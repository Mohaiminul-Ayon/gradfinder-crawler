"""E1-02 trust boundaries. Each test names the sub-story it proves; approved and rejected cases side by side."""

import asyncio
import json
import logging
from types import SimpleNamespace

import pytest
from scrapy.exceptions import IgnoreRequest
from scrapy.http import HtmlResponse, Request, Response
from scrapy.settings import Settings
from twisted.python.failure import Failure

from gradcrawl import credentials, settings as crawl_settings
from gradcrawl.credentials import Redactor, Secret, install_redactor, redact
from gradcrawl.manifest import connect
from gradcrawl.scope import Seeds
from gradcrawl.spiders.discover import DiscoverSpider
from gradcrawl.trust import HostBudget, TrustMiddleware, check_rate_settings, check_request, check_response, public_host

SEEDS = Seeds([{
    "id": "x-cs", "institution": "X", "department": "CS", "country": "US", "program": "PhD",
    "start_urls": ["https://cs.x.edu/phd/"], "source": "test",
    "scope": [{"prefix": "https://cs.x.edu/", "purpose": "department"},
              {"prefix": "https://www.x.edu/programs/cs/", "purpose": "program"}],
}])
public = lambda host: True  # noqa: E731  (DNS is tested separately)


def make_spider(tmp_path):
    db = tmp_path / "m.db"
    conn = connect(db)
    with conn:
        conn.execute("insert into institutions (id, name, country, start_url, source, grad_relevance, city, state, updated_at) values ('ipeds:1', 'X', 'US', 'https://x.edu/', 'test', 'yes', null, null, 'now')")
        conn.execute("insert into programs (id, institution_id, department, program, start_urls, scope, override, source) values ('x-cs', 'ipeds:1', 'CS', 'PhD', ?, ?, 1, 'test')",
                     (json.dumps(["https://cs.x.edu/"]), json.dumps([{"prefix": "https://cs.x.edu/", "purpose": "department"}])))
    conn.close()
    return DiscoverSpider(db=str(db)), db


def review_rows(db):
    conn = connect(db)
    rows = [tuple(r) for r in conn.execute("select program_id, url, reason from review order by url")]
    conn.close()
    return rows


def middleware(seeds=SEEDS, **overrides):
    s = Settings({"TRUST_MIN_INTERVAL": 0, "TRUST_MAX_REQUESTS_PER_HOST": 100, "DOWNLOAD_DELAY": 0,
                  "CONCURRENT_REQUESTS_PER_DOMAIN": 1, **overrides})
    mw = TrustMiddleware(SimpleNamespace(settings=s, spider=SimpleNamespace(seeds=seeds)))
    mw.is_public = public  # fixture hosts don't resolve; non-public handling is tested on its own
    return mw


# E1-02.01 trust policy: every school has approved host + purpose entries
def test_real_cohort_scope_has_purposes():
    cohort = json.load(open("cohort.json", encoding="utf-8"))
    for p in cohort["programs"]:
        assert p["override"]["approved"]
        for s in p["override"]["scope"]:
            assert s["prefix"].startswith("https://") and s["purpose"] in ("program", "department", "institution")


# E1-02.03 scheme restriction / E1-02.04 scope and redirect targets
@pytest.mark.parametrize("url,sitemap,expected", [
    ("https://cs.x.edu/phd/", False, None),                                   # approved
    ("https://www.x.edu/programs/cs/funding", False, None),                    # approved, program purpose
    ("https://cs.x.edu/robots.txt", False, None),                              # robots.txt on approved host
    ("https://www.x.edu/sitemap.xml", True, None),                             # sitemap on approved host
    ("http://cs.x.edu/phd/", False, "trust: not HTTPS"),
    ("ftp://cs.x.edu/phd/", False, "trust: not HTTPS"),
    ("https://evil.example/phd/", False, "trust: unapproved host"),
    ("https://www.x.edu/athletics/", False, "trust: outside approved scope"),  # approved host, wrong path
    ("https://evil.example/sitemap.xml", True, "trust: unapproved host"),
])
def test_check_request(url, sitemap, expected):
    assert check_request(url, SEEDS, sitemap=sitemap, is_public=public) == expected


def test_non_public_destinations_blocked():
    assert check_request("https://cs.x.edu/phd/", SEEDS, is_public=lambda h: False) == "trust: non-public address"
    assert not public_host("127.0.0.1") and not public_host("10.1.2.3") and not public_host("169.254.169.254")
    assert not public_host("localhost") and not public_host("::1")
    assert public_host("8.8.8.8")


