"""CS faculty from CSRankings (csrankings.org, github.com/emeryberger/CSrankings), matched to our universities.

    uv run python -m gradcrawl.csrankings

CSRankings is a curated list of CS faculty at research universities with their homepage, Google Scholar id and
papers in top venues. It fills in professors our crawl hasn't reached yet, and research areas from where they
publish. It is not the university's own page, so the site shows it as "from CSRankings" and never as a verified
fact. The data is licensed CC BY-NC-ND 4.0: usable while GradFinder is free, credited wherever it is shown.
Refreshed at most once every REFRESH_DAYS (the list changes slowly).
"""

import argparse
import csv
import io
import json
import re
import sys
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from gradcrawl import countries
from gradcrawl.manifest import DEFAULT_DB, connect
from gradcrawl.scope import domain_of

BASE = "https://raw.githubusercontent.com/emeryberger/CSrankings/gh-pages/"
FILES = ("csrankings.csv", "institutions.csv", "generated-author-info.csv")
RECENT_YEARS = 5
REFRESH_DAYS = 7
COUNTRIES = {"us": "US", **{c.code: name for name, c in countries.COUNTRIES.items()}}  # CSRankings' country code → ours

# CSRankings venue → research area (the areas csrankings.org shows)
AREAS = {
    "Artificial intelligence": ("aaai", "ijcai"), "Computer vision": ("cvpr", "eccv", "iccv"),
    "Machine learning": ("icml", "kdd", "nips", "iclr"), "Natural language processing": ("acl", "emnlp", "naacl"),
    "Information retrieval and the web": ("sigir", "www"), "Computer architecture": ("asplos", "isca", "micro", "hpca"),
    "Computer networks": ("sigcomm", "nsdi"), "Computer security": ("ccs", "oakland", "usenixsec", "ndss", "pets"),
    "Databases": ("sigmod", "vldb", "icde", "pods"), "Design automation": ("dac", "iccad"),
    "Embedded and real-time systems": ("emsoft", "rtas", "rtss"), "High-performance computing": ("hpdc", "ics", "sc"),
    "Mobile computing": ("mobicom", "mobisys", "sensys"), "Measurement and performance analysis": ("imc", "sigmetrics"),
    "Operating systems": ("osdi", "sosp", "eurosys", "fast", "usenixatc"), "Programming languages": ("popl", "pldi", "icfp", "oopsla"),
    "Software engineering": ("fse", "icse", "ase", "issta"), "Algorithms and complexity": ("focs", "soda", "stoc"),
    "Cryptography": ("crypto", "eurocrypt"), "Logic and verification": ("cav", "lics"),
    "Computational biology and bioinformatics": ("ismb", "recomb"), "Computer graphics": ("siggraph", "siggraph-asia", "eurographics"),
    "Economics and computation": ("ec", "wine"), "Human-computer interaction": ("chiconf", "ubicomp", "uist"),
    "Robotics": ("icra", "iros", "rss"), "Visualization": ("vis", "vr"), "Computer science education": ("sigcse",),
}
# CSRankings affiliations whose campus the web domain and name can't tell us (None: not one of our universities)
CAMPUS = {
    "Arizona State University": "Arizona State University Campus Immersion",
    "CUNY": "CUNY Graduate School and University Center",
    "Indiana University": "Indiana University-Bloomington",
    "Rutgers University": "Rutgers University-New Brunswick",
    "University of Minnesota": "University of Minnesota-Twin Cities",
    "Jacobs University Bremen": "Constructor University",  # its new name
    "University of Magdeburg": "Otto von Guericke University Magdeburg",
    "TTI Chicago": None,  # its own institute, on a uchicago.edu address
}
MATCHED_BY_ADDRESS = ("us", "de")  # these lists were made without CSRankings' names; the others give them
AREA_OF = {v: a for a, venues in AREAS.items() for v in venues}


def rows(text: str):
    return csv.DictReader(io.StringIO(text.lstrip("﻿")))


def clean_name(name: str) -> str:
    return re.sub(r"\s+\d{4}$", "", name.strip())  # "Wei Wang 0001": DBLP's number for people with the same name


def homepage(raw: str) -> str | None:
    s = (raw or "").strip()
    if s and "://" not in s:
        s = "https://" + s
    p = urlsplit(s)
    return s if p.scheme in ("http", "https") and "." in (p.hostname or "") else None


def norm_inst(name: str) -> str:
    name = re.sub(r"-(?:main campus|[a-z ]+ campus)$", "", name.lower())
    return " ".join(re.sub(r"[^a-z0-9]+", " ", name.replace("univ.", "university")).split())


def institutions(files: dict) -> dict:
    """CSRankings affiliation → its row, for the countries we cover."""
    return {r["institution"].strip(): r for r in rows(files["institutions.csv"]) if r.get("countryabbrv", "").lower() in COUNTRIES}


def faculty(files: dict, since: int) -> list[dict]:
    """Faculty in our countries with papers in CSRankings venues since `since`, with their areas (most papers first)."""
    ours = institutions(files)
    counts = defaultdict(Counter)
    for r in rows(files["generated-author-info.csv"]):
        area = AREA_OF.get(r.get("area", ""))
        try:
            year, n = int(r["year"]), float(r["adjustedcount"])
        except (KeyError, TypeError, ValueError):
            continue
        if area and year >= since and n > 0:
            counts[r["name"].strip()][area] += n
    best = {}
    for r in rows(files["csrankings.csv"]):
        name, aff = r["name"].strip(), r["affiliation"].strip()
        if aff not in ours or not counts[name]:
            continue  # another country, or an alias / no recent papers in these venues
        sid = (r.get("scholarid") or "").strip()
        person = {"name": clean_name(name), "affiliation": aff, "homepage": homepage(r.get("homepage")),
                  "scholar_id": sid if sid and sid != "NOSCHOLARPAGE" else None,
                  "areas": [a for a, _ in counts[name].most_common()], "papers": sum(counts[name].values())}
        key = (aff, person["homepage"] or person["name"])  # aliases share a homepage: keep the most-published
        if key not in best or person["papers"] > best[key]["papers"]:
            best[key] = person
    return list(best.values())


