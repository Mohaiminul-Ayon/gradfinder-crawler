import copy
import json

import pytest

from gradcrawl import manifest
from gradcrawl.manifest import apply_cohort, connect, grad_relevance, import_directory, load_seeds, public_url, read_directory

FIXTURE = "tests/fixtures/hd_sample.csv"


def program(pid, iid, override=None):
    p = {"id": pid, "institution_id": iid, "department": "CS", "program": "PhD in CS"}
    if override:
        p["override"] = override
    return p


COHORT = {"programs": [
    program("alpha-cs", "ipeds:100001", {
        "start_urls": ["https://cs.alpha.edu/phd/#apply"], "scope": [{"prefix": "https://cs.alpha.edu/", "purpose": "department"}], "approved": "test review",
    }),
    program("beta-cs", "ipeds:100002"),
    program("gamma-cs", "ipeds:100003"),
    program("gamma-west-cs", "ipeds:100004"),
    program("eta-cs", "ipeds:100008"),
]}


@pytest.fixture
def db(tmp_path):
    conn = connect(tmp_path / "m.db")
    report = import_directory(conn, read_directory(FIXTURE), source="IPEDS fixture")
    yield conn, report, tmp_path / "m.db"
    conn.close()


def ids(conn):
    return [r["id"] for r in conn.execute("select id from institutions order by id")]


# E1-01.01 / .02: required columns, directory fields map to one stable institution
def test_valid_row_maps_to_stable_institution(db):
    conn, _, _ = db
    row = conn.execute("select * from institutions where id = 'ipeds:100001'").fetchone()
    assert (row["name"], row["country"], row["start_url"], row["source"]) == (
        "Alpha University", "US", "https://www.alpha.edu/", "IPEDS fixture")
    assert (row["city"], row["state"]) == ("Austin", "TX")


# E1-01.03: fragments and host case do not create extra seeds
def test_url_normalized():
    assert public_url("HTTPS://WWW.Beta.EDU/#home") == public_url("www.beta.edu") == "https://www.beta.edu/"
    # a fragment with spaces is dropped, not a reason to reject (seen in the real HD2024 file)
    assert public_url("https://www.u.edu/tampa#location=Tampa, FL") == "https://www.u.edu/tampa"
    with pytest.raises(ValueError, match="malformed"):
        public_url("https://www.a.edu/ and https://b.edu/")


# E1-01.04: same name, distinct IDs stay separate
def test_campus_identity_preserved(db):
    conn, _, _ = db
    gammas = conn.execute("select id, start_url from institutions where name = 'Gamma College' order by id").fetchall()
    assert [tuple(r) for r in gammas] == [
        ("ipeds:100003", "https://www.gamma.edu/"), ("ipeds:100004", "https://www.gamma-west.edu/")]


# E1-01.05: malformed or non-HTTPS rows go to rejects
def test_rejects(db):
    _, report, _ = db
    reasons = {r.get("id", f"row{r['row']}"): r["reason"] for r in report.rejected}
    assert reasons["ipeds:100005"].startswith("not HTTPS")
    assert reasons["ipeds:100006"].startswith("malformed")
    assert reasons["row11"] == "missing UNITID or INSTNM"
    assert "ipeds:100005" not in ids(db[0])


# E1-01.06: missing signal is unknown, not excluded; explicit 'no' is excluded with a reason
def test_graduate_relevance(db):
    conn, report, _ = db
    assert conn.execute("select grad_relevance from institutions where id = 'ipeds:100008'").fetchone()[0] == "unknown"
    assert {"row": 8, "id": "ipeds:100007", "reason": "no graduate programs (HLOFFER < 7)"} in report.excluded
    assert [grad_relevance(v) for v in ("9", "7", "6", "-3", "", None, "x")] == [
        "yes", "yes", "no", "unknown", "unknown", "unknown", "unknown"]


