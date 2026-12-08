"""All US CS departments from IPEDS completions (MVP scope v2)."""

import csv
import json

import pytest

from gradcrawl.departments import build, cs_degrees, main
from gradcrawl.manifest import connect, import_directory, load_seeds, read_directory

BETA = {"programs": [{
    "id": "alpha-cs", "institution_id": "ipeds:100001", "department": "Computer Science", "program": "PhD in CS",
    "override": {"start_urls": ["https://cs.alpha.edu/phd/"], "scope": [{"prefix": "https://cs.alpha.edu/", "purpose": "department"}],
                 "approved": "test review"},
}]}


def degrees():
    return cs_degrees(csv.DictReader(open("tests/fixtures/c_sample.csv", encoding="utf-8")))


def test_cs_degrees_from_completions():
    d = degrees()
    assert d == {"100001": {"phd", "ms"}, "100002": {"ms"}, "100004": {"phd"}, "100007": {"phd"}}
    # bachelor's only (100003), second majors (100004 ms), zero awards (100008) and non-CS codes (100005) don't count


def test_build_programs(tmp_path):
    db = tmp_path / "m.db"
    conn = connect(db)
    import_directory(conn, read_directory("tests/fixtures/hd_sample.csv"), source="IPEDS fixture")
    report = build(conn, degrees(), BETA)
    assert report == {"departments": 3, "phd": 2, "ms": 2, "with_approved_start_pages": 1, "with_department_page": 0,
                      "not_imported": 1}
    seeds = {d["id"]: d for d in load_seeds(db).depts}
    assert seeds["alpha-cs"]["start_urls"] == ["https://cs.alpha.edu/phd/"]           # approved start pages kept
    assert seeds["u100002-cs"]["scope"][0]["purpose"] == "institution"                # others start at the homepage
    assert seeds["u100002-cs"]["start_urls"] == ["https://www.beta.edu/"]
    rows = {r["id"]: json.loads(r["degrees"]) for r in conn.execute("select id, degrees from programs")}
    assert rows == {"alpha-cs": ["ms", "phd"], "u100002-cs": ["ms"], "u100004-cs": ["phd"]}


# A known department homepage is crawled first, but only inside the university's own domain
def test_department_page_is_an_extra_start(tmp_path):
    db = tmp_path / "m.db"
    conn = connect(db)
    import_directory(conn, read_directory("tests/fixtures/hd_sample.csv"), source="IPEDS fixture")
    pages = {"approved": "t", "pages": {"ipeds:100002": "https://cs.beta.edu/"}}
    assert build(conn, degrees(), BETA, pages)["with_department_page"] == 1
    seeds = {d["id"]: d for d in load_seeds(db).depts}
    assert seeds["u100002-cs"]["start_urls"] == ["https://cs.beta.edu/", "https://www.beta.edu/"]
    with pytest.raises(ValueError):
        build(conn, degrees(), BETA, {"approved": "t", "pages": {"ipeds:100002": "https://beta.evil.com/"}})
    with pytest.raises(ValueError, match="approved"):
        build(conn, degrees(), BETA, {"pages": {"ipeds:100002": "https://cs.beta.edu/"}})


def test_rebuild_is_idempotent(tmp_path):
    db = tmp_path / "m.db"
    conn = connect(db)
    import_directory(conn, read_directory("tests/fixtures/hd_sample.csv"), source="IPEDS fixture")
    build(conn, degrees(), BETA)
    build(conn, degrees(), BETA)
    assert conn.execute("select count(*) from programs").fetchone()[0] == 3


def test_cli(tmp_path, capsys):
    db = tmp_path / "m.db"
    conn = connect(db)
    import_directory(conn, read_directory("tests/fixtures/hd_sample.csv"), source="IPEDS fixture")
    conn.close()
    cohort = tmp_path / "cohort.json"
    cohort.write_text(json.dumps(BETA))
    assert main(["--completions", "tests/fixtures/c_sample.csv", "--cohort", str(cohort), "--db", str(db)]) == 0
    assert json.loads(capsys.readouterr().out)["departments"] == 3


def test_beta_cohort_still_exactly_five():
    from gradcrawl.manifest import apply_cohort
    with pytest.raises(ValueError, match="exactly 5"):
        apply_cohort(connect(":memory:"), BETA)


def test_phd_awards_order_the_list():
    from gradcrawl.departments import phd_awards
    with open("tests/fixtures/c_sample.csv", encoding="utf-8") as f:
        awards = phd_awards(csv.DictReader(f))
    assert set(awards) == {"100001", "100004", "100007"} and all(n > 0 for n in awards.values())
