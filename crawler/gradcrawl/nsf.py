"""Active NSF computer science grants of our professors, from the NSF Award Search API (public records, no key).

    uv run python -m gradcrawl.nsf

Each grant names its principal investigator with their email. A grant counts for a professor we already have
(from a faculty page or CSRankings) at the university of that email address, matched by first and last name.
It tells a student who has research money right now, and gives an email when the faculty page doesn't show
one. Nobody new is added from grants: a grant holder can be in another department. Refreshed weekly.
"""

import argparse
import json
import sys
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit

from gradcrawl.csrankings import norm_inst, programs_by_domain
from gradcrawl.manifest import DEFAULT_DB, connect
from gradcrawl.papers import norm
from gradcrawl.scope import domain_of

API = "https://api.nsf.gov/services/v1/awards.json"
FIELDS = "id,title,piFirstName,piLastName,piEmail,awardeeName,expDate,dirAbbr"
CISE = "47.070"  # NSF's Computer and Information Science and Engineering assistance listing
PAGE, MAX_OFFSET = 100, 3000  # the API returns at most about 3,000 results per search: narrower dates beyond that
REFRESH_DAYS = 7
NOT_RESEARCH = ("travel", "conference", "workshop", "student travel", "doctoral consortium")


def api_get(params: dict, urlopen=urllib.request.urlopen) -> dict:
    req = urllib.request.Request(f"{API}?{urllib.parse.urlencode(params)}", headers={"User-Agent": "gradcrawl/0.1 (weekly)"})
    time.sleep(0.3)
    with urlopen(req, timeout=120) as r:
        return json.loads(r.read())["response"]


def awards(start: date, end: date, get=api_get) -> list[dict]:
    """CISE awards ending between start and end, split into shorter date ranges when there are too many."""
    us = lambda d: d.strftime("%m/%d/%Y")
    params = {"cfdaNumber": CISE, "expDateStart": us(start), "expDateEnd": us(end), "rpp": PAGE, "printFields": FIELDS}
    first = get({**params, "offset": 0})
    total = int(first["metadata"]["totalCount"])
    if total > MAX_OFFSET and end - start > timedelta(days=1):
        mid = start + (end - start) / 2
        return awards(start, mid, get) + awards(mid + timedelta(days=1), end, get)
    out = list(first.get("award", []))
    for offset in range(PAGE, total, PAGE):
        out += get({**params, "offset": offset}).get("award", [])
    return out


def research(a: dict) -> bool:
    return a.get("dirAbbr") == "CISE" and not a.get("title", "").lower().startswith(NOT_RESEARCH)


def match(conn, grants: list[dict]) -> dict:
    """(program_id, our name) → {email, grants}, for our professors who lead an active grant."""
    by_domain, by_name = programs_by_domain(conn)
    people = defaultdict(set)  # (program, first, last) → our names
    for r in conn.execute("select program_id, subject as name from claims where kind = 'professor' and status = 'verified'"
                          " union select program_id, name from csrankings_faculty"):
        w = norm(r["name"])
        if w:
            people[(r["program_id"], w[0], w[-1])].add(r["name"])
    found = defaultdict(lambda: {"emails": set(), "grants": {}})
    for a in grants:
        email = (a.get("piEmail") or "").strip().lower()
        host = email.rsplit("@", 1)[-1] if "@" in email else ""
        program = by_domain.get(domain_of(host)) if host.endswith(".edu") else None
        if not program:  # personal or shared address: the university on the award
            program = by_name.get(norm_inst(a.get("awardeeName", "").replace(" at ", " ")))
        w = norm(f"{a.get('piFirstName', '')} {a.get('piLastName', '')}")
        key = (program, w[0], w[-1]) if program and w else None
        if key in people:
            f = found[key]
            f["emails"].add(email)
            f["grants"][a["id"]] = {"id": a["id"], "title": a["title"].strip(), "ends": iso(a["expDate"])}
    out = {}
    for key, f in found.items():
        emails = {e for e in f["emails"] if e}
        out[(key[0], sorted(people[key])[0])] = {
            "email": emails.pop() if len(emails) == 1 else None,  # two addresses: maybe two people, give neither
            "grants": sorted(f["grants"].values(), key=lambda g: g["ends"], reverse=True)}
    return out


def iso(us: str) -> str:
    return datetime.strptime(us, "%m/%d/%Y").date().isoformat()


def fresh(conn, today: datetime) -> bool:
    last = conn.execute("select max(fetched_at) from nsf_grants").fetchone()[0]
    return bool(last) and last > (today - timedelta(days=REFRESH_DAYS)).isoformat(timespec="seconds")


def run(conn, grants: list[dict], today: datetime) -> dict:
    found = match(conn, [a for a in grants if research(a)])
    stamp = today.isoformat(timespec="seconds")
    with conn:  # replace the whole list, so ended grants drop out
        conn.execute("delete from nsf_grants")
        conn.executemany("insert into nsf_grants (program_id, name, email, grants, fetched_at) values (?, ?, ?, ?, ?)",
                         [(p, n, f["email"], json.dumps(f["grants"]), stamp) for (p, n), f in found.items()])
    return {"awards": len(grants), "professors": len(found), "with_email": sum(bool(f["email"]) for f in found.values())}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--force", action="store_true", help="refresh even if the list is recent")
    args = ap.parse_args(argv)
    conn, today = connect(args.db), datetime.now(timezone.utc)
    if fresh(conn, today) and not args.force:
        print(json.dumps({"skipped": "fresh"}))
        return 0
    start = today.date()
    print(json.dumps(run(conn, awards(start, start + timedelta(days=366 * 10)), today)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
