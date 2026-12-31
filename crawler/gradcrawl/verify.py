"""E1-06/E1-07 verification: a claim is published only if the page itself proves it.

    uv run python -m gradcrawl.verify run
    uv run python -m gradcrawl.verify accept --id 12 --reviewer "Name"    # E1-06.10 reviewer sign-off
    uv run python -m gradcrawl.verify reject --id 12 --reviewer "Name" --reason "..."

Core check (ported from the legacy Go verifier): the quote must be on the current page text, and the
value must be in the quote. A model can invent a value, but not a sentence that isn't there.
Deadlines also need their intake stated on the page (no copying last year's date forward); funding
"full" needs tuition AND living support in the quote, for international or all applicants. Conflicting
verified dates for the same intake pause both. Claims from an older version of a page are superseded.
"""

import argparse
import json
import re
import sqlite3
import sys
from calendar import monthrange
from datetime import date
from urllib.parse import urlsplit

from gradcrawl.admissions import NAMES_DOCUMENT, addresses, is_portal
from gradcrawl.classify import in_cs_department, quotes_other_program, is_university_wide, page_subject
from gradcrawl.manifest import DEFAULT_DB, connect
from gradcrawl.scope import department_sites, domain_of, on_site
from gradcrawl.spiders.base import now

MAX_QUOTE = 400
MIN_WORDS = 3
FOLD = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-", " ": " "})
ELLIPSIS = re.compile(r"\s*(?:\.\.\.|…|\[\.\.\.\])\s*")
MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november",
     "december"], 1)}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})
MONTHS["sept"] = 9
DMY = re.compile(r"\b(\d{1,2})(?:\.|\s?(?:st|nd|rd|th))?(?:\s+of)?\s+([a-z]{3,9})\.?,?(?:\s+(\d{4}))?\b", re.I)
MDY = re.compile(r"\b([a-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?\b", re.I)
DOTTED = re.compile(r"\b(\d{1,2})\.\s?(\d{2})\.?(?:\s?(\d{4}))?(?!\d)")  # German style 31.05. or 31.05.2027
END_OF = re.compile(r"\bend of ([a-z]{3,9})(?:\s+(\d{4}))?\b", re.I)
ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
NUM_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")  # US style 12/15/2026
WORD_NUMS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7}


def normalize(s: str) -> str:
    return " ".join(s.translate(FOLD).lower().split())


def quote_on_page(quote: str, page: str, min_words: int = MIN_WORDS) -> bool:
    """Non-empty, short, and on the page; a quote shortened with "..." passes if every piece is, in order."""
    if not normalize(quote) or len(quote) > MAX_QUOTE:
        return False
    p, at, words = normalize(page), 0, 0
    for piece in ELLIPSIS.split(quote):
        piece = normalize(piece)
        if not piece:
            continue
        n = len(piece.split())
        if n < 2:
            return False
        i = p.find(piece, at)
        if i < 0:
            return False
        at, words = i + len(piece), words + n
    return words >= min_words


def dates_in(s: str) -> list[tuple[int | None, int, int]]:
    """(year or None, month, day) for each date written in s; year is None when the text omits it."""
    out = []

    def add(y, m, d):
        try:
            date(y or 2000, m, d)  # rejects 31 February and the like (2000 is a leap year)
            out.append((y, m, d))
        except ValueError:
            pass

    for g in DMY.finditer(s):
        if g.group(2).lower() in MONTHS:
            add(int(g.group(3)) if g.group(3) else None, MONTHS[g.group(2).lower()], int(g.group(1)))
    for g in MDY.finditer(s):
        if g.group(1).lower() in MONTHS:
            add(int(g.group(3)) if g.group(3) else None, MONTHS[g.group(1).lower()], int(g.group(2)))
    for g in ISO.finditer(s):
        add(int(g.group(1)), int(g.group(2)), int(g.group(3)))
    for g in DOTTED.finditer(s):
        add(int(g.group(3)) if g.group(3) else None, int(g.group(2)), int(g.group(1)))
    for g in END_OF.finditer(s):
        if g.group(1).lower() in MONTHS:
            m, y = MONTHS[g.group(1).lower()], int(g.group(2)) if g.group(2) else None
            add(y, m, monthrange(y or 2027, m)[1])
    for g in NUM_DATE.finditer(s):
        add(int(g.group(3)), int(g.group(1)), int(g.group(2)))
    return out


