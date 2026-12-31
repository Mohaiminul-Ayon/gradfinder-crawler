"""Public snapshot: January rule states, funding label, privacy and shape gates."""

import json
from datetime import datetime, timezone

import pytest

from gradcrawl.extract import store_claims
from gradcrawl.manifest import connect
from gradcrawl.publish import build, intakes, is_closed, main, validate
from gradcrawl.verify import run as verify

NOW = datetime(2027, 1, 20, 12, tzinfo=timezone.utc)  # mid-January launch
PAGE = ("Fall 2027 applications are due December 15, 2026. International applicants must apply by February 1, 2027. "
        "All admitted PhD students receive a full tuition waiver and a stipend of $30,000 per year. "
        "Minimum TOEFL iBT 80. Prof. Ada Lovelace works on machine learning. The X Fellowship is open to "
        "applicants of any citizenship and awards $10,000.")


def db(tmp_path, page=PAGE, last_success="2027-01-20T06:00:00+00:00", fail=0):
    conn = connect(tmp_path / "m.db")
    with conn:
        conn.execute("insert into institutions (id, name, country, start_url, source, grad_relevance, city, state, updated_at) values ('ipeds:1', 'X University', 'US', 'https://www.x.edu/', 't', 'yes', 'Austin', 'TX', 'now')")
        conn.execute("insert into institutions (id, name, country, start_url, source, grad_relevance, city, state, updated_at) values ('ipeds:2', 'Y University', 'US', 'https://www.y.edu/', 't', 'yes', 'Boise', 'ID', 'now')")
        for pid, iid in (("x-cs", "ipeds:1"), ("y-cs", "ipeds:2")):
            conn.execute("insert into programs (id, institution_id, department, program, start_urls, scope, override, source, degrees)"
                         " values (?, ?, 'Computer Science', 'CS', '[]', '[]', 0, 't', '[\"phd\"]')", (pid, iid))
        conn.execute("insert into pages (program_id, url, tags, first_seen, last_seen, content_hash, text, last_success, fail_count)"
                     " values ('x-cs', 'https://cs.x.edu/phd/', 'phd', 'now', 'now', 'h1', ?, ?, ?)", (page, last_success, fail))
    return conn


def claim(field, value, quote, kind="program", subject="phd", **kw):
    return {"kind": kind, "subject": subject, "field": field, "value": value, "quote": quote, **kw}


def publish(conn, *claims, now=NOW):
    store_claims(conn, "https://cs.x.edu/phd/", "h1", "x-cs", list(claims), "gemini")
    verify(conn)
    return build(conn, now)


def intake(snap, pid="x-cs", cycle="Fall 2027"):
    return next(p for p in snap["programs"] if p["id"] == pid)["offers"]["phd"]["intakes"][cycle]


def test_intakes_and_closing_boundary():
    assert intakes(NOW.date()) == ["Fall 2027", "Fall 2028"]
    assert intakes(datetime(2027, 8, 1).date()) == ["Fall 2028", "Fall 2029"]
    # a date-only Feb 1 deadline is open all of Feb 1 everywhere, closed from Feb 2 12:00 UTC
    assert not is_closed("2027-02-01", datetime(2027, 2, 2, 11, tzinfo=timezone.utc))
    assert is_closed("2027-02-01", datetime(2027, 2, 2, 12, tzinfo=timezone.utc))


def test_open_closed_not_announced_unknown(tmp_path):
    conn = db(tmp_path)
    snap = publish(conn,
        claim("deadline", "2027-02-01", "International applicants must apply by February 1, 2027.", intake="Fall 2027",
              applicant="international"))
    st = intake(snap)
    assert st["status"] == "open" and st["deadline"] == "2027-02-01" and st["evidence"]["quote"].startswith("International")
    assert intake(snap, cycle="Fall 2028") == {"status": "not_announced", "checked": "2027-01-20T06:00:00+00:00"}
    assert intake(snap, pid="y-cs")["status"] == "unknown"           # never checked: not "not announced"
    later = build(conn, datetime(2027, 3, 1, tzinfo=timezone.utc))
    assert intake(later)["status"] == "closed"
    assert snap["coverage"]["open"] == 1


def test_domestic_or_priority_dates_dont_make_open(tmp_path):
    conn = db(tmp_path)
    snap = publish(conn, claim("deadline", "2026-12-15", "Fall 2027 applications are due December 15, 2026.",
                               intake="Fall 2027", applicant="domestic"))
    assert intake(snap)["status"] == "not_announced"


