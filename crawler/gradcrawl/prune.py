"""Keep only current data: drop facts and reading tasks that belong to an older version of a page.

    uv run python -m gradcrawl.prune

A page is one row that a refresh overwrites when its text changes and leaves alone when it doesn't. The facts and
queue entries of the replaced text stay behind, so they go here, after verification has marked them. A reviewer's
decision is kept. A page that later goes back to an earlier text is queued and read again.
"""

import argparse
import json
import sqlite3
import sys

from gradcrawl.manifest import DEFAULT_DB, connect


def run(conn: sqlite3.Connection) -> dict:
    with conn:
        counts = {
            "claims": conn.execute(
                "delete from claims where status in ('superseded', 'rejected', 'unsupported') and reviewer is null"
                " and not exists (select 1 from pages p where p.program_id = claims.program_id and p.url = claims.url"
                " and p.content_hash = claims.content_hash)").rowcount,
            "queue": conn.execute(
                "delete from extract_queue where (url, content_hash) not in"
                " (select url, content_hash from pages where content_hash is not null)").rowcount,
        }
    conn.execute("vacuum")  # gives the freed space back, so the saved file shrinks too
    return counts


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default=str(DEFAULT_DB))
    print(json.dumps(run(connect(ap.parse_args(argv).db))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