# E1-01.07: cohort is exactly five distinct schools
def test_cohort_needs_five_distinct_institutions(db):
    conn, _, _ = db
    too_few = {"programs": COHORT["programs"][:4]}
    same_school = {"programs": COHORT["programs"][:4] + [program("alpha-ee", "ipeds:100001")]}
    for bad in (too_few, same_school):
        with pytest.raises(ValueError, match="exactly 5"):
            apply_cohort(conn, copy.deepcopy(bad))
    not_imported = {"programs": COHORT["programs"][:4] + [program("delta-cs", "ipeds:100005")]}
    with pytest.raises(ValueError, match="not imported"):
        apply_cohort(conn, not_imported)


def test_real_cohort_lists_five_distinct_schools():
    cohort = json.loads(open("cohort.json", encoding="utf-8").read())
    assert len({p["institution_id"] for p in cohort["programs"]}) == 5
    assert cohort["programs"][0]["id"] == "utsa-cs"  # prototype first


# E1-01.08: an approved override replaces the start for that program only
def test_override_applies_to_one_program(db):
    conn, _, path = db
    apply_cohort(conn, copy.deepcopy(COHORT))
    seeds = {d["id"]: d for d in load_seeds(path).depts}
    assert seeds["alpha-cs"]["start_urls"] == ["https://cs.alpha.edu/phd/"]
    assert seeds["alpha-cs"]["source"] == "test review"
    assert seeds["beta-cs"]["start_urls"] == ["https://www.beta.edu/"]
    assert seeds["beta-cs"]["scope"] == [
        {"prefix": "https://www.beta.edu/", "purpose": "institution", "domain": "beta.edu"}]
    assert seeds["beta-cs"]["source"] == "IPEDS fixture"


def test_unapproved_override_rejected(db):
    conn, _, _ = db
    cohort = copy.deepcopy(COHORT)
    del cohort["programs"][0]["override"]["approved"]
    with pytest.raises(ValueError, match="approved"):
        apply_cohort(conn, cohort)


# E1-01.09: reimport yields zero duplicates
def test_reimport_is_idempotent(db):
    conn, first, _ = db
    before = ids(conn)
    second = import_directory(conn, read_directory(FIXTURE), source="IPEDS fixture")
    assert ids(conn) == before
    assert (second.inserted, second.updated, second.unchanged) == (0, 0, first.inserted)
    apply_cohort(conn, copy.deepcopy(COHORT))
    apply_cohort(conn, copy.deepcopy(COHORT))
    assert conn.execute("select count(*) from programs").fetchone()[0] == 5


def test_changed_row_counts_as_update(db):
    conn, _, _ = db
    rows = read_directory(FIXTURE)
    rows[0]["INSTNM"] = "Alpha University (renamed)"
    report = import_directory(conn, rows, source="IPEDS fixture")
    assert report.updated == 1
    assert conn.execute("select name from institutions where id = 'ipeds:100001'").fetchone()[0].endswith("(renamed)")


# E1-01.10: totals reconcile accepted, excluded and rejected rows
def test_report_reconciles(db):
    _, report, _ = db
    assert report.total == 10
    assert (report.accepted, len(report.excluded), len(report.rejected)) == (5, 2, 3)
    assert report.reconciles() and report.as_dict()["reconciles"]


def test_cli_writes_report_and_fails_on_bad_cohort(tmp_path, capsys):
    cohort = tmp_path / "cohort.json"
    cohort.write_text(json.dumps(COHORT))
    db_path = tmp_path / "m.db"
    assert manifest.main(["--directory", FIXTURE, "--cohort", str(cohort), "--db", str(db_path)]) == 0
    saved = json.loads((tmp_path / "import-report.json").read_text())
    assert saved["reconciles"] and len(saved["cohort"]) == 5
    cohort.write_text(json.dumps({"programs": []}))
    assert manifest.main(["--directory", FIXTURE, "--cohort", str(cohort), "--db", str(db_path)]) == 1


def test_load_seeds_needs_manifest(tmp_path):
    with pytest.raises(FileNotFoundError, match="gradcrawl.manifest"):
        load_seeds(tmp_path / "missing.db")
