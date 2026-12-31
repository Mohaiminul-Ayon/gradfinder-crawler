"""E1-06 deadline and E1-07 funding verification."""

import json

import pytest

from gradcrawl.classify import page_subject
from gradcrawl.extract import normalize_claim, store_claims
from gradcrawl.manifest import connect
from gradcrawl.verify import dates_in, decide, intake_year, quote_on_page, run, verify_claim

PAGE = (
    "Fall 2027 Doctoral Application Deadlines. Applications must be submitted by 15 December 2026. "
    "Priority Deadline: December 1. Final Deadline: January 15. International applicants must apply by "
    "December 15, 2026 at 11:59 pm CST. All full-time, admitted PhD students receive a tuition waiver, stipend, "
    "and health insurance. The stipend starts from $24,000 per year. Funding is provided for five years. "
    "Fellowships of $5,000 are competitive. Some awards are for U.S. citizens and permanent residents only. "
    "Applicants receive 50% tuition remission and a stipend. Minimum TOEFL iBT 79 or IELTS 6.5. "
    "Prof. Ada Lovelace works on machine learning and compilers. Email: ada@x.edu"
)


def claim(field, value, quote, kind="program", subject="phd", intake=None, **detail):
    raw = {"kind": kind, "subject": subject, "field": field, "value": value, "quote": quote, "intake": intake or "", **detail}
    n = normalize_claim(raw)
    return n


def check(field, value, quote, page=PAGE, **kw):
    return verify_claim(claim(field, value, quote, **kw), page)


def test_quote_on_page_core():
    assert quote_on_page("The stipend starts from $24,000 per year.", PAGE)
    assert quote_on_page("the  STIPEND starts from $24,000 per year", PAGE)            # case and spacing
    assert quote_on_page("Applications must be submitted ... 15 December 2026.", PAGE)  # ellipsis, in order
    assert not quote_on_page("The stipend starts from $30,000 per year.", PAGE)        # invented value
    assert not quote_on_page("stipend", PAGE)                                          # too short to mean anything
    assert not quote_on_page("x " * 300, PAGE)


def test_dates_in():
    assert (2026, 12, 15) in dates_in("by 15 December 2026") and (2026, 12, 15) in dates_in("December 15th, 2026")
    assert (None, 1, 15) in dates_in("Final Deadline: January 15.") and (2026, 12, 15) in dates_in("12/15/2026")
    assert dates_in("February 30, 2027") == []
    assert intake_year("Fall 2027", 12) == 2026 and intake_year("Fall 2027", 1) == 2027


# E1-06.01 / .02: intake key and deadline types stay distinct
def test_deadline_types_and_intake():
    assert check("deadline", "2026-12-15", "Applications must be submitted by 15 December 2026.", intake="Fall 2027") is None
    assert check("deadline", "2026-12-01", "Priority Deadline: December 1.", intake="Fall 2027", deadline_type="priority") is None
    assert check("deadline", "2027-01-15", "Final Deadline: January 15.", intake="Fall 2027") is None
    c = claim("deadline", "2026-01-15", "Final Deadline: January 15.", intake="Fall 2027")
    assert verify_claim(c, PAGE) is None and c["value"] == "2027-01-15"  # year follows from the stated intake
    assert check("deadline", "2026-12-20", "Applications must be submitted by 15 December 2026.", intake="Fall 2027") == "date not in quote"


# E1-06.03: an international date must say international
def test_applicant_scope():
    q = "International applicants must apply by December 15, 2026 at 11:59 pm CST."
    assert check("deadline", "2026-12-15", q, intake="Fall 2027", applicant="international") is None
    assert check("deadline", "2026-12-01", "Priority Deadline: December 1.", intake="Fall 2027",
                 applicant="international") == "quote doesn't say international"


# E1-06.04 / .05: precision and published time zone are kept only as printed
def test_time_and_zone():
    q = "International applicants must apply by December 15, 2026 at 11:59 pm CST."
    c = claim("deadline", "2026-12-15", q, intake="Fall 2027", time="11:59", timezone="CST")
    assert verify_claim(c, PAGE) is None and c["detail"]["timezone"] == "CST"
    c = claim("deadline", "2026-12-15", "Applications must be submitted by 15 December 2026.", intake="Fall 2027",
              time="17:00", timezone="CST")
    assert verify_claim(c, PAGE) is None and "time" not in c["detail"] and "timezone" not in c["detail"]
    assert "time" not in claim("deadline", "2026-12-15", "x y z", intake="Fall 2027")["detail"]