def test_failed_fetch_is_unknown_not_not_announced(tmp_path):
    conn = db(tmp_path, last_success="2027-01-01T00:00:00+00:00", fail=3)
    snap = publish(conn)
    assert intake(snap)["status"] == "unknown" and next(p for p in snap["programs"] if p["id"] == "x-cs")["stale"]


def test_conflict_is_unknown(tmp_path):
    conn = db(tmp_path)
    snap = publish(conn,
        claim("deadline", "2026-12-15", "Fall 2027 applications are due December 15, 2026.", intake="Fall 2027"),
        claim("deadline", "2027-02-01", "International applicants must apply by February 1, 2027.", intake="Fall 2027"))
    assert intake(snap) == {"status": "unknown", "why": "conflicting dates"}


def test_funding_requirements_professors_scholarships(tmp_path):
    conn = db(tmp_path)
    snap = publish(conn,
        claim("tuition_waiver", "yes", "All admitted PhD students receive a full tuition waiver and a stipend of $30,000 per year."),
        claim("stipend_usd", "30000", "All admitted PhD students receive a full tuition waiver and a stipend of $30,000 per year."),
        claim("english_min", "TOEFL iBT 80", "Minimum TOEFL iBT 80."),
        claim("areas", "machine learning", "Prof. Ada Lovelace works on machine learning.", kind="professor", subject="Ada Lovelace"),
        claim("citizenship", "any", "The X Fellowship is open to applicants of any citizenship and awards $10,000.",
              kind="scholarship", subject="X Fellowship"))
    offer = next(p for p in snap["programs"] if p["id"] == "x-cs")["offers"]["phd"]
    assert offer["fully_funded"] and offer["funding"]["stipend_usd"]["value"] == "30000"
    assert offer["requirements"]["english_min"]["value"] == "TOEFL iBT 80"
    assert snap["professors"][0]["name"] == "Ada Lovelace" and snap["professors"][0]["fields"]["areas"]["value"] == "machine learning"
    assert snap["scholarships"][0]["name"] == "X Fellowship"


# How to apply: required documents and the official admissions pages
def test_documents_and_apply_pages(tmp_path):
    page = PAGE + " Applicants submit a CV, transcripts and two letters of recommendation."
    conn = db(tmp_path, page=page)
    with conn:
        conn.execute("update pages set tags = 'admissions,phd', title = 'Apply to the PhD'")
        conn.execute("insert into pages (program_id, url, tags, title, first_seen, last_seen) values"
                     " ('x-cs', 'https://cs.x.edu/never-fetched/', 'admissions', 'Old', 'now', 'now')")
    q = "Applicants submit a CV, transcripts and two letters of recommendation."
    snap = publish(conn, claim("documents", "CV, transcripts", q), claim("letters", "2", q))
    x = next(p for p in snap["programs"] if p["id"] == "x-cs")
    assert x["offers"]["phd"]["requirements"]["documents"]["value"] == "CV, transcripts"
    assert x["offers"]["phd"]["requirements"]["letters"]["value"] == "2"
    assert x["apply_pages"] == [{"url": "https://cs.x.edu/phd/", "title": "Apply to the PhD"}]  # unfetched pages left out
    with conn:  # under whole-institution scope another department's admissions page is not a CS apply link
        conn.execute("update programs set override = 0, start_urls = '[\"https://www.x.edu/\"]'")
        conn.execute("insert into pages (program_id, url, tags, title, first_seen, last_seen, last_success) values"
                     " ('x-cs', 'https://marine.x.edu/apply/', 'admissions', 'Marine Science', 'now', 'now', '2027-01-20T06:00:00+00:00')")
    urls = [a["url"] for a in next(p for p in build(conn, NOW)["programs"] if p["id"] == "x-cs")["apply_pages"]]
    assert urls == ["https://cs.x.edu/phd/"]


def test_unverified_claims_never_published(tmp_path):
    conn = db(tmp_path)
    snap = publish(conn, claim("stipend_usd", "99000", "The stipend is $99,000."))
    assert next(p for p in snap["programs"] if p["id"] == "x-cs")["offers"]["phd"]["funding"] == {}


