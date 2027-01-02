"""E1-01 seed manifest: import the IPEDS directory into SQLite, then apply the beta cohort.

    uv run python -m gradcrawl.manifest --directory data/hd2024.csv --cohort cohort.json

Institutions come from the IPEDS "Directory information" (HD) file. The cohort config picks the
programs to crawl; an approved override replaces the institution homepage as that program's start.
"""

import argparse
import csv
import json
import sqlite3
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from gradcrawl.countries import COUNTRIES
from gradcrawl.scope import Seeds, domain_of, normalize

CRAWLER_DIR = Path(__file__).resolve().parents[1]
DEFAULT_DB = CRAWLER_DIR / "data" / "manifest.db"
COHORT_SIZE = 5

SCHEMA = """
create table if not exists institutions (
  id text primary key,                      -- 'ipeds:<UNITID>', stable across name changes
  name text not null,
  country text not null,
  start_url text not null,
  source text not null,
  grad_relevance text not null check (grad_relevance in ('yes', 'no', 'unknown')),
  city text,
  state text,
  updated_at text not null
);
create table if not exists programs (
  id text primary key,
  institution_id text not null references institutions(id),
  department text not null,
  program text not null,
  start_urls text not null,                 -- JSON array
  scope text not null,                      -- JSON array of {prefix, purpose}
  override integer not null,
  source text not null
);
create table if not exists scholarship_sources (  -- approved official pages of external awards
  id text primary key,
  name text not null,
  org text not null,
  start_urls text not null,                  -- JSON array
  scope text not null,                       -- JSON array of {prefix, purpose: "scholarship"}
  source text not null
);
create table if not exists pages (           -- E1-03: discovered official pages
  program_id text not null,
  url text not null,
  tags text not null,                        -- comma-separated
  title text,
  via text,                                  -- seed | sitemap | link
  parent text,                               -- page that linked here (lineage)
  depth integer,
  first_seen text not null,
  last_seen text not null,
  primary key (program_id, url)
);
create table if not exists extract_queue (   -- E1-04: changed page content waiting for extraction
  url text not null,
  content_hash text not null,
  program_id text not null,
  queued_at text not null,
  done_at text,
  primary key (url, content_hash)            -- same content is extracted once
);
create table if not exists claims (          -- E1-05/E1-06: extracted facts and their verification
  id integer primary key,
  program_id text not null,
  url text not null,
  content_hash text not null,
  kind text not null,                        -- program | professor | scholarship
  subject text not null,                     -- phd / ms, professor name, or award name
  field text not null,
  value text not null,                       -- standardized
  value_raw text not null,                   -- as extracted
  intake text,
  quote text,
  status text not null,                      -- pending | verified | rejected | unsupported
  reason text,
  source text not null,                      -- gemini | manual
  created_at text not null,
  verified_at text
);
create table if not exists runs (            -- E1-04.10: audit of every refresh/discovery run
  id integer primary key,
  kind text not null,
  started_at text not null,
  finished_at text,
  reason text,
  unchanged integer default 0,
  changed integer default 0,
  failed integer default 0
);
create table if not exists page_links (      -- links on faculty pages (profile, website, scholar, linkedin) and application links
  program_id text not null,
  url text not null,                         -- the page the link is on
  href text not null,
  text text not null,
  kind text not null,                        -- name | website | scholar | linkedin | portal (online application)
  primary key (program_id, url, href, kind)
);
create table if not exists csrankings_faculty (  -- from CSRankings (not from the university's page)
  program_id text not null,
  name text not null,
  homepage text,
  scholar_id text,
  areas text not null,                       -- JSON list, most papers first
  fetched_at text not null,
  primary key (program_id, name)
);
create table if not exists nsf_grants        -- active NSF research grants of our professors (public award records)
  (program_id text not null,
  name text not null,                        -- the professor's name as we have it
  email text,                                -- as given in the grant record
  grants text not null,                      -- JSON [{id, title, ends}], latest end first
  fetched_at text not null,
  primary key (program_id, name)
);
create table if not exists professor_papers (  -- recent work from OpenAlex (not from the university's page)
  program_id text not null,
  name text not null,
  author_id text,                            -- OpenAlex author, null when no single confident match
  papers text not null,                      -- JSON [{title, year, url}]
  fetched_at text not null,
  primary key (program_id, name)
);
create table if not exists review (          -- E1-02.02: sources an operator must look at
  program_id text not null,
  url text not null,
  reason text not null,
  parent text,
  first_seen text not null,
  last_seen text not null,
  primary key (program_id, url, reason)
);
"""


