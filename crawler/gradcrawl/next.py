"""Crawl the universities that have no admissions facts or no list of application documents yet: find pages, fetch, extract, verify.

    uv run python -m gradcrawl.next --count 5
    uv run python -m gradcrawl.next --no-extract --together 10 --minutes 280   # crawl only, as many as fit in the time

Picks scholarship sources with no page text yet, then departments with no verified program fact or no documents list that weren't crawled in the last RECRAWL_DAYS: never crawled ones first, then most CS PhD
graduates (IPEDS). For each one: discover its pages (time-capped), fetch them, extract its most useful pages
with Gemini (page cap), verify. --together crawls that many universities side by side: each is its own site, still
asked for one page per 10 seconds. Crawling
never waits for Gemini: once the day's quota is used up (or with --no-extract) universities are still crawled,
and their pages wait in the queue for the daily extraction, which reads the most useful pages first.
Publishing is the pipeline's next step, so the site gets every finished university at once.
"""

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from gradcrawl import extract, verify
from gradcrawl.manifest import CRAWLER_DIR, DEFAULT_DB, connect
from gradcrawl.scope import domain_of

RECRAWL_DAYS = 14


def pending(conn, count: int, now: datetime | None = None) -> list[str]:
    cutoff = ((now or datetime.now(timezone.utc)) - timedelta(days=RECRAWL_DAYS)).isoformat(timespec="seconds")
    awards = [r["id"] for r in conn.execute(
        "select id from scholarship_sources s where (crawled_at is null or crawled_at < ?) and not exists"
        " (select 1 from pages g where g.program_id = s.id and g.text is not null) order by rowid", (cutoff,))]
    return (awards + [r["id"] for r in conn.execute(
        "select p.id from programs p where p.start_urls != '[]' and (p.crawled_at is null or p.crawled_at < ?) and (not exists"
        " (select 1 from claims c where c.program_id = p.id and c.kind = 'program' and c.status = 'verified' and c.source != 'rules')"
        " or not exists (select 1 from claims c where c.program_id = p.id and c.field = 'documents' and c.kind = 'program' and c.status = 'verified'))"
        " order by p.crawled_at is not null, coalesce(p.phd_awards, 0) desc, p.id", (cutoff,))])[:count]


def batches(conn, ids: list[str], size: int) -> list[list[str]]:
    """Groups of up to `size` universities on different web domains (campuses sharing one take turns)."""
    domain = {r["id"]: domain_of(urlsplit(r["start_url"]).hostname or "") for r in conn.execute(
        "select p.id, i.start_url from programs p join institutions i on i.id = p.institution_id"
        " union all select id, json_extract(start_urls, '$[0]') from scholarship_sources")}
    out: list[list[str]] = []
    for pid in ids:
        group = next((g for g in out if len(g) < size and domain[pid] not in {domain[x] for x in g}), None)
        if group is None:
            out.append([pid])
        else:
            group.append(pid)
    return out


def crawl(spider: str, db: str, programs: str, minutes: int, settings=()) -> int:
    cmd = [sys.executable, "-m", "scrapy", "crawl", spider, "-a", f"db={db}", "-a", f"programs={programs}",
           "-s", f"CLOSESPIDER_TIMEOUT={minutes * 60}", "-s", "LOG_LEVEL=WARNING", *settings]
    return subprocess.run(cmd, cwd=CRAWLER_DIR).returncode  # a fresh process each time: Twisted can't restart


def run(db: str, count: int, discover_minutes: int, pages: int, llm, crawl=crawl, settings=(),
        minutes: float | None = None, clock=time.monotonic, together: int = 1) -> list[dict]:
    conn = connect(db)
    done, start = [], clock()
    for group in batches(conn, pending(conn, count), together):
        if minutes is not None and clock() - start > minutes * 60:
            break  # no new university once the time budget is spent; the next run continues
        codes = {s: crawl(s, db, ",".join(group), discover_minutes, settings) for s in ("discover", "refresh")}
        with conn:
            t = datetime.now(timezone.utc).isoformat(timespec="seconds")
            for table in ("programs", "scholarship_sources"):
                conn.executemany(f"update {table} set crawled_at = ? where id = ?", [(t, pid) for pid in group])
        for pid in group:
            row = {"program": pid, **codes}
            row["pages"] = conn.execute("select count(*) from pages where program_id = ? and text is not null",
                                        (pid,)).fetchone()[0]
            out = extract.run(conn, llm, limit=pages, program_id=pid) if llm else {"pages": 0}
            row["extracted"] = out["pages"]
            verify.run(conn)
            row["verified"] = conn.execute("select count(*) from claims where program_id = ? and status = 'verified'",
                                           (pid,)).fetchone()[0]
            done.append(row)
            print(json.dumps(row), flush=True)
            if llm and llm.budget.used() >= llm.budget.limit:
                print("Gemini quota used up for today; crawling continues, extraction waits for the daily run",
                      file=sys.stderr)
                llm = None
    return done


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--count", type=int, default=5, help="universities to add this run")
    ap.add_argument("--discover-minutes", type=int, default=10)
    ap.add_argument("--pages", type=int, default=25, help="Gemini calls per university")
    ap.add_argument("--minutes", type=float, help="stop starting new universities after this long")
    ap.add_argument("--together", type=int, default=1, help="universities crawled side by side")
    ap.add_argument("--no-extract", action="store_true", help="crawl only; the daily run extracts")
    args = ap.parse_args(argv)
    from gradcrawl.llm import default_llm

    conn = connect(args.db)
    llm = None
    if not args.no_extract:
        try:
            llm = default_llm(conn)
        except ValueError as e:  # no key: still crawl, extraction waits for a key
            print(f"extraction skipped: {e}", file=sys.stderr)
    run(args.db, args.count, args.discover_minutes, args.pages, llm, minutes=args.minutes,
        together=args.together)
    return 0


if __name__ == "__main__":
    sys.exit(main())
