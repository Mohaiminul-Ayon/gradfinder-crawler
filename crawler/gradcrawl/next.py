"""Add universities one at a time: finish each (find pages, fetch, extract, verify) before starting the next.

    uv run python -m gradcrawl.next --count 5

Picks departments that have never been crawled, most CS PhD graduates first (IPEDS). For each one: discover
its pages (time-capped), fetch them, extract its most useful pages with Gemini (page cap), verify. Stops early
when the day's Gemini quota is used up; that university's remaining pages wait in the queue for the daily run.
Publishing is the pipeline's next step, so the site gets every finished university at once.
"""

import argparse
import json
import subprocess
import sys

from gradcrawl import extract, verify
from gradcrawl.manifest import CRAWLER_DIR, DEFAULT_DB, connect


def pending(conn, count: int) -> list[str]:
    return [r["id"] for r in conn.execute(
        "select p.id from programs p where not exists"
        " (select 1 from pages g where g.program_id = p.id and g.text is not null)"
        " order by coalesce(p.phd_awards, 0) desc, p.id limit ?", (count,))]


def crawl(spider: str, db: str, program: str, minutes: int, settings=()) -> int:
    cmd = [sys.executable, "-m", "scrapy", "crawl", spider, "-a", f"db={db}", "-a", f"programs={program}",
           "-s", f"CLOSESPIDER_TIMEOUT={minutes * 60}", "-s", "LOG_LEVEL=WARNING", *settings]
    return subprocess.run(cmd, cwd=CRAWLER_DIR).returncode  # a fresh process each time: Twisted can't restart


def run(db: str, count: int, discover_minutes: int, pages: int, llm, crawl=crawl, settings=()) -> list[dict]:
    conn = connect(db)
    done = []
    for pid in pending(conn, count):
        row = {"program": pid, "discover": crawl("discover", db, pid, discover_minutes, settings)}
        row["refresh"] = crawl("refresh", db, pid, discover_minutes, settings)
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
            print("Gemini quota used up for today; the rest waits for tomorrow", file=sys.stderr)
            break
    return done


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--count", type=int, default=5, help="universities to add this run")
    ap.add_argument("--discover-minutes", type=int, default=10)
    ap.add_argument("--pages", type=int, default=25, help="Gemini calls per university")
    args = ap.parse_args(argv)
    from gradcrawl.llm import CallBudget, Gemini, daily_limit

    conn = connect(args.db)
    try:
        llm = Gemini(CallBudget(conn, daily_limit()))
    except ValueError as e:  # no key: still crawl, extraction waits for a key
        print(f"extraction skipped: {e}", file=sys.stderr)
        llm = None
    run(args.db, args.count, args.discover_minutes, args.pages, llm)
    return 0


if __name__ == "__main__":
    sys.exit(main())