def programs_by_domain(conn) -> tuple[dict, dict]:
    """Our CS programs by the university's web domain (only domains no other university shares), and by name."""
    ours = conn.execute(
        "select i.id, i.name, i.start_url, (select p.id from programs p where p.institution_id = i.id"
        "  order by p.department like '%computer science%' desc, p.id limit 1) as program_id from institutions i").fetchall()
    domains = defaultdict(set)
    for r in ours:
        if r["program_id"]:
            domains[domain_of(urlsplit(r["start_url"]).hostname or "")].add(r["program_id"])
    by_domain = {d: next(iter(p)) for d, p in domains.items() if len(p) == 1}  # campuses sharing a domain: use the name
    by_name = {norm_inst(r["name"]): r["program_id"] for r in ours if r["program_id"]}
    return by_domain, by_name


def programs_by_affiliation(conn) -> dict[str, list]:
    """CSRankings affiliation → [(program, web domain)] of our universities whose list names it (countries/*.json)."""
    out = defaultdict(list)
    for r in conn.execute("select i.csrankings_name as name, i.start_url, p.id from institutions i join programs p on p.institution_id = i.id"
                          " where i.csrankings_name is not null order by p.rowid"):
        out[r["name"]].append((r["id"], domain_of(urlsplit(r["start_url"]).hostname or "")))
    return out


def match_institutions(conn, institutions: dict) -> dict:
    """CSRankings affiliation → our program: the name our list gives it, else the university's web domain, else its name.
    An affiliation that two of our universities share goes to the first; run() moves each professor to their own."""
    by_domain, by_name = programs_by_domain(conn)
    listed = {name: programs[0][0] for name, programs in programs_by_affiliation(conn).items()}
    out = {}
    for aff, r in institutions.items():
        if aff in listed or r.get("countryabbrv", "us").lower() not in MATCHED_BY_ADDRESS:
            out[aff] = listed.get(aff)
            continue
        if aff in CAMPUS:
            out[aff] = by_name.get(norm_inst(CAMPUS[aff] or ""))
            continue
        host = urlsplit((r.get("homepage") or "").strip()).hostname or ""
        program = by_domain.get(domain_of(host)) if host.endswith((".edu", ".de")) else None
        out[aff] = program or by_name.get(norm_inst(aff))
    return {a: p for a, p in out.items() if p}


def fresh(conn, today: datetime) -> bool:
    last = conn.execute("select max(fetched_at) from csrankings_faculty").fetchone()[0]
    have = {r[0] for r in conn.execute("select distinct i.country from csrankings_faculty f join programs p on p.id = f.program_id"
                                       " join institutions i on i.id = p.institution_id")}
    want = {r[0] for r in conn.execute("select distinct i.country from programs p join institutions i on i.id = p.institution_id")}
    return bool(last) and last > (today - timedelta(days=REFRESH_DAYS)).isoformat(timespec="seconds") \
        and not (want & set(COUNTRIES.values())) - have  # a new country doesn't wait for next week


def download(name: str, urlopen=urllib.request.urlopen) -> str:
    req = urllib.request.Request(BASE + name, headers={"User-Agent": "gradcrawl/0.1 (weekly faculty list)"})
    with urlopen(req, timeout=300) as r:
        return r.read().decode("utf-8")


def run(conn, files: dict, today: datetime) -> dict:
    people = faculty(files, today.year - RECENT_YEARS)
    programs = match_institutions(conn, institutions(files))
    shared = {name: own for name, own in programs_by_affiliation(conn).items() if len(own) > 1}

    def program_of(p: dict) -> str:
        """Two universities on one CSRankings row ("Chalmers/GU"): a professor belongs to the one their homepage is at."""
        at = domain_of(urlsplit(p["homepage"] or "").hostname or "")
        return next((pid for pid, domain in shared.get(p["affiliation"], ()) if domain == at), programs[p["affiliation"]])

    stamp = today.isoformat(timespec="seconds")
    kept = [(program_of(p), p["name"], p["homepage"], p["scholar_id"], json.dumps(p["areas"]), stamp)
            for p in people if p["affiliation"] in programs]
    with conn:  # replace the whole list, so people who left drop out
        conn.execute("delete from csrankings_faculty")
        conn.executemany("insert or ignore into csrankings_faculty (program_id, name, homepage, scholar_id, areas, fetched_at)"
                         " values (?, ?, ?, ?, ?, ?)", kept)
    return {"faculty": len(people), "matched_universities": len(set(programs.values())), "professors": len(kept)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--force", action="store_true", help="refresh even if the list is recent")
    args = ap.parse_args(argv)
    conn, today = connect(args.db), datetime.now(timezone.utc)
    if fresh(conn, today) and not args.force:
        print(json.dumps({"skipped": "fresh"}))
        return 0
    print(json.dumps(run(conn, {f: download(f) for f in FILES}, today)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
