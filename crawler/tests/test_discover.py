import asyncio
import json

from scrapy.http import HtmlResponse, Request
from scrapy.spiders.sitemap import Sitemap

from gradcrawl.manifest import apply_country, connect
from gradcrawl.spiders.discover import DiscoverSpider

PAGE = b"""<html><head><title>PhD Admissions</title></head><body>
<a href="/graduate/funding#x">Funding</a>
<a href="/academics/">Academics</a>
<a href="/about">About us</a>
<a href="/news/phd-funding">News</a>
<a href="http://cs.x.edu/faculty">Faculty (http)</a>
<a href="https://other.edu/admissions">Other school</a>
<a href="/files/deadlines.pdf">Deadlines PDF</a>
</body></html>"""


def spider(tmp_path):
    db = tmp_path / "m.db"
    conn = connect(db)
    with conn:
        conn.execute("insert into institutions (id, name, country, start_url, source, grad_relevance, city, state, updated_at) values ('ipeds:1', 'X', 'US', 'https://x.edu/', 'test', 'yes', null, null, 'now')")
        conn.execute("insert into programs (id, institution_id, department, program, start_urls, scope, override, source) values ('x-cs', 'ipeds:1', 'CS', 'PhD', ?, ?, 1, 'test')",
                     (json.dumps(["https://cs.x.edu/"]), json.dumps([{"prefix": "https://cs.x.edu/", "purpose": "department"}])))
    conn.close()
    return DiscoverSpider(db=str(db))


def response(url, body=PAGE, meta=None):
    req = Request(url, meta={"depth": 1, **(meta or {})})
    return HtmlResponse(url, body=body, request=req, encoding="utf-8")


def test_parse_page_emits_item_and_follows_only_in_scope_useful_links(tmp_path):
    s = spider(tmp_path)
    out = list(s.parse_page(response("https://cs.x.edu/graduate/phd", meta={"via": "seed"})))
    items = [o for o in out if isinstance(o, dict)]
    links = sorted(o.url for o in out if isinstance(o, Request))
    assert len(items) == 1
    assert items[0]["dept_id"] == "x-cs" and items[0]["tags"] == ["admissions", "phd"] and items[0]["via"] == "seed"
    assert links == ["https://cs.x.edu/academics/", "https://cs.x.edu/graduate/funding"]
    funding = next(o for o in out if isinstance(o, Request) and o.url.endswith("funding"))
    assert all(r.method == "GET" and r.errback == s.on_error for r in out if isinstance(r, Request))
    assert funding.meta["parent"] == "https://cs.x.edu/graduate/phd"


def test_redirect_out_of_scope_is_dropped(tmp_path):
    assert list(spider(tmp_path).parse_page(response("https://other.edu/admissions"))) == []


def test_untagged_page_still_follows_links_but_emits_nothing(tmp_path):
    body = b"<title>About</title><a href='/graduate/admissions'>Apply</a>"
    out = list(spider(tmp_path).parse_page(response("https://cs.x.edu/about", body=body)))
    assert [type(o) for o in out] == [Request]


def test_approved_program_page_is_kept_whatever_its_address(tmp_path):
    apply_country(connect(tmp_path / "m.db"), {"approved": "checked", "country": "Germany", "code": "de", "universities": [
        {"id": "x", "name": "X", "city": "X", "url": "https://www.uni-x.de/", "degrees": ["ms"], "pages": ["https://www.uni-x.de/en/619499.html"]}]})
    s = DiscoverSpider(db=str(tmp_path / "m.db"))
    page = response("https://www.uni-x.de/en/619499.html", b"<title>Informatics</title>", {"via": "seed"})
    assert [o["tags"] for o in s.parse_page(page)] == [["grad"]]


def test_anchor_text_tags_page(tmp_path):
    body = b"<title>Support</title>"
    out = list(spider(tmp_path).parse_page(response("https://cs.x.edu/grad/support", body, {"anchor": "Stipend"})))
    assert out[0]["tags"] == ["funding"]


def test_sitemap_filter_keeps_index_entries_and_useful_in_scope_urls(tmp_path):
    s = spider(tmp_path)
    urlset = Sitemap(b"""<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://cs.x.edu/graduate/admissions</loc></url>
      <url><loc>https://cs.x.edu/about</loc></url>
      <url><loc>https://cs.x.edu/news/admissions-day</loc></url>
      <url><loc>https://other.edu/admissions</loc></url>
      <url><loc>http://cs.x.edu/funding</loc></url></urlset>""")
    assert [e["loc"] for e in s.sitemap_filter(urlset)] == ["https://cs.x.edu/graduate/admissions"]
    index = Sitemap(b"""<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>https://cs.x.edu/page-sitemap.xml</loc></sitemap></sitemapindex>""")
    assert [e["loc"] for e in s.sitemap_filter(index)] == ["https://cs.x.edu/page-sitemap.xml"]


def test_start_yields_seed_pages_and_robots(tmp_path):
    s = spider(tmp_path)

    async def collect():
        return [r async for r in s.start()]

    s._obey_robotstxt = True
    reqs = asyncio.run(collect())
    assert [r.url for r in reqs] == ["https://cs.x.edu/", "https://cs.x.edu/robots.txt"]
    assert reqs[0].method == "GET" and reqs[0].errback == s.on_error


def test_funding_in_phd_page_body_adds_funding_tag(tmp_path):
    body = b"<title>PhD Program</title><p>All admitted students receive a stipend.</p>"
    out = list(spider(tmp_path).parse_page(response("https://cs.x.edu/graduate/phd", body)))
    assert out[0]["tags"] == ["funding", "phd"]


def test_funding_words_in_unrelated_page_body_ignored(tmp_path):
    body = b"<title>Faculty</title><p>Hiring a research assistantship.</p>"
    out = list(spider(tmp_path).parse_page(response("https://cs.x.edu/people/faculty", body)))
    assert out[0]["tags"] == ["faculty"]


def test_only_sitemaps_on_approved_hosts_are_followed(tmp_path):
    s = spider(tmp_path)
    assert any(rx.search("https://cs.x.edu/sitemap.xml") for rx in s._follow)
    assert not any(rx.search("https://www.x.edu/sitemap.xml") for rx in s._follow)
    assert not any(rx.search("https://cs.x.edu.evil.com/sitemap.xml") for rx in s._follow)
