"""CSRankings faculty matched to our universities, offline."""

from datetime import datetime, timezone

from gradcrawl import csrankings
from gradcrawl.extract import store_claims
from gradcrawl.manifest import apply_country, connect
from gradcrawl.publish import build
from gradcrawl.verify import run as verify

NOW = datetime(2027, 1, 20, 12, tzinfo=timezone.utc)
FILES = {
    "institutions.csv": "\ufeffinstitution,region,countryabbrv,homepage\n"
                        "X University,northamerica,us,https://www.cs.x.edu/\n"
                        "Univ. of Y,northamerica,us,https://cs.y.org/\n"
                        "Z Tech,europe,de,https://www.informatik.z.de/en/\n"
                        "Q Paris,europe,xx,https://q.fr/\n",
    "csrankings.csv": "name,affiliation,homepage,scholarid,orcid\n"
                      "Ada Lovelace,X University,https://ada.x.edu/,abcAAAAJ,\n"
                      "Ada  Lovelace,X University,https://ada.x.edu/,abcAAAAJ,\n"  # alias, no papers of its own
                      "Wei Wang 0001,X University,cs.x.edu/~wei,NOSCHOLARPAGE,\n"
                      "Old Timer,X University,https://old.x.edu/,,\n"
                      "Grace Hopper,Univ. of Y,https://grace.y.org/,,\n"
                      "Hans Z,Z Tech,https://z.de/hans,,\n"
                      "Marie Q,Q Paris,https://q.fr/marie,,\n",
    "generated-author-info.csv": '"name","dept","area","count","adjustedcount","year"\n'
                                 "Ada Lovelace,X University,acl,1.0,0.5,2025\n"
                                 "Ada Lovelace,X University,icml,1.0,0.25,2024\n"
                                 "Ada Lovelace,X University,emnlp,1.0,0.5,2026\n"
                                 "Wei Wang 0001,X University,sigmod,1.0,1.0,2026\n"
                                 "Old Timer,X University,stoc,1.0,1.0,2001\n"
                                 "Grace Hopper,Univ. of Y,pldi,1.0,1.0,2026\n"
                                 "Hans Z,Z Tech,cvpr,1.0,1.0,2026\n"
                                 "Marie Q,Q Paris,cvpr,1.0,1.0,2026\n",
}


def make_db(tmp_path):
    conn = connect(tmp_path / "m.db")
    with conn:
        for i, (name, url) in enumerate((("X University-Main Campus", "https://www.x.edu/"), ("University of Y", "https://www.y.org/")), 1):
            conn.execute("insert into institutions (id, name, country, start_url, source, grad_relevance, city, state, updated_at) values (?, ?, 'US', ?, 't', 'yes', 'A', 'TX', 'now')", (f"ipeds:{i}", name, url))
            conn.execute("insert into programs (id, institution_id, department, program, start_urls, scope, override, source, degrees)"
                         " values (?, ?, 'Computer Science', 'CS', '[]', '[]', 1, 't', '[\"phd\"]')", (f"p{i}-cs", f"ipeds:{i}"))
        conn.execute("insert into pages (program_id, url, tags, first_seen, last_seen, content_hash, text, last_success)"
                     " values ('p1-cs', 'https://cs.x.edu/people/', 'faculty', 'now', 'now', 'h', ?, '2027-01-20T06:00:00+00:00')",
                     ("Faculty. Prof. Ada K. Lovelace works on machine learning.",))
    store_claims(conn, "https://cs.x.edu/people/", "h", "p1-cs", [{"kind": "professor", "subject": "Ada K. Lovelace",
                 "field": "areas", "value": "machine learning", "quote": "Prof. Ada K. Lovelace works on machine learning."}], "gemini")
    verify(conn)
    return conn


def page(conn, program, url, text):
    with conn:
        conn.execute("insert into pages (program_id, url, tags, first_seen, last_seen, content_hash, text, last_success)"
                     " values (?, ?, 'grad', 'now', 'now', 'h', ?, '2027-01-20T06:00:00+00:00')", (program, url, text))
    return url, "h", program


def test_faculty_list():
    got = {p["name"]: p for p in csrankings.faculty(FILES, since=2022)}
    assert set(got) == {"Ada Lovelace", "Wei Wang", "Grace Hopper", "Hans Z"}  # no alias, no inactive, no other country
    assert got["Ada Lovelace"]["areas"] == ["Natural language processing", "Machine learning"]
    assert got["Wei Wang"]["homepage"] == "https://cs.x.edu/~wei" and got["Wei Wang"]["scholar_id"] is None


def test_published_with_our_professors(tmp_path):
    conn = make_db(tmp_path)
    assert csrankings.run(conn, FILES, NOW) == {"faculty": 4, "matched_universities": 2, "professors": 3}
    assert csrankings.fresh(conn, NOW)
    snap = build(conn, NOW)
    profs = {p["name"]: p for p in snap["professors"]}
    ada = profs["Ada K. Lovelace"]  # same person as CSRankings' "Ada Lovelace": one card, the verified facts kept
    assert "Ada Lovelace" not in profs and ada["fields"]["areas"]["value"] == "machine learning"
    assert ada["links"] == {"website": "https://ada.x.edu/", "scholar": "https://scholar.google.com/citations?user=abcAAAAJ"}
    assert ada["csrankings"]["areas"][0] == "Natural language processing"
    grace = profs["Grace Hopper"]  # matched by name ("Univ. of Y" ~ "University of Y"); its homepage domain differs
    assert grace["program_id"] == "p2-cs" and grace["fields"] == {} and grace["source"] is None
    assert snap["coverage"]["professors"] == 3 and snap["coverage"]["professors_from_csrankings"] == 3


