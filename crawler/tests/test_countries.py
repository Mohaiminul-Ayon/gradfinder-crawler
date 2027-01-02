"""Universities outside the US: their own semesters, dates, money and applicant words (countries/*.json)."""

import json
from datetime import datetime, timezone

import pytest

from gradcrawl.extract import run as extract, store_claims
from gradcrawl.manifest import CRAWLER_DIR, apply_country, connect, load_seeds
from gradcrawl.next import pending
from gradcrawl.publish import build
from gradcrawl.verify import cs_pages, dates_in, run

URL = "https://www.uni-x.de/en/informatics-master/"
UNI = {"approved": "checked", "country": "Germany", "code": "de", "universities": [
    {"id": "x", "name": "University X", "city": "Xstadt", "url": "https://www.uni-x.de/", "degrees": ["ms"], "pages": [URL]}]}
PAGE = """Informatics - Master of Science. Language of instruction: English. Application periods: April 15 - May 31
(non-EU nationals), April 15 - July 15 (EU nationals) for the winter semester. Non-EU nationals pay 1.500 € tuition fees
per semester. The Master's in Informatics needs TOEFL iBT 88. Applications for the winter semester 2027/28: 15.09.
Dr. Ada Lovelace coordinates the program."""


def make(tmp_path):
    conn = connect(tmp_path / "m.db")
    apply_country(conn, UNI)
    with conn:
        conn.execute("insert into pages (program_id, url, tags, title, first_seen, last_seen, last_success, content_hash, text)"
                     " values ('de-x-cs', ?, 'grad', 'Informatics - Master of Science', 'now', 'now', '2026-12-31T00:00:00+00:00', 'h1', ?)", (URL, PAGE))
    return conn


def claim(field, value, quote, **kw):
    return {"kind": "program", "subject": "ms", "field": field, "value": value, "quote": quote, **kw}


@pytest.mark.parametrize("c, value, reason", [
    (claim("language", "english", "Language of instruction: English."), "english", None),
    (claim("language", "german", "Language of instruction: English."), "german", "language not in quote"),
    (claim("tuition", "€1,500 per semester", "Non-EU nationals pay 1.500 € tuition fees per semester."), "€1,500 per semester", None),
    (claim("tuition", "€3,000 per semester", "Non-EU nationals pay 1.500 € tuition fees per semester."), "€3,000 per semester", "amount not in quote"),
    (claim("tuition", "none", "Non-EU nationals pay 1.500 € tuition fees per semester."), "none", "quote doesn't say there is no tuition"),
    (claim("tuition_usd", "1500", "Non-EU nationals pay 1.500 € tuition fees per semester."), "1500", "not an amount in US dollars"),
    (claim("english_min", "TOEFL iBT 88", "The Master's in Informatics needs TOEFL iBT 88."), "TOEFL iBT 88", None),
    # the page names winter semester 2027/28, so its yearly dates belong to 2027, September included
    (claim("deadline", "2026-05-31", "April 15 - May 31 (non-EU nationals)", intake="Fall 2027", applicant="international"), "2027-05-31", None),
    (claim("deadline", "2027-09-15", "Applications for the winter semester 2027/28: 15.09.", intake="Fall 2027"), "2027-09-15", None),
])
def test_german_claims(tmp_path, c, value, reason):
    conn = make(tmp_path)
    store_claims(conn, URL, "h1", "de-x-cs", [c], "gemini")
    run(conn)
    r = conn.execute("select value, status, reason from claims").fetchone()
    assert (r["value"], r["reason"]) == (value, reason)


def test_program_page_gives_no_professors(tmp_path):
    conn = make(tmp_path)
    store_claims(conn, URL, "h1", "de-x-cs", [{"kind": "professor", "subject": "Ada Lovelace", "field": "title", "value": "Dr.",
                                               "quote": "Dr. Ada Lovelace coordinates the program."}], "gemini")
    run(conn)
    assert conn.execute("select status from claims").fetchone()[0] == "rejected"


