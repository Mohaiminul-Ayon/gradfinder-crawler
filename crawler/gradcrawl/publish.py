"""Publish the public snapshot the student site reads: verified claims only (E1-08/E1-09 data side).

    uv run python -m gradcrawl.publish --out ../site/data/snapshot.json

Per program, degree and intake the status follows the January rule (CR-01):
  open           a verified final deadline (international or all applicants) that hasn't passed
  closed         that deadline has passed everywhere on Earth (date-only deadlines stay open through the day)
  not_announced  the program's pages were checked recently but publish no date for that intake
  unknown        pages failing or never checked, or conflicting dates: never shown to students as a date
A date is never carried from one intake to the next. Nothing private goes out: only public page facts,
their quotes, source URLs and check times; the snapshot is validated before it is written.
"""

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from gradcrawl import links
from gradcrawl.admissions import DOCUMENT, SOURCE as RULES
from gradcrawl.classify import for_other_degree
from gradcrawl.countries import is_abroad
from gradcrawl.manifest import DEFAULT_DB, connect
from gradcrawl.papers import norm
from gradcrawl.verify import cs_pages

SCHEMA_VERSION = 1
STALE_AFTER = timedelta(hours=48)
RECENT = timedelta(days=7)
FUNDING_FIELDS = ("funding", "stipend_usd", "funding_years", "tuition_waiver", "tuition_usd", "tuition", "tuition_local", "application_fee_usd")
REQUIREMENT_FIELDS = ("language", "english_min", "gre", "documents", "letters")
APPLY_PAGES = 4


def intakes(today: date) -> list[str]:
    """The fall cycles students are acting on: from July, next fall and the one after."""
    y = today.year + 1 if today.month >= 7 else today.year
    return [f"Fall {y}", f"Fall {y + 1}"]


def country_name(code: str) -> str:
    return "United States" if code == "US" else code


def rank(detail: dict) -> tuple:
    """Which of a program's usual deadlines to show: a final one, and the one for international applicants."""
    return detail.get("deadline_type", "final") == "final", detail.get("applicant") == "international"


def is_closed(deadline: str, now: datetime) -> bool:
    """Closed once the date has ended everywhere (UTC-12), so a date-only deadline stays open all day."""
    end = datetime.combine(date.fromisoformat(deadline) + timedelta(days=1), datetime.min.time(), timezone.utc)
    return now >= end + timedelta(hours=12)


