"""Application documents and the online application link, found by plain rules."""

import json

import pytest

from gradcrawl.admissions import degrees_of, documents_in, email_in, is_portal, portal_links, run
from gradcrawl.classify import classify, is_university_wide
from gradcrawl.extract import page_score, queue
from gradcrawl.manifest import connect
from gradcrawl.pagetext import main_text
from gradcrawl.publish import build
from gradcrawl.spiders.discover import DiscoverSpider
from gradcrawl.verify import quote_on_page, run as verify

LIST = ("How to apply. Applicants must submit the following: Official transcripts from every college attended. "
        "Three letters of recommendation. A statement of purpose. A current resume or CV.")


def test_documents_use_the_pages_own_words_and_quote():
    value, quote = documents_in(LIST)
    assert value == "Official transcripts, Three letters of recommendation, statement of purpose, resume or CV"
    assert quote_on_page(quote, LIST)


def test_a_long_list_is_quoted_in_pieces():
    filler = "Please read this long note about how and where to send it before you go on to the next one, thank you very much. "
    page = f"You must submit: Transcripts from all colleges. {filler}Two letters of recommendation. {filler}Statement of purpose. {filler}Resume of your work."
    value, quote = documents_in(page)
    assert " ... " in quote and len(quote) <= 400 and quote_on_page(quote, page)
    assert value == "Transcripts, Two letters of recommendation, Statement of purpose, Resume"


@pytest.mark.parametrize("page", [
    "Our MS degree is described in the PhD Handbook. See the handbook.",
    "Submit your transcripts.",  # one document is not a list
    "Applicants for the faculty position must submit a CV, a research statement, a teaching statement and three references.",
    "To apply for a graduate assistantship you must submit a resume, transcripts and two letters of recommendation.",
    "Some programs may require a statement of purpose, a resume, and letters of recommendation.",
    "Letters of recommendation are not required. A resume is optional. Submit your transcripts.",
    "How many pages must my statement of purpose be? Can I submit a resume? What is the deadline for recommendation letters?",
    "Tips on how to write a personal statement and prepare your resume. You need both.",
])
def test_not_a_list_of_application_documents(page):
    assert documents_in(page) is None


def test_the_graduate_schools_list_must_hold_for_every_program():
    assert documents_in(LIST, university_wide=True)
    assert documents_in(LIST.replace("Applicants", "Nursing applicants"), university_wide=True) is None
    assert documents_in("Applicants must submit transcripts and a resume.", university_wide=True) is None  # too thin


@pytest.mark.parametrize("url,title,wide", [
    ("https://grad.x.edu/admissions/how-to-apply", "How to Apply | Graduate School", True),
    ("https://www.x.edu/admissions-aid/graduate-admissions/first-time-graduate-students.html", "First-Time Graduate Students", True),
    ("https://gradschool.x.edu/graduateadmissions/", "Application Requirements", True),
    ("https://anthropology.x.edu/graduate-studies/admissions/", "Admission Information", False),
    ("https://www.x.edu/graduate/admissions/art-history", "Graduate Admissions", False),
    ("https://www.x.edu/graduate/admissions", "Graduate Admissions | Department of Linguistics", False),
    ("https://www.x.edu/admissions/apply", "Apply", False),  # says nothing about graduates
    ("https://www.x.edu/undergraduate/admissions/apply", "Undergraduate Admissions", False),
])
def test_university_wide_admissions_pages(url, title, wide):
    assert is_university_wide(url, title) == wide


def test_degrees_come_from_the_page_then_the_words_near_the_fact():
    assert degrees_of("https://cs.x.edu/phd/apply", "Apply") == ["phd"]
    assert degrees_of("https://cs.x.edu/apply", "MS Admissions") == ["ms"]
    assert degrees_of("https://cs.x.edu/apply", "Apply", "PhD applicants send") == ["phd"]
    assert degrees_of("https://cs.x.edu/apply", "Apply") == ["phd", "ms"]


