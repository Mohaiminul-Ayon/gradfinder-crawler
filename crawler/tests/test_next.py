"""One university at a time: order, per-university crawl and extraction, quota stop."""

import json
from datetime import datetime, timezone

from gradcrawl import next as nxt
from gradcrawl.llm import CallBudget
from gradcrawl.manifest import connect, load_seeds
from gradcrawl.extract import queue

TEXT = "Computer Science PhD admissions. Applications are due December 15. Submit a CV and transcripts."


def make_db(tmp_path):
    db = tmp_path / "m.db"
    conn = connect(db)
    with conn:
        for n, awards in ((1, 10), (2, 90), (3, None), (4, 50)):
            conn.execute("insert into institutions (id, name, country, start_url, source, grad_relevance, city, state, updated_at) values (?, ?, 'US', ?, 't', 'yes', null, null, 'now')",
                         (f"ipeds:{n}", f"U{n}", f"https://www.u{n}.edu/"))
            conn.execute("insert into programs (id, institution_id, department, program, start_urls, scope, override,"
                         " source, degrees, phd_awards) values (?, ?, 'Computer Science', 'CS', ?, ?, 0, 't', '[\"phd\"]', ?)",
                         (f"u{n}-cs", f"ipeds:{n}", json.dumps([f"https://www.u{n}.edu/"]),
                          json.dumps([{"prefix": f"https://www.u{n}.edu/", "purpose": "institution"}]), awards))
        # u4 already has an admissions fact and a documents list
        conn.execute("insert into pages (program_id, url, tags, first_seen, last_seen, content_hash, text) values"
                     " ('u4-cs', 'https://cs.u4.edu/', 'phd', 'now', 'now', 'h', ?)", (TEXT,))
        conn.executemany("insert into claims (program_id, url, content_hash, kind, subject, field, value, value_raw, quote, status,"
                         " source, created_at) values ('u4-cs', 'https://cs.u4.edu/', 'h', 'program', 'phd', ?, ?, ?, 'Submit a CV and transcripts.', 'verified', ?, 'now')",
                         [("gre", "optional", "optional", "gemini"), ("documents", "CV, transcripts", "CV, transcripts", "manual")])
    conn.close()
    return str(db)


def test_pending_is_universities_without_facts_every_two_weeks(tmp_path):
    conn = connect(make_db(tmp_path))
    assert nxt.pending(conn, 10) == ["u2-cs", "u1-cs", "u3-cs"]  # most PhD graduates first; u4 has facts
    with conn:
        conn.execute("update programs set crawled_at = '2027-01-10T00:00:00+00:00' where id = 'u2-cs'")
    day = lambda d: datetime(2027, 1, d, tzinfo=timezone.utc)
    assert nxt.pending(conn, 10, day(20)) == ["u1-cs", "u3-cs"] and nxt.pending(conn, 10, day(25)) == ["u1-cs", "u3-cs", "u2-cs"]  # never crawled first


def test_a_university_without_a_documents_list_is_crawled_again(tmp_path):
    conn = connect(make_db(tmp_path))
    with conn:
        conn.execute("delete from claims where field = 'documents'")
    assert nxt.pending(conn, 10) == ["u2-cs", "u4-cs", "u1-cs", "u3-cs"]
    with conn:  # the graduate school's list alone doesn't make up for having no facts about the CS program
        conn.execute("update claims set field = 'documents', source = 'rules'")
    assert "u4-cs" in nxt.pending(conn, 10)


def test_new_scholarship_sources_come_first(tmp_path):
    db = make_db(tmp_path)
    conn = connect(db)
    with conn:
        conn.execute("insert into scholarship_sources (id, name, org, country, start_urls, scope, source) values"
                     " ('sch-x', 'X', 'X', 'Germany', '[\"https://x.org/a\"]', '[]', 't')")
    assert nxt.pending(conn, 2) == ["sch-x", "u2-cs"]
    nxt.run(db, 1, 1, 25, None, crawl=lambda *a: 0, together=5)
    assert nxt.pending(conn, 1) == ["u2-cs"]


def test_side_by_side_crawls_keep_shared_domains_apart(tmp_path):
    db = make_db(tmp_path)
    conn = connect(db)
    with conn:
        conn.execute("update institutions set start_url = 'https://campus.u2.edu/' where id = 'ipeds:1'")
    log = []
    nxt.run(db, 9, 1, 25, None, crawl=lambda s, d, ids, m, st=(): log.append((s, ids)) or 0, together=10)
    assert log == [("discover", "u2-cs,u3-cs"), ("refresh", "u2-cs,u3-cs"), ("discover", "u1-cs"), ("refresh", "u1-cs")]
    assert nxt.pending(conn, 9) == []  # crawled just now


def test_load_seeds_only(tmp_path):
    seeds = load_seeds(make_db(tmp_path), {"u2-cs"})
    assert [d["id"] for d in seeds.depts] == ["u2-cs"]


class FakeLLM:
    def __init__(self, budget):
        self.budget, self.calls = budget, []

    def generate_json(self, prompt, schema):
        self.budget.take()
        self.calls.append(prompt)
        return {"claims": [{"kind": "program", "subject": "phd", "field": "documents", "value": "CV, transcripts",
                            "quote": "Submit a CV and transcripts."}]}


def test_each_university_finished_before_the_next(tmp_path):
    db = make_db(tmp_path)
    log = []

    def fake_crawl(spider, db_, pid, minutes, settings=()):
        log.append((spider, pid))
        if spider == "refresh":  # pretend the crawl found and fetched two pages
            c = connect(db_)
            with c:
                for k in (1, 2):
                    url = f"https://cs.{pid[:2]}.edu/phd{k}/"
                    c.execute("insert into pages (program_id, url, tags, title, first_seen, last_seen, content_hash, text)"
                              " values (?, ?, 'admissions,phd', 'Computer Science PhD', 'now', 'now', 'h', ?)", (pid, url, TEXT))
                    c.execute("insert into extract_queue (url, content_hash, program_id, queued_at) values (?, 'h', ?, 'now')",
                              (url, pid))
            c.close()
        return 0

    conn = connect(db)
    llm = FakeLLM(CallBudget(conn, limit=3))
    done = nxt.run(db, 3, 1, 25, llm, crawl=fake_crawl)
    assert log[:4] == [("discover", "u2-cs"), ("refresh", "u2-cs"), ("discover", "u1-cs"), ("refresh", "u1-cs")]
    # the quota (3 calls) ran out during u1: crawling still goes on to u3, without extraction
    assert [d["program"] for d in done] == ["u2-cs", "u1-cs", "u3-cs"]
    assert done[0]["extracted"] == 2 and done[0]["verified"] == 2 and done[2]["extracted"] == 0
    assert queue(conn, 10, "u1-cs") and len(queue(conn, 10, "u3-cs")) == 2  # unread pages wait for the daily run


def test_time_budget_stops_new_universities(tmp_path):
    db = make_db(tmp_path)
    ticks = iter([0, 0, 400, 800])  # start, then before each university (seconds)
    done = nxt.run(db, 3, 1, 25, None, crawl=lambda *a, **k: 0, minutes=5, clock=lambda: next(ticks))
    assert [d["program"] for d in done] == ["u2-cs"]  # 400 s > 5 min: no second university
