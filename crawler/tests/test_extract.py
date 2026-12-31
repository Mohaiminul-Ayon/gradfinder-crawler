"""E1-05 structured extraction, with a fake model (no network, no key)."""

import io
import json

import pytest

from gradcrawl import extract, llm
from gradcrawl.extract import Malformed, normalize_claim, run, store_claims
from gradcrawl.llm import BudgetExhausted, CallBudget, Gemini
from gradcrawl.manifest import connect

URL = "https://cs.x.edu/phd/"
TEXT = ("PhD Admissions. Fall 2027 applications are due December 15, 2026. All admitted PhD students receive "
        "a stipend of $34,500 per year and a full tuition waiver. Minimum TOEFL iBT 90.")
GOOD = {"claims": [
    {"kind": "program", "subject": "phd", "field": "deadline", "value": "2026-12-15", "intake": "Fall 2027",
     "quote": "Fall 2027 applications are due December 15, 2026."},
    {"kind": "program", "subject": "PhD", "field": "stipend_usd", "value": "$34,500", "intake": "",
     "quote": "All admitted PhD students receive a stipend of $34,500 per year and a full tuition waiver."},
    {"kind": "program", "subject": "phd", "field": "english_min", "value": "TOEFL iBT 90", "quote": "Minimum TOEFL iBT 90."},
]}


class FakeLLM:
    def __init__(self, *outputs, budget=None):
        self.outputs, self.prompts, self.budget = list(outputs), [], budget

    def generate_json(self, prompt, schema):
        if self.budget:
            self.budget.take()
        self.prompts.append(prompt)
        return self.outputs.pop(0)


def make_db(tmp_path, pages=((URL, TEXT),)):
    conn = connect(tmp_path / "m.db")
    with conn:
        conn.execute("insert into institutions (id, name, country, start_url, source, grad_relevance, city, state, updated_at) values ('ipeds:1', 'X University', 'US', 'https://x.edu/', 't', 'yes', null, null, 'now')")
        conn.execute("insert into programs (id, institution_id, department, program, start_urls, scope, override, source) values ('x-cs', 'ipeds:1', 'Computer Science', 'PhD', '[]', '[]', 1, 't')")
        for i, (url, text) in enumerate(pages):
            conn.execute("insert into pages (program_id, url, tags, first_seen, last_seen, content_hash, text)"
                         " values ('x-cs', ?, 'phd', 'now', 'now', ?, ?)", (url, f"h{i}", text))
            conn.execute("insert into extract_queue (url, content_hash, program_id, queued_at) values (?, ?, 'x-cs', ?)",
                         (url, f"h{i}", f"t{i}"))
    return conn


def claims(conn):
    return [dict(r) for r in conn.execute("select field, value, value_raw, intake, status, reason, source from claims order by id")]


# E1-05.01 typed payload validates deadline, intake, funding and requirements
def test_typed_payload():
    n = normalize_claim(GOOD["claims"][0])
    assert (n["field"], n["value"], n["intake"]) == ("deadline", "2026-12-15", "Fall 2027")
    assert normalize_claim({"kind": "program", "subject": "ms", "field": "funding", "value": "Partial", "quote": "q"})["value"] == "partial"
    docs = {"kind": "program", "subject": "phd", "field": "documents", "value": "CV; transcripts,statement of purpose", "quote": "q"}
    assert normalize_claim(docs)["value"] == "CV, transcripts, statement of purpose"
    for bad in (
        {"kind": "program", "subject": "phd", "field": "deadline", "value": "Dec 15", "intake": "Fall 2027", "quote": "q"},
        {"kind": "program", "subject": "phd", "field": "deadline", "value": "2026-12-15", "quote": "q"},       # no intake
        {"kind": "program", "subject": "phd", "field": "deadline", "value": "2026-12-15", "intake": "2027", "quote": "q"},
        {"kind": "program", "subject": "bachelor", "field": "gre", "value": "optional", "quote": "q"},
        {"kind": "program", "subject": "phd", "field": "gre", "value": "maybe", "quote": "q"},
        {"kind": "program", "subject": "phd", "field": "documents", "value": " , ;", "quote": "q"},
        {"kind": "program", "subject": "phd", "field": "letters", "value": "three", "quote": "q"},
        {"kind": "program", "subject": "phd", "field": "salary", "value": "1", "quote": "q"},
        {"kind": "professor", "subject": "Ada", "field": "email", "value": "ada at x", "quote": "q"},
        {"kind": "scholarship", "subject": "X Award", "field": "citizenship", "value": "some", "quote": "q"},
        "not a claim",
    ):
        with pytest.raises(Malformed):
            normalize_claim(bad)


