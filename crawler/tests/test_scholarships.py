"""Approved external scholarship sources."""

import copy
import json

import pytest
from scrapy.http import HtmlResponse, Request

from gradcrawl.manifest import apply_scholarships, connect, load_seeds
from gradcrawl.spiders.discover import DiscoverSpider

DATA = {"approved": "test review", "sources": [
    {"id": "sch-x", "name": "X Fellowship", "org": "X Foundation", "start_urls": ["https://x.org/fellowship/"],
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
    assert {"sch-fulbright", "sch-nsf-grfp"} <= ids and data["approved"]
    apply_scholarships(connect(":memory:"), data)