def test_middleware_rechecks_redirect_target():
    mw = middleware()
    ok = Request("https://cs.x.edu/phd/")
    (mw.process_request(ok))  # approved: no exception
    redirected = ok.replace(url="https://evil.example/landing", meta={"redirect_urls": [ok.url]})
    with pytest.raises(IgnoreRequest, match="unapproved host"):
        (mw.process_request(redirected))
    to_http = ok.replace(url="http://cs.x.edu/phd/", meta={"redirect_urls": [ok.url]})
    with pytest.raises(IgnoreRequest, match="not HTTPS"):
        (mw.process_request(to_http))


# E1-02.05 per-host limits: a run budget, and settings that can't undercut the 10 s floor
def test_host_budget():
    b = HostBudget(max_requests=2)
    b.take("a.edu"), b.take("a.edu"), b.take("b.edu")  # other hosts are independent
    with pytest.raises(Exception, match="a.edu"):
        b.take("a.edu")


@pytest.mark.parametrize("bad", [
    {"DOWNLOAD_DELAY": 5},                       # below the floor
    {"RANDOMIZE_DOWNLOAD_DELAY": True},          # jitter down to 5 s
    {"CONCURRENT_REQUESTS_PER_DOMAIN": 2},       # two at once
    {"TRUST_MIN_INTERVAL": -1},
])
def test_rate_settings_floor(bad):
    good = {"TRUST_MIN_INTERVAL": 10, "DOWNLOAD_DELAY": 10, "RANDOMIZE_DOWNLOAD_DELAY": False, "CONCURRENT_REQUESTS_PER_DOMAIN": 1}
    check_rate_settings(Settings(good))
    with pytest.raises(ValueError):
        check_rate_settings(Settings({**good, **bad}))


def test_real_settings_meet_floor():
    check_rate_settings(Settings({k: getattr(crawl_settings, k) for k in dir(crawl_settings) if k.isupper()}))


def test_middleware_budget_refuses_extra_requests():
    mw = middleware(TRUST_MAX_REQUESTS_PER_HOST=1)
    (mw.process_request(Request("https://cs.x.edu/phd/")))
    with pytest.raises(IgnoreRequest, match="budget"):
        (mw.process_request(Request("https://cs.x.edu/phd/funding")))


def test_settings_floor_matches_delay():
    assert crawl_settings.TRUST_MIN_INTERVAL >= 10
    assert crawl_settings.DOWNLOADER_MIDDLEWARES["gradcrawl.trust.TrustMiddleware"] < 100  # before robots.txt


# E1-02.06 content limits
@pytest.mark.parametrize("url,status,ctype,expected", [
    ("https://cs.x.edu/phd/", 200, "text/html; charset=utf-8", None),
    ("https://cs.x.edu/robots.txt", 200, "text/plain", None),
    ("https://cs.x.edu/sitemap.xml", 200, "application/xml", None),
    ("https://cs.x.edu/sitemap.xml.gz", 200, "application/octet-stream", None),
    ("https://cs.x.edu/missing", 404, "text/html", None),
    ("https://cs.x.edu/logo", 200, "image/png", "trust: unsupported media image/png"),
    ("https://cs.x.edu/file", 200, "application/octet-stream", "trust: unsupported media application/octet-stream"),
    ("https://cs.x.edu/blank", 200, "", "trust: unsupported media (none)"),
])
def test_check_response(url, status, ctype, expected):
    assert check_response(url, status, ctype) == expected


def test_middleware_drops_unsupported_media():
    resp = Response("https://cs.x.edu/x.pdf", headers={"Content-Type": "application/pdf"}, request=Request("https://cs.x.edu/x.pdf"))
    with pytest.raises(IgnoreRequest, match="unsupported media"):
        middleware().process_response(resp.request, resp)
    assert crawl_settings.DOWNLOAD_MAXSIZE == 5 * 1024 * 1024