@pytest.mark.parametrize("href,ok", [
    ("https://apply.x.edu/apply/", True),
    ("https://gradapply.x.edu/apply/?sr=1", True),
    ("https://www.applyweb.com/xgrad/index.ftl", True),
    ("https://gradcas.liaisoncas.com/applicant-ux/", True),
    ("https://calstate.cas.myliaison.com/applicant-ux/", True),
    ("https://engineeringcas.liaisoncas.com/applicant-ux/", True),
    ("https://csdcas.liaisoncas.com/applicant-ux/", False),  # speech-language pathology only
    ("https://ptcas.liaisoncas.com/applicant-ux/", False),  # physical therapy only
    ("https://app.applyyourself.com/?id=x-g", True),
    ("https://www.calstate.edu/apply", True),
    ("https://www.x.edu/graduate/apply", False),          # an information page
    ("https://apply.other.edu/apply/", False),            # another university
    ("https://apply.x.edu/register/openhouse", False),    # an event form
    ("https://apply.x.edu.evil.com/apply/", False),
    ("https://notapplyweb.com/x", False),
    ("https://apps.x.edu/budget/worksheet.aspx", False),
    ("https://www.applyweb.com/fixie/form/s/T071l1k", False),  # an inquiry form
    ("https://apply.x.edu/account/login?r=/apply/", False),
    ("https://xu.my.site.com/admissions/s/login/", True),
    ("https://apply.commonapp.org/", False),              # undergraduates
    ("javascript:alert(1)//apply.x.edu", False),
])
def test_portal_addresses(href, ok):
    assert is_portal(href, "x.edu") == ok


HTML = """<html><body><nav><a href="https://apply.x.edu/apply/">Apply now</a></nav><main>
<p>Ready? <a href="https://gradapply.x.edu/apply/?utm_source=cs&amp;sr=1">Start your graduate application</a> today.</p>
<p>%s</p><p><a href="https://cs.x.edu/faq">FAQ</a></p>
<p>Freshmen use the <a href="https://apply.x.edu/apply/">undergraduate application</a>.</p></main></body></html>""" % LIST


def test_portal_links_come_from_the_main_text_with_their_words():
    got = portal_links("https://cs.x.edu/graduate/apply", HTML, "x.edu")
    assert got == [("https://gradapply.x.edu/apply/?sr=1", "Ready? Start your graduate application today.", "portal")]
    assert quote_on_page(got[0][1], main_text(HTML))


def test_a_link_inside_a_long_text_keeps_the_words_next_to_it():
    long = "This sentence is about something else and goes on for quite a while. " * 6
    html = f'<main><div>{long}Go to the <a href="https://apply.x.edu/apply/">page</a> to start. {long}</div></main>'
    [(href, said, _)] = portal_links("https://cs.x.edu/graduate/faq", html, "x.edu")
    assert said == "Go to the page to start." and quote_on_page(said, main_text(html))


def make_db(tmp_path, pages):
    conn = connect(tmp_path / "m.db")
    with conn:
        conn.execute("insert into institutions (id, name, country, start_url, source, grad_relevance, city, state, updated_at) values ('ipeds:1', 'X', 'US', 'https://www.x.edu/', 't', 'yes', null, null, 'now')")
        conn.execute("insert into programs (id, institution_id, department, program, start_urls, scope, override, source, degrees)"
                     " values ('x-cs', 'ipeds:1', 'CS', 'CS', ?, ?, 0, 't', '[\"phd\", \"ms\"]')",
                     (json.dumps(["https://www.x.edu/", "https://cs.x.edu/"]),
                      json.dumps([{"prefix": "https://www.x.edu/", "purpose": "institution"}])))
        for url, title, html in pages:
            conn.execute("insert into pages (program_id, url, tags, title, first_seen, last_seen, content_hash, text, last_success)"
                         " values ('x-cs', ?, 'admissions', ?, 'now', 'now', 'h', ?, '2027-01-20T06:00:00+00:00')", (url, title, main_text(html)))
            conn.executemany("insert into page_links (program_id, url, href, text, kind) values ('x-cs', ?, ?, ?, ?)",
                             [(url, *x) for x in portal_links(url, html, "x.edu")])
    return conn


