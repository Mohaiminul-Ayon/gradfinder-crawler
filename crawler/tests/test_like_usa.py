"""Every country the same way as the USA: whole-site crawl, professors from staff pages, fees with owner and period."""

import asyncio
from datetime import datetime, timezone

import pytest
from scrapy.http import HtmlResponse, Request

from gradcrawl.classify import classify, for_other_degree, names_cs, other_program, page_subject
from gradcrawl.countries import COUNTRIES
from gradcrawl.extract import Malformed, normalize_claim, queue, run as extract, store_claims
from gradcrawl.manifest import apply_country, connect, load_seeds
from gradcrawl.next import pending
from gradcrawl.pagetext import main_text
from gradcrawl.papers import OpenAlex
from gradcrawl.publish import build
from gradcrawl.scope import domain_of
from gradcrawl.spiders.discover import DiscoverSpider
from gradcrawl.verify import cs_pages, dates_in, intake_on_page, run as verify, verify_claim

NOW = datetime(2027, 1, 20, 12, tzinfo=timezone.utc)
HOME, DEPT, MSC = "https://www.x.nl/en", "https://cs.x.nl/", "https://www.x.nl/en/masters/computing-science"
FEES = "https://www.x.nl/en/study/tuition-fees"
X = {"id": "x", "name": "X University", "city": "Xstad", "type": "public", "url": HOME, "degrees": ["ms", "phd"], "csrankings_name": "X",
     "department_pages": [DEPT], "pages": {"masters": [MSC], "tuition": [FEES], "admissions": ["https://apply.xlab.eu/msc/"]}}
CLOSED = {**X, "id": "closed", "name": "Closed University", "url": "https://www.closed.nl/", "department_pages": [], "pages": {}}
LIST = {"approved": "checked", "country": "Netherlands", "code": "nl", "universities": [X, CLOSED]}


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "m.db")
    apply_country(c, LIST)
    return c


def add(conn, program, url, title, text, claims, tags="grad"):
    with conn:
        conn.execute("insert into pages (program_id, url, tags, title, first_seen, last_seen, last_success, content_hash, text)"
                     " values (?, ?, ?, ?, 'now', 'now', '2027-01-20T00:00:00+00:00', 'h', ?)", (program, url, tags, title, text))
    store_claims(conn, url, "h", program, claims, "gemini")
    verify(conn)


def test_starts_at_the_department_and_covers_the_whole_site(conn, tmp_path):
    seeds = load_seeds(tmp_path / "m.db")
    [x] = seeds.depts  # the university that refuses robots is stored, and never fetched
    assert x["start_urls"] == [DEPT, MSC, FEES, "https://apply.xlab.eu/msc/", HOME] and x["override"] == 0
    for url in ("https://www.x.nl/en/anything", "https://staff.x.nl/people", "https://xlab.eu/"):
        assert seeds.match(url) == ("nl-x-cs", "institution")
    assert seeds.match("https://www.y.nl/") is None
    assert pending(conn, 9) == ["nl-x-cs"]


@pytest.mark.parametrize("host, domain", [("www.cs.x.edu", "x.edu"), ("comp.anu.edu.au", "anu.edu.au"), ("www.i.u-tokyo.ac.jp", "u-tokyo.ac.jp"),
                                          ("informatics.tuwien.ac.at", "tuwien.ac.at"), ("ivi.uva.nl", "uva.nl"), ("uva.nl", "uva.nl"),
                                          ("www.iu.org", "iu.org"), ("cs.y.org", "cs.y.org")])
def test_domain_of(host, domain):
    assert domain_of(host) == domain


def test_a_division_called_faculty_is_no_list_of_professors():
    url = "https://www.x.nl/en/faculty-of-science/education"
    assert "faculty" in classify(url) and "faculty" not in classify(url, abroad=True)
    assert "faculty" in classify("https://cs.x.nl/people", abroad=True) and "faculty" in classify("https://cs.x.nl/a", "Academic staff", abroad=True)
    assert DiscoverSpider.wanted("https://cs.x.nl/our-staff", "", "institution", True, abroad=True)


def test_computer_science_under_its_european_names():
    url = "https://www.x.nl/en/masters/computing-science"
    assert page_subject(url, "Informatics Institute", abroad=True) == "cs" and page_subject("https://www.x.edu/a", "Informatics Institute") == "other"


