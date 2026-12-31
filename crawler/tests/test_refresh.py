"""E1-04 fetch and change detection, offline."""

import asyncio
import json

import pytest
from scrapy.exceptions import IgnoreRequest
from scrapy.http import HtmlResponse, Request, Response
from twisted.python.failure import Failure

from gradcrawl.manifest import connect
from gradcrawl.pagetext import fingerprint, main_text
from gradcrawl.spiders.refresh import MAX_FAILURES, RefreshSpider

URL = "https://cs.x.edu/phd/"


def html(deadline="December 15, 2026", nav="Home | About"):
    return (f"<html><head><title>PhD</title><script>var x=1</script></head><body><nav>{nav}</nav>"
            f"<main><h1>PhD Admissions</h1><p>Fall 2027 applications are due {deadline}.</p></main>"
            f"<footer>© 2026 X University</footer></body></html>")


def make_db(tmp_path):
    db = tmp_path / "m.db"
    conn = connect(db)
    with conn:
        conn.execute("insert into institutions (id, name, country, start_url, source, grad_relevance, city, state, updated_at) values ('ipeds:1', 'X', 'US', 'https://x.edu/', 'test', 'yes', null, null, 'now')")
        conn.execute("insert into programs (id, institution_id, department, program, start_urls, scope, override, source) values ('x-cs', 'ipeds:1', 'CS', 'PhD', ?, ?, 1, 'test')",
                     (json.dumps([URL]), json.dumps([{"prefix": "https://cs.x.edu/", "purpose": "department"}])))
        conn.execute("insert into pages (program_id, url, tags, first_seen, last_seen) values ('x-cs', ?, 'phd', 'now', 'now')", (URL,))
    conn.close()
    return db


def requests(spider):
    async def collect():
        return [r async for r in spider.start()]
    return asyncio.run(collect())


def fetch(spider, body=None, status=200, headers=None):
    req = requests(spider)[0]
    resp = (HtmlResponse(URL, body=body.encode(), status=status, headers=headers or {}, request=req, encoding="utf-8")
            if body is not None else Response(URL, status=status, request=req))
    list(spider.parse(resp) or [])
    return req


def row(db, sql, *args):
    conn = connect(db)
    r = conn.execute(sql, args).fetchone()
    conn.close()
    return r


def queued(db):
    return row(db, "select count(*) from extract_queue")[0]


# E1-04.03 relevant text only
def test_main_text_drops_navigation_and_scripts():
    text = main_text(html())
    assert text == "PhD Admissions Fall 2027 applications are due December 15, 2026."
    assert main_text("<body><nav>menu</nav><p>Only body</p></body>") == "Only body"


# E1-04.04 cosmetic changes don't count
def test_fingerprint_ignores_case_spacing_and_nav():
    assert fingerprint("Due  December 15") == fingerprint("due december 15")
    assert fingerprint(main_text(html(nav="Home"))) == fingerprint(main_text(html(nav="Home | News | Give")))
    assert fingerprint(main_text(html())) != fingerprint(main_text(html(deadline="January 5, 2027")))


def test_first_fetch_stores_text_and_queues(tmp_path):
    db = make_db(tmp_path)
    s = RefreshSpider(db=str(db))
    fetch(s, html(), headers={"ETag": '"v1"'})
    p = row(db, "select content_hash, text, etag, last_success, fail_count from pages")
    assert p["content_hash"] == fingerprint(main_text(html())) and "December 15, 2026" in p["text"]
    assert p["etag"] == '"v1"' and p["last_success"] and p["fail_count"] == 0
    assert queued(db) == 1 and s.counts == {"unchanged": 0, "changed": 1, "failed": 0}


# E1-04.04 / .06: unchanged content advances the checked time without queueing AI
def test_unchanged_page_advances_check_without_queue(tmp_path):
    db = make_db(tmp_path)
    fetch(RefreshSpider(db=str(db)), html())
    first = row(db, "select last_success from pages")[0]
    s = RefreshSpider(db=str(db))
    fetch(s, html(nav="Home | Brand new menu"))
    assert queued(db) == 1 and s.counts["unchanged"] == 1
    assert row(db, "select last_success from pages")[0] >= first


# E1-04.05 / .09: an edited deadline queues once
def test_changed_deadline_queues_once(tmp_path):
    db = make_db(tmp_path)
    fetch(RefreshSpider(db=str(db)), html())
    s = RefreshSpider(db=str(db))
    fetch(s, html(deadline="January 5, 2027"))
    assert queued(db) == 2 and s.counts["changed"] == 1
    conn = connect(db)
    with conn:  # the same content arriving again (e.g. a retried run) adds no second task
        conn.execute("update pages set content_hash = 'old'")
    conn.close()
    fetch(RefreshSpider(db=str(db)), html(deadline="January 5, 2027"))
    assert queued(db) == 2


