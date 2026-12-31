"""Professor links from official faculty pages, and recent papers from OpenAlex."""

import io
import json
from datetime import datetime, timezone

from gradcrawl import links, papers
from gradcrawl.extract import store_claims
from gradcrawl.manifest import connect
from gradcrawl.publish import build
from gradcrawl.verify import run as verify

NOW = datetime(2027, 1, 20, 12, tzinfo=timezone.utc)
DIRECTORY = "Faculty. Prof. Ada Lovelace works on machine learning. Prof. Alan Turing works on cryptography."
PROFILE = "Ada Lovelace. Professor. Ada Lovelace works on natural language processing. Email: ada@x.edu"


def test_classify_links():
    got = links.page_links("https://cs.x.edu/people/", [
        ("/people/ada", "Ada Lovelace"), ("https://www.linkedin.com/in/ada/", "LinkedIn"),
        ("https://scholar.google.com/citations?user=abc", "Google Scholar"), ("https://ada-lab.org/", "Lab website"),
        ("/news/", "News"), ("mailto:ada@x.edu", "Email"), ("https://www.linkedin.com/company/x", "LinkedIn"),
    ])
    assert ("https://cs.x.edu/people/ada", "Ada Lovelace", "name") in got
    assert {k for _, _, k in got} == {"name", "linkedin", "scholar", "website"} and len(got) == 4
    assert links.classify("https://lcsr.x.edu/", "Laboratory for Computational Sensing and Robotics") is None  # institute
    assert links.classify("https://x.edu/news", "Langmead Lab team recognized with Best Paper Award") is None  # headline
    assert links.classify("https://x.edu/lab", "Langmead Lab") == "website"


def make_db(tmp_path):
    conn = connect(tmp_path / "m.db")
    with conn:
        conn.execute("insert into institutions (id, name, country, start_url, source, grad_relevance, city, state, updated_at) values ('ipeds:1', 'X University-Main Campus', 'US', 'https://www.x.edu/', 't', 'yes', 'A', 'TX', 'now')")
        conn.execute("insert into programs (id, institution_id, department, program, start_urls, scope, override, source, degrees)"
                     " values ('x-cs', 'ipeds:1', 'Computer Science', 'CS', '[]', '[]', 1, 't', '[\"phd\"]')")
        for url, text in (("https://cs.x.edu/people/", DIRECTORY), ("https://cs.x.edu/people/ada", PROFILE)):
            conn.execute("insert into pages (program_id, url, tags, first_seen, last_seen, content_hash, text, last_success)"
                         " values ('x-cs', ?, 'faculty', 'now', 'now', 'h', ?, '2027-01-20T06:00:00+00:00')", (url, text))
    links.save(conn, "x-cs", "https://cs.x.edu/people/", [
        ("https://cs.x.edu/people/ada", "Ada Lovelace", "name"), ("https://turing.org/", "Lab website", "website")])
    links.save(conn, "x-cs", "https://cs.x.edu/people/ada", [
        ("https://www.linkedin.com/in/ada/", "LinkedIn", "linkedin"), ("https://ada-lab.org/", "Lab website", "website")])
    p = lambda name, field, value, quote: {"kind": "professor", "subject": name, "field": field, "value": value, "quote": quote}
    store_claims(conn, "https://cs.x.edu/people/", "h", "x-cs", [
        p("Ada Lovelace", "areas", "machine learning", "Prof. Ada Lovelace works on machine learning."),
        p("Alan Turing", "areas", "cryptography", "Prof. Alan Turing works on cryptography.")], "gemini")
    store_claims(conn, "https://cs.x.edu/people/ada", "h", "x-cs", [
        p("Ada Lovelace", "areas", "natural language processing", "Ada Lovelace works on natural language processing.")], "gemini")
    verify(conn)
    return conn


def test_links_go_to_the_right_professor(tmp_path):
    conn = make_db(tmp_path)
    profs = {p["name"]: p for p in build(conn, NOW)["professors"]}
    ada, alan = profs["Ada Lovelace"]["links"], profs["Alan Turing"]["links"]
    assert ada == {"page": "https://cs.x.edu/people/ada", "linkedin": "https://www.linkedin.com/in/ada/",
                   "website": "https://ada-lab.org/"}
    assert alan == {}  # the directory's lab link could be anyone's, so it isn't given to Alan