def parse_ts(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


def evidence(c) -> dict:
    return {"value": c["value"], "quote": c["quote"], "source": c["url"], "verified_at": c["verified_at"],
            "reviewed": bool(c["reviewer"])}  # a reviewer's name is not public


def best(got: list, is_cs) -> dict:
    """The evidence to show when several pages state it: a CS page before the graduate school's, then the fullest list of
    documents or the link most pages give, then the newest. scope "university" marks the graduate school's general rule."""
    said = Counter(c["value"] for c in got)
    c = max(got, key=lambda c: (is_cs(c), sum(bool(rx.search(c["value"])) for rx in DOCUMENT.values()), said[c["value"]], c["id"]))
    return evidence(c) if is_cs(c) else {**evidence(c), "scope": "university"}


def build(conn, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    cycles = intakes(now.date())
    claims = defaultdict(list)
    for c in conn.execute("select c.*, p.title as page_title from claims c left join pages p on p.url = c.url"
                          " and p.program_id = c.program_id where c.status in ('verified', 'conflict') order by c.id"):
        claims[c["program_id"]].append(c)
    hidden = not_ready(conn, claims)
    checks = {r["program_id"]: r for r in conn.execute(
        "select program_id, max(last_success) as last_success, sum(coalesce(fail_count, 0) > 0) as failing,"
        " count(*) as pages from pages group by program_id")}
    apply_pages = defaultdict(list)  # official CS admissions pages that answer "how do I apply?"
    on_cs_page = cs_pages(conn)
    is_cs = lambda c: on_cs_page(c["program_id"], c["url"], c["page_title"], general=False)  # noqa: E731
    for r in conn.execute("select program_id, url, title from pages where tags like '%admissions%'"
                          " and last_success is not null order by (tags like '%phd%') desc, depth, url"):
        if len(apply_pages[r["program_id"]]) < APPLY_PAGES and on_cs_page(r["program_id"], r["url"], r["title"]):
            apply_pages[r["program_id"]].append({"url": r["url"], "title": r["title"]})
    programs = []
    for p in conn.execute("select p.*, i.name as institution, i.city, i.state, i.country, i.type, i.start_url as homepage"
                          " from programs p join institutions i on i.id = p.institution_id order by i.name"):
        if p["id"] in hidden:
            continue
        chk = checks.get(p["id"])
        last = parse_ts(chk["last_success"]) if chk else None
        recently_checked = bool(last and now - last <= RECENT)
        entry = {"id": p["id"], "institution": p["institution"], "city": p["city"], "state": p["state"], "country": country_name(p["country"]), "type": p["type"],
                 "department": p["department"], "homepage": p["homepage"],
                 "degrees": json.loads(p["degrees"] or '["phd"]'), "last_checked": chk["last_success"] if chk else None,
                 "stale": not last or now - last > STALE_AFTER, "apply_pages": apply_pages[p["id"]], "offers": {}}
        for degree in entry["degrees"]:
            mine = [c for c in claims[p["id"]] if c["kind"] == "program" and c["subject"] == degree]
            offer = {"intakes": {}, "funding": {}, "requirements": {}}
            usual = None  # the program's usual Fall deadline when its pages give a date without a year
            for c in mine:
                d = json.loads(c["detail"] or "{}")
                if (c["field"] == "deadline" and c["status"] == "verified" and d.get("recurring")
                        and c["intake"].startswith("Fall") and d.get("applicant", "all") in ("international", "all")
                        and (usual is None or rank(d) >= rank(usual_detail))):
                    usual_detail = d
                    usual = {"month_day": c["value"][5:], "type": d.get("deadline_type", "final"), "evidence": evidence(c)}
            for cycle in cycles:
                dl = [c for c in mine if c["field"] == "deadline" and c["intake"] == cycle
                      and not json.loads(c["detail"] or "{}").get("recurring")]
                usable = [c for c in dl if json.loads(c["detail"] or "{}").get("applicant", "all") in ("international", "all")]
                if any(c["status"] == "conflict" for c in usable):
                    offer["intakes"][cycle] = {"status": "unknown", "why": "conflicting dates"}
                    continue
                final = [c for c in usable if json.loads(c["detail"] or "{}").get("deadline_type", "final") == "final"]
                if final:
                    c = max(final, key=lambda c: c["value"])  # latest final date if several (e.g. intl vs all)
                    d = json.loads(c["detail"] or "{}")
                    offer["intakes"][cycle] = {
                        "status": "closed" if is_closed(c["value"], now) else "open",
                        "deadline": c["value"], "time": d.get("time"), "timezone": d.get("timezone"),
                        "applicant": d.get("applicant", "all"), "evidence": evidence(c),
                        "other_deadlines": [{"type": json.loads(o["detail"] or "{}").get("deadline_type"), **evidence(o)}
                                            for o in usable if o is not c and o["status"] == "verified"],
                    }
                elif recently_checked:
                    offer["intakes"][cycle] = {"status": "not_announced", "checked": chk["last_success"]}
                else:
                    offer["intakes"][cycle] = {"status": "unknown", "why": "pages not checked recently"}
                if usual and offer["intakes"][cycle]["status"] in ("not_announced", "unknown"):
                    offer["intakes"][cycle]["usual"] = usual
            for f in FUNDING_FIELDS:
                got = [c for c in mine if c["field"] == f and c["status"] == "verified"]
                if got:
                    offer["funding"][f] = {**evidence(got[-1]), "basis": json.loads(got[-1]["detail"] or "{}").get("basis")}
            for f in REQUIREMENT_FIELDS:
                got = [c for c in mine if c["field"] == f and c["status"] == "verified"]
                if got:
                    offer["requirements"][f] = best(got, is_cs) if f == "documents" else evidence(got[-1])
            got = [c for c in mine if c["field"] == "portal" and c["status"] == "verified"]
            if got:
                offer["portal"] = best(got, is_cs)  # where the online application is filled in, with the page that links to it
            got = [c for c in mine if c["field"] == "email" and c["status"] == "verified"]
            if got:
                read = [c for c in got if c["source"] != RULES]  # the model reads who an address is for; the plain rules fill the gaps
                offer["contact"] = evidence(read[-1]) if read else best(got, is_cs)  # address for applicants, with its quote
            f = offer["funding"]
            offer["fully_funded"] = bool(
                f.get("funding", {}).get("value") == "full"
                or (f.get("tuition_waiver", {}).get("value") == "yes" and "stipend_usd" in f))
            entry["offers"][degree] = offer
        programs.append(entry)

    professors = defaultdict(lambda: {"fields": {}})
    pages_of = defaultdict(set)
    names_of = defaultdict(dict)  # spellings of one person's name ("Matthew Green", "Matthew D. Green"), in order
    ours = {}  # person → their key, so each person is one card

    def key_of(program_id, name):
        words = norm(name) or [name]
        key = ours.setdefault((program_id, words[0], words[-1]), (program_id, name))
        names_of[key][name] = None
        return key

    for c in conn.execute("select * from claims where status = 'verified' and kind = 'professor' order by id"):
        if c["program_id"] in hidden:
            continue
        key = key_of(c["program_id"], c["subject"])
        professors[key].update(program_id=c["program_id"], name=key[1], source=c["url"])
        professors[key]["fields"][c["field"]] = evidence(c)
        pages_of[key].add(c["url"])
    on_page = defaultdict(set)  # page → professors whose facts came from it
    for key, urls in pages_of.items():
        for u in urls:
            on_page[(key[0], u)].add(key[1])
    for key, prof in professors.items():
        prof["links"] = {}
        for u in sorted(pages_of[key]):
            rows = conn.execute("select href, text, kind from page_links where program_id = ? and url = ? and kind != 'portal'", (key[0], u)).fetchall()
            for name in names_of[key]:
                for k, v in links.for_professor(rows, name, single=len(on_page[(key[0], u)]) == 1).items():
                    prof["links"].setdefault(k, v)
    shared = Counter((key[0], v) for key, prof in professors.items() for k, v in prof["links"].items() if k != "page")
    for key, prof in professors.items():  # one "website" given to several people is a shared lab's, not theirs
        prof["links"] = {k: v for k, v in prof["links"].items() if k == "page" or shared[(key[0], v)] == 1}
    # CSRankings: links and areas for professors we have, and the ones our crawl hasn't reached yet
    for r in conn.execute("select * from csrankings_faculty order by program_id, name"):
        if r["program_id"] in hidden:
            continue
        key = key_of(r["program_id"], r["name"])
        prof = professors[key]
        if "name" not in prof:  # not on the faculty pages we've read
            prof.update(program_id=r["program_id"], name=r["name"], source=None, links={})
        if r["homepage"]:
            prof["links"].setdefault("website", r["homepage"])
        if r["scholar_id"]:
            prof["links"].setdefault("scholar", f"https://scholar.google.com/citations?user={r['scholar_id']}")
        prof["csrankings"] = {"areas": json.loads(r["areas"])}
    papers = {(r["program_id"], r["name"]): r for r in conn.execute("select * from professor_papers")}
    for key, prof in professors.items():
        found = [papers[(key[0], n)] for n in names_of[key] if (key[0], n) in papers]
        pp = next((r for r in found if r["author_id"]), None)
        prof["papers"] = json.loads(pp["papers"]) if pp else []
        if pp and pp["author_id"]:
            prof["links"]["openalex"] = f"https://openalex.org/{pp['author_id']}"
    nsf = {(r["program_id"], r["name"]): r for r in conn.execute("select * from nsf_grants")}
    for key, prof in professors.items():  # active NSF grants: public award records, not the university's page
        g = next((nsf[(key[0], n)] for n in names_of[key] if (key[0], n) in nsf), None)
        if g:
            prof["nsf"] = {"email": g["email"], "grants": [
                {**x, "url": f"https://www.nsf.gov/awardsearch/showAward?AWD_ID={x['id']}"} for x in json.loads(g["grants"])]}

    sources = {s["id"]: s for s in conn.execute("select id, name, org, country, start_urls from scholarship_sources order by rowid")}
    sch_apply = defaultdict(list)  # an award's own application pages
    for r in conn.execute("select program_id, url, title from pages where last_success is not null and"
                          " (tags like '%admissions%' or url like '%apply%' or url like '%application%')"
                          " order by depth, length(url)"):
        if r["program_id"] in sources and len(sch_apply[r["program_id"]]) < APPLY_PAGES:
            sch_apply[r["program_id"]].append({"url": r["url"], "title": r["title"]})
    # every approved award has a card with its official page, even before its facts are read
    scholarships = defaultdict(lambda: {"fields": {}})
    country_of = {p["id"]: p["country"] for p in programs}
    for i, src in sources.items():
        scholarships[(i, src["name"])].update(
            id=i, name=src["name"], source=json.loads(src["start_urls"])[0], org=src["org"],
            country=src["country"] or "United States", program_id=None, apply_pages=sch_apply[i])
    awards = conn.execute("select * from claims where status = 'verified' and kind = 'scholarship' order by id").fetchall()
    foreign = {r["id"] for r in conn.execute("select p.id, i.country from programs p join institutions i on i.id = p.institution_id")
               if is_abroad(r["country"])}
    elsewhere = {(c["program_id"], c["subject"]) for c in awards if c["program_id"] in foreign and for_other_degree(c["quote"] or "")}
    for c in awards:
        if c["program_id"] in hidden or (c["program_id"], c["subject"]) in elsewhere:
            continue
        src = sources.get(c["program_id"])
        if src and same_award(src["name"], c["subject"]):
            scholarships[(c["program_id"], src["name"])]["fields"][c["field"]] = evidence(c)
            continue
        key = (c["program_id"], c["subject"])
        scholarships[key].update(id=f"{c['program_id']}:{c['subject']}", name=c["subject"], source=c["url"],
                                 org=src["org"] if src else None,
                                 country=(src["country"] if src else country_of.get(c["program_id"])) or "United States", program_id=None if src else c["program_id"],
                                 apply_pages=sch_apply[c["program_id"]] if src else [{"url": c["url"], "title": None}])
        scholarships[key]["fields"][c["field"]] = evidence(c)

    snapshot = {
        "schema": SCHEMA_VERSION, "generated_at": now.isoformat(timespec="seconds"), "intakes": cycles,
        "country": "US", "department": "Computer Science",
        "programs": programs, "professors": list(professors.values()), "scholarships": list(scholarships.values()),
        "coverage": {
            "departments": len(programs),
            "open": sum(any(i.get("status") == "open" for o in p["offers"].values() for i in o["intakes"].values())
                        for p in programs),
            "with_documents": sum(any("documents" in o["requirements"] for o in p["offers"].values()) for p in programs),
            "with_portal": sum(any("portal" in o for o in p["offers"].values()) for p in programs),
            "professors": len(professors), "scholarships": len(scholarships),
            "professors_from_csrankings": sum("csrankings" in p for p in professors.values()),
            "professors_with_nsf_grants": sum("nsf" in p for p in professors.values()),
        },
    }
    validate(snapshot)
    return snapshot


def not_ready(conn, claims: dict) -> set[str]:
    """Programs of countries outside the US that have no verified program fact at any university yet: a country opens on
    the site with its first proven facts, not with a list of names."""
    country = {r["id"]: r["country"] for r in conn.execute(
        "select p.id, i.country from programs p join institutions i on i.id = p.institution_id")}
    ready = {country.get(pid) for pid, got in claims.items() if any(c["kind"] == "program" and c["status"] == "verified" for c in got)}
    return {pid for pid, name in country.items() if is_abroad(name) and name not in ready}


def same_award(name: str, subject: str) -> bool:
    """Whether a page's name for an award is our approved award: one name's telling words contain the other's."""
    a, b = ({w for w in re.findall(r"\w+", re.sub(r"(?<=\w)\.(?=\w)|['’]s\b", "", s.casefold()))} - {
        "the", "of", "for", "and", "in", "program", "programme", "scholarship", "scholarships", "fellowship", "fellowships",
        "award", "awards", "programs", "programmes"} for s in (name, subject))
    return bool(a) and (a <= b or len(b) > 1 and b <= a)


PRIVATE_KEYS = {"text", "content_hash", "etag", "fail_count", "reason", "review", "profile", "password", "token"}


def validate(s: dict) -> None:
    """Shape and privacy gate: the snapshot is public, so anything unexpected stops publication."""
    for k in ("schema", "generated_at", "intakes", "programs", "professors", "scholarships", "coverage"):
        if k not in s:
            raise ValueError(f"snapshot missing {k}")

    def walk(x, path="$"):
        if isinstance(x, dict):
            for k, v in x.items():
                if k in PRIVATE_KEYS:
                    raise ValueError(f"private field {path}.{k} in snapshot")
                walk(v, f"{path}.{k}")
        elif isinstance(x, list):
            for i, v in enumerate(x):
                walk(v, f"{path}[{i}]")

    walk(s)
    for p in s["programs"]:
        for degree, offer in p["offers"].items():
            for cycle, st in offer["intakes"].items():
                if st["status"] not in ("open", "closed", "not_announced", "unknown"):
                    raise ValueError(f"{p['id']} {degree} {cycle}: bad status")
                if st["status"] in ("open", "closed") and not (st.get("evidence", {}).get("quote") and st.get("deadline")):
                    raise ValueError(f"{p['id']} {degree} {cycle}: date without evidence")
                if st.get("deadline") and cycle not in s["intakes"]:
                    raise ValueError(f"{p['id']}: deadline for an intake outside the feed")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Publish the public snapshot")
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--out", default=str(Path(__file__).resolve().parents[2] / "site" / "data" / "snapshot.json"))
    args = ap.parse_args(argv)
    snap = build(connect(args.db))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(out)  # the site never sees a half-written file; on failure the last good snapshot stays
    print(json.dumps(snap["coverage"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
