"""Find official admissions, funding and faculty pages for each seeded department.

    uv run scrapy crawl discover -O data/discovered.jsonl
    uv run scrapy crawl discover -a db=other.db -s JOBDIR=data/job   # resumable

Needs the seed manifest first: uv run python -m gradcrawl.manifest --directory <IPEDS HD.csv>

Starts from each seed's start URLs and from sitemaps listed in robots.txt, stays inside
the seed's scope prefixes over HTTPS, and follows only tagged or hub links. TrustMiddleware
(gradcrawl/trust.py) refuses anything else; refusals and relevant links to unapproved hosts
land in the manifest's review table.
"""

import re
from collections import defaultdict
from datetime import datetime, timezone
from urllib.parse import urlsplit

import scrapy
from scrapy.http import TextResponse
from scrapy.spiders import SitemapSpider

from gradcrawl.classify import FUNDING_BODY, TAGS, classify, is_cs, is_facet, is_hub, is_nav, is_skipped
from gradcrawl.manifest import DEFAULT_DB
from gradcrawl.scope import normalize
from gradcrawl.spiders.base import ManifestMixin


class DiscoverSpider(ManifestMixin, SitemapSpider):
    name = "discover"
    sitemap_rules = [("", "parse_page")]

    def __init__(self, db: str = str(DEFAULT_DB), programs: str | None = None, *args, **kwargs):
        self.init_manifest(db, programs)
        self.allowed_domains = sorted(self.seeds.allowed_domains())
        self.sitemap_urls = [f"https://{h}/robots.txt" for h in sorted(self.seeds.start_hosts())]
        # Only follow sitemaps (from robots.txt or sitemap indexes) on approved hosts; TrustMiddleware rechecks.
        self.sitemap_follow = [rf"^https://([^/]+\.)?{re.escape(d)}/" for d in self.allowed_domains]
        self.found: dict[str, set[str]] = defaultdict(set)
        super().__init__(*args, **kwargs)

    async def start(self):
        for d in self.seeds.depts:
            for url in d["start_urls"]:
                yield scrapy.Request(url, self.parse_page, errback=self.on_error, meta={"via": "seed", "program": d["id"]})
        async for req in super().start():
            yield req

    def sitemap_filter(self, entries):
        index = getattr(entries, "type", None) == "sitemapindex"
        for e in entries:
            loc = normalize(e["loc"])
            if not loc.startswith("https://"):
                continue
            m = self.seeds.match(loc)
            useful = m and not is_skipped(loc) and (
                (classify(loc) and self.keep(loc, "", m[1]))
                or (m[1] == "institution" and is_cs(loc))  # e.g. the CS major page that links to the department
            )
            if index or useful:
                e["loc"] = loc
                yield e

    def sitemap_request(self, loc, callback, entry, *, source, response):
        if source == "urlset":
            meta = {"via": "sitemap", "parent": response.url, "program": self.seeds.dept_for(loc)}
            return scrapy.Request(loc, callback=callback, errback=self.on_error, meta=meta,
                                  priority=self.priority(loc, "", nav_counts=False))
        # sitemap files may sit outside the program's path prefix
        return scrapy.Request(loc, callback=callback, errback=self.on_error, meta={"sitemap": True})

    @staticmethod
    def keep(url: str, title: str, purpose: str) -> bool:
        """Under whole-institution scope, record only CS pages and graduate-school-wide pages."""
        return purpose != "institution" or is_cs(url, title) or "graduate" in f"{url} {title}".lower()

    @staticmethod
    def wanted(link: str, text: str, purpose: str, on_cs_page: bool) -> bool:
        """Whether to follow a link. From a university homepage, head for the CS department first."""
        if purpose != "institution" or on_cs_page:
            return bool(classify(link, text)) or is_hub(link, text)
        return is_cs(link, text) or is_nav(link, text)

    @staticmethod
    def priority(link: str, text: str, nav_counts: bool) -> int:
        """CS pages first (tagged ones before the rest), then navigation toward the department, then other
        tagged pages (graduate-school-wide), so a crawl from a homepage reaches the department early."""
        cs, tagged = is_cs(link, text), bool(classify(link, text))
        if cs:
            return 30 if tagged else 20
        if nav_counts and is_nav(link, text):
            return 10
        return 5 if tagged else 0

    def parse_page(self, response):
        url = normalize(response.url)
        m = self.seeds.match(url)
        if m is None or not url.startswith("https://") or not isinstance(response, TextResponse):
            return  # redirected out of scope, or not an HTML/text page
        dept, purpose = m
        title = " ".join(response.css("title::text").get(default="").split())
        anchor = response.meta.get("anchor", "")
        on_cs_page = is_cs(url, f"{title} {anchor}")
        tags = classify(url, f"{title} {anchor}")
        if purpose == "scholarship" and "funding" not in tags:
            tags = sorted([*tags, "funding"])  # every page of an approved award is about that award
        if {"phd", "admissions"} & set(tags) and "funding" not in tags:
            if FUNDING_BODY.search(response.xpath("string(//body)").get(default="")):
                tags = sorted([*tags, "funding"])
        if tags and self.keep(url, f"{title} {anchor}", purpose):
            self.found[dept].update(tags)
            self.logger.info("found %s [%s] %s", dept, ",".join(tags), url)  # visible mid-run; the feed file is buffered
            item = {
                "dept_id": dept,
                "url": url,
                "tags": tags,
                "title": title,
                "via": response.meta.get("via", "link"),
                "parent": response.meta.get("parent"),
                "depth": response.meta.get("depth", 0),
                "status": response.status,
                "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
            self.save_page(item)
            yield item
        for a in response.css("a[href]"):
            link = normalize(response.urljoin(a.attrib["href"]))
            text = " ".join(" ".join(a.css("::text").getall()).split())
            if is_skipped(link) or is_facet(urlsplit(link).query):
                continue
            if not link.startswith("https://") or self.seeds.dept_for(link) != dept:
                p = urlsplit(link)
                if p.scheme in ("http", "https") and not self.seeds.host_allowed(p.hostname) and classify(link, text):
                    self.review(dept, link, "unapproved host", parent=url)  # E1-02.02
                continue
            if self.wanted(link, text, self.seeds.match(link)[1], on_cs_page):
                priority = self.priority(link, text, nav_counts=not on_cs_page)
                yield scrapy.Request(
                    link, self.parse_page, errback=self.on_error, priority=priority,
                    meta={"via": "link", "parent": url, "anchor": text, "program": dept},
                )

    def on_error(self, failure):
        if not self.review_refusal(failure):
            self.logger.warning("fetch failed %s: %s", failure.request.url, failure.getErrorMessage())

    def save_page(self, item: dict) -> None:
        """Discovered pages live in the manifest, keyed by program and URL, so reruns and resumes never duplicate."""
        with self.conn:
            self.conn.execute(
                "insert into pages (program_id, url, tags, title, via, parent, depth, first_seen, last_seen)"
                " values (?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " on conflict (program_id, url) do update set tags = excluded.tags, title = excluded.title,"
                " last_seen = excluded.last_seen",
                (item["dept_id"], item["url"], ",".join(item["tags"]), item["title"], item["via"], item["parent"],
                 item["depth"], item["checked_at"], item["checked_at"]),
            )

    def closed(self, reason):
        # E1-03.09: a program missing a page type needs an operator look. Only a finished crawl proves a miss;
        # a crawl cut short (timeout, Ctrl-C) just logs it.
        for d in self.seeds.depts:
            if d.get("kind") == "scholarship":
                continue  # an award has no PhD/faculty pages to miss
            for tag in sorted(set(TAGS) - self.found[d["id"]]):
                self.logger.warning("%s: no %s page found", d["id"], tag)
                if reason == "finished":
                    self.review(d["id"], d["start_urls"][0], f"missing page: {tag}")
        if self.reviewed:
            self.logger.warning("%d sources sent to the review table", len(self.reviewed))
        self.conn.close()