def intake_on_page(intake: str, page: str, abroad: bool = False) -> bool:
    """Whether the page names this intake; outside the US, Fall 2027 is also "winter semester 2027/28"."""
    page = normalize(page)
    if normalize(intake) in page:
        return True
    season, year = intake.split()
    word = {"Fall": r"(?:winter|ws|wise)", "Spring": r"(?:summer|ss|sose)"}.get(season)
    return bool(abroad and word and re.search(rf"\b{word}\b[^.;\d]{{0,40}}(?:{year}(?!\d)|{year[2:]} ?/ ?\d\d)", page))


def intake_year(intake: str, month: int, first_month: int = 7) -> int:
    """Calendar year of a deadline in `month` for an intake: deadlines run July of the year before to June
    (Fall 2027: Jul 2026 – Jun 2027). Applications for any term close well before it starts."""
    year = int(intake.split()[1])
    return year - 1 if month >= first_month else year


def abroad(c) -> bool:
    return dict(c).get("country") not in (None, "US")


NOT_EU = re.compile(r"\bnon[- ]?(?:eu|german)|third[- ]countr|(?:not|outside)[^.;]{0,40}\b(?:eu|european union)\b|\bvisa\b|uni-?assist", re.I)


def check_deadline(c: dict, page: str) -> str | None:
    d = date.fromisoformat(c["value"])
    found = dates_in(c["quote"])
    if (d.year, d.month, d.day) in found:
        year_ok = True
    elif (None, d.month, d.day) in found:
        # date without a year: a dated deadline only when the page names this intake (the year then follows from
        # it); otherwise it is the program's usual deadline, shown as "usually <month day>" and never as open/closed
        if not c["intake"]:
            return "date has no year and no intake"
        if intake_on_page(c["intake"], page, abroad(c)):
            year_ok = True
            # German deadlines for October run up to September of the same year, not only until June
            c["value"] = d.replace(year=intake_year(c["intake"], d.month, 11 if abroad(c) and c["intake"].startswith("Fall") else 7)).isoformat()  # the model's year sum is not trusted
        else:
            c["detail"]["recurring"] = True
            year_ok = True
    else:
        return "date not in quote"
    if c["intake"] and not c["detail"].get("recurring"):
        if not intake_on_page(c["intake"], page, abroad(c)):
            return f"intake {c['intake']} not stated on page"  # no carrying a prior cycle's date forward
        if d.year < int(c["intake"].split()[1]) - 1:
            return "date belongs to an earlier cycle"
    detail = c["detail"]
    if detail.get("time") and detail["time"] not in c["quote"]:
        # the date stands on its quote; a time the quote doesn't print is dropped, not guessed (E1-06.05)
        detail.pop("time")
        detail.pop("timezone", None)
    if detail.get("applicant") == "international" and "international" not in normalize(c["quote"]) and not (
            abroad(c) and NOT_EU.search(c["quote"])):
        return "quote doesn't say international"
    return None if year_ok else "date not in quote"


def count_in_quote(n: str, quote: str) -> bool:
    """A small count written as digits or a word ("three letters")."""
    words = [w for w, k in WORD_NUMS.items() if k == int(n)]
    return number_in_quote(n, quote) or any(re.search(rf"\b{w}\b", normalize(quote)) for w in words)


def number_in_quote(n: str, quote: str) -> bool:
    q = normalize(quote).replace(",", "")
    if re.search(rf"(?<![\d.]){re.escape(n)}(?![\d])", q):
        return True
    k = int(n)
    return k % 1000 == 0 and re.search(rf"\$?{k // 1000}\s?k\b", q) is not None


DOMESTIC_ONLY = re.compile(r"u\.?s\.? citizens?|permanent residents?|domestic (?:students|applicants)", re.I)