PROF = {"kind": "professor", "subject": "Ada Lovelace", "field": "title", "value": "full professor", "quote": "Ada Lovelace is full professor of computing."}


@pytest.mark.parametrize("url, title, status", [
    (DEPT + "people/", "People", "verified"), ("https://www.x.nl/en/computer-science/staff", "Staff", "verified"),
    (MSC, "Computing Science", "rejected"),  # a program page names its coordinators
    ("https://www.x.nl/en/history/staff", "Staff | History", "rejected"), ("https://www.x.nl/en/staff", "Staff", "rejected")])
def test_professors_come_from_the_departments_own_staff_pages(conn, url, title, status):
    add(conn, "nl-x-cs", url, title, PROF["quote"], [PROF], tags="faculty")
    assert conn.execute("select status from claims").fetchone()[0] == status


def fee(value, quote, field="tuition", country="Netherlands"):
    return verify_claim({"kind": "program", "subject": "ms", "field": field, "value": value, "quote": quote, "detail": {}, "country": country, "url": FEES}, quote)


NON_EU = "quote doesn't say this is the fee for international students"


@pytest.mark.parametrize("value, quote, reason", [
    ("€21,500 per year", "Tuition fee non-EU students: € 21.500 per year", None),
    ("€21,500 per year", "Tuition fees 2027-2028 ... Non-EU/EFTA students € 21 500", None),
    ("€21,500 per year", "Tuition fee 2027-2028: EU students € 2.694, non-EU students € 21.500", None),
    ("€2,694 per year", "Tuition fee 2027-2028: EU students € 2.694, non-EU students € 21.500", "quote's lower fee is the local one"),
    ("€2,694 per year", "The tuition fee is € 2.694 per year", NON_EU),
    ("€26,479 per year", "Institutional rate 2027/2028 ... MSc € 26.479", None),  # the Dutch name for what non-EU students pay
    ("€2,694 per year", "Statutory tuition fee: € 2.694 per year", NON_EU),
    ("€21,500", "Tuition fee non-EU students: € 21.500 per year", "the period the amount is for is not in the quote"),
    ("€21,500 per year", "Tuition fee non-EU students: € 21.500", "the period the amount is for is not in the quote"),
    ("€22,500 per year", "Tuition fee non-EU students: € 21.500 per year", "amount not in quote"),
])
def test_the_main_fee_is_the_international_one(value, quote, reason):
    assert fee(value, quote) == reason


@pytest.mark.parametrize("value, quote, reason", [
    ("€2,694 per year", "Statutory tuition fee: € 2.694 per year", None),
    ("€2,694 per year", "Tuition fee 2027-2028: EU students € 2.694, non-EU students € 21.500", None),
    ("€21,500 per year", "Tuition fee 2027-2028: EU students € 2.694, non-EU students € 21.500", "quote's higher fee is not the local one"),
    ("€21,500 per year", "Tuition fee non-EU students: € 21.500 per year", "quote doesn't say this is the local fee"),
])
def test_the_local_fee_is_kept_apart(value, quote, reason):
    assert fee(value, quote, "tuition_local") == reason


def test_fees_elsewhere():
    assert fee("A$48,000 per year", "Annual tuition fee, international students: A$48,000", country="Australia") is None
    assert fee("A$9,314 per year", "Annual tuition fee: A$9,314", country="Australia") == NON_EU
    assert fee("¥535,800 per year", "Tuition fee: ¥535,800 per year", country="Japan") is None  # everyone pays the same
    assert fee("CHF 730 per semester", "Tuition fee for international students: CHF 730 per semester", country="Switzerland") is None
    assert fee("€1,500 per semester", "Non-EU nationals pay 1.500 € tuition fees per semester.", country="Germany") is None
    assert fee("$1,500 per year", "Tuition for international students: $1,500 per year", country="US") == "asked only outside the US"


@pytest.mark.parametrize("country, intake, text, named", [
    ("Netherlands", "Fall 2027", "Programmes starting in September 2027", True), ("Netherlands", "Fall 2027", "academic year 2027–2028", True),
    ("Netherlands", "Fall 2027", "academic year 2026-2027", False), ("Netherlands", "Spring 2028", "the February 2028 intake", True),
    ("Australia", "Fall 2027", "Semester 2, July 2027", True), ("Germany", "Fall 2027", "winter semester 2027/28", True),
    ("US", "Fall 2027", "academic year 2027-2028, from September 2027", False)])