def offers(conn):
    run(conn)
    verify(conn)
    return build(conn)["programs"][0]["offers"]


def test_from_page_to_snapshot_with_proof(tmp_path):
    conn = make_db(tmp_path, [("https://cs.x.edu/phd/apply", "PhD Admissions", HTML)])
    o = offers(conn)
    assert o["phd"]["portal"]["value"] == "https://gradapply.x.edu/apply/?sr=1"
    assert o["phd"]["portal"]["source"] == "https://cs.x.edu/phd/apply" and "graduate application" in o["phd"]["portal"]["quote"]
    assert "transcripts" in o["phd"]["requirements"]["documents"]["value"] and "scope" not in o["phd"]["requirements"]["documents"]
    assert "portal" not in o["ms"] and "documents" not in o["ms"]["requirements"]  # the page is about the PhD only
    ids = [r[0] for r in conn.execute("select id from claims order by id")]
    offers(conn)
    assert ids == [r[0] for r in conn.execute("select id from claims order by id")]  # a second run changes nothing
    with conn:
        conn.execute("delete from page_links")
    assert "portal" not in offers(conn)["phd"]  # the page no longer links to it


def test_the_graduate_schools_page_counts_only_until_the_department_says_it(tmp_path):
    grad = ("https://grad.x.edu/admissions/apply", "How to Apply | Graduate School", HTML)
    art = ("https://art.x.edu/graduate/admissions", "Graduate Admissions | Department of Art", HTML)
    conn = make_db(tmp_path / "a", [art])
    assert "documents" not in offers(conn)["ms"]["requirements"]
    conn = make_db(tmp_path / "b", [grad, art])
    docs = offers(conn)["ms"]["requirements"]["documents"]
    assert docs["scope"] == "university" and docs["source"] == grad[0]
    conn = make_db(tmp_path / "c", [grad, ("https://cs.x.edu/graduate/admissions", "Graduate Admissions", HTML)])
    docs = offers(conn)["ms"]["requirements"]["documents"]
    assert docs["source"] == "https://cs.x.edu/graduate/admissions" and "scope" not in docs


def test_published_bad_values_are_judged_again(tmp_path):
    page = "Credits 30 credit hours. Our MS degree is in the PhD Handbook."
    conn = make_db(tmp_path, [("https://cs.x.edu/ms/", "MS in Computer Science", f"<main>{page}</main>")])
    with conn:
        for field, value, quote in (("tuition_usd", "30", "Credits 30 credit hours"), ("documents", "MS degree, PhD Handbook", "Our MS degree is in the PhD Handbook.")):
            conn.execute("insert into claims (program_id, url, content_hash, kind, subject, field, value, value_raw, quote, detail, status, source, created_at)"
                         " values ('x-cs', 'https://cs.x.edu/ms/', 'h', 'program', 'ms', ?, ?, ?, ?, '{}', 'verified', 'gemini', 'now')", (field, value, value, quote))
    o = offers(conn)["ms"]
    assert "tuition_usd" not in o["funding"] and "documents" not in o["requirements"]


