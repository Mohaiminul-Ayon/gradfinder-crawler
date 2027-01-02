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

from gradcrawl.classify import FUNDING_BODY, HOW_TO_APPLY, TAGS, classify, crawl_value, is_cs, is_facet, is_hub, is_nav, is_skipped, is_university_wide
from gradcrawl.countries import is_abroad
from gradcrawl.manifest import DEFAULT_DB
from gradcrawl.scope import department_sites, normalize, on_site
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
        self.home = home = {d["id"]: [s["prefix"] for s in d["scope"] if s["purpose"] == "institution"][:1] for d in self.seeds.depts}
        self.abroad = {d["id"]: d.get("kind") != "scholarship" and is_abroad(d["country"]) for d in self.seeds.depts}
        self.sites = {d["id"]: department_sites([u for u in d["start_urls"] if home[d["id"]] and u not in home[d["id"]]])
                      for d in self.seeds.depts}  # the CS department's own pages under whole-institution scope
        super().__init__(*args, **kwargs)

    async def start(self):
        for d in self.seeds.depts:
            for url in d["start_urls"]:
                # a country's list names up to ten pages of a university: fetched before any link found on them
                yield scrapy.Request(url, self.parse_page, errback=self.on_error, priority=50 if self.abroad[d["id"]] else 0,
                                     meta={"via": "seed", "program": d["id"], "listed": self.abroad[d["id"]] and url not in self.home[d["id"]]})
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
                (classify(loc, abroad=self.abroad[m[0]]) and self.keep(loc, "", m[1], on_site(loc, self.sites[m[0]])))
                or (m[1] == "institution" and is_cs(loc))  # e.g. the CS major page that links to the department
            )
            if index or useful:
                e["loc"] = loc
                yield e

    def sitemap_request(self, loc, callback, entry, *, source, response):
        if source == "urlset":
            meta = {"via": "sitemap", "parent": response.url, "program": self.seeds.dept_for(loc)}
            return scrapy.Request(loc, callback=callback, errback=self.on_error, meta=meta,
                                  priority=self.priority(loc, "", nav_counts=False,
                                                         in_dept=on_site(loc, self.sites.get(meta["program"], [])),
                                                         abroad=self.abroad.get(meta["program"], False)))
        # sitemap files may sit outside the program's path prefix
        return scrapy.Request(loc, callback=callback, errback=self.on_error, meta={"sitemap": True})

    @staticmethod
    def keep(url: str, title: str, purpose: str, in_dept: bool = False) -> bool:
        """Under whole-institution scope, record only CS pages and graduate-school-wide pages."""
        return purpose != "institution" or in_dept or is_cs(url, title) or "graduate" in f"{url} {title}".lower() \
            or is_university_wide(url, title)

    @staticmethod
    def wanted(link: str, text: str, purpose: str, on_cs_page: bool, abroad: bool = False) -> bool:
        """Whether to follow a link. From a university homepage, head for the CS department first."""
        if purpose != "institution" or on_cs_page:
            return bool(classify(link, text, abroad)) or is_hub(link, text)
        return is_cs(link, text) or is_nav(link, text) or is_university_wide(link, text)

    @staticmethod
    def priority(link: str, text: str, nav_counts: bool, in_dept: bool = False, abroad: bool = False) -> int:
        """CS pages first (most useful first), then navigation toward the department, then other
        tagged pages (graduate-school-wide), so a crawl from a homepage reaches the department early."""
        if in_dept or is_cs(link, text):
            return crawl_value(link, text, abroad)
        if is_university_wide(link, text) and HOW_TO_APPLY.search(f"{link} {text}"):
            return 38  # the graduate school's own list of what to send, before the CS degree pages
        if nav_counts and is_nav(link, text):
            return 10
        return 5 if classify(link, text, abroad) else 0

    def parse_page(self, response):
        url = normalize(response.url)
        m = self.seeds.match(url)
        if m is None or not url.startswith("https://") or not isinstance(response, TextResponse):
            return  # redirected out of scope, or not an HTML/text page
        dept, purpose = m
        abroad = self.abroad[dept]
        title = " ".join(response.css("title::text").get(default="").split())
        anchor = response.meta.get("anchor", "")
        # a listed page that moved is still the page that was listed
        listed = response.meta.get("listed", False)
        in_dept = listed or on_site(url, self.sites[dept])
        on_cs_page = in_dept or is_cs(url, f"{title} {anchor}")
        tags = classify(url, f"{title} {anchor}", abroad)
        if purpose == "scholarship" and "funding" not in tags:
            tags = sorted([*tags, "funding"])  # every page of an approved award is about that award
        if not tags and purpose == "program" and response.meta.get("via") == "seed":
            tags = ["grad"]  # opened and approved by hand, whatever its address says (www.uni-x.de/en/619499.html)
        if {"phd", "admissions"} & set(tags) and "funding" not in tags:
            if FUNDING_BODY.search(response.xpath("string(//body)").get(default="")):
                tags = sorted([*tags, "funding"])
        # the university's general fee or language page that a listed page links to
        linked = response.meta.get("linked") and {"admissions", "funding"} & set(tags)
        if tags and (linked or self.keep(url, f"{title} {anchor}", purpose, in_dept)):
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
            if self.wanted(link, text, self.seeds.match(link)[1], on_cs_page, abroad):
                priority = self.priority(link, text, nav_counts=not on_cs_page, in_dept=listed or on_site(link, self.sites[dept]), abroad=abroad)
                yield scrapy.Request(
                    link, self.parse_page, errback=self.on_error, priority=priority,
                    meta={"via": "link", "parent": url, "anchor": text, "program": dept, "linked": listed},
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
            for tag in sorted(set(TAGS) - {"grad"} - self.found[d["id"]]):
                self.logger.warning("%s: no %s page found", d["id"], tag)
                if reason == "finished":
                    self.review(d["id"], d["start_urls"][0], f"missing page: {tag}")
        if self.reviewed:
            self.logger.warning("%d sources sent to the review table", len(self.reviewed))
        self.conn.close()