def test_intakes_by_country(country, intake, text, named):
    assert intake_on_page(intake, text, country) is named


def test_numbers_and_dates_are_read_the_countrys_way():
    assert dates_in("before 03/04/2027") == [(2027, 3, 4)] and dates_in("before 03/04/2027 or 1-5-2027", abroad=True) == [(2027, 4, 3), (2027, 5, 1)]
    c = {"kind": "program", "subject": "ms", "field": "english_min", "value": "IELTS 6.5", "quote": "IELTS: minimum score 6,5", "detail": {}, "country": "Netherlands"}
    assert verify_claim(c, c["quote"]) is None and verify_claim({**c, "country": "US"}, c["quote"]) == "score not in quote"


def test_languages():
    c = {"kind": "program", "subject": "ms", "field": "language", "quote": "q"}
    assert normalize_claim({**c, "value": "English and Dutch"})["value"] == "english and dutch"
    with pytest.raises(Malformed):
        normalize_claim({**c, "value": "Klingon"})


def test_prompt_names_the_countrys_months_and_languages(conn):
    add(conn, "nl-x-cs", MSC, "Computing Science", "text", [])
    with conn:
        conn.execute("insert into extract_queue (url, content_hash, program_id, queued_at) values (?, 'h', 'nl-x-cs', 'now')", (MSC,))
    seen = []

    class Llm:
        def generate_json(self, prompt, schema):
            seen.append(prompt)
            return {"claims": []}
    extract(conn, Llm())
    assert "starts in September" in seen[0] and "in February" in seen[0] and "english | dutch" in seen[0] and "October" not in seen[0]


def test_openalex_looks_in_the_right_country():
    api = OpenAlex(pause=0)
    api.get = lambda path, **_: {"results": [{"id": "https://openalex.org/I1", "country_code": "US"}, {"id": "https://openalex.org/I2", "country_code": "NL"}]}
    assert (api.institution("X", "Netherlands"), api.institution("X"), api.institution("X", "Japan")) == ("I2", "I1", None)


def test_every_country_row_is_complete():
    assert len({c.code for c in COUNTRIES.values()}) == len(COUNTRIES)
    assert all(1 <= c.fall <= 12 and 1 <= c.spring <= 12 for c in COUNTRIES.values())


def test_a_country_without_a_row_is_refused(tmp_path):
    with pytest.raises(ValueError):
        apply_country(connect(tmp_path / "m.db"), {**LIST, "country": "Atlantis"})


def usa(conn):
    with conn:
        conn.execute("insert into institutions (id, name, country, start_url, source, grad_relevance, city, state, updated_at)"
                     " values ('ipeds:1', 'U', 'US', 'https://www.u.edu/', 't', 'yes', 'A', 'TX', 'now')")
        conn.execute("insert into programs (id, institution_id, department, program, start_urls, scope, override, source, degrees) values"
                     " ('u1-cs', 'ipeds:1', 'Computer Science', 'CS', '[\"https://www.u.edu/\"]',"
                     " '[{\"prefix\": \"https://www.u.edu/\", \"purpose\": \"institution\"}]', 0, 't', '[\"ms\", \"phd\"]')")
        conn.execute("insert into csrankings_faculty values ('u1-cs', 'Grace Hopper', null, null, '[\"Databases\"]', 'now')")
    text = ("Fall 2027 deadline: 02/01/2027 for all applicants. Tuition is $12,000 per year. Prof. Ada Lovelace works on databases."
            " The X Award pays $5,000.")
    add(conn, "u1-cs", "https://cs.u.edu/graduate/admissions", "Computer Science Admissions", text, [
        {"kind": "program", "subject": "ms", "field": "deadline", "value": "2027-02-01", "intake": "Fall 2027", "quote": "Fall 2027 deadline: 02/01/2027 for all applicants."},
        {"kind": "program", "subject": "ms", "field": "tuition_usd", "value": "12000", "quote": "Tuition is $12,000 per year."},
        {"kind": "professor", "subject": "Ada Lovelace", "field": "areas", "value": "databases", "quote": "Prof. Ada Lovelace works on databases."},
        {"kind": "scholarship", "subject": "X Award", "field": "amount", "value": "$5,000", "quote": "The X Award pays $5,000."}], tags="admissions")


def american(snap):
    return ([p for p in snap["programs"] if p["country"] == "United States"], [p for p in snap["professors"] if p["program_id"] == "u1-cs"],
            [s for s in snap["scholarships"] if s["country"] == "United States"])