@dataclass
class Report:
    source: str
    total: int = 0
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    excluded: list[dict] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)

    @property
    def accepted(self) -> int:
        return self.inserted + self.updated + self.unchanged

    def reconciles(self) -> bool:
        return self.total == self.accepted + len(self.excluded) + len(self.rejected)

    def as_dict(self) -> dict:
        return {**asdict(self), "accepted": self.accepted, "reconciles": self.reconciles()}


def connect(db: str | Path) -> sqlite3.Connection:
    Path(db).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    conn.execute("pragma foreign_keys = on")
    conn.executescript(SCHEMA)
    _add_columns(conn, "pages", PAGE_FETCH_COLUMNS)
    # public | private and the name in CSRankings, where a country's list says it
    _add_columns(conn, "institutions", {"type": "text", "csrankings_name": "text"})
    _add_columns(conn, "claims", {"detail": "text", "reviewer": "text", "reviewed_at": "text"})
    _add_columns(conn, "scholarship_sources", {"country": "text", "crawled_at": "text"})
    _add_columns(conn, "programs", {"degrees": "text", "phd_awards": "integer", "crawled_at": "text"})  # degrees: JSON list; awards: IPEDS
    return conn


# Fetch state per page (E1-04), added to databases created before these columns existed.
PAGE_FETCH_COLUMNS = {
    "etag": "text", "last_modified": "text", "content_hash": "text", "text": "text",
    "last_success": "text", "last_attempt": "text", "fail_count": "integer default 0", "changed_at": "text",
    "portal_at": "text",  # when the page was last read for application links
}


def _add_columns(conn: sqlite3.Connection, table: str, columns: dict[str, str]) -> None:
    have = {r["name"] for r in conn.execute(f"pragma table_info({table})")}
    for name, decl in columns.items():
        if name not in have:
            conn.execute(f"alter table {table} add column {name} {decl}")
    conn.commit()


def public_url(raw: str) -> str:
    """Directory web address as a normalized HTTPS URL. Raises ValueError for rejects."""
    raw = raw.strip()
    if not raw:
        raise ValueError("missing web address")
    if "://" not in raw:
        raw = "https://" + raw  # IPEDS lists most addresses without a scheme
    url = normalize(raw)
    p = urlsplit(url)
    if p.scheme != "https":
        raise ValueError(f"not HTTPS: {raw}")
    host = p.hostname or ""
    if " " in url or "." not in host or host.startswith(".") or host.endswith("."):
        raise ValueError(f"malformed web address: {raw}")
    return url


def grad_relevance(hloffer: str | None) -> str:
    """IPEDS HLOFFER (highest level offered): 7+ is master's or above. Missing stays unknown."""
    try:
        level = int((hloffer or "").strip())
    except ValueError:
        return "unknown"
    if level < 0:  # -3 = not available
        return "unknown"
    return "yes" if level >= 7 else "no"


def read_directory(path: str | Path) -> list[dict]:
    data = Path(path).read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252")  # older IPEDS releases are Windows-1252
    return list(csv.DictReader(text.splitlines()))


