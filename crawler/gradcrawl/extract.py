"""E1-05 structured extraction: changed page text → typed claims, each with an exact quote.

    uv run python -m gradcrawl.extract run                 # process extract_queue (needs GEMINI_API_KEY)
    uv run python -m gradcrawl.extract manual --url URL --file claims.json   # analyst input, same validator

One model call per changed page returns program, professor and scholarship claims. Only the page's own
public text (from an approved source) goes to the model. Claims start as 'pending' (or 'unsupported' when
the quote is missing); gradcrawl.verify decides what becomes 'verified'.
"""

import argparse
import json
import re
import sqlite3
import sys
from datetime import date
from itertools import zip_longest
from pathlib import Path

from gradcrawl.classify import HOW_TO_APPLY
from gradcrawl.countries import COUNTRIES, LANGUAGES, is_abroad, starts
from gradcrawl.manifest import CRAWLER_DIR, DEFAULT_DB, connect
from gradcrawl.spiders.base import now

MAX_PAGE_CHARS = 24_000
INTAKE = re.compile(r"^(Fall|Spring|Summer|Winter) (\d{4})$")

ENUMS = {
    "funding": {"full", "partial", "none", "varies"},
    "gre": {"required", "optional", "not required"},
    "tuition_waiver": {"yes", "no"},
    "citizenship": None,  # "any", "us_only", or "listed: A, B"
    "degree": {"phd", "ms", "both"},
}
FIELDS = {
    "program": {"deadline", "funding", "stipend_usd", "funding_years", "tuition_waiver", "english_min", "gre",
                "application_fee_usd", "tuition_usd", "documents", "letters", "email", "tuition", "tuition_local", "language"},
    "professor": {"title", "areas", "email"},
    "scholarship": {"amount", "citizenship", "degree", "deadline", "documents", "letters"},
}
INTS = {"stipend_usd", "funding_years", "application_fee_usd", "tuition_usd", "letters"}
# Optional qualifiers, kept in the claim's detail (E1-06/E1-07): which deadline, for whom, when, on what basis.
DETAIL = {
    "deadline_type": {"final", "priority", "funding"},
    "applicant": {"international", "domestic", "all"},
    "time": None,       # HH:MM as published
    "timezone": None,   # as published, e.g. "ET", "CST", "11:59 pm Pacific"
    "basis": {"guaranteed", "competitive", "typical"},
}

SCHEMA = {
    "type": "object",
    "properties": {"claims": {"type": "array", "items": {
        "type": "object",
        "properties": {k: {"type": "string"} for k in ("kind", "subject", "field", "value", "intake", "quote", *DETAIL)},
        "required": ["kind", "subject", "field", "value", "quote"],
    }}},
    "required": ["claims"],
}

PROMPT = """You extract facts from ONE official university web page for international graduate applicants.
Return JSON {{"claims": [...]}}. One claim per fact. Only facts written on this page; never guess or use outside knowledge.

Each claim: kind, subject, field, value, intake, quote.
- quote: copy the exact sentence(s) from the page that state the fact, word for word (max 300 characters).
- kind "program", subject "phd" or "ms". Fields:
  deadline (value YYYY-MM-DD; intake like "Fall 2027" exactly as the page names it; if the page gives no year,
  use the year implied by that intake and still quote the exact words; deadline_type final | priority | funding;
  applicant international | domestic | all; time HH:MM and timezone only if the page prints them),
  funding (full | partial | none | varies; basis guaranteed | competitive | typical; applicant as above),
  stipend_usd (yearly number), funding_years (number), tuition_waiver (yes | no), english_min (e.g. "TOEFL iBT 79"),
  gre (required | optional | not required), application_fee_usd (number), tuition_usd (yearly number),
  documents (comma-separated application materials the page requires, in the page's own words, e.g.
  "statement of purpose, transcripts, CV"), letters (number of recommendation letters required),
  email (the address applicants should write to about admission to this program, such as the graduate
  admissions office or program coordinator; only if written on the page, never a professor's own address).
- kind "professor", subject = full name. Fields: title, areas (comma-separated research areas), email (only if written).
- kind "scholarship", subject = award name. Fields: amount (with its currency and period as
  printed, e.g. "€992 a month"), citizenship (any | us_only | listed: Country, Country),
  degree (phd | ms | both), deadline (YYYY-MM-DD with intake if given), documents (comma-separated
  application materials, in the page's own words), letters (number of recommendation letters).
Program facts are for the Computer Science degree only: when the page covers several programs, leave out what it says
about the others (Data Science, Cybersecurity, ...). Leave a fact out if the page doesn't state it. intake is "" when not applicable.

University: {institution}. Department: {department}. Page: {url}

PAGE TEXT:
{text}
"""