def without_times(x):
    if isinstance(x, dict):
        return {k: without_times(v) for k, v in x.items() if k != "verified_at"}
    return [without_times(v) for v in x] if isinstance(x, (list, tuple)) else x


def test_usa_output_stays_the_same_and_a_country_opens_with_its_first_proven_fact(tmp_path):
    alone = connect(tmp_path / "alone.db")
    usa(alone)
    before = build(alone, NOW)
    offer = before["programs"][0]["offers"]["ms"]
    assert offer["intakes"]["Fall 2027"]["deadline"] == "2027-02-01" and offer["funding"]["tuition_usd"]["value"] == "12000"
    assert len(before["professors"]) == 2 and len(before["scholarships"]) == 1

    conn = connect(tmp_path / "both.db")
    usa(conn)
    apply_country(conn, LIST)
    with conn:
        conn.execute("insert into csrankings_faculty values ('nl-closed-cs', 'Jan Jansen', null, null, '[\"Databases\"]', 'now')")
    award = {"kind": "scholarship", "subject": "Y Award", "field": "amount", "value": "€5,000", "quote": "The Y Award pays €5,000 once."}
    add(conn, "nl-x-cs", FEES, "Tuition fees", award["quote"] + " Taught in English only.", [award])
    after = build(conn, NOW)
    assert without_times(after) == without_times(before)  # names and awards alone don't open a country

    store_claims(conn, FEES, "h", "nl-x-cs", [{"kind": "program", "subject": "ms", "field": "language", "value": "english", "quote": "Taught in English only."}], "gemini")
    verify(conn)
    after = build(conn, NOW)
    assert without_times(american(after)) == without_times(american(before))
    assert [p["id"] for p in after["programs"]] == ["nl-closed-cs", "u1-cs", "nl-x-cs"]
    assert [s["country"] for s in after["scholarships"]] == ["United States", "Netherlands"]
    assert "Jan Jansen" in {p["name"] for p in after["professors"]}


def test_only_pages_about_the_degree_prove_program_facts(conn):
    ok = cs_pages(conn)
    assert ok("nl-x-cs", MSC + "/admission", "Admission") and ok("nl-x-cs", FEES, "Tuition fees")
    assert not ok("nl-x-cs", "https://www.x.nl/en/masters/history", "History") and not ok("nl-x-cs", "https://www.x.nl/en/about", "About us")


def test_listed_pages_come_first_and_count_when_they_moved(conn, tmp_path):
    spider = DiscoverSpider(db=str(tmp_path / "m.db"), programs="nl-x-cs")

    async def collect():
        return [r async for r in spider.start()]
    spider._obey_robotstxt = True
    seeds = [r for r in asyncio.run(collect()) if r.meta.get("via") == "seed"]
    assert len(seeds) == 5 and {r.priority for r in seeds} == {50}  # before every link found on the way
    moved = "https://www.x.nl/support/costs/tuition-fees"
    page = HtmlResponse(moved, body=b"<title>Tuition fees</title><main>x</main>", encoding="utf-8",
                        request=Request(moved, meta={"via": "seed", "listed": True, "program": "nl-x-cs"}))
    list(spider.parse_page(page))
    assert cs_pages(conn)("nl-x-cs", moved, "Tuition fees")
    assert not cs_pages(conn)("nl-x-cs", "https://www.x.nl/support/costs/rent", "Rent")


@pytest.mark.parametrize("url, title, subject", [
    ("https://x.nl/bachelor/computer-science/admission", "Admission - Computer Science", "other"),
    ("https://x.nl/pre-masters/pre-masters-computing-science/tuition", "Tuition", "other"),
    ("https://x.nl/masters/msc-computer-science/applicants-with-a-bachelor-degree", "Applicants with an international bachelor degree", "cs")])
def test_bachelor_and_pre_master_pages_say_nothing_about_the_master(url, title, subject):
    assert page_subject(url, title, abroad=True) == subject


def test_a_menu_that_was_never_closed_does_not_swallow_the_page():
    html = "<body><nav>Home<div></nav><nav class='current'><div><main><p>IELTS 6.5</p></main></body>"
    assert main_text(html, unclosed_menus=True) == "IELTS 6.5" and "IELTS" not in main_text(html)