def import_directory(conn: sqlite3.Connection, rows: list[dict], source: str) -> Report:
    report = Report(source=source, total=len(rows))
    seen: set[str] = set()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with conn:
        for n, row in enumerate(rows, start=2):  # row 1 is the header
            row = {k.strip().upper(): (v or "").strip() for k, v in row.items() if k}
            unitid, name = row.get("UNITID", ""), row.get("INSTNM", "")
            if not unitid.isdigit() or not name:
                report.rejected.append({"row": n, "reason": "missing UNITID or INSTNM"})
                continue
            try:
                url = public_url(row.get("WEBADDR", ""))
            except ValueError as e:
                report.rejected.append({"row": n, "id": f"ipeds:{unitid}", "reason": str(e)})
                continue
            iid = f"ipeds:{unitid}"
            if iid in seen:
                report.excluded.append({"row": n, "id": iid, "reason": "duplicate UNITID in input"})
                continue
            seen.add(iid)
            relevance = grad_relevance(row.get("HLOFFER"))
            if relevance == "no":
                report.excluded.append({"row": n, "id": iid, "reason": "no graduate programs (HLOFFER < 7)"})
                continue
            new = (name, "US", url, source, relevance, row.get("CITY") or None, row.get("STABBR") or None)
            old = conn.execute(
                "select name, country, start_url, source, grad_relevance, city, state from institutions where id = ?",
                (iid,),
            ).fetchone()
            if old is None:
                report.inserted += 1
            elif tuple(old) == new:
                report.unchanged += 1
                continue
            else:
                report.updated += 1
            conn.execute(
                "insert into institutions (id, name, country, start_url, source, grad_relevance, city, state, updated_at)"
                " values (?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " on conflict(id) do update set name = excluded.name, country = excluded.country,"
                " start_url = excluded.start_url, source = excluded.source, grad_relevance = excluded.grad_relevance,"
                " city = excluded.city, state = excluded.state, updated_at = excluded.updated_at",
                (iid, *new, now),
            )
    return report


def as_list(v) -> list:
    return v if isinstance(v, list) else [v] if v else []


def apply_cohort(conn: sqlite3.Connection, cohort: dict, exact_size: int | None = COHORT_SIZE, replace: bool = True) -> Seeds:
    """Validate programs against imported institutions and store them. The hand-picked beta cohort must be
    exactly COHORT_SIZE; the generated all-US list (gradcrawl.departments) passes exact_size=None.
    replace=False adds to the programs already stored instead of replacing them."""
    programs = cohort.get("programs") or []
    institutions = {p.get("institution_id") for p in programs}
    if exact_size is not None and (len(programs) != exact_size or len(institutions) != exact_size):
        raise ValueError(f"cohort must list exactly {exact_size} programs at {exact_size} distinct institutions")
    if len(institutions) != len(programs):
        raise ValueError("each institution may appear once")
    depts = []
    for p in programs:
        inst = conn.execute("select * from institutions where id = ?", (p.get("institution_id"),)).fetchone()
        if inst is None:
            raise ValueError(f"program {p.get('id')}: institution {p.get('institution_id')} not imported")
        override = p.get("override")
        if override and not override.get("approved"):
            raise ValueError(f"program {p.get('id')}: override needs an 'approved' note")
        depts.append({
            "id": p.get("id"),
            "institution": inst["name"],
            "department": p.get("department"),
            "country": inst["country"],
            "program": p.get("program"),
            # a known department homepage is crawled first; it must sit inside the university's domain (Seeds checks)
            "start_urls": list(override["start_urls"]) if override
            else [*as_list(p.get("department_page")), inst["start_url"]],
            "scope": list(override["scope"]) if override else [{"prefix": inst["start_url"], "purpose": "institution"}],
            "source": override["approved"] if override else inst["source"],
            "institution_id": inst["id"],
            "override": bool(override),
            "degrees": list(p.get("degrees") or ["phd"]),
            "phd_awards": p.get("phd_awards"),
        })
    seeds = Seeds(depts)  # same checks the spider relies on: required fields, HTTPS, start inside scope
    with conn:
        if replace:
            conn.execute("delete from programs")
        conn.executemany(
            "insert into programs (id, institution_id, department, program, start_urls, scope, override, source, degrees,"
            " phd_awards) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (d["id"], d["institution_id"], d["department"], d["program"],
                 json.dumps(d["start_urls"]), json.dumps(d["scope"]), int(d["override"]), d["source"],
                 json.dumps(d["degrees"]), d.get("phd_awards"))
                for d in seeds.depts
            ],
        )
    return seeds


