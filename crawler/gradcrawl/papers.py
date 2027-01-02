"""Recent papers for each verified professor, from OpenAlex (a free scholarly index, not the university page).

    uv run python -m gradcrawl.papers --limit 500

A professor is matched to an OpenAlex author by name AND their university; when that isn't a single clear
match the professor gets no papers rather than someone else's. Papers are refreshed after REFRESH_DAYS.
OPENALEX_API_KEY (optional, free at openalex.org) gives the run its own daily budget instead of a shared one.
"""

import argparse
import json
import os
import re
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from gradcrawl.countries import COUNTRIES, is_abroad
from gradcrawl.manifest import DEFAULT_DB, connect

API = "https://api.openalex.org"
PAPERS = 3
REFRESH_DAYS = 30
SUFFIXES = {"jr", "sr", "ii", "iii", "iv"}


def norm(name: str) -> list[str]:
    """Name words for comparing people: accents and Jr/III dropped, and initials too unless only one word is left."""
    plain = "".join(ch for ch in unicodedata.normalize("NFKD", name.lower()) if not unicodedata.combining(ch))
    words = [w for w in re.sub(r"[^a-z\s-]", " ", plain).replace("-", " ").split() if w not in SUFFIXES]
    full = [w for w in words if len(w) > 1]
    return full if len(full) > 1 else words  # "C. R. Ramakrishnan" and "I. V. Ramakrishnan" are two people


def same_person(ours: str, theirs: str) -> bool:
    """First and last names agree; middle names and initials may differ ("Tavis Anderson" ~ "Tavis K. Anderson")."""
    a, b = norm(ours), norm(theirs)
    return bool(a and b) and a[0] == b[0] and a[-1] == b[-1]


def institution_query(name: str) -> str:
    return re.sub(r"-(?:main campus|seattle campus|college park|urbana-champaign)$", "", name, flags=re.I).replace("-", " ")


class OpenAlex:
    def __init__(self, key: str | None = None, urlopen=urllib.request.urlopen, pause: float = 0.15):
        self.key, self.urlopen, self.pause = key, urlopen, pause

    def get(self, path: str, **params) -> dict:
        if self.key:
            params["api_key"] = self.key
        ua = os.environ.get("CRAWLER_USER_AGENT") or "gradcrawl/0.1 (scholarly lookups; low rate)"
        req = urllib.request.Request(f"{API}/{path}?{urllib.parse.urlencode(params)}", headers={"User-Agent": ua})
        time.sleep(self.pause)
        with self.urlopen(req, timeout=30) as r:
            return json.loads(r.read())

    def institution(self, name: str, country: str = "US") -> str | None:
        res = self.get("institutions", search=institution_query(name), **{"per-page": 3}, select="id,country_code")
        code = COUNTRIES[country].code.upper() if is_abroad(country) else country  # US institutions are stored as "US"
        found = [r for r in res.get("results", []) if r.get("country_code") == code]
        return found[0]["id"].rsplit("/", 1)[-1] if found else None

    def author(self, name: str, inst: str) -> str | None:
        res = self.get("authors", search=name, filter=f"last_known_institutions.id:{inst}", **{"per-page": 5},
                       select="id,display_name")
        hits = [r for r in res.get("results", []) if same_person(name, r.get("display_name", ""))]
        return hits[0]["id"].rsplit("/", 1)[-1] if len(hits) == 1 else None  # none or ambiguous: no papers

    def works(self, author: str) -> list[dict]:
        res = self.get("works", filter=f"author.id:{author}", sort="publication_date:desc",
                       **{"per-page": PAPERS}, select="id,title,publication_year,doi")
        return [{"title": w["title"], "year": w.get("publication_year"), "url": w.get("doi") or w["id"]}
                for w in res.get("results", []) if w.get("title")]


def due(conn, limit: int, today: datetime) -> list:
    cutoff = (today - timedelta(days=REFRESH_DAYS)).isoformat(timespec="seconds")
    return conn.execute(
        "with people as (select program_id, subject as name from claims where kind = 'professor' and status = 'verified'"
        "  union select program_id, name from csrankings_faculty)"
        " select f.program_id, f.name, i.name as institution, i.country from people f"
        " join programs p on p.id = f.program_id join institutions i on i.id = p.institution_id"
        " left join professor_papers pp on pp.program_id = f.program_id and pp.name = f.name"
        " where pp.fetched_at is null or pp.fetched_at < ?"
        " order by pp.fetched_at is not null, f.program_id limit ?", (cutoff, limit)).fetchall()


def run(conn, api: OpenAlex, limit: int, today: datetime | None = None) -> dict:
    counts = {"professors": 0, "matched": 0, "failed": 0}
    institutions: dict[str, str | None] = {}
    today = today or datetime.now(timezone.utc)
    for r in due(conn, limit, today):
        try:
            if r["institution"] not in institutions:
                institutions[r["institution"]] = api.institution(r["institution"], r["country"])
            inst = institutions[r["institution"]]
            author = api.author(r["name"], inst) if inst else None
            papers = api.works(author) if author else []
        except (OSError, ValueError, KeyError) as e:  # network or format trouble: keep what we had, try next run
            counts["failed"] += 1
            print(f"openalex failed for a professor: {type(e).__name__}", file=sys.stderr)
            if counts["failed"] >= 10:
                break  # budget used up or service down
            continue
        with conn:
            conn.execute("insert into professor_papers (program_id, name, author_id, papers, fetched_at)"
                         " values (?, ?, ?, ?, ?) on conflict (program_id, name) do update set"
                         " author_id = excluded.author_id, papers = excluded.papers, fetched_at = excluded.fetched_at",
                         (r["program_id"], r["name"], author, json.dumps(papers), today.isoformat(timespec="seconds")))
        counts["professors"] += 1
        counts["matched"] += bool(author)
    return counts


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--limit", type=int, default=500)
    args = ap.parse_args(argv)
    print(json.dumps(run(connect(args.db), OpenAlex(os.environ.get("OPENALEX_API_KEY") or None), args.limit)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