def test_the_masters_in_cs_speaks_for_itself_and_its_neighbours_do_not(conn, tmp_path):
    ok = cs_pages(conn)
    assert ok("nl-x-cs", MSC + "/admission", "Admission")
    for url in ("https://www.x.nl/en/masters/artificial-intelligence/admission", "https://www.x.nl/en/masters/data-science-and-ai/tuition"):
        assert not ok("nl-x-cs", url, "Artificial Intelligence - Admission")
    near = {**X, "id": "near", "url": "https://www.near.nl/", "department_pages": ["https://www.near.nl/department-of-computing-sciences"],
            "pages": {"masters": ["https://www.near.nl/master/artificial-intelligence"]}}
    apply_country(conn, {**LIST, "universities": [X, near]})  # no master's in CS itself: the nearest one stands for it
    assert cs_pages(conn)("nl-near-cs", "https://www.near.nl/master/artificial-intelligence/admission", "Admission - Artificial Intelligence")


def test_listed_pages_are_read_first(conn):
    with conn:
        for url, via, tags in ((FEES, "seed", "funding"), (MSC + "/admission/apply", "link", "admissions,funding,grad")):
            conn.execute("insert into pages (program_id, url, tags, title, via, first_seen, last_seen, content_hash, text)"
                         " values ('nl-x-cs', ?, ?, 'x', ?, 'now', 'now', 'h', 'x')", (url, tags, via))
            conn.execute("insert into extract_queue (url, content_hash, program_id, queued_at) values (?, 'h', 'nl-x-cs', 'now')", (url,))
    assert [r["url"] for r in queue(conn, 9)] == [FEES, MSC + "/admission/apply"]


def test_the_day_studies_start_is_no_deadline():
    def check(quote):
        c = {"kind": "program", "field": "deadline", "value": "2027-09-01", "quote": quote, "intake": "Fall 2027", "detail": {}, "country": "Netherlands"}
        return verify_claim(c, quote + " September 2027")
    assert check("The start date of this programme is September 1st.") == "date is when the studies start"
    assert check("To start in 2027, apply before September 1st.") is None


def test_a_fee_table_stands_under_its_heading():
    page = "Programme form Tuition fees Nationality Year Fee non-EU/EEA 2027-2028 € 24900 full-time"
    c = {"kind": "program", "subject": "ms", "field": "tuition", "value": "€24,900 per year", "detail": {}, "country": "Netherlands",
         "quote": "non-EU/EEA 2027-2028 € 24900 full-time", "url": FEES}
    assert verify_claim(c, page) is None
    assert verify_claim(c, page.replace("Tuition fees", "Living costs")) == "tuition is not an amount of money in the quote"


def test_two_fees_for_one_year_are_not_shown(conn):
    def claim(value, quote):
        return {"kind": "program", "subject": "ms", "field": "tuition", "value": value, "quote": quote, "intake": "Fall 2027"}
    quotes = ["Non-EU/EEA students (institutional fee) 2027-2028: €22,000", "Tuition fee 2027-2028 for non-EU/EEA students: € 26,100",
              "Tuition fee 2027-2028 for non-EU/EEA students: € 26,100.00"]
    add(conn, "nl-x-cs", MSC + "/a", "Computing Science", quotes[1], [claim("€26,100 per year", quotes[1])])
    add(conn, "nl-x-cs", MSC + "/b", "Computing Science", quotes[2], [claim("€26,100.00 per year", quotes[2])])
    assert [r["status"] for r in conn.execute("select status from claims")] == ["verified"] * 2
    add(conn, "nl-x-cs", MSC, "Computing Science", quotes[0], [claim("€22,000 per year", quotes[0])])
    assert {r["status"] for r in conn.execute("select status from claims")} == {"conflict"}


def test_the_general_page_a_listed_page_links_to_counts(conn, tmp_path):
    spider, language = DiscoverSpider(db=str(tmp_path / "m.db"), programs="nl-x-cs"), "https://www.x.nl/en/more/language-requirements-master"
    body = f'<title>Computing Science</title><a href="{language}">language requirement page</a>'.encode()
    [link] = [r for r in spider.parse_page(HtmlResponse(MSC, body=body, encoding="utf-8", request=Request(MSC, meta={
        "via": "seed", "listed": True, "program": "nl-x-cs"}))) if isinstance(r, Request)]
    assert link.url == language and link.priority >= 40  # before the crawl's time is up
    list(spider.parse_page(HtmlResponse(language, body=b"<title>Language requirements</title>", encoding="utf-8", request=link)))
    assert cs_pages(conn)("nl-x-cs", language, "Language requirements")
    assert not cs_pages(conn)("nl-x-cs", "https://www.x.nl/en/more/other-requirements", "Other requirements")