# E1-06.06: a prior cycle's date can't enter the current feed
def test_no_extrapolation():
    old_page = "Fall 2026 applications are due December 15, 2025."
    assert check("deadline", "2025-12-15", "Fall 2026 applications are due December 15, 2025.", page=old_page,
                 intake="Fall 2027") == "intake Fall 2027 not stated on page"
    # a year-less date on a page that doesn't name the intake is only the usual date, never a dated deadline
    c = claim("deadline", "2027-12-01", "Priority Deadline: December 1.", intake="Fall 2028", deadline_type="priority")
    assert verify_claim(c, PAGE) is None and c["detail"]["recurring"] is True


# E1-07.01-.07 funding gates
def test_funding_gates():
    full = "All full-time, admitted PhD students receive a tuition waiver, stipend, and health insurance."
    assert check("funding", "full", full, basis="guaranteed") is None
    assert check("funding", "full", "Applicants receive 50% tuition remission and a stipend.") == "partial tuition percentage is not full funding"
    assert check("funding", "full", "The stipend starts from $24,000 per year.") == "full funding needs tuition coverage in the quote"
    assert check("stipend_usd", "24000", "The stipend starts from $24,000 per year.") is None
    assert check("stipend_usd", "30000", "The stipend starts from $24,000 per year.") == "amount not in quote"
    assert check("funding_years", "5", "Funding is provided for five years.") is None
    assert check("funding_years", "4", "Funding is provided for five years.") == "duration not in quote"
    assert check("funding", "partial", "Fellowships of $5,000 are competitive.", basis="guaranteed") == "competitive funding labelled guaranteed"
    assert check("funding", "partial", "Some awards are for U.S. citizens and permanent residents only.") == "funding terms are for domestic applicants only"


def test_professor_and_scholarship_and_requirements():
    q = "Prof. Ada Lovelace works on machine learning and compilers."
    assert check("areas", "machine learning, compilers", q, kind="professor", subject="Ada Lovelace") is None
    assert check("email", "ada@x.edu", "Email: ada@x.edu ... works on machine", kind="professor", subject="Ada Lovelace") == "quote not on page"
    assert check("email", "ada@x.edu", q, kind="professor", subject="Ada Lovelace") is None
    assert check("email", "ada@x.edu", "Email: ada@x.edu", kind="professor", subject="Ada Lovelace") is None
    assert check("areas", "machine learning", "machine learning", kind="professor", subject="Ada Lovelace") == "quote not on page"
    assert check("areas", "robotics", q, kind="professor", subject="Ada Lovelace") == "areas not in quote"
    us = "Some awards are for U.S. citizens and permanent residents only."
    assert check("citizenship", "us_only", us, kind="scholarship", subject="X Award") is None
    assert check("english_min", "TOEFL iBT 79", "Minimum TOEFL iBT 79 or IELTS 6.5.") is None
    req = "Submit a statement of purpose, unofficial transcripts, a CV and three letters of recommendation."
    page = PAGE + " " + req
    assert check("documents", "statement of purpose, unofficial transcripts, CV, letters of recommendation", req, page=page) is None
    assert check("documents", "statement of purpose, writing sample", req, page=page) == "documents not in quote"
    titles = "Read the PhD Handbook. Dual MS degree options."
    assert check("documents", "MS degree, PhD Handbook", titles, page=titles) == "no application document named"
    assert check("documents", "essay on goals", "Send an essay on goals.", page="Send an essay on goals.") is None
    assert check("letters", "3", req, page=page) is None
    assert check("letters", "2", req, page=page) == "letter count not in quote"
    assert check("documents", "statement of purpose, CV", req, page=page, kind="scholarship", subject="X Award") is None
    assert check("english_min", "TOEFL iBT 90", "Minimum TOEFL iBT 79 or IELTS 6.5.") == "score not in quote"