# Added for universities outside the US, which name semesters, money and applicants differently.
ABROAD = """
This university is in {country}. Follow these rules as well:
- Intakes: a year of studies starts in {fall}, so {fall} 2027, winter semester 2027/28 and academic year 2027-2028 are all
  intake "Fall 2027"; the second start is in {spring}, so {spring} 2028 and summer semester 2028 are "Spring 2028". A yearly
  date without a year belongs to intake "{intake}" for the {fall} start. In 31.05., 31/05 and 31-05 the day comes first.
- When a period is given ("15 April - 31 May"), the deadline is its last day. Applicants who are not EU citizens are
  applicant "international"; citizens of {country} or the EU, and people with a degree from {country}, are "domestic".
  Give both when they differ.
- Extra program fields: tuition (what international, non-EU students pay{foreign_fee}, as amount, currency and period, e.g. "€1,500 per
  semester" or "€21,500 per year", or "none" when the page says there are no tuition fees; the small semester contribution
  is not tuition), tuition_local (the lower fee for citizens of {country} or the EU, such as a statutory fee, written the
  same way), language (language of instruction: english | {languages}, or two of them as "english and ...").
  The quote of a fee must hold the amount, whose fee it is and its period or academic year; join parts that stand apart
  on the page with " ... ", in the order they stand there. Give the newest academic year only. Never give the local fee as tuition.
- Computer Science may be called Informatics or Computing Science here. When the whole page is about one master's in
  artificial intelligence, data science or cyber security, give that program's facts.
- Kind "professor" only for full, associate and assistant professors and lecturers on a list of the department's staff:
  no PhD students, postdocs, support staff or program coordinators.
- Never use the fields that end in _usd.
"""


class Malformed(ValueError):
    pass