def test_two_spellings_are_one_professor(tmp_path):
    conn = make_db(tmp_path)
    url = "https://cs.x.edu/people/ada"
    with conn:
        conn.execute("insert into pages (program_id, url, tags, first_seen, last_seen, content_hash, text, last_success)"
                     " values ('p1-cs', ?, 'faculty', 'now', 'now', 'h', 'Ada Lovelace is a full professor of computing.', '2027-01-20T06:00:00+00:00')", (url,))
    store_claims(conn, url, "h", "p1-cs", [{"kind": "professor", "subject": "Ada Lovelace", "field": "title",
                 "value": "full professor", "quote": "Ada Lovelace is a full professor of computing."}], "gemini")
    verify(conn)
    [ada] = build(conn, NOW)["professors"]
    assert set(ada["fields"]) == {"areas", "title"}


def test_campus_names(tmp_path):
    conn = connect(tmp_path / "m.db")
    with conn:
        for i, (name, url) in enumerate((("Arizona State University Campus Immersion", "https://www.asu.edu/"),
                                         ("Arizona State University Digital Immersion", "https://www.asu.edu/"),
                                         ("University of Chicago", "https://www.uchicago.edu/")), 1):
            conn.execute("insert into institutions (id, name, country, start_url, source, grad_relevance, city, state, updated_at) values (?, ?, 'US', ?, 't', 'yes', 'A', 'TX', 'now')", (f"ipeds:{i}", name, url))
            conn.execute("insert into programs (id, institution_id, department, program, start_urls, scope, override, source, degrees)"
                         " values (?, ?, 'Computer Science', 'CS', '[]', '[]', 1, 't', '[]')", (f"p{i}-cs", f"ipeds:{i}"))
    got = csrankings.match_institutions(conn, {
        "Arizona State University": {"homepage": "https://scai.engineering.asu.edu/"},
        "University of Chicago": {"homepage": "https://computerscience.uchicago.edu/"},
        "TTI Chicago": {"homepage": "https://ttic.uchicago.edu"}})
    assert got == {"Arizona State University": "p1-cs", "University of Chicago": "p3-cs"}


def test_german_faculty_reach_their_university(tmp_path):
    conn = make_db(tmp_path)
    csrankings.run(conn, FILES, NOW)
    assert csrankings.fresh(conn, NOW)
    apply_country(conn, {"approved": "checked", "country": "Germany", "code": "de", "universities": [
        {"id": "z", "name": "Technical University of Z", "city": "Z", "type": "public", "url": "https://www.z.de/",
         "degrees": ["ms"], "pages": ["https://www.z.de/master/"]}]})
    store_claims(conn, *page(conn, "de-z-cs", "https://www.z.de/master/", "Language of instruction: English."), [
        {"kind": "program", "subject": "ms", "field": "language", "value": "english", "quote": "Language of instruction: English."}], "gemini")
    verify(conn)
    assert not csrankings.fresh(conn, NOW)  # a new country doesn't wait for next week's list
    assert csrankings.run(conn, FILES, NOW)["professors"] == 4
    assert csrankings.fresh(conn, NOW)
    snap = build(conn, NOW)
    hans = next(p for p in snap["professors"] if p["name"] == "Hans Z")
    assert hans["program_id"] == "de-z-cs" and hans["csrankings"]["areas"] == ["Computer vision"]
    assert {p["id"]: p["type"] for p in snap["programs"]} == {"p1-cs": None, "p2-cs": None, "de-z-cs": "public"}


def test_our_list_names_the_affiliation_and_a_shared_row_counts_nobody_twice(tmp_path):
    conn = make_db(tmp_path)
    uni = {"city": "G", "type": "public", "degrees": ["ms"], "department_pages": [], "pages": {}}
    apply_country(conn, {"approved": "checked", "country": "Sweden", "code": "se", "universities": [
        {**uni, "id": "c", "name": "Chalmers University of Technology", "url": "https://www.chalmers.se/", "csrankings_name": "Chalmers/GU"},
        {**uni, "id": "g", "name": "University of Gothenburg", "url": "https://www.gu.se/", "csrankings_name": "Chalmers/GU"}]})
    people = (("Ann A", "https://www.cse.chalmers.se/~ann"), ("Bo B", "https://www.gu.se/en/bo"), ("Cy C", "https://cy.github.io/"))
    files = {
        "institutions.csv": "institution,region,countryabbrv,homepage\nChalmers/GU,europe,se,https://www.chalmers.se/en/departments/cse/\n"
                            "University of Y,europe,se,https://y.se/\n",  # the name of a US university of ours: not that one
        "csrankings.csv": "name,affiliation,homepage,scholarid,orcid\n" + "".join(f"{n},Chalmers/GU,{h},,\n" for n, h in people)
                          + "Dag D,University of Y,https://y.se/dag,,\n",
        "generated-author-info.csv": "name,dept,area,count,adjustedcount,year\n" + "".join(f"{n},x,acl,1,1,2026\n" for n in ("Ann A", "Bo B", "Cy C", "Dag D"))}
    csrankings.run(conn, files, NOW)
    got = [tuple(r) for r in conn.execute("select program_id, name from csrankings_faculty order by name")]
    assert got == [("se-c-cs", "Ann A"), ("se-g-cs", "Bo B"), ("se-c-cs", "Cy C")]