def check_funding(c: dict) -> str | None:
    q, f, v, detail = normalize(c["quote"]), c["field"], c["value"], c["detail"]
    if f in ("stipend_usd", "application_fee_usd", "tuition_usd") and not number_in_quote(v, c["quote"]):
        return "amount not in quote"
    if f == "tuition_usd" and not re.search(rf"\$ ?{v}(?![\d])|(?<![\d.]){v}(?:\.00)? ?(?:usd|dollars)", q.replace(",", "")):
        return "tuition is not an amount of money in the quote"  # "30 credit hours" is not a price
    if f == "funding_years" and not count_in_quote(v, c["quote"]):
        return "duration not in quote"
    if f == "funding" and v == "full":
        if "tuition" not in q:
            return "full funding needs tuition coverage in the quote"
        if not re.search(r"stipend|salary|living|assistantship", q):
            return "full funding needs living support in the quote"
        if re.search(r"\b(?!100)\d{1,2}\s?%", q):
            return "partial tuition percentage is not full funding"
    if f in ("funding", "stipend_usd", "tuition_waiver") and DOMESTIC_ONLY.search(q) and "international" not in q:
        if detail.get("applicant") in ("international", "all", None):
            return "funding terms are for domestic applicants only"
    if f == "funding" and detail.get("basis") == "guaranteed" and re.search(r"competitive|may be|eligible for|considered", q):
        return "competitive funding labelled guaranteed"
    return None


def check_other(c: dict, page: str) -> str | None:
    q = normalize(c["quote"])
    if c["kind"] == "professor":
        if normalize(c["subject"]) not in normalize(page):
            return "name not on page"
        if c["field"] == "email" and c["value"] not in normalize(page):
            return "email not on page"
        if c["field"] == "areas" and not any(normalize(a) in q for a in c["value"].split(",") if a.strip()):
            return "areas not in quote"
    if c["kind"] == "program" and c["field"] == "email" and c["value"] not in q and c["value"] not in {a for _, _, a in addresses(c["quote"])}:
        return "email not in quote"  # the quote is what says this address is for applicants
    if c["kind"] == "scholarship":
        if c["field"] == "citizenship" and c["value"] == "us_only" and not DOMESTIC_ONLY.search(q):
            return "us_only without citizenship wording"
        if c["field"] == "citizenship" and c["value"].startswith("listed:"):
            missing = [x for x in c["value"][7:].split(",") if x.strip() and normalize(x) not in q]
            if missing:
                return "listed countries not in quote"
    if c["field"] == "documents":
        missing = [x for x in c["value"].split(",") if normalize(x) not in q and normalize(x).rstrip("s") not in q]
        if missing:
            return "documents not in quote"
        if not NAMES_DOCUMENT.search(c["value"]):
            return "no application document named"  # only page titles, such as "MS degree, PhD Handbook"
    if c["field"] == "portal" and not is_portal(c["value"], domain_of(urlsplit(c["url"]).hostname or "")):
        return "not an application link"
    if c["field"] == "letters" and not count_in_quote(c["value"], c["quote"]):
        return "letter count not in quote"
    if c["field"] == "english_min":
        scores = re.findall(r"\d+(?:\.\d+)?", c["value"])
        if not scores or not all(re.search(rf"(?<![\d.]){re.escape(s)}(?![\d])", q) for s in scores):
            return "score not in quote"
    if c["field"] in ("gre", "tuition_waiver", "title") and len(q.split()) < MIN_WORDS:
        return "quote too short"
    return None


NO_TUITION = re.compile(r"\b(?:no|not charge(?: any)?|without|free of|not pay(?: any)?) (?:general )?tuition|tuition(?: fees?)?:? (?:none|free)|no fees", re.I)


def check_tuition(c: dict) -> str | None:
    """Tuition outside the US, in the page's own currency: every number in the value is in the quote, with money."""
    def plain(s):
        return re.sub(r"(?<=\d)[.,](?=\d{3}(?!\d))", "", s)
    if c["value"].lower() == "none":
        return None if NO_TUITION.search(c["quote"]) else "quote doesn't say there is no tuition"
    numbers = re.findall(r"\d+", re.sub(r"[.,]\d\d(?!\d)", "", plain(c["value"])))
    if not numbers or not all(re.search(rf"(?<![\d.,]){n}(?!\d)", plain(c["quote"])) for n in numbers):
        return "amount not in quote"
    if not re.search(r"€|\beur|£|\bgbp|\bchf|\bsek|\bdkk", c["quote"], re.I) or "tuition" not in normalize(c["quote"]):
        return "tuition is not an amount of money in the quote"
    return None


OTHER_PROGRAM = "quote is about another program"