# E1-05.05 raw and standardized values both survive
def test_raw_and_standardized_kept(tmp_path):
    conn = make_db(tmp_path)
    run(conn, FakeLLM(GOOD), reference={})
    stipend = next(c for c in claims(conn) if c["field"] == "stipend_usd")
    assert (stipend["value"], stipend["value_raw"], stipend["status"], stipend["source"]) == ("34500", "$34,500", "pending", "gemini")
    assert conn.execute("select done_at from extract_queue").fetchone()[0]


# E1-05.03 only the approved page's public text goes to the provider
def test_prompt_contains_only_page_text(tmp_path):
    long_text = TEXT + " filler" * 10_000
    conn = make_db(tmp_path, pages=((URL, long_text),))
    fake = FakeLLM(GOOD)
    run(conn, fake, reference={})
    prompt = fake.prompts[0]
    assert TEXT in prompt and "X University" in prompt and URL in prompt
    assert len(prompt) < extract.MAX_PAGE_CHARS + 3000 and "m.db" not in prompt


# E1-05.04 missing quote marks the claim unsupported
def test_missing_quote_is_unsupported(tmp_path):
    conn = make_db(tmp_path)
    out = {"claims": [{"kind": "program", "subject": "phd", "field": "gre", "value": "optional", "quote": ""}]}
    run(conn, FakeLLM(out), reference={})
    assert claims(conn)[0]["status"] == "unsupported" and claims(conn)[0]["reason"] == "no quote"


# E1-05.06 malformed output never reaches the verifier
def test_malformed_output_goes_to_review(tmp_path):
    conn = make_db(tmp_path)
    counts = run(conn, FakeLLM({"facts": "nope"}), reference={})
    assert counts["malformed"] == 1 and claims(conn) == []
    assert conn.execute("select reason from review").fetchone()[0] == "extraction malformed"
    conn2 = make_db(tmp_path / "b")
    counts = run(conn2, FakeLLM({"claims": [{"kind": "program", "subject": "phd", "field": "gre", "value": "maybe", "quote": "q"}]}), reference={})
    assert counts["rejected"] == 1 and claims(conn2) == []


# E1-05.07 absent facts stay unknown: no claim is invented for them
def test_absent_fields_stay_unknown(tmp_path):
    conn = make_db(tmp_path)
    run(conn, FakeLLM(GOOD), reference={})
    assert {c["field"] for c in claims(conn)} == {"deadline", "stipend_usd", "english_min"}


# E1-05.08 the daily ceiling defers work, with no billing fallback
def test_budget_defers_remaining_pages(tmp_path):
    conn = make_db(tmp_path, pages=((URL, TEXT), ("https://cs.x.edu/ms/", TEXT)))
    budget = CallBudget(conn, limit=1)
    counts = run(conn, FakeLLM(GOOD, GOOD, budget=budget), reference={})
    assert counts["pages"] == 1 and counts["deferred"] == 1
    assert conn.execute("select count(*) from extract_queue where done_at is null").fetchone()[0] == 1
    with pytest.raises(BudgetExhausted):
        budget.take()


def test_stale_tasks_closed(tmp_path):
    conn = make_db(tmp_path)
    with conn:
        conn.execute("update pages set content_hash = 'newer'")
    fake = FakeLLM()
    assert run(conn, fake, reference={})["pages"] == 0 and fake.prompts == []


# E1-05.09 manual extraction passes the same validator
def test_manual_extraction(tmp_path, capsys):
    conn = make_db(tmp_path)
    conn.close()
    f = tmp_path / "manual.json"
    f.write_text(json.dumps(GOOD))
    assert extract.main(["--db", str(tmp_path / "m.db"), "manual", "--url", URL, "--file", str(f)]) == 0
    f.write_text(json.dumps({"claims": [{"kind": "program", "subject": "phd", "field": "gre", "value": "maybe", "quote": "q"}]}))
    assert extract.main(["--db", str(tmp_path / "m.db"), "manual", "--url", URL, "--file", str(f)]) == 1
    conn = connect(tmp_path / "m.db")
    assert {c["source"] for c in claims(conn)} == {"manual"} and len(claims(conn)) == 3


