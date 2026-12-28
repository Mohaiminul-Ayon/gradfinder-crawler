"""Links a faculty page gives for its professors: profile pages (by name), personal or lab websites, Google
Scholar and LinkedIn. Only links printed on the official page are kept; nothing is searched for elsewhere."""

import re
from urllib.parse import urljoin, urlsplit

# The link text names a site ("Website", "Personal homepage", "Langmead Lab"), not "Laboratory for ..." (an
# institute) or a news headline that mentions a lab.
WEBSITE = re.compile(r"^(?:\S+\s+){0,7}(?:home\s?page|web\s?site|web\s?page|lab(?:oratory)?|research\s+group)[\s,.]*$", re.I)
NAME = re.compile(r"^[A-Z][\w'.-]*(?:\s+[A-Z][\w'.-]*){1,4}$")  # "Ada Lovelace", "Alan M. Turing"


def classify(href: str, text: str) -> str | None:
    host = (urlsplit(href).hostname or "").lower()
    path = urlsplit(href).path
    if host.endswith("linkedin.com") and path.startswith("/in/"):
        return "linkedin"
    if host == "scholar.google.com" and path.startswith("/citations"):
        return "scholar"
    if WEBSITE.search(text):
        return "website"
    if NAME.match(text) and len(text) <= 60:
        return "name"
    return None


def page_links(base: str, anchors) -> list[tuple[str, str, str]]:
    """anchors: (href, text) pairs from the page. Returns (absolute https/http href, text, kind)."""
    out = set()
    for href, text in anchors:
        text = " ".join((text or "").split())
        href = urljoin(base, (href or "").strip())
        if urlsplit(href).scheme not in ("http", "https"):
            continue
        kind = classify(href, text)
        if kind:
            out.add((href.split("#")[0], text, kind))
    return sorted(out)


def save(conn, program_id: str, url: str, links, portal: bool = False) -> None:
    """Replace the page's professor links, or with portal=True its application links (gradcrawl.admissions)."""
    conn.execute("delete from page_links where program_id = ? and url = ? and (kind = 'portal') = ?", (program_id, url, portal))
    conn.executemany("insert or ignore into page_links (program_id, url, href, text, kind) values (?, ?, ?, ?, ?)",
                     [(program_id, url, h, t, k) for h, t, k in links])


def for_professor(rows, name: str, single: bool) -> dict:
    """rows: page_links of the pages a professor's facts came from. A name link is their profile; the other
    kinds only count on a page about this one professor, where they can't belong to someone else."""
    norm = " ".join(name.lower().split())
    out = {}
    for r in rows:
        kind = classify(r["href"], r["text"])  # today's rule, so links saved under an older rule are re-judged
        if kind == "name" and " ".join(r["text"].lower().split()) == norm:
            out.setdefault("page", r["href"])
        elif kind and kind != "name" and single:
            out.setdefault(kind, r["href"])
    return out