def apply_scholarships(conn: sqlite3.Connection, data: dict) -> Seeds:
    """Store the approved external scholarship sources (scholarships.json); validated like programs."""
    approved = data.get("approved")
    if not approved:
        raise ValueError("scholarship sources need an 'approved' note")
    depts = []
    for s in data.get("sources") or []:
        if any(e.get("purpose") != "scholarship" for e in s.get("scope") or []):
            raise ValueError(f"scholarship {s.get('id')}: scope purpose must be 'scholarship'")
        depts.append({"id": s.get("id"), "institution": s.get("org"), "department": "Scholarship", "country": s.get("country"),
                      "program": s.get("name"), "start_urls": s.get("start_urls"), "scope": s.get("scope"),
                      "source": approved, "kind": "scholarship"})
    seeds = Seeds(depts)
    with conn:
        ids = [d["id"] for d in seeds.depts]
        conn.execute(f"delete from scholarship_sources where id not in ({','.join('?' * len(ids))})", ids)
        conn.executemany(
            "insert into scholarship_sources (id, name, org, country, start_urls, scope, source) values (?, ?, ?, ?, ?, ?, ?)"
            " on conflict (id) do update set name = excluded.name, org = excluded.org, country = excluded.country,"
            " start_urls = excluded.start_urls, scope = excluded.scope, source = excluded.source",  # crawled_at stays
            [(d["id"], d["program"], d["institution"], d["country"], json.dumps(d["start_urls"]), json.dumps(d["scope"]),
              d["source"]) for d in seeds.depts])
    return seeds


def country_seed(u: dict) -> dict:
    """Where the crawl of one university from a country's list starts, and how far it may go."""
    if isinstance(u["pages"], list):
        return {"start_urls": u["pages"], "scope": [{"prefix": p, "purpose": "program"} for p in u["pages"]], "override": True}
    home = public_url(u["url"])
    starts = [public_url(p) for p in [*u["department_pages"], *(p for kind in u["pages"].values() for p in kind)]]
    if not starts:
        return {"start_urls": [], "scope": [], "override": False}
    sites, domains = [home], {domain_of(urlsplit(home).hostname)}
    for p in starts:  # a department or course on a web domain of its own (cs.lth.se for lunduniversity.lu.se)
        if domain_of(urlsplit(p).hostname) not in domains:
            domains.add(domain_of(urlsplit(p).hostname))
            sites.append(f"https://{urlsplit(p).hostname}/")
    return {"start_urls": list(dict.fromkeys([*starts, home])), "scope": [{"prefix": s, "purpose": "institution"} for s in sites],
            "override": False}


def apply_country(conn: sqlite3.Connection, data: dict) -> Seeds:
    """Store the approved universities of one country outside the US (countries/*.json). Like a US university, one starts
    at its department and homepage and may be searched as a whole. A university whose list gives only "pages", each
    checked by hand, keeps to those and the pages below them. One whose site refuses robots has no start page: it is
    stored, so its professors from CSRankings have a place, and never fetched."""
    if not data.get("approved"):
        raise ValueError("a country's universities need an 'approved' note")
    if COUNTRIES.get(data["country"]) is None or COUNTRIES[data["country"]].code != data["code"]:
        raise ValueError(f"{data['country']} ({data['code']}) has no row in gradcrawl.countries")
    country, code, t = data["country"], data["code"], datetime.now(timezone.utc).isoformat(timespec="seconds")
    names = {"phd": "PhD", "ms": "MS"}
    depts = [{
        "id": f"{code}-{u['id']}-cs", "institution_id": f"{code}:{u['id']}", "institution": u["name"], "city": u["city"], "type": u.get("type"),
        "home": public_url(u["url"]), "department": "Computer Science", "country": country, "degrees": u["degrees"],
        "program": "Computer Science (" + ", ".join(names[d] for d in ("phd", "ms") if d in u["degrees"]) + ")",
        "csrankings_name": u.get("csrankings_name"), **country_seed(u), "source": data["approved"]} for u in data["universities"]]
    seeds = Seeds([d for d in depts if d["start_urls"]])
    with conn:
        for d in depts:
            conn.execute(
                "insert into institutions (id, name, country, start_url, source, grad_relevance, city, type, csrankings_name, updated_at)"
                " values (?, ?, ?, ?, ?, 'yes', ?, ?, ?, ?) on conflict (id) do update set name = excluded.name,"
                " start_url = excluded.start_url, source = excluded.source, city = excluded.city, type = excluded.type,"
                " csrankings_name = excluded.csrankings_name, updated_at = excluded.updated_at",
                (d["institution_id"], d["institution"], country, d["home"], d["source"], d["city"], d["type"], d["csrankings_name"], t))
            conn.execute(
                "insert into programs (id, institution_id, department, program, start_urls, scope, override, source, degrees)"
                " values (?, ?, ?, ?, ?, ?, ?, ?, ?) on conflict (id) do update set program = excluded.program, override = excluded.override,"
                " start_urls = excluded.start_urls, scope = excluded.scope, source = excluded.source, degrees = excluded.degrees",
                (d["id"], d["institution_id"], d["department"], d["program"], json.dumps(d["start_urls"]),
                 json.dumps(d["scope"]), int(d["override"]), d["source"], json.dumps(d["degrees"])))
        ids = [d["id"] for d in depts]
        conn.execute("delete from programs where institution_id in (select id from institutions where country = ?)"
                     f" and id not in ({','.join('?' * len(ids))})", (country, *ids))
    return seeds