# E1-05.02 / .10 reference card: agreement passes, mismatch opens review
def test_reference_card(tmp_path):
    ref = {URL: [{"kind": "program", "subject": "phd", "field": "deadline", "value": "2026-12-15"},
                 {"kind": "program", "subject": "phd", "field": "stipend_usd", "value": "34500"}]}
    conn = make_db(tmp_path)
    run(conn, FakeLLM(GOOD), reference=ref)
    assert conn.execute("select count(*) from review").fetchone()[0] == 0
    conn2 = make_db(tmp_path / "b")
    ref[URL][1]["value"] = "40000"
    run(conn2, FakeLLM(GOOD), reference=ref)
    assert conn2.execute("select reason from review").fetchone()[0] == "reference mismatch: program/phd/stipend_usd"


# Scholarship-source pages (no program row) reach extraction too
def test_scholarship_source_pages_extracted(tmp_path):
    conn = make_db(tmp_path, pages=())
    url = "https://www.award.org/apply"
    with conn:
        conn.execute("insert into scholarship_sources (id, name, org, start_urls, scope, source) values ('sch-x', 'X Award', 'X Foundation', '[]', '[]', 't')")
        conn.execute("insert into pages (program_id, url, tags, first_seen, last_seen, content_hash, text)"
                     " values ('sch-x', ?, 'funding', 'now', 'now', 'h', 'The X Award is open to any citizenship.')", (url,))
        conn.execute("insert into extract_queue (url, content_hash, program_id, queued_at) values (?, 'h', 'sch-x', 't')", (url,))
    out = {"claims": [{"kind": "scholarship", "subject": "X Award", "field": "citizenship", "value": "any",
                       "quote": "The X Award is open to any citizenship."}]}
    fake = FakeLLM(out)
    assert run(conn, fake, reference={})["pages"] == 1 and "X Foundation" in fake.prompts[0]
    assert claims(conn)[0]["status"] == "pending"


# Under whole-institution scope, other departments' pages are never sent to the model
def test_non_cs_pages_not_extracted(tmp_path):
    conn = make_db(tmp_path, pages=((URL, TEXT), ("https://www.civil.x.edu/grad/admissions/", TEXT)))
    with conn:
        conn.execute("update programs set override = 0, start_urls = '[\"https://x.edu/\"]'")
    assert [r["url"] for r in extract.queue(conn, 10)] == [URL]


def test_real_reference_file_loads():
    ref = extract.load_reference()
    assert "https://future.utsa.edu/programs/doctoral/computer-science/" in ref


# Gemini adapter: key from the environment, sent as a header, never in the URL; calls counted
def test_gemini_adapter(tmp_path, monkeypatch):
    conn = connect(tmp_path / "m.db")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        Gemini(CallBudget(conn, 5))
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTESTKEY000000000000000000000000000")
    seen = {}

    def fake_urlopen(req, timeout):
        seen["url"], seen["key"] = req.full_url, req.get_header("X-goog-api-key")
        body = {"candidates": [{"content": {"parts": [{"text": json.dumps(GOOD)}]}}]}
        return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setattr(llm.urllib.request, "urlopen", fake_urlopen)
    g = Gemini(CallBudget(conn, 5), model="test-model")
    assert g.generate_json("p", extract.SCHEMA) == GOOD
    assert "AIza" not in seen["url"] and seen["key"].startswith("AIza") and "test-model" in seen["url"]
    assert g.budget.used() == 1 and repr(g.key) == "<secret GEMINI_API_KEY>"


# Scholarship how-to-apply facts, and re-reading award pages after the prompt gains fields
def test_scholarship_documents_and_requeue(tmp_path):
    n = normalize_claim({"kind": "scholarship", "subject": "X Award", "field": "documents",
                         "value": "essay; two references", "quote": "q"})
    assert n["value"] == "essay, two references"
    conn = make_db(tmp_path, pages=())
    url = "https://www.award.org/apply"
    with conn:
        conn.execute("insert into scholarship_sources (id, name, org, start_urls, scope, source) values ('sch-x', 'X Award', 'X Foundation', '[]', '[]', 't')")
        conn.execute("insert into pages (program_id, url, tags, first_seen, last_seen, content_hash, text)"
                     " values ('sch-x', ?, 'funding', 'now', 'now', 'h', 'Apply with an essay.')", (url,))
        conn.execute("insert into extract_queue (url, content_hash, program_id, queued_at, done_at)"
                     " values (?, 'h', 'sch-x', 't', 'done')", (url,))
    assert extract.requeue_scholarship_pages(conn) == 1
    assert [r["url"] for r in extract.queue(conn, 10)] == [url]  # program pages are not touched