def normalize_claim(c: dict) -> dict:
    """Validate one claim and add its standardized value. Raises Malformed."""
    if not isinstance(c, dict):
        raise Malformed("claim is not an object")
    kind, field = str(c.get("kind", "")).strip().lower(), str(c.get("field", "")).strip().lower()
    subject, raw = str(c.get("subject", "")).strip(), str(c.get("value", "")).strip()
    intake, quote = str(c.get("intake") or "").strip(), str(c.get("quote") or "").strip()
    if kind not in FIELDS or field not in FIELDS[kind]:
        raise Malformed(f"unknown {kind}/{field}")
    if not subject or not raw:
        raise Malformed(f"{kind}/{field}: empty subject or value")
    if kind == "program":
        subject = subject.lower()
        if subject not in ("phd", "ms"):
            raise Malformed(f"program subject must be phd or ms: {subject}")
    if intake and not INTAKE.match(intake):
        raise Malformed(f"intake not like 'Fall 2027': {intake}")
    value = raw
    if field == "deadline":
        try:
            value = date.fromisoformat(raw).isoformat()
        except ValueError:
            raise Malformed(f"deadline not YYYY-MM-DD: {raw}") from None
        if kind == "program" and not intake:
            raise Malformed("program deadline without intake")
    elif field in INTS:
        digits = re.sub(r"[,$\s]|usd", "", raw.lower())
        if not digits.isdigit():
            raise Malformed(f"{field} not a number: {raw}")
        value = str(int(digits))
    elif field == "citizenship":
        v = raw.lower()
        if not (v in ("any", "us_only") or v.startswith("listed:")):
            raise Malformed(f"citizenship must be any, us_only or listed: …: {raw}")
        value = v
    elif field in ENUMS and ENUMS[field]:
        value = raw.lower()
        if value not in ENUMS[field]:
            raise Malformed(f"{field} must be one of {sorted(ENUMS[field])}: {raw}")
    elif field == "language":
        words = [w for w in re.split(r"[\s,/&|]+|\band\b", raw.lower()) if w]
        if not words or not set(words) <= LANGUAGES:
            raise Malformed(f"language must be one or more of {sorted(LANGUAGES)}: {raw}")
        value = " and ".join(dict.fromkeys(words))
    elif field == "documents":
        items = [x.strip() for x in re.split(r"[,;\n]", raw) if x.strip()]
        if not items:
            raise Malformed("documents: empty list")
        value = ", ".join(items)
    elif field == "email":
        value = raw.lower()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", value):
            raise Malformed(f"not an email: {raw}")
    detail = {}
    for k, allowed in DETAIL.items():
        v = str(c.get(k) or "").strip()
        if not v:
            continue
        if allowed is not None:
            v = v.lower()
            if v not in allowed:
                raise Malformed(f"{k} must be one of {sorted(allowed)}: {v}")
        elif k == "time" and not re.fullmatch(r"\d{1,2}:\d{2}", v):
            raise Malformed(f"time not HH:MM: {v}")
        detail[k] = v
    if field == "deadline":
        detail.setdefault("deadline_type", "final")
        detail.setdefault("applicant", "all")
    return {"kind": kind, "subject": subject, "field": field, "value": value, "value_raw": raw,
            "intake": intake or None, "quote": quote, "detail": detail}


def store_claims(conn, url, content_hash, program_id, claims, source):
    """Validate and store; returns (stored, rejected reasons). Missing quote → 'unsupported'."""
    stored, rejected = 0, []
    with conn:
        for c in claims:
            try:
                n = normalize_claim(c)
            except Malformed as e:
                rejected.append(str(e))
                continue
            status, reason = ("pending", None) if n["quote"] else ("unsupported", "no quote")
            conn.execute(
                "insert into claims (program_id, url, content_hash, kind, subject, field, value, value_raw, intake,"
                " quote, detail, status, reason, source, created_at) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (program_id, url, content_hash, n["kind"], n["subject"], n["field"], n["value"], n["value_raw"],
                 n["intake"], n["quote"], json.dumps(n["detail"]), status, reason, source, now()))
            stored += 1
    return stored, rejected


def review(conn, program_id, url, reason):
    t = now()
    with conn:
        conn.execute("insert into review (program_id, url, reason, first_seen, last_seen) values (?, ?, ?, ?, ?)"
                     " on conflict (program_id, url, reason) do update set last_seen = excluded.last_seen",
                     (program_id, url, reason, t, t))


def compare_reference(conn, url, content_hash, program_id, reference: dict) -> list[str]:
    """E1-05.10: a hand-reviewed reference card that disagrees with extraction opens review."""
    mismatches = []
    for exp in reference.get(url, []):
        got = conn.execute(
            "select value from claims where url = ? and content_hash = ? and kind = ? and subject = ? and field = ?",
            (url, content_hash, exp["kind"], exp["subject"], exp["field"])).fetchall()
        if str(exp["value"]) not in {r[0] for r in got}:
            mismatches.append(f"reference mismatch: {exp['kind']}/{exp['subject']}/{exp['field']}")
    for m in mismatches:
        review(conn, program_id, url, m)
    return mismatches


def load_reference(path: Path = CRAWLER_DIR / "reference.json") -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


GOOD_URL = re.compile(r"admission|apply|prospective|requirement|deadline|funding|financial|ph\.?d|doctoral|graduate|masters", re.I)
NOISE_URL = re.compile(r"news|events?/|stor(?:y|ies)|seminar|talks?/|awards?/|thesis|defense|blog|calendar|summit|alumni|giving", re.I)


