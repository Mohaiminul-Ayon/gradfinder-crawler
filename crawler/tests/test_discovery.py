"""E1-03 program link discovery: from a university homepage to the CS PhD pages, offline."""

import json

from scrapy.http import HtmlResponse, Request

from gradcrawl import settings as crawl_settings
from gradcrawl.manifest import connect
from gradcrawl.scope import Seeds
from gradcrawl.spiders.discover import DiscoverSpider
from gradcrawl.trust import check_request

HOME = "https://www.x.edu/"
SITE = {
    HOME: ("X University", [
        ("/academics/", "Academics"), ("/athletics/", "Athletics"), ("/news/", "News"),
        ("/about/", "About X"), ("/undergraduate/apply", "Apply"), ("https://x.edu.evil.com/cs", "Computer Science"),
    ]),
    "https://www.x.edu/academics/": ("Academics", [
        ("https://engineering.x.edu/", "College of Engineering"), ("/history/", "History"),
    ]),
    "https://engineering.x.edu/": ("College of Engineering", [
        ("https://cs.x.edu/", "Department of Computer Science"), ("/mechanical/", "Mechanical Engineering"),
    ]),
    "https://engineering.x.edu/mechanical/": ("Mechanical Engineering", []),
    "https://cs.x.edu/": ("Computer Science", [
        ("/graduate/phd/", "PhD Program"), ("/people/faculty/", "Faculty"), ("/about/", "About"),
    ]),
    "https://cs.x.edu/graduate/phd/": ("PhD in Computer Science", [], "All admitted students receive a stipend."),
    "https://cs.x.edu/people/faculty/": ("Faculty", []),
}


def page(url):
    title, links, *body = SITE[url]
    anchors = "".join(f'<a href="{h}">{t}</a>' for h, t in links)
    return f"<html><head><title>{title}</title></head><body><p>{''.join(body)}</p>{anchors}</body></html>".encode()


def manifest(tmp_path, scope):
    db = tmp_path / "m.db"
    conn = connect(db)
    with conn:
        conn.execute("insert into institutions (id, name, country, start_url, source, grad_relevance, city, state, updated_at) values ('ipeds:1', 'X University', 'US', ?, 'test', 'yes', null, null, 'now')", (HOME,))
        conn.execute("insert into programs (id, institution_id, department, program, start_urls, scope, override, source) values ('x-cs', 'ipeds:1', 'CS', 'PhD', ?, ?, 0, 'test')",
                     (json.dumps([scope[0]["prefix"]]), json.dumps(scope)))
    conn.close()
    return db


def crawl(spider):
    """Breadth-first offline crawl with Scrapy's rules: dedupe, DEPTH_LIMIT and the trust check."""
    queue = [Request(d["start_urls"][0], meta={"depth": 0, "via": "seed", "program": d["id"]}) for d in spider.seeds.depts]
    seen, fetched, items = set(), [], []
    while queue:
        req = queue.pop(0)
        if req.url in seen or req.meta["depth"] > crawl_settings.DEPTH_LIMIT:
            continue
        seen.add(req.url)
        if check_request(req.url, spider.seeds, is_public=lambda h: True) or req.url not in SITE:
            continue
        fetched.append(req.url)
        for out in spider.parse_page(HtmlResponse(req.url, body=page(req.url), request=req, encoding="utf-8")):
            if isinstance(out, dict):
                items.append(out)
            else:
                out.meta["depth"] = req.meta["depth"] + 1
                queue.append(out)
    return fetched, items


INSTITUTION = [{"prefix": HOME, "purpose": "institution"}]


# E1-03.03: from the homepage, the crawl reaches the CS PhD page within the depth limit, across subdomains
def test_homepage_reaches_cs_phd_page(tmp_path):
    spider = DiscoverSpider(db=str(manifest(tmp_path, INSTITUTION)))
    fetched, items = crawl(spider)
    phd = next(i for i in items if i["url"] == "https://cs.x.edu/graduate/phd/")
    assert phd["tags"] == ["funding", "phd"] and phd["depth"] == 4
    assert any(i["url"] == "https://cs.x.edu/people/faculty/" and i["tags"] == ["faculty"] for i in items)