def make_db(tmp_path, page=PAGE):
    conn = connect(tmp_path / "m.db")
    with conn:
        conn.execute("insert into institutions (id, name, country, start_url, source, grad_relevance, city, state, updated_at) values ('ipeds:1', 'X', 'US', 'https://x.edu/', 't', 'yes', null, null, 'now')")
        conn.execute("insert into programs (id, institution_id, department, program, start_urls, scope, override, source) values ('x-cs', 'ipeds:1', 'CS', 'PhD', '[]', '[]', 1, 't')")
        conn.execute("insert into pages (program_id, url, tags, first_seen, last_seen, content_hash, text)"
                     " values ('x-cs', 'https://cs.x.edu/phd/', 'phd', 'now', 'now', 'h1', ?)", (page,))
    return conn


def add(conn, *claims, h="h1"):
    store_claims(conn, "https://cs.x.edu/phd/", h, "x-cs", list(claims), "gemini")


def statuses(conn):
    return [(r["field"], r["value"], r["status"]) for r in conn.execute("select * from claims order by id")]


def raw(field, value, quote, **kw):
    return {"kind": "program", "subject": "phd", "field": field, "value": value, "quote": quote, **kw}


def test_run_verifies_rejects_and_reviews(tmp_path):
    conn = make_db(tmp_path)
    add(conn, raw("stipend_usd", "24000", "The stipend starts from $24,000 per year."),
        raw("stipend_usd", "99000", "The stipend is $99,000."))
    counts = run(conn)
    assert counts["verified"] == 1 and counts["rejected"] == 1
    assert statuses(conn) == [("stipend_usd", "24000", "verified"), ("stipend_usd", "99000", "rejected")]
    assert "quote not on page" in conn.execute("select reason from review").fetchone()[0]


# E1-06.07: two active conflicting dates pause publication
def test_conflicting_dates_pause(tmp_path):
    page = PAGE + " Fall 2027 applications close January 5, 2027."
    conn = make_db(tmp_path, page)
    add(conn, raw("deadline", "2026-12-15", "Applications must be submitted by 15 December 2026.", intake="Fall 2027"),
        raw("deadline", "2027-01-05", "Fall 2027 applications close January 5, 2027.", intake="Fall 2027"),
        raw("deadline", "2026-12-01", "Priority Deadline: December 1.", intake="Fall 2027", deadline_type="priority"))
    counts = run(conn)
    assert counts["conflicts"] == 1
    assert [s for *_, s in statuses(conn)] == ["conflict", "conflict", "verified"]  # priority deadline unaffected


# E1-07.09: claims from an older version of the page are superseded
def test_outdated_claims_superseded(tmp_path):
    conn = make_db(tmp_path)
    add(conn, raw("stipend_usd", "24000", "The stipend starts from $24,000 per year."))
    run(conn)
    with conn:
        conn.execute("update pages set content_hash = 'h2'")
    assert run(conn)["superseded"] == 1 and statuses(conn)[0][2] == "superseded"


# Under whole-institution scope, only CS pages may supply program facts
def test_program_facts_only_from_cs_pages(tmp_path):
    conn = make_db(tmp_path)
    funded = "All full-time, admitted PhD students receive a tuition waiver, stipend, and health insurance."
    with conn:
        conn.execute("update programs set override = 0, start_urls = ?", ('["https://www.cs.x.edu/", "https://x.edu/"]',))
        for url, title in (("https://marine.x.edu/grad/", "Graduate Admissions | Marine Science"),
                           ("https://gradschool.x.edu/cs-phd/", "Doctoral programs"),
                           ("https://www.cs.x.edu/apply/", "Apply"),
                           ("https://gradschool.x.edu/apply/", "Computer Science PhD")):
            conn.execute("insert into pages (program_id, url, tags, title, first_seen, last_seen, content_hash, text)"
                         " values ('x-cs', ?, 'phd', ?, 'now', 'now', 'h1', ?)", (url, title, PAGE))
    for url in ("https://marine.x.edu/grad/", "https://gradschool.x.edu/cs-phd/", "https://www.cs.x.edu/apply/",
                "https://gradschool.x.edu/apply/"):
        store_claims(conn, url, "h1", "x-cs", [raw("funding", "full", funded)], "gemini")
    run(conn)
    got = {r["url"]: (r["status"], r["reason"]) for r in conn.execute("select url, status, reason from claims")}
    assert got["https://marine.x.edu/grad/"] == ("rejected", "page is not about computer science")
    assert all(got[u][0] == "verified" for u in ("https://gradschool.x.edu/cs-phd/", "https://www.cs.x.edu/apply/",
                                                  "https://gradschool.x.edu/apply/"))