LISTED = 9  # a page that a country's list names: fetched and read before those the crawler found


def page_score(r) -> float:
    """Most useful first when the model quota is short: admissions and funding pages, then faculty lists."""
    t, u = r["tags"] or "", r["url"]
    return (3 * ("admissions" in t) + 2 * ("funding" in t) + ("phd" in t) + ("grad" in t) + ("faculty" in t)
            + 2 * bool(GOOD_URL.search(u)) + 2 * bool(HOW_TO_APPLY.search(u)) - 4 * bool(NOISE_URL.search(u)) - 0.3 * u.count("/"))


def queue(conn: sqlite3.Connection, limit: int, program_id: str | None = None):
    """Pending tasks whose page still has that content: each program's best pages first, taking turns so one
    big university can't use up the day's quota."""
    rows = conn.execute(
        "select q.url, q.content_hash, q.program_id, p.text, p.tags, p.title, s.id as source_id,"
        " coalesce(i.name, s.org) as institution, coalesce(g.department, 'Scholarship') as department, i.country, p.via"
        " from extract_queue q join pages p on p.url = q.url and p.program_id = q.program_id"
        " left join programs g on g.id = q.program_id left join institutions i on i.id = g.institution_id"
        " left join scholarship_sources s on s.id = q.program_id"  # external award pages have no program row
        " where q.done_at is null and p.content_hash = q.content_hash and (i.id is not null or s.id is not null)"
        " and (? is null or q.program_id = ?) order by q.queued_at", (program_id, program_id)).fetchall()
    from gradcrawl.admissions import documents_in
    from gradcrawl.verify import cs_pages

    on_cs_page = cs_pages(conn)  # another department's page would only be rejected later: don't spend quota on it
    rows = [r for r in rows if r["source_id"]
            or on_cs_page(r["program_id"], r["url"], r["title"], "professor" if "faculty" in (r["tags"] or "") else "program")]
    by_program: dict[str, list] = {}
    # a page that really lists the application documents usually states the other requirements too
    for r in sorted(rows, key=lambda r: page_score(r) + 3 * bool(documents_in(r["text"] or ""))
                    + LISTED * (r["via"] == "seed" and is_abroad(r["country"])), reverse=True):
        by_program.setdefault(r["program_id"], []).append(r)
    turns = [r for tier in zip_longest(*by_program.values()) for r in tier if r is not None]
    return turns[:limit]


def run(conn: sqlite3.Connection, llm, limit: int = 1000, reference: dict | None = None,
        program_id: str | None = None, minutes: float | None = None) -> dict:
    import time

    from gradcrawl.llm import BudgetExhausted, LLMError
    from gradcrawl.publish import intakes

    start = time.monotonic()

    reference = reference if reference is not None else load_reference()
    counts = {"pages": 0, "claims": 0, "rejected": 0, "malformed": 0, "deferred": 0}
    with conn:  # tasks for content that has since changed again are obsolete
        conn.execute("update extract_queue set done_at = ? where done_at is null and content_hash not in"
                     " (select content_hash from pages where pages.url = extract_queue.url)", (now(),))
    for task in queue(conn, limit, program_id):
        if minutes is not None and time.monotonic() - start > minutes * 60:
            break  # the rest stays queued; leaves the run time to publish and save
        prompt = PROMPT.format(institution=task["institution"], department=task["department"], url=task["url"],
                               text=(task["text"] or "")[:MAX_PAGE_CHARS])
        if is_abroad(task["country"]):
            fall, spring = starts(task["country"])
            prompt += ABROAD.format(country=task["country"], intake=intakes(date.today())[0], fall=fall, spring=spring,
                                    foreign_fee=f" (the {COUNTRIES[task['country']].foreign_fee} fee)" * bool(COUNTRIES[task["country"]].foreign_fee),
                                    languages=" | ".join(COUNTRIES[task["country"]].languages) or "the page's word")
        try:
            out = llm.generate_json(prompt, SCHEMA)
        except BudgetExhausted:
            counts["deferred"] += 1
            break  # stays queued for tomorrow; no paid fallback
        except LLMError as e:
            counts["deferred"] += 1
            print(f"extract deferred {task['url']}: {e}", file=sys.stderr)
            continue
        claims = out.get("claims") if isinstance(out, dict) else None
        if not isinstance(claims, list):
            counts["malformed"] += 1
            review(conn, task["program_id"], task["url"], "extraction malformed")
        else:
            stored, rejected = store_claims(conn, task["url"], task["content_hash"], task["program_id"], claims,
                                           getattr(llm, "last_model", None) or "gemini")  # which model read it
            counts["claims"] += stored
            counts["rejected"] += len(rejected)
            compare_reference(conn, task["url"], task["content_hash"], task["program_id"], reference)
        with conn:
            conn.execute("update extract_queue set done_at = ? where url = ? and content_hash = ?",
                         (now(), task["url"], task["content_hash"]))
        counts["pages"] += 1
    return counts