def verify_claim(c: dict, page: str) -> str | None:
    """None if verified, else the reason it is rejected."""
    # an address is distinctive on its own, so "Email: ada@x.edu" is enough of a quote; the email check still applies
    if not quote_on_page(c["quote"] or "", page, min_words=2 if c["field"] == "email" else MIN_WORDS):
        return "quote not on page"
    if c["kind"] == "program" and quotes_other_program(c["quote"], abroad(c)):
        return OTHER_PROGRAM
    if abroad(c) and c["field"].endswith("_usd") and not re.search(r"\$|\busd\b", c["quote"], re.I):
        return "not an amount in US dollars"
    if c["field"] == "tuition":
        return check_tuition(c)
    if c["field"] == "language" and not all(w in normalize(c["quote"]) for w in c["value"].split(" and ")):
        return "language not in quote"
    if c["field"] == "deadline":
        return check_deadline(c, page)
    if c["kind"] == "program" and c["field"] in ("funding", "stipend_usd", "funding_years", "tuition_waiver",
                                                 "application_fee_usd", "tuition_usd"):
        return check_funding(c)
    return check_other(c, page)


def review(conn, program_id, url, reason):
    t = now()
    conn.execute("insert into review (program_id, url, reason, first_seen, last_seen) values (?, ?, ?, ?, ?)"
                 " on conflict (program_id, url, reason) do update set last_seen = excluded.last_seen",
                 (program_id, url, reason, t, t))


def cs_pages(conn):
    """Program and professor facts must come from a CS page: one whose title or address is about computer
    science, or that names no field but is in an approved scope or on the department's own site. So another
    department's "all our graduate students are funded" never lands on the CS program."""
    progs = {}
    for r in conn.execute("select p.id, p.override, p.start_urls, i.start_url as home, i.country from programs p"
                          " join institutions i on i.id = p.institution_id"):
        starts = json.loads(r["start_urls"])
        progs[r["id"]] = (bool(r["override"]), department_sites([u for u in starts if u != r["home"]]),
                          starts, r["country"])

    def ok(program_id: str, url: str, title: str | None, kind: str = "program") -> bool:
        if program_id not in progs:
            return False  # e.g. a scholarship-source page describing someone's degree
        override, sites, approved, country = progs[program_id]
        if kind == "professor" and country != "US":
            return False  # a German program page names its coordinators, not the department's professors
        if country != "US":  # opened and checked by hand, so their own word for it, "Informatics", is no problem
            return any(url == a or url.startswith(a.rstrip("/") + "/") for a in approved)
        subject = page_subject(url, title)
        if kind == "professor" and in_cs_department(url, title):
            return True
        return subject == "cs" or subject is None and (override or on_site(url, sites))
    return ok


COUNTRY = "(select i.country from programs g join institutions i on i.id = g.institution_id where g.id = c.program_id)"
NOT_CS = "page is not about computer science"
UNIVERSITY_WIDE = ("documents", "portal")  # the same for every graduate program, so the graduate school's page proves them


def on_topic(on_cs_page, r, title: str | None) -> bool:
    return on_cs_page(r["program_id"], r["url"], title, r["kind"]) or (
        r["kind"] == "program" and r["field"] in UNIVERSITY_WIDE and is_university_wide(r["url"], title))


def reject_other_departments(conn, on_cs_page, t: str) -> int:
    """Facts published earlier get today's CS-page check too, except those a reviewer decided. Paused dates go
    back to verified first, so a date that only clashed with another department's is published again."""
    conn.execute("update claims set status = 'verified', reason = null where status = 'conflict' and reviewer is null")
    bad = [(NOT_CS, t, r["id"]) for r in conn.execute(
        "select c.id, c.program_id, c.url, c.kind, c.field, p.title from claims c left join pages p on p.url = c.url and p.program_id = c.program_id"
        " where c.status = 'verified' and c.kind in ('program', 'professor') and c.reviewer is null").fetchall()
        if not on_topic(on_cs_page, r, r["title"])]
    bad += [(OTHER_PROGRAM, t, r["id"]) for r in conn.execute(
        f"select c.id, c.quote, {COUNTRY} as country from claims c where c.status = 'verified' and c.kind = 'program'"
        " and c.reviewer is null").fetchall() if quotes_other_program(r["quote"] or "", abroad(r))]
    conn.executemany("update claims set status = 'rejected', reason = ?, verified_at = ? where id = ?", bad)
    return len(bad)