@pytest.mark.parametrize("field, value, page, reason", [
    ("email", "ada@x.nl", "Ada Byron, associate professor, Algorithms, ada@x.nl", None),
    ("email", "ada@x.nl", "Ada Byron, Office of Student Affairs, ada@x.nl", "no professor's title beside the name"),
    ("title", "Assistant Professor", "Assistant Professor Ada Byron, Algorithms group", None),
    ("title", "Ada Byron", "Assistant Professor Ada Byron, Algorithms group", "no professor's title beside the name")])
def test_a_staff_list_proves_who_is_a_professor(field, value, page, reason):
    claim = {"kind": "professor", "subject": "Ada Byron", "field": field, "value": value, "quote": page, "detail": {}, "url": DEPT}
    assert verify_claim({**claim, "country": "Netherlands"}, page) == reason
    assert verify_claim({**claim, "country": "US"}, page) is None


@pytest.mark.parametrize("path, other", [
    ("/apply-msc/msc-programmes/msc-nanoscience", True), ("/en/education/master/programmes/sustainable-energy-technology/", True),
    ("/apply-msc/msc-programmes/msc-cs", False), ("/en/masters/computing-science/fees", False),
    ("/en/masters/general-information/language", False), ("/masters-programs/tuition-fees-scholarships", False), ("/en/education/fees", False)])
def test_another_programs_page_is_not_a_general_page(path, other):
    assert other_program("https://www.x.nl" + path) is other
    assert not other_program("https://www.x.nl" + path, ["https://www.x.nl" + path.rstrip("/")])


def test_a_list_of_examples_is_not_what_is_needed():
    page = "Transcript of records. Example Portfolio: check the portfolio requirements of your programme."
    c = {"kind": "program", "subject": "ms", "field": "documents", "value": "transcript, portfolio", "detail": {}, "quote": page, "url": MSC}
    assert verify_claim({**c, "country": "Netherlands"}, page) == "examples, not what an application needs"
    assert verify_claim({**c, "country": "US"}, page) is None
    desk = "Bring your diploma, transcript and portfolio, so we can certify the copies for you."
    assert verify_claim({**c, "country": "Netherlands", "url": MSC + "/contact/desk", "quote": desk}, desk)


def test_business_informatics_is_a_neighbour_of_computing_science():
    assert not names_cs("Business Informatics") and names_cs("Informatics") and names_cs("Computing Science")
    assert page_subject("https://www.x.nl/how-to-apply-numerus-fixus", "How do I apply?", True) == "other"


def test_documents_asked_of_local_degrees_are_not_ours():
    page = "This programme requires students with a Dutch Bachelor's degree to upload: Bachelor's transcript. Others: a non-Dutch diploma and a transcript."
    c = {"kind": "program", "subject": "ms", "field": "documents", "value": "transcript", "detail": {}, "url": MSC, "country": "Netherlands"}
    assert verify_claim({**c, "quote": page[:88]}, page) == "asked of applicants with a local degree"
    assert verify_claim({**c, "quote": "a non-Dutch diploma and a transcript"}, page) is None


def test_a_page_with_each_programs_own_list_proves_none(conn):
    url, needs = "https://www.x.nl/en/admission/master-application-documents", "Checklist: curriculum vitae and two academic letters of reference."
    claim = [{"kind": "program", "subject": "ms", "field": "documents", "value": "curriculum vitae, two academic letters", "quote": needs}]
    every = "Physics Chemistry Law Psychology Nursing Mathematics Statistics Aerospace Business "
    add(conn, "nl-x-cs", url, "Master application documents", every + needs, claim, "admissions,grad")
    assert conn.execute("select reason from claims").fetchone()[0] == "page lists each program's own documents"
    add(conn, "nl-x-cs", url + "-2", "Master application documents", needs, claim, "admissions,grad")
    assert conn.execute("select status from claims where url like '%-2'").fetchone()[0] == "verified"


def test_an_award_for_another_masters_is_not_shown():
    assert for_other_degree("for students who want to study the Master of Science in Public Policy and Human Development")
    assert not for_other_degree("for students who want to study the Master of Science in Computer Science")
    assert not for_other_degree("for students who want to study at the university")