# Which pages come first, for the crawler and for the model
def test_how_to_apply_pages_come_first(tmp_path):
    score = lambda u: page_score({"tags": "admissions", "url": u})
    assert score("https://cs.x.edu/graduate/how-to-apply") > score("https://cs.x.edu/graduate/admitted")
    assert classify("https://grad.x.edu/application-checklist") == ["admissions"]
    grad = "https://grad.x.edu/admissions/how-to-apply"
    assert DiscoverSpider.wanted(grad, "How to apply", "institution", on_cs_page=False)
    assert DiscoverSpider.keep(grad, "How to apply", "institution")
    first = DiscoverSpider.priority(grad, "How to apply", nav_counts=True)
    assert DiscoverSpider.priority("https://www.x.edu/academics/", "Academics", nav_counts=True) < first
    assert first < DiscoverSpider.priority("https://cs.x.edu/graduate/admissions", "Admissions", nav_counts=True)
    conn = make_db(tmp_path, [("https://cs.x.edu/graduate/admissions/a", "CS Admissions", "<main>Welcome to the program.</main>"),
                              ("https://cs.x.edu/graduate/admissions/b", "CS Admissions", f"<main>{LIST}</main>")])
    with conn:
        conn.execute("insert into extract_queue select url, content_hash, program_id, 'now', null from pages")
    assert [r["url"][-1] for r in queue(conn, 10)] == ["b", "a"]


def test_a_table_of_every_programs_rules_is_not_the_schools_own_list():
    row = "Plant Science, MS Admission Criteria: Transcripts/ Personal Statement/ 3 Letters of Recommendation Apply by May 1. "
    page = "Applicants must submit the following. " + row
    assert documents_in(page, university_wide=True)
    assert documents_in(page + row * 20, university_wide=True) is None


def test_a_link_for_another_field_on_the_graduate_schools_page_is_not_ours(tmp_path):
    html = '<main><h1>Apply to a graduate program</h1><p>{} <a href="https://apply.x.edu/apply/">Start your application</a></p></main>'
    url = "https://grad.x.edu/admissions/apply"
    assert "portal" in offers(make_db(tmp_path / "a", [(url, "How to Apply | Graduate School", html.format("All applicants:"))]))["ms"]
    assert "portal" not in offers(make_db(tmp_path / "b", [(url, "How to Apply | Graduate School", html.format("Nursing applicants:"))]))["ms"]


@pytest.mark.parametrize("text, address", [
    ("Questions about your application? Write to gradadmit@cs.x.edu or call us.", "gradadmit@cs.x.edu"),
    ("Student Counselling Service, room 3 studienberatung [at] x.edu", "studienberatung@x.edu"),
    ("For more information contact the Graduate Program Coordinator, Ann Lee, alee@x.edu.", "alee@x.edu"),
    ("Professor Ann Lee works on robots. alee@x.edu", None),  # a teacher's own address
    ("Contact webmaster@x.edu or undergrad-admissions@x.edu with questions", None),
    ("Questions about your application? Write to admissions@other.org", None),  # not the university's own address
    ("Meet us at x.edu to apply", None),
])
def test_the_address_for_applicants(text, address):
    got = email_in(text, "x.edu")
    assert (got and got[0]) == address
    assert not got or quote_on_page(got[1], text, min_words=2)


def test_an_address_reaches_the_site_and_the_model_goes_first(tmp_path):
    page = "<main>Graduate admission to our PhD program. Questions about the application? Write to phd-office(at)cs.x.edu. Ann Lee: alee@x.edu</main>"
    conn = make_db(tmp_path, [("https://cs.x.edu/phd/apply", "PhD Admissions", page)])
    contact = offers(conn)["phd"]["contact"]
    assert contact["value"] == "phd-office@cs.x.edu" and "phd-office(at)cs.x.edu" in contact["quote"]
    with conn:
        conn.execute("insert into claims (program_id, url, content_hash, subject, field, value, quote, kind, value_raw, detail, status, source, created_at)"
                     " values ('x-cs', 'https://cs.x.edu/phd/apply', 'h', 'phd', 'email', 'alee@x.edu', 'Ann Lee: alee@x.edu', 'program', 'alee@x.edu', '{}', 'pending', 'model', 'now')")
    assert offers(conn)["phd"]["contact"]["value"] == "alee@x.edu"