# E1-03.06: unrelated sections are not queued; lookalike hosts are not ours
def test_unrelated_sections_not_fetched(tmp_path):
    fetched, _ = crawl(DiscoverSpider(db=str(manifest(tmp_path, INSTITUTION))))
    for url in ("https://www.x.edu/athletics/", "https://www.x.edu/news/", "https://www.x.edu/history/",
                "https://www.x.edu/about/", "https://www.x.edu/undergraduate/apply", "https://cs.x.edu/about/",
                "https://x.edu.evil.com/cs"):
        assert url not in fetched


# E1-03.08: every page keeps the page that led to it
def test_lineage_recorded(tmp_path):
    _, items = crawl(DiscoverSpider(db=str(manifest(tmp_path, INSTITUTION))))
    by_url = {i["url"]: i for i in items}
    assert by_url["https://cs.x.edu/graduate/phd/"]["parent"] == "https://cs.x.edu/"


# Whole-institution scope covers the university's domain only; exact prefixes stay exact
def test_institution_scope_covers_domain_only():
    s = Seeds([{"id": "x-cs", "institution": "X", "department": "CS", "country": "US", "program": "PhD",
                "start_urls": [HOME], "source": "t", "scope": INSTITUTION}])
    assert all(s.host_allowed(h) for h in ("www.x.edu", "x.edu", "cs.x.edu", "a.b.x.edu"))
    assert not any(s.host_allowed(h) for h in ("x.edu.evil.com", "notx.edu", "evil.com"))
    assert check_request("https://cs.x.edu/phd/", s, is_public=lambda h: True) is None
    d = Seeds([{"id": "y-cs", "institution": "Y", "department": "CS", "country": "US", "program": "PhD",
                "start_urls": ["https://cs.y.edu/"], "source": "t", "scope": [{"prefix": "https://cs.y.edu/", "purpose": "department"}]}])
    assert not d.host_allowed("www.y.edu") and not d.host_allowed("ai.cs.y.edu")


def test_institution_domain_is_the_edu_name():
    s = Seeds([{"id": "mit-cs", "institution": "MIT", "department": "CS", "country": "US", "program": "PhD",
                "start_urls": ["https://web.mit.edu/"], "source": "t",
                "scope": [{"prefix": "https://web.mit.edu/", "purpose": "institution"}]}])
    assert s.host_allowed("www.eecs.mit.edu") and s.host_allowed("mit.edu") and not s.host_allowed("mit.edu.evil.com")


def test_exact_prefix_wins_over_institution():
    s = Seeds([
        {"id": "x-ms", "institution": "X", "department": "CS", "country": "US", "program": "MS",
         "start_urls": [HOME], "source": "t", "scope": INSTITUTION},
        {"id": "x-phd", "institution": "X", "department": "CS", "country": "US", "program": "PhD",
         "start_urls": ["https://cs.x.edu/phd/"], "source": "t", "scope": [{"prefix": "https://cs.x.edu/phd/", "purpose": "program"}]},
    ])
    assert s.match("https://cs.x.edu/phd/funding") == ("x-phd", "program")
    assert s.match("https://cs.x.edu/people/") == ("x-ms", "institution")


# E1-03.09: a finished crawl that missed a page type opens a review task; a cut-short crawl does not
def test_misses_become_review_tasks_only_when_finished(tmp_path):
    db = manifest(tmp_path, INSTITUTION)
    spider = DiscoverSpider(db=str(db))
    spider.found["x-cs"] = {"phd", "funding", "faculty"}
    spider.closed("closespider_timeout")
    spider = DiscoverSpider(db=str(db))
    spider.found["x-cs"] = {"phd", "funding", "faculty"}
    spider.closed("finished")
    conn = connect(db)
    rows = [tuple(r) for r in conn.execute("select program_id, url, reason from review")]
    conn.close()
    assert rows == [("x-cs", HOME, "missing page: admissions")]


# E1-03.10: rerunning or resuming never duplicates discovered pages
def test_rerun_does_not_duplicate_pages(tmp_path):
    db = manifest(tmp_path, INSTITUTION)
    for _ in range(2):
        crawl(DiscoverSpider(db=str(db)))
    conn = connect(db)
    urls = [r[0] for r in conn.execute("select url from pages")]
    lineage = conn.execute("select parent from pages where url = 'https://cs.x.edu/graduate/phd/'").fetchone()[0]
    conn.close()
    assert len(urls) == len(set(urls)) and "https://cs.x.edu/graduate/phd/" in urls
    assert lineage == "https://cs.x.edu/"