# What a page is about, with real addresses and titles that used to slip through or must keep passing
@pytest.mark.parametrize("url, title, subject", [
    ("https://degrees.asu.edu/masters-phd/major/ASU00/GCHLHINMAS/health-informatics-mas", "Health Informatics Degree, MAS | ASU", "other"),
    ("https://cec.fiu.edu/phd-in-civil-engineering/", "Ph.D. in Civil Engineering | FIU College of Engineering & Computing", "other"),
    ("https://cs.brown.edu/degrees/cybersecurity/admissions/", "Brown CS: Applying", "other"),
    ("https://cse.gatech.edu/cse-ms-application-requirements", "CSE M.S. Application Requirements | School of Computational Science and Engineering", "other"),
    ("https://cs.arizona.edu/graduate/phd-minor-non-csc-majors", "Ph.D. Minor for Non-CSC Majors | Computer Science", "other"),
    ("https://bioinformatics.ucsd.edu/admissions/grad", "Admissions", "other"),
    ("https://computing.nova.edu/admissions/", "Graduate Admissions | College of Computing, AI, and Cybersecurity", "cs"),
    ("https://luddy.iu.edu/admissions/graduate/index.html", "Graduate Admissions: Admissions: Luddy School of Informatics, Computing, and Engineering", "cs"),
    ("https://www.rit.edu/study/computing-and-information-sciences-phd", "Computing and Information Sciences Ph.D. | RIT", "cs"),
    ("https://degrees.asu.edu/ESCSBIOIMS/", "Biomedical Informatics Concentration, Computer Science Degree, MS | ASU", "cs"),
    ("https://www.cs.cmu.edu/education/graduate-admissions", "Griffin School Graduate Admissions", "cs"),
    ("https://engineering.lehigh.edu/cse/academics/graduate/admissions", "Graduate Admissions Process | Rossin College", "cs"),
    ("https://gradschool.x.edu/apply/", "Apply", None),
    ("https://www.augusta.edu/programs/kinesiology-ms.php", "MS in Kinesiology | Degree Program", "other"),
    ("https://www.kutztown.edu/departments/social-work/master-of-social-work", "Master of Social Work (MSW Degree) - Kutztown University", "other"),
    ("https://mscs.uic.edu/graduate/international-applicants/", "International Applicants | Dept of Math, Stat, & Comp Sci | UIC", "other"),
    ("https://cec.fiu.edu/online-ms-in-construction-management/", "Online MS in Construction Management | FIU College of Engineering & Computing", "other"),
    ("https://computing.engineering.uconn.edu/master-of-science-ms/", "Master of Science (M.S.) | School of Computing | UConn", "cs"),
    ("https://website.cs.vt.edu/academic/graduate/doctorate.html", "Doctorate (Ph.D.) | Computer Science | Virginia Tech", "cs"),
    ("https://computing.engineering.uconn.edu/person/jeffrey-chuang-ph-d/", "Jeffrey Chuang, Ph.D. | School of Computing | UConn", "cs"),
    ("https://catalog.uwm.edu/engineering-phd/", "Engineering, PhD: Computer Science | UW-Milwaukee Academic Catalog", "cs"),
    ("https://www.cs.jhu.edu/masters-artificial-intelligence/", "Master of Science in Engineering, Artificial Intelligence - Department of Computer Science", "cs"),
])
def test_page_subject(url, title, subject):
    assert page_subject(url, title) == subject