def test_privacy_and_shape_gate(tmp_path):
    snap = build(db(tmp_path), NOW)
    validate(snap)
    text = json.dumps(snap)
    assert "content_hash" not in text and "PhD students receive" not in text  # page text is not published
    bad = json.loads(text)
    bad["programs"][0]["text"] = "x"
    with pytest.raises(ValueError, match="private"):
        validate(bad)
    bad = json.loads(text)
    bad["programs"][0]["offers"]["phd"]["intakes"]["Fall 2027"] = {"status": "open", "deadline": "2027-02-01"}
    with pytest.raises(ValueError, match="evidence"):
        validate(bad)


def test_cli_writes_atomically(tmp_path, capsys):
    db(tmp_path).close()
    out = tmp_path / "site" / "snapshot.json"
    assert main(["--db", str(tmp_path / "m.db"), "--out", str(out)]) == 0
    assert json.loads(out.read_text())["schema"] == 1 and not out.with_suffix(".tmp").exists()


# A date without a year on a page that doesn't name the intake shows as the usual deadline, never open/closed
def test_usual_deadline(tmp_path):
    page = "PhD applications: the deadline is December 15. Funding is available."
    conn = db(tmp_path, page=page)
    snap = publish(conn, claim("deadline", "2026-12-15", "PhD applications: the deadline is December 15.", intake="Fall 2027"))
    for cycle in snap["intakes"]:
        st = intake(snap, cycle=cycle)
        assert st["status"] == "not_announced" and "deadline" not in st
        assert st["usual"]["month_day"] == "12-15" and st["usual"]["evidence"]["quote"].endswith("December 15.")
    assert snap["coverage"]["open"] == 0


# Scholarships carry their own documents and application links
def test_scholarship_how_to_apply(tmp_path):
    page = PAGE + " Apply with an essay, a CV and two letters of recommendation."
    conn = db(tmp_path, page=page)
    q = "Apply with an essay, a CV and two letters of recommendation."
    with conn:
        conn.execute("insert into scholarship_sources (id, name, org, start_urls, scope, source) values ('sch-x', 'X Award', 'X Foundation', '[\"https://award.org/\"]', '[]', 't')")
        conn.execute("insert into pages (program_id, url, tags, title, first_seen, last_seen, content_hash, text, last_success)"
                     " values ('sch-x', 'https://award.org/apply/', 'admissions,funding', 'How to apply', 'now', 'now', 'h9', ?, ?)",
                     (page, "2027-01-20T06:00:00+00:00"))
    store_claims(conn, "https://award.org/apply/", "h9", "sch-x", [
        claim("documents", "essay, CV", q, kind="scholarship", subject="X Award"),
        claim("letters", "2", q, kind="scholarship", subject="X Award")], "gemini")
    snap = publish(conn, claim("citizenship", "any", "The X Fellowship is open to applicants of any citizenship and awards $10,000.",
                               kind="scholarship", subject="X Fellowship"))
    by = {s["name"]: s for s in snap["scholarships"]}
    assert by["X Award"]["fields"]["documents"]["value"] == "essay, CV" and by["X Award"]["fields"]["letters"]["value"] == "2"
    assert by["X Award"]["apply_pages"] == [{"url": "https://award.org/apply/", "title": "How to apply"}]
    assert by["X Award"]["country"] == by["X Fellowship"]["country"] == "United States"
    assert by["X Fellowship"]["apply_pages"] == [{"url": "https://cs.x.edu/phd/", "title": None}]  # found on a program page


# Admissions contact: the address applicants write to, verified like any other fact
def test_admissions_email(tmp_path):
    page = PAGE + " Questions about admission? Email gradadmit@cs.x.edu."
    conn = db(tmp_path, page=page)
    snap = publish(conn,
        claim("email", "GradAdmit@cs.x.edu", "Questions about admission? Email gradadmit@cs.x.edu."),
        claim("email", "dean@x.edu", "Questions about admission? Email gradadmit@cs.x.edu."))  # address not in quote
    offer = next(p for p in snap["programs"] if p["id"] == "x-cs")["offers"]["phd"]
    assert offer["contact"]["value"] == "gradadmit@cs.x.edu"
    assert offer["contact"]["quote"] == "Questions about admission? Email gradadmit@cs.x.edu."
    reasons = [r[0] for r in conn.execute("select reason from claims where field = 'email' and status = 'rejected'")]
    assert reasons == ["email not in quote"]
