"""All US Computer Science departments, from IPEDS completions (MVP scope v2).

    uv run python -m gradcrawl.departments --completions data/ipeds/C2024_a.csv
    uv run python -m gradcrawl.departments          # only add missing universities and new department pages

A university is in if, in the completions year, it awarded at least one research doctorate (AWLEVEL 17)
or master's (AWLEVEL 7) as a first major in a core CS code. Each becomes one program that starts at the
university homepage with whole-institution scope; the hand-reviewed beta cohort (cohort.json) keeps its
approved exact start pages. Replaces the programs table; institutions must already be imported.

extra_departments.json lists universities that teach CS but report it under another code; they are added
after the list is built, and by every pipeline run, so the stored list gets them without a rebuild.
"""

import argparse
import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

from gradcrawl.manifest import CRAWLER_DIR, DEFAULT_DB, apply_cohort, apply_country, apply_scholarships, as_list, connect
from gradcrawl.scope import Seeds

# Computer and Information Sciences, General; Artificial Intelligence; Computer Science.
CS_CIPS = ("11.0101", "11.0102", "11.0701")
LEVELS = {"17": "phd", "7": "ms"}


def cs_degrees(rows) -> dict[str, set[str]]:
    """UNITID → degrees awarded in CS ({'phd', 'ms'})."""
    out: dict[str, set[str]] = defaultdict(set)
    for r in rows:
        r = {k.strip().upper(): (v or "").strip() for k, v in r.items() if k}
        if r.get("CIPCODE") in CS_CIPS and r.get("MAJORNUM") == "1" and r.get("AWLEVEL") in LEVELS:
            if (r.get("CTOTALT") or "0").isdigit() and int(r["CTOTALT"]) > 0:
                out[r["UNITID"]].add(LEVELS[r["AWLEVEL"]])
    return out


def phd_awards(rows) -> dict[str, int]:
    """UNITID → CS research doctorates awarded; sets the order universities are added in."""
    out: dict[str, int] = defaultdict(int)
    for r in rows:
        r = {k.strip().upper(): (v or "").strip() for k, v in r.items() if k}
        if r.get("CIPCODE") in CS_CIPS and r.get("MAJORNUM") == "1" and r.get("AWLEVEL") == "17":
            out[r["UNITID"]] += int(r["CTOTALT"]) if (r.get("CTOTALT") or "").isdigit() else 0
    return out


def build(conn, degrees: dict[str, set[str]], cohort: dict, pages: dict | None = None,
          awards: dict[str, int] | None = None) -> dict:
    """pages: department_pages.json, institution id → the CS department's own homepage, or a list
    of its pages (extra start pages)."""
    dept_page = (pages or {}).get("pages", {})
    if dept_page and not (pages or {}).get("approved"):
        raise ValueError("department pages need an 'approved' note")
    beta = {p["institution_id"]: p for p in cohort.get("programs", [])}
    imported = {r["id"]: r for r in conn.execute("select id, name from institutions")}
    programs, missing = [], []
    for unitid, degs in sorted(degrees.items()):
        iid = f"ipeds:{unitid}"
        if iid not in imported:
            missing.append(iid)  # rejected or excluded at import (e.g. no web address)
            continue
        names = {"phd": "PhD", "ms": "MS"}
        label = "Computer Science (" + ", ".join(names[d] for d in ("phd", "ms") if d in degs) + ")"
        if iid in beta:
            programs.append({**beta[iid], "program": label, "degrees": sorted(degs), "phd_awards": (awards or {}).get(unitid)})
        else:
            programs.append({"id": f"u{unitid}-cs", "institution_id": iid, "department": "Computer Science",
                             "program": label, "degrees": sorted(degs), "department_page": dept_page.get(iid),
                             "phd_awards": (awards or {}).get(unitid)})
    for iid, p in beta.items():  # a beta school missing from completions still stays
        if not any(x["institution_id"] == iid for x in programs):
            programs.append(p)
    apply_cohort(conn, {"programs": programs}, exact_size=None)
    return {
        "departments": len(programs),
        "phd": sum("phd" in (p.get("degrees") or []) for p in programs),
        "ms": sum("ms" in (p.get("degrees") or []) for p in programs),
        "with_approved_start_pages": sum(bool(p.get("override")) for p in programs),
        "with_department_page": sum(bool(p.get("department_page")) for p in programs),
        "not_imported": len(missing),
    }


def add_extra(conn, extra: dict) -> int:
    """Add the approved extra universities that have no program yet; returns how many were added."""
    if not extra.get("approved"):
        raise ValueError("extra departments need an 'approved' note")
    have = {r["institution_id"] for r in conn.execute("select institution_id from programs")}
    names = {"phd": "PhD", "ms": "MS"}
    new = [{**p, "department": "Computer Science",
            "program": "Computer Science (" + ", ".join(names[d] for d in ("phd", "ms") if d in p["degrees"]) + ")"}
           for p in extra["programs"] if p["institution_id"] not in have]
    if new:
        apply_cohort(conn, {"programs": new}, exact_size=None, replace=False)
    return len(new)


def set_pages(conn, pages: dict) -> int:
    """Give stored programs the department pages found since they were added; returns how many changed. A page
    outside the university's own domain is refused."""
    if not pages.get("approved"):
        raise ValueError("department pages need an 'approved' note")
    changed = 0
    for p in conn.execute("select p.*, i.name as institution, i.country, i.start_url as home from programs p"
                          " join institutions i on i.id = p.institution_id where p.override = 0").fetchall():
        own = as_list(pages["pages"].get(p["institution_id"]))
        if not own or json.loads(p["start_urls"]) == [*own, p["home"]]:
            continue
        Seeds([{**dict(p), "start_urls": [*own, p["home"]], "scope": json.loads(p["scope"])}])
        with conn:
            conn.execute("update programs set start_urls = ? where id = ?", (json.dumps([*own, p["home"]]), p["id"]))
        changed += 1
    return changed


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--completions", help="IPEDS completions CSV; without it only the extra universities are added")
    ap.add_argument("--cohort", default=str(CRAWLER_DIR / "cohort.json"))
    ap.add_argument("--pages", default=str(CRAWLER_DIR / "department_pages.json"))
    ap.add_argument("--extra", default=str(CRAWLER_DIR / "extra_departments.json"))
    ap.add_argument("--db", default=str(DEFAULT_DB))
    args = ap.parse_args(argv)
    conn, report = connect(args.db), {}
    pages = json.loads(Path(args.pages).read_text(encoding="utf-8")) if Path(args.pages).exists() else None
    if args.completions:
        text = Path(args.completions).read_bytes().decode("utf-8-sig", errors="replace")
        report = build(conn, cs_degrees(csv.DictReader(text.splitlines())),
                       json.loads(Path(args.cohort).read_text(encoding="utf-8")), pages,
                       phd_awards(csv.DictReader(text.splitlines())))
    report["extra_added"] = add_extra(conn, json.loads(Path(args.extra).read_text(encoding="utf-8")))
    if pages:
        report["department_pages_set"] = set_pages(conn, pages)
    report["scholarship_sources"] = len(apply_scholarships(
        conn, json.loads((CRAWLER_DIR / "scholarships.json").read_text(encoding="utf-8"))).depts)
    for f in sorted((CRAWLER_DIR / "countries").glob("*.json")):
        data = json.loads(f.read_text(encoding="utf-8"))
        report[f.stem] = {"universities": len(data["universities"]), "crawled": len(apply_country(conn, data).depts)}
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