# E1-04.02 revalidation: stored ETag is sent, 304 is unchanged
def test_conditional_request_and_304(tmp_path):
    db = make_db(tmp_path)
    fetch(RefreshSpider(db=str(db)), html(), headers={"ETag": '"v1"', "Last-Modified": "Mon, 07 Dec 2026 10:00:00 GMT"})
    s = RefreshSpider(db=str(db))
    req = fetch(s, None, status=304)
    assert req.headers[b"If-None-Match"] == b'"v1"' and req.headers[b"If-Modified-Since"].startswith(b"Mon")
    assert 304 in req.meta["handle_httpstatus_list"]
    assert s.counts["unchanged"] == 1 and queued(db) == 1


# E1-04.07 / .08: failures keep the last good check and go to review after the cap
def test_failures_preserve_last_success_and_cap(tmp_path):
    db = make_db(tmp_path)
    fetch(RefreshSpider(db=str(db)), html())
    good = row(db, "select last_success from pages")[0]
    for i in range(MAX_FAILURES):
        s = RefreshSpider(db=str(db))
        req = requests(s)[0]
        try:
            raise TimeoutError("timed out")
        except TimeoutError:
            f = Failure()
        f.request = req
        s.on_error(f)
        assert row(db, "select fail_count from pages")[0] == i + 1
    assert row(db, "select last_success from pages")[0] == good
    assert row(db, "select reason from review")[0] == f"fetch failing ({MAX_FAILURES}+ tries)"
    fetch(RefreshSpider(db=str(db)), html())  # a success resets the streak
    assert row(db, "select fail_count from pages")[0] == 0


def test_trust_refusal_counts_as_failure_and_review(tmp_path):
    db = make_db(tmp_path)
    s = RefreshSpider(db=str(db))
    req = requests(s)[0]
    try:
        raise IgnoreRequest("trust: non-public address")
    except IgnoreRequest:
        f = Failure()
    f.request = req
    s.on_error(f)
    assert row(db, "select reason from review")[0] == "trust: non-public address"
    assert s.counts["failed"] == 1


def test_server_error_is_a_failure(tmp_path):
    db = make_db(tmp_path)
    s = RefreshSpider(db=str(db))
    fetch(s, "<p>oops</p>", status=500)
    assert s.counts["failed"] == 1 and row(db, "select last_success from pages")[0] is None


# E1-04.10 every run is audited
def test_run_recorded(tmp_path):
    db = make_db(tmp_path)
    s = RefreshSpider(db=str(db))
    fetch(s, html())
    s.closed("finished")
    r = row(db, "select kind, reason, unchanged, changed, failed, finished_at from runs")
    assert tuple(r)[:5] == ("refresh", "finished", 0, 1, 0) and r["finished_at"]


def test_refresh_needs_manifest(tmp_path):
    with pytest.raises(FileNotFoundError):
        RefreshSpider(db=str(tmp_path / "none.db"))


def test_faculty_page_links_are_kept(tmp_path):
    db = make_db(tmp_path)
    conn = connect(db)
    with conn:
        conn.execute("update pages set tags = 'faculty'")
    conn.close()
    body = ('<html><body><main><p>Faculty</p><a href="/people/ada">Ada Lovelace</a>'
            '<a href="https://www.linkedin.com/in/ada/">LinkedIn</a><a href="/news/">News</a></main></body></html>')
    fetch(RefreshSpider(db=str(db)), body)
    conn = connect(db)
    got = {(r["href"], r["kind"]) for r in conn.execute("select href, kind from page_links")}
    assert got == {("https://cs.x.edu/people/ada", "name"), ("https://www.linkedin.com/in/ada/", "linkedin")}


# Application links: a page last read before they were saved is read whole once more, then only when it changes
def test_admissions_page_is_read_once_for_application_links(tmp_path):
    db = make_db(tmp_path)
    page = html().replace("</main>", '<p>Start your <a href="https://gradapply.x.edu/apply/">graduate application here</a></p></main>')
    fetch(RefreshSpider(db=str(db)), page, headers={"ETag": '"v1"'})
    assert row(db, "select href, kind from page_links")[:] == ("https://gradapply.x.edu/apply/", "portal")
    assert requests(RefreshSpider(db=str(db)))[0].headers.get("If-None-Match") == b'"v1"'
    conn = connect(db)
    with conn:
        conn.execute("update pages set portal_at = null")
    conn.close()
    assert requests(RefreshSpider(db=str(db)))[0].headers.get("If-None-Match") is None
    fetch(RefreshSpider(db=str(db)), html(), headers={"ETag": '"v2"'})
    assert row(db, "select count(*) from page_links")[0] == 0  # the link is gone from the page