class FakeAPI:
    def __init__(self, routes):
        self.routes, self.seen = routes, []

    def __call__(self, req, timeout):
        self.seen.append(req.full_url)
        for part, body in self.routes.items():
            if part in req.full_url:
                return io.BytesIO(json.dumps(body).encode())
        raise OSError("no route")


def test_papers_matched_by_name_and_university(tmp_path):
    conn = make_db(tmp_path)
    fake = FakeAPI({
        "/institutions?": {"results": [{"id": "https://openalex.org/I1", "country_code": "US"}]},
        "/authors?search=Ada": {"results": [{"id": "https://openalex.org/A1", "display_name": "Ada K. Lovelace"}]},
        "/authors?search=Alan": {"results": [{"id": "https://openalex.org/A2", "display_name": "Alan Turing"},
                                              {"id": "https://openalex.org/A3", "display_name": "Alan M. Turing"}]},
        "/works?": {"results": [{"id": "https://openalex.org/W1", "title": "Low-resource NLP", "publication_year": 2026,
                                  "doi": "https://doi.org/10.1/x"}]},
    })
    counts = papers.run(conn, papers.OpenAlex(urlopen=fake, pause=0), limit=10, today=NOW)
    assert counts == {"professors": 2, "matched": 1, "failed": 0}
    assert "X+University" in fake.seen[0] and "Main" not in fake.seen[0]  # IPEDS suffix dropped for the search
    profs = {p["name"]: p for p in build(conn, NOW)["professors"]}
    assert profs["Ada Lovelace"]["papers"] == [{"title": "Low-resource NLP", "year": 2026, "url": "https://doi.org/10.1/x"}]
    assert profs["Ada Lovelace"]["links"]["openalex"] == "https://openalex.org/A1"
    assert profs["Alan Turing"]["papers"] == []  # two possible Alan Turings: none rather than the wrong one
    assert papers.run(conn, papers.OpenAlex(urlopen=fake, pause=0), limit=10, today=NOW)["professors"] == 0  # fresh


def test_same_person():
    assert papers.same_person("Tavis Anderson", "Tavis K. Anderson")
    assert not papers.same_person("Tavis Anderson", "Travis Anderson")
    assert papers.same_person("Zaid Harchaoui", "Zaïd Harchaoui")
    assert not papers.same_person("C. R. Ramakrishnan", "I. V. Ramakrishnan")
    assert not papers.same_person("Joseph J. LaViola Jr.", "Joseph T. Kider Jr.")


def test_shared_lab_site_is_nobodys_website(tmp_path):
    conn = make_db(tmp_path)
    url = "https://cs.x.edu/people/alan"
    text = "Alan Turing. Professor. Alan Turing works on cryptography and logic."
    with conn:
        conn.execute("insert into pages (program_id, url, tags, first_seen, last_seen, content_hash, text, last_success)"
                     " values ('x-cs', ?, 'faculty', 'now', 'now', 'h', ?, '2027-01-20T06:00:00+00:00')", (url, text))
    links.save(conn, "x-cs", url, [("https://ada-lab.org/", "Lab website", "website")])
    store_claims(conn, url, "h", "x-cs", [{"kind": "professor", "subject": "Alan Turing", "field": "areas",
                 "value": "cryptography and logic", "quote": "Alan Turing works on cryptography and logic."}], "gemini")
    verify(conn)
    profs = {p["name"]: p for p in build(conn, NOW)["professors"]}
    assert "website" not in profs["Ada Lovelace"]["links"] and "website" not in profs["Alan Turing"]["links"]
    assert profs["Ada Lovelace"]["links"]["linkedin"]


def test_papers_look_for_the_university_in_its_own_country():
    fake = FakeAPI({"/institutions?": {"results": [{"id": "https://openalex.org/I1", "country_code": "US"},
                                                   {"id": "https://openalex.org/I2", "country_code": "DE"}]}})
    api = papers.OpenAlex(urlopen=fake, pause=0)
    assert (api.institution("X"), api.institution("X", "Germany")) == ("I1", "I2")