# E1-02.07 secrets from the environment, names only
def test_secret_prints_name_only(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyD-test-value-1234567890abcdefghij")
    s = Secret("GEMINI_API_KEY")
    assert repr(s) == str(s) == f"{s!s}" == "<secret GEMINI_API_KEY>"
    assert s.reveal().startswith("AIza")
    monkeypatch.delenv("GEMINI_API_KEY")
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        Secret("GEMINI_API_KEY")


# E1-02.08 tokens and credentials never appear in logs
def test_redact_patterns(monkeypatch):
    monkeypatch.setenv("SOME_TOKEN", "s3cr3t-value-xyz")
    Secret("SOME_TOKEN")
    for raw in (
        "calling with s3cr3t-value-xyz",
        "GET https://api.example/v1?key=AIzaSyA1234567890abcdefghijklmnopqrstu",
        "api_key=abc123 token: zzz password=hunter2",
        'payload {"access_token": "eyJabc.def"}',
        "Authorization: Bearer eyJhbGciOi.payload.sig",
        "fetch https://user:pa55@cs.x.edu/phd",
    ):
        out = redact(raw)
        for leaked in ("s3cr3t-value-xyz", "AIzaSyA123", "abc123", "zzz", "hunter2", "eyJ", "pa55"):
            assert leaked not in out, (raw, out)
    assert redact("found x-cs [funding] https://cs.x.edu/phd/") == "found x-cs [funding] https://cs.x.edu/phd/"


def test_redactor_masks_formatted_log_records():
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "request %s", ("https://a.edu/?api_key=SECRET1",), None)
    Redactor().filter(record)
    assert "SECRET1" not in record.getMessage()


def test_install_redactor_attaches_once():
    handler = logging.StreamHandler()
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        install_redactor()
        install_redactor()
        assert sum(isinstance(f, credentials.Redactor) for f in handler.filters) == 1
    finally:
        root.removeHandler(handler)


# E1-02.09 invalid config stops before outbound work
def test_invalid_limits_refused():
    with pytest.raises(ValueError):
        middleware(TRUST_MAX_REQUESTS_PER_HOST=0)
    with pytest.raises(ValueError):
        middleware(TRUST_MIN_INTERVAL=5)  # DOWNLOAD_DELAY 0 is below it


def test_spider_refuses_manifest_without_programs(tmp_path):
    db = tmp_path / "empty.db"
    connect(db).close()
    with pytest.raises(ValueError, match="no programs"):
        DiscoverSpider(db=str(db))


def test_spider_refuses_bad_policy(tmp_path):
    db = tmp_path / "bad.db"
    conn = connect(db)
    with conn:
        conn.execute("insert into institutions (id, name, country, start_url, source, grad_relevance, city, state, updated_at) values ('ipeds:1', 'X', 'US', 'https://x.edu/', 'test', 'yes', null, null, 'now')")
        conn.execute("insert into programs (id, institution_id, department, program, start_urls, scope, override, source) values ('x-cs', 'ipeds:1', 'CS', 'PhD', ?, ?, 1, 'test')",
                     (json.dumps(["https://cs.x.edu/"]), json.dumps([{"prefix": "https://cs.x.edu/", "purpose": "everything"}])))
    conn.close()
    with pytest.raises(ValueError, match="purpose"):
        DiscoverSpider(db=str(db))


# E1-02.02 unapproved or disallowed sources enter review
def test_refusals_go_to_review(tmp_path):
    spider, db = make_spider(tmp_path)
    blocked = Request("https://evil.example/landing", meta={"program": "x-cs", "parent": "https://cs.x.edu/phd/"})
    spider.on_error(_failure(blocked, "trust: unapproved host"))
    spider.on_error(_failure(Request("https://cs.x.edu/private/"), "Forbidden by robots.txt"))
    spider.on_error(_failure(Request("https://cs.x.edu/dup"), "Filtered duplicate"))  # not a trust event
    spider.on_error(_failure(blocked, "trust: unapproved host"))                       # same event twice → one row
    assert review_rows(db) == [
        ("x-cs", "https://cs.x.edu/private/", "Forbidden by robots.txt"),
        ("x-cs", "https://evil.example/landing", "trust: unapproved host"),
    ]


def test_relevant_link_to_unapproved_host_goes_to_review(tmp_path):
    spider, db = make_spider(tmp_path)
    body = (b"<title>PhD</title><a href='https://gradschool.x.edu/funding'>Funding</a>"
            b"<a href='https://twitter.com/xcs'>Follow us</a><a href='mailto:admissions@x.edu'>Admissions</a>")
    resp = HtmlResponse("https://cs.x.edu/phd/", body=body, request=Request("https://cs.x.edu/phd/", meta={"depth": 0}))
    list(spider.parse_page(resp))
    assert review_rows(db) == [("x-cs", "https://gradschool.x.edu/funding", "unapproved host")]


def _failure(request, message):
    try:
        raise IgnoreRequest(message)
    except IgnoreRequest:
        f = Failure()
    f.request = request
    return f