def run(conn: sqlite3.Connection) -> dict:
    counts = {"verified": 0, "rejected": 0, "superseded": 0, "conflicts": 0}
    t = now()
    with conn:
        counts["superseded"] = conn.execute(
            "update claims set status = 'superseded', verified_at = ? where status in ('pending', 'verified', 'conflict')"
            " and content_hash != (select content_hash from pages p where p.url = claims.url and p.program_id = claims.program_id)",
            (t,)).rowcount
        # published before today's rules on what counts as a price or a document: judged again
        conn.execute("update claims set status = 'pending' where status = 'verified' and reviewer is null"
                     " and kind = 'program' and field in ('tuition_usd', 'documents', 'portal') and exists"
                     " (select 1 from pages p where p.url = claims.url and p.program_id = claims.program_id)")
        rows = conn.execute(
            f"select c.*, {COUNTRY} as country, p.text as page, p.title as page_title from claims c"
            " join pages p on p.url = c.url and p.program_id = c.program_id"
            " where c.status = 'pending'").fetchall()
        on_cs_page = cs_pages(conn)
        counts["wrong_department"] = reject_other_departments(conn, on_cs_page, t)
        for r in rows:
            c = {**dict(r), "detail": json.loads(r["detail"] or "{}")}
            reason = verify_claim(c, r["page"] or "")
            if not reason and c["kind"] in ("program", "professor") and not on_topic(on_cs_page, c, r["page_title"]):
                reason = NOT_CS
            if reason:
                counts["rejected"] += 1
                conn.execute("update claims set status = 'rejected', reason = ?, verified_at = ? where id = ?", (reason, t, r["id"]))
                review(conn, r["program_id"], r["url"], f"claim rejected: {r['field']} ({reason})")
            else:
                counts["verified"] += 1
                conn.execute("update claims set status = 'verified', reason = null, verified_at = ?, detail = ?, value = ?"
                             " where id = ?", (t, json.dumps(c["detail"]), c["value"], r["id"]))
        counts["conflicts"] = mark_conflicts(conn)
    return counts


def mark_conflicts(conn) -> int:
    """E1-06.07: two different verified dates for the same deadline pause publication of both."""
    groups = conn.execute(
        "select program_id, subject, intake, json_extract(detail, '$.deadline_type') as dtype,"
        " json_extract(detail, '$.applicant') as who, count(distinct value) as n from claims"
        " where status in ('verified', 'conflict') and field = 'deadline' and kind = 'program'"
        " and json_extract(detail, '$.recurring') is null"  # a usual date never pauses a dated one
        " group by 1, 2, 3, 4, 5 having n > 1").fetchall()
    for g in groups:
        conn.execute(
            "update claims set status = 'conflict', reason = 'conflicting dates' where status = 'verified'"
            " and field = 'deadline' and kind = 'program' and json_extract(detail, '$.recurring') is null"
            " and program_id = ? and subject = ? and intake = ?"
            " and json_extract(detail, '$.deadline_type') = ? and json_extract(detail, '$.applicant') = ?",
            (g["program_id"], g["subject"], g["intake"], g["dtype"], g["who"]))
        review(conn, g["program_id"], "-", f"conflicting {g['subject']} {g['intake']} {g['dtype']} deadlines")
    return len(groups)


def decide(conn, claim_id: int, reviewer: str, accept: bool, reason: str | None = None) -> None:
    """E1-06.10: a reviewer's decision is kept with the claim."""
    if not reviewer.strip():
        raise ValueError("reviewer name required")
    with conn:
        n = conn.execute(
            "update claims set status = ?, reason = ?, reviewer = ?, reviewed_at = ? where id = ?",
            ("verified" if accept else "rejected", None if accept else (reason or "rejected by reviewer"),
             reviewer.strip(), now(), claim_id)).rowcount
    if n != 1:
        raise ValueError(f"no claim {claim_id}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="E1-06/E1-07 verification")
    ap.add_argument("--db", default=str(DEFAULT_DB))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run")
    for name in ("accept", "reject"):
        p = sub.add_parser(name)
        p.add_argument("--id", type=int, required=True)
        p.add_argument("--reviewer", required=True)
        p.add_argument("--reason")
    args = ap.parse_args(argv)
    conn = connect(args.db)
    if args.cmd == "run":
        print(json.dumps(run(conn), indent=2))
    else:
        decide(conn, args.id, args.reviewer, args.cmd == "accept", args.reason)
        print(f"claim {args.id} {args.cmd}ed by {args.reviewer}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