def test_snapshot_names_the_country_and_prefers_the_international_date(tmp_path):
    conn = make(tmp_path)
    with conn:
        conn.execute("update pages set text = replace(text, '2027/28', '')")
    dates = [("2027-05-31", "April 15 - May 31 (non-EU nationals)", "international"),
             ("2027-07-15", "April 15 - July 15 (EU nationals) for the winter semester", "all")]
    store_claims(conn, URL, "h1", "de-x-cs", [claim("deadline", d, q, intake="Fall 2027", applicant=who) for d, q, who in dates], "gemini")
    run(conn)
    p = build(conn, datetime(2026, 12, 31, tzinfo=timezone.utc))["programs"][0]
    assert (p["country"], p["city"], p["degrees"]) == ("Germany", "Xstadt", ["ms"])
    assert p["offers"]["ms"]["intakes"]["Fall 2027"]["usual"]["month_day"] == "05-31"


def test_prompt_explains_german_semesters_only_abroad(tmp_path):
    conn = make(tmp_path)
    with conn:
        conn.execute("insert into extract_queue (url, content_hash, program_id, queued_at) values (?, 'h1', 'de-x-cs', 'now')", (URL,))
    seen = []

    class Llm:
        def generate_json(self, prompt, schema):
            seen.append(prompt)
            return {"claims": []}
    extract(conn, Llm())
    assert "This university is in Germany" in seen[0] and "winter semester" in seen[0]


def test_apply_again_keeps_the_crawl_date_and_drops_removed(tmp_path):
    conn = make(tmp_path)
    assert pending(conn, 5) == ["de-x-cs"]
    with conn:
        conn.execute("update programs set crawled_at = '2026-12-30'")
    two = {**UNI, "universities": [*UNI["universities"], {**UNI["universities"][0], "id": "y", "name": "Y"}]}
    apply_country(conn, two)
    assert conn.execute("select crawled_at from programs where id = 'de-x-cs'").fetchone()[0] == "2026-12-30"
    apply_country(conn, UNI)
    assert [r["id"] for r in conn.execute("select id from programs")] == ["de-x-cs"]


@pytest.mark.parametrize("path", sorted((CRAWLER_DIR / "countries").glob("*.json")), ids=lambda p: p.stem)
def test_country_files_apply(tmp_path, path):
    data = json.loads(path.read_text(encoding="utf-8"))
    conn = connect(tmp_path / "m.db")
    apply_country(conn, data)
    closed = [u["id"] for u in data["universities"] if isinstance(u["pages"], dict) and not (u["department_pages"] or any(u["pages"].values()))]
    assert len({u["id"] for u in data["universities"]}) == len(data["universities"])
    assert len(load_seeds(tmp_path / "m.db").depts) == len(data["universities"]) - len(closed)
    assert {u["type"] for u in data["universities"]} <= {"public", "private"}
    assert conn.execute("select count(*) from programs").fetchone()[0] == len(data["universities"])


def test_only_approved_pages_and_those_below_them_prove_facts(tmp_path):
    ok = cs_pages(make(tmp_path))
    assert ok("de-x-cs", URL, "Informatics") and ok("de-x-cs", URL + "apply/", "How to apply")
    assert not ok("de-x-cs", URL.rstrip("/") + "-german", "Computer Science taught in German")


@pytest.mark.parametrize("text, found", [
    ("Winter 15. September / Summer 15. March", [(None, 9, 15), (None, 3, 15)]),
    ("to the 31 th of May", [(None, 5, 31)]),
    ("01.02. – 31.05.2027", [(None, 2, 1), (2027, 5, 31)]),
    ("at the end of April 2027", [(2027, 4, 30)]),
    ("TOEFL 4.5, IELTS 6.50, €1.500", []),
])
def test_german_dates(text, found):
    assert dates_in(text) == found
