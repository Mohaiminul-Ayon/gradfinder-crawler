"""Approved external scholarship sources."""

import copy
import json

import pytest
from scrapy.http import HtmlResponse, Request

from gradcrawl.manifest import apply_scholarships, connect, load_seeds
from gradcrawl.spiders.discover import DiscoverSpider

DATA = {"approved": "test review", "sources": [
    {"id": "sch-x", "name": "X Fellowship", "org": "X Foundation", "country": "Germany", "start_urls": ["https://x.org/fellowship/"],
     "scope": [{"prefix": "https://x.org/fellowship/", "purpose": "scholarship"}]}]}


def test_sources_load_as_seeds(tmp_path):
    db = tmp_path / "m.db"
    conn = connect(db)
    apply_scholarships(conn, copy.deepcopy(DATA))
    conn.close()
    seeds = load_seeds(db)
    d = seeds.depts[0]
    assert (d["id"], d["kind"], d["institution"], d["program"]) == ("sch-x", "scholarship", "X Foundation", "X Fellowship")
    assert seeds.host_allowed("x.org") and seeds.dept_for("https://x.org/fellowship/eligibility") == "sch-x"
    assert seeds.dept_for("https://x.org/jobs/") is None


@pytest.mark.parametrize("mutate", [
    lambda d: d.pop("approved"),
    lambda d: d["sources"][0]["scope"][0].update(purpose="institution"),
    lambda d: d["sources"][0].pop("country"),
    lambda d: d["sources"][0].update(start_urls=["http://x.org/fellowship/"]),
])
def test_bad_sources_refused(tmp_path, mutate):
    data = copy.deepcopy(DATA)
    mutate(data)
    with pytest.raises(ValueError):
        apply_scholarships(connect(tmp_path / "m.db"), data)


def test_every_award_page_is_kept_and_no_misses(tmp_path):
    db = tmp_path / "m.db"
    conn = connect(db)
    apply_scholarships(conn, copy.deepcopy(DATA))
    conn.close()
    s = DiscoverSpider(db=str(db))
    resp = HtmlResponse("https://x.org/fellowship/", body=b"<title>X Fellowship</title><p>About</p>",
                        request=Request("https://x.org/fellowship/", meta={"depth": 0}), encoding="utf-8")
    items = [o for o in s.parse_page(resp) if isinstance(o, dict)]
    assert items[0]["tags"] == ["funding"]
    s.found.clear()
    s.closed("finished")
    conn = connect(db)
    assert conn.execute("select count(*) from review").fetchone()[0] == 0


def test_real_sources_file():
    data = json.load(open("scholarships.json", encoding="utf-8"))
    ids = {s["id"] for s in data["sources"]}
    assert {"sch-fulbright", "sch-nsf-grfp", "sch-daad-master"} <= ids and data["approved"]
    apply_scholarships(connect(":memory:"), data)


def test_reapplying_keeps_the_crawl_time_and_drops_removed_sources():
    conn = connect(":memory:")
    two = copy.deepcopy(DATA)
    two["sources"].append({**two["sources"][0], "id": "sch-y"})
    apply_scholarships(conn, two)
    conn.execute("update scholarship_sources set crawled_at = '2027-01-01'")
    apply_scholarships(conn, copy.deepcopy(DATA))
    assert [tuple(r) for r in conn.execute("select id, country, crawled_at from scholarship_sources")] == [("sch-x", "Germany", "2027-01-01")]


@pytest.mark.parametrize("subject, same", [
    ("X Peace Fellowship Program", True), ("The X's Peace Award (XPA)", True), ("X Star Scholarship", False), ("X", False)])
def test_same_award(subject, same):
    from gradcrawl.publish import same_award
    assert same_award("X Peace Fellowship", subject) is same