def test_admissions_requeue(tmp_path):
    conn = make_db(tmp_path)
    with conn:
        conn.execute("update extract_queue set done_at = 'done'")
        conn.execute("update pages set tags = 'admissions,phd'")
    assert extract.queue(conn, 10) == []
    assert extract.requeue_admissions_pages(conn) == 1
    assert [r["url"] for r in extract.queue(conn, 10)] == [URL]
    assert "admissions office" in extract.PROMPT


# Model fallback: a busy model hands the page on; used-up or failing models drop out; the answer says who read it
class FakeModel:
    def __init__(self, model, *results, budget=None):
        self.model, self.results, self.budget, self.calls = model, list(results), budget, 0

    def generate_json(self, prompt, schema):
        self.calls += 1
        if self.budget:
            self.budget.take()
        r = self.results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def test_model_chain(tmp_path):
    conn = connect(tmp_path / "m.db")
    first = FakeModel("gemini", GOOD, budget=CallBudget(conn, 1))
    second = FakeModel("gemma", llm.LLMError("Gemini HTTP 503"), GOOD)
    third = FakeModel("gemma-small", GOOD, GOOD)
    chain = llm.Chain([first, second, third], max_failures=1)
    assert chain.generate_json("p", {}) == GOOD and chain.last_model == "gemini"
    assert chain.generate_json("p", {}) == GOOD and chain.last_model == "gemma-small"  # first used up, second busy
    assert chain.generate_json("p", {}) == GOOD and chain.last_model == "gemma-small" and second.calls == 1  # second left out
    third.results = [llm.LLMError("timeout")]
    with pytest.raises(llm.LLMError, match="gemma-small: timeout"):
        chain.generate_json("p", {})
    with pytest.raises(BudgetExhausted):  # nothing left to try: the extract loop stops instead of skipping every page
        chain.generate_json("p", {})


def test_budgets_are_per_model_and_run_records_model(tmp_path, monkeypatch):
    conn = make_db(tmp_path)
    a, b = CallBudget(conn, 1), CallBudget(conn, 1, "gemma-4-31b-it")
    a.take()
    b.take()  # its own row, not the first model's
    assert a.used() == 1 and b.used() == 1
    run(conn, llm.Chain([FakeModel("gemma-4-31b-it", GOOD)]))
    assert {c["source"] for c in claims(conn)} == {"gemma-4-31b-it"}
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTESTKEY000000000000000000000000000")
    chain = llm.default_llm(conn)
    assert [m.model for m in chain.models] == ["gemini-3.5-flash-lite", "gemma-4-31b-it", "gemma-4-26b-a4b-it"]


def test_run_stops_after_minutes(tmp_path):
    conn = make_db(tmp_path, pages=((URL, TEXT), ("https://cs.x.edu/ms/", TEXT)))
    fake = FakeLLM(GOOD, GOOD)
    assert run(conn, fake, minutes=0)["pages"] == 0 and fake.prompts == []


# Pacing: calls wait to stay under the model's requests-a-minute and tokens-a-minute limits
def test_pacing(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTESTKEY000000000000000000000000000")
    body = {"candidates": [{"content": {"parts": [{"text": json.dumps(GOOD)}]}}]}
    monkeypatch.setattr(llm.urllib.request, "urlopen", lambda req, timeout: io.BytesIO(json.dumps(body).encode()))
    now, slept = [0.0], []
    def nap(s):
        slept.append(round(s, 1))
        now[0] += s
    g = Gemini(CallBudget(tmp_path and connect(tmp_path / "m.db"), 10), rpm=15, tpm=250_000)
    g.sleep, g.clock = nap, lambda: now[0]
    g.generate_json("p", {})
    g.generate_json("p", {})
    assert slept == [4.0]  # 15 a minute: one call every 4 s
    g.tpm, slept[:] = 1_000, []
    g.generate_json("x" * 8_000, {})  # ~2,000 tokens: the next call must wait two minutes
    now[0] += 1
    g.generate_json("p", {})
    assert slept[-1] > 100

