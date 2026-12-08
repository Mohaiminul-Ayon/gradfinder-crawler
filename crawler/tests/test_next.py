"""One university at a time: order, per-university crawl and extraction, quota stop."""

import json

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
            conn.execute("insert into institutions values (?, ?, 'US', ?, 't', 'yes', null, null, 'now')",
                         (f"ipeds:{n}", f"U{n}", f"https://www.u{n}.edu/"))
            conn.execute("insert into programs (id, institution_id, department, program, start_urls, scope, override,"
                         " source, degrees, phd_awards) values (?, ?, 'Computer Science', 'CS', ?, ?, 0, 't', '[\"phd\"]', ?)",
                         (f"u{n}-cs", f"ipeds:{n}", json.dumps([f"https://www.u{n}.edu/"]),
                          json.dumps([{"prefix": f"https://www.u{n}.edu/", "purpose": "institution"}]), awards))
        # u4 was already crawled
        conn.execute("insert into pages (program_id, url, tags, first_seen, last_seen, content_hash, text) values"
                     " ('u4-cs', 'https://cs.u4.edu/', 'phd', 'now', 'now', 'h', 'x')")
    conn.close()
    return str(db)


def test_pending_order_skips_crawled(tmp_path):
    conn = connect(make_db(tmp_path))
    assert nxt.pending(conn, 10) == ["u2-cs", "u1-cs", "u3-cs"]  # most PhD graduates first, crawled u4 skipped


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
