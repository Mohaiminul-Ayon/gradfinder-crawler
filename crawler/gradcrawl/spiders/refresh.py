"""E1-04 daily refresh: recheck every discovered page and queue only real content changes for extraction.

    uv run scrapy crawl refresh                # all pages in data/manifest.db
    uv run scrapy crawl refresh -a db=other.db

Per page: conditional request (ETag / Last-Modified) → 304 is unchanged. Otherwise the main text is
fingerprinted; the same fingerprint is unchanged (menus, footers and spacing don't count), a new one is
stored and queued once in extract_queue. A failed fetch never advances last_success; after
MAX_FAILURES failures in a row the page goes to review. Each run is recorded in the runs table.
"""

from urllib.parse import urlsplit

import scrapy
from scrapy.http import TextResponse

from gradcrawl import links
from gradcrawl.admissions import portal_links
from gradcrawl.countries import is_abroad
from gradcrawl.extract import LISTED, page_score
from gradcrawl.manifest import DEFAULT_DB
from gradcrawl.pagetext import fingerprint, main_text
from gradcrawl.scope import domain_of
from gradcrawl.spiders.base import ManifestMixin, now

MAX_FAILURES = 3


def may_link_portal(page) -> bool:
    return bool({"admissions", "grad", "phd"} & set((page["tags"] or "").split(",")))


class RefreshSpider(ManifestMixin, scrapy.Spider):
    name = "refresh"
    custom_settings = {"DEPTH_LIMIT": 0, "RETRY_TIMES": 1}

    def __init__(self, db: str = str(DEFAULT_DB), programs: str | None = None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.init_manifest(db, programs)
        self.allowed_domains = sorted(self.seeds.allowed_domains())
        self.abroad = {d["id"] for d in self.seeds.depts if d.get("kind") != "scholarship" and is_abroad(d["country"])}
        self.counts = {"unchanged": 0, "changed": 0, "failed": 0}
        with self.conn:
            self.run_id = self.conn.execute(
                "insert into runs (kind, started_at) values ('refresh', ?)", (now(),)).lastrowid

    def pages(self):
        rows = self.conn.execute(
            "select program_id, url, tags, via, etag, last_modified, content_hash, fail_count, portal_at from pages order by program_id, url"
        ).fetchall()
        return [r for r in rows if self.only is None or r["program_id"] in self.only]

    async def start(self):
        for p in self.pages():
            headers = {}
            known = p["content_hash"] and (p["portal_at"] or not may_link_portal(p))  # else get the whole page once, for its links
            if known and p["etag"]:
                headers["If-None-Match"] = p["etag"]
            if known and p["last_modified"]:
                headers["If-Modified-Since"] = p["last_modified"]
            yield scrapy.Request(
                p["url"], self.parse, errback=self.on_error, headers=headers, dont_filter=True,
                priority=round(10 * (page_score(p) + LISTED * (p["via"] == "seed" and p["program_id"] in self.abroad))),  # a run cut short has fetched the most useful pages
                meta={"program": p["program_id"], "page": dict(p), "handle_httpstatus_list": [304]},
            )

    def parse(self, response):
        page, t = response.meta["page"], now()
        if response.status == 304:
            self.unchanged(page, t)
            return
        if response.status != 200 or not isinstance(response, TextResponse):
            self.failed(page, f"HTTP {response.status}")
            return
        # the US pages keep the text they were read with
        text = main_text(response.text, unclosed_menus=page["program_id"] in self.abroad)
        h = fingerprint(text)
        etag = response.headers.get(b"ETag", b"").decode("latin-1") or None
        modified = response.headers.get(b"Last-Modified", b"").decode("latin-1") or None
        with self.conn:
            self.conn.execute(
                "update pages set etag = ?, last_modified = ?, last_success = ?, last_attempt = ?, fail_count = 0"
                " where program_id = ? and url = ?", (etag, modified, t, t, page["program_id"], page["url"]))
            if "faculty" in (page["tags"] or "") and (h != page["content_hash"] or not self.conn.execute(
                    "select 1 from page_links where program_id = ? and url = ? and kind != 'portal' limit 1",
                    (page["program_id"], page["url"])).fetchone()):
                anchors = [(a.attrib.get("href"), " ".join(a.css("::text").getall())) for a in response.css("a[href]")]
                links.save(self.conn, page["program_id"], page["url"], links.page_links(response.url, anchors))
            if may_link_portal(page):
                links.save(self.conn, page["program_id"], page["url"], portal_links(
                    response.url, response.text, domain_of(urlsplit(page["url"]).hostname or "")), portal=True)
                self.conn.execute("update pages set portal_at = ? where program_id = ? and url = ?",
                                  (t, page["program_id"], page["url"]))
            if h == page["content_hash"]:
                self.counts["unchanged"] += 1
                return
            self.conn.execute(
                "update pages set content_hash = ?, text = ?, changed_at = ? where program_id = ? and url = ?",
                (h, text, t, page["program_id"], page["url"]))
            self.conn.execute(
                "insert into extract_queue (url, content_hash, program_id, queued_at) values (?, ?, ?, ?)"
                " on conflict do nothing", (page["url"], h, page["program_id"], t))
        self.counts["changed"] += 1
        self.logger.info("changed %s %s", page["program_id"], page["url"])

    def unchanged(self, page, t):
        with self.conn:
            self.conn.execute(
                "update pages set last_success = ?, last_attempt = ?, fail_count = 0 where program_id = ? and url = ?",
                (t, t, page["program_id"], page["url"]))
        self.counts["unchanged"] += 1

    def failed(self, page, why: str):
        with self.conn:
            self.conn.execute(
                "update pages set last_attempt = ?, fail_count = coalesce(fail_count, 0) + 1"
                " where program_id = ? and url = ?", (now(), page["program_id"], page["url"]))
            fails = self.conn.execute("select fail_count from pages where program_id = ? and url = ?",
                                      (page["program_id"], page["url"])).fetchone()[0]
        self.counts["failed"] += 1
        self.logger.warning("refresh failed (%d in a row) %s: %s", fails, page["url"], why)
        if fails >= MAX_FAILURES:
            self.review(page["program_id"], page["url"], f"fetch failing ({MAX_FAILURES}+ tries)")

    def on_error(self, failure):
        self.review_refusal(failure)
        self.failed(failure.request.meta["page"], failure.getErrorMessage())

    def closed(self, reason):
        with self.conn:
            self.conn.execute(
                "update runs set finished_at = ?, reason = ?, unchanged = ?, changed = ?, failed = ? where id = ?",
                (now(), reason, self.counts["unchanged"], self.counts["changed"], self.counts["failed"], self.run_id))
        self.logger.info("refresh %s: %s", reason, self.counts)
        self.conn.close()