def load_seeds(db: str | Path, only: set[str] | None = None) -> Seeds:
    """All programs and scholarship sources, or only the ids in `only` (one university at a time)."""
    if not Path(db).exists():
        raise FileNotFoundError(f"{db} not found; run: uv run python -m gradcrawl.manifest --directory <HD.csv>")
    conn = connect(db)
    rows = conn.execute(
        "select p.*, i.name as institution, i.country from programs p join institutions i on i.id = p.institution_id"
        " where p.start_urls != '[]' order by p.rowid"  # without a start page: a site that refuses robots
    ).fetchall()
    sources = conn.execute("select * from scholarship_sources order by rowid").fetchall()
    conn.close()
    if only is not None:
        rows, sources = [r for r in rows if r["id"] in only], [s for s in sources if s["id"] in only]
    if not rows and not sources:
        raise ValueError(f"{db} has no programs; apply a cohort first")
    depts = [{**dict(r), "kind": "program", "start_urls": json.loads(r["start_urls"]), "scope": json.loads(r["scope"])}
             for r in rows]
    depts += [{"id": s["id"], "institution": s["org"], "department": "Scholarship",
               "country": s["country"] or "United States", "program": s["name"], "start_urls": json.loads(s["start_urls"]), "scope": json.loads(s["scope"]),
               "source": s["source"], "kind": "scholarship"} for s in sources]
    return Seeds(depts)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--directory", required=True, help="IPEDS HD CSV")
    ap.add_argument("--cohort", default=str(CRAWLER_DIR / "cohort.json"))
    ap.add_argument("--db", default=str(DEFAULT_DB))
    args = ap.parse_args(argv)
    conn = connect(args.db)
    report = import_directory(conn, read_directory(args.directory), source=f"IPEDS {Path(args.directory).name}")
    out = report.as_dict()
    scholarships = CRAWLER_DIR / "scholarships.json"
    if scholarships.exists():
        out["scholarship_sources"] = len(apply_scholarships(conn, json.loads(scholarships.read_text(encoding="utf-8"))).depts)
    try:
        seeds = apply_cohort(conn, json.loads(Path(args.cohort).read_text(encoding="utf-8")))
        out["cohort"] = [{"id": d["id"], "institution": d["institution"], "override": d["override"]} for d in seeds.depts]
    except ValueError as e:
        out["cohort_error"] = str(e)
    Path(args.db).with_name("import-report.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    summary = {k: out[k] for k in ("total", "accepted", "inserted", "updated", "unchanged", "reconciles")}
    print(json.dumps({**summary, "excluded": len(report.excluded), "rejected": len(report.rejected),
                      **{k: out[k] for k in ("cohort", "cohort_error") if k in out}}, indent=2))
    return 0 if report.reconciles() and "cohort_error" not in out else 1


if __name__ == "__main__":
    sys.exit(main())