def requeue_scholarship_pages(conn: sqlite3.Connection) -> int:
    """Read every scholarship-source page again, e.g. after new scholarship fields were added to the prompt."""
    with conn:
        return conn.execute(
            "insert into extract_queue (url, content_hash, program_id, queued_at)"
            " select p.url, p.content_hash, p.program_id, ? from pages p join scholarship_sources s on s.id = p.program_id"
            " where p.content_hash is not null and p.text is not null"
            " on conflict (url, content_hash) do update set done_at = null", (now(),)).rowcount


def requeue_admissions_pages(conn: sqlite3.Connection) -> int:
    """Read every program admissions page again, e.g. after the admissions email was added to the prompt."""
    with conn:
        return conn.execute(
            "insert into extract_queue (url, content_hash, program_id, queued_at)"
            " select p.url, p.content_hash, p.program_id, ? from pages p join programs g on g.id = p.program_id"
            " where p.tags like '%admissions%' and p.content_hash is not null and p.text is not null"
            " on conflict (url, content_hash) do update set done_at = null", (now(),)).rowcount


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="E1-05 extraction")
    ap.add_argument("--db", default=str(DEFAULT_DB))
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--limit", type=int, default=1000)
    r.add_argument("--minutes", type=float, help="stop starting new pages after this long")
    m = sub.add_parser("manual")
    m.add_argument("--url", required=True)
    m.add_argument("--file", required=True, help='JSON {"claims": [...]} in the model format')
    sub.add_parser("requeue-scholarships", help="read all scholarship-source pages again")
    sub.add_parser("requeue-admissions", help="read all program admissions pages again")
    args = ap.parse_args(argv)
    conn = connect(args.db)
    if args.cmd == "requeue-scholarships":
        print(json.dumps({"requeued": requeue_scholarship_pages(conn)}))
        return 0
    if args.cmd == "requeue-admissions":
        print(json.dumps({"requeued": requeue_admissions_pages(conn)}))
        return 0
    if args.cmd == "manual":
        page = conn.execute("select program_id, content_hash from pages where url = ?", (args.url,)).fetchone()
        if page is None:
            print(f"{args.url} is not a discovered page", file=sys.stderr)
            return 1
        data = json.loads(Path(args.file).read_text(encoding="utf-8"))
        stored, rejected = store_claims(conn, args.url, page["content_hash"], page["program_id"],
                                        data.get("claims", []), "manual")
        print(json.dumps({"stored": stored, "rejected": rejected}, indent=2))
        return 0 if not rejected else 1
    from gradcrawl.llm import default_llm

    try:
        llm = default_llm(conn)
    except ValueError as e:
        print(f"extraction skipped: {e}", file=sys.stderr)
        return 2
    print(json.dumps(run(conn, llm, args.limit, minutes=args.minutes), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