# Facts published before the check got stricter are withdrawn, and the date they clashed with comes back
def test_other_departments_facts_are_withdrawn(tmp_path):
    conn = make_db(tmp_path)
    health, cs = "https://x.edu/health-informatics-ms/", "https://www.cs.x.edu/apply/"
    topic = "https://www.cs.x.edu/research/cybersecurity"
    with conn:
        conn.execute("update programs set override = 0, start_urls = '[\"https://x.edu/\"]'")
        for url, title in ((health, "Health Informatics MS"), (cs, "Apply"), (topic, "Cybersecurity | Computer Science")):
            conn.execute("insert into pages (program_id, url, tags, title, first_seen, last_seen, content_hash, text)"
                         " values ('x-cs', ?, 'phd', ?, 'now', 'now', 'h1', ?)", (url, title, PAGE))
        for i, (url, kind, status, who) in enumerate(((health, "program", "conflict", None), (cs, "program", "conflict", None),
                (health, "professor", "verified", None), (topic, "professor", "verified", None), (topic, "program", "verified", None),
                (health, "program", "verified", "Founder"))):
            conn.execute("insert into claims (id, program_id, url, content_hash, kind, subject, field, value, value_raw, intake, detail,"
                         " status, reviewer, source, created_at) values (?, 'x-cs', ?, 'h1', ?, 'phd', ?, ?, '', 'Fall 2027',"
                         " '{\"deadline_type\": \"final\", \"applicant\": \"all\"}', ?, ?, 'gemini', 'now')",
                         (i, url, kind, "deadline" if status == "conflict" else "areas", f"2027-01-{i + 1:02}", status, who))
    assert run(conn)["wrong_department"] == 3 and run(conn)["wrong_department"] == 0
    status = [r["status"] for r in conn.execute("select status from claims order by id")]
    # the health page's date and professor go, the CS date returns; a CS research page keeps its professors, not degree
    # facts; what a reviewer accepted stays
    assert status == ["rejected", "verified", "rejected", "verified", "rejected", "verified"]


# E1-06.10: reviewer decision kept with the claim
def test_reviewer_sign_off(tmp_path):
    conn = make_db(tmp_path)
    add(conn, raw("stipend_usd", "99000", "The stipend is $99,000."))
    run(conn)
    cid = conn.execute("select id from claims").fetchone()[0]
    decide(conn, cid, "Founder", accept=True)
    r = conn.execute("select status, reviewer, reviewed_at, quote from claims").fetchone()
    assert (r["status"], r["reviewer"]) == ("verified", "Founder") and r["reviewed_at"] and r["quote"]
    with pytest.raises(ValueError):
        decide(conn, cid, " ", accept=False)
    with pytest.raises(ValueError):
        decide(conn, 999, "Founder", accept=False)


@pytest.mark.parametrize("value,quote,ok", [
    ("30", "Credits 30 credit hours", False),  # Arizona State Digital Immersion
    ("48", "Minimum Hours 48", False),
    ("30", "30 credits at $1,200 per credit", False),
    ("1200", "30 credits at $1,200 per credit", True),
    ("24500", "Tuition is $24,500.00 a year", True),
    ("24500", "Tuition is 24,500 USD a year", True),
])
def test_tuition_is_money_not_credits(value, quote, ok):
    assert (check("tuition_usd", value, quote, page=quote) is None) == ok


# One page for several programs: a sentence that names another one's degree isn't about ours
@pytest.mark.parametrize("quote, other", [
    ("Data Science MS - Fall Admit Only Fall 2027 January 15, 2027", True),
    ("GRE scores are not required for the data science MS.", True),
    ("Computer Science MS - Fall Admit Fall 2027 January 15, 2027", False),
    ("Required for the MS in Computer Science and the MS in Data Science.", False),
    ("Applicants need a bachelor's degree in mathematics or a related field.", False),
])
def test_quote_about_another_program(tmp_path, quote, other):
    conn = make_db(tmp_path)
    page = "Admissions. " + quote
    with conn:
        conn.execute("insert into pages (program_id, url, tags, title, first_seen, last_seen, content_hash, text)"
                     " values ('x-cs', 'https://www.cs.x.edu/a/', 'phd', 'Computer Science', 'now', 'now', 'h1', ?)", (page,))
    store_claims(conn, "https://www.cs.x.edu/a/", "h1", "x-cs", [raw("gre", "not required", quote)], "gemini")
    run(conn)
    r = conn.execute("select reason from claims").fetchone()
    assert (r["reason"] == "quote is about another program") == other
