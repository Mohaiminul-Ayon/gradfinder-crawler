"""Application documents, the online application link and the email address for applicants, read from admissions pages by plain rules (no model calls).

    uv run python -m gradcrawl.admissions --db data/manifest.db

Documents: the place on a page that names two or more application documents and says they are needed. The value
uses the page's own words and the quote is the page's own text, so gradcrawl.verify checks it like any other claim.
Portal: a link in the page's main text to a known application system or the university's own "apply" site. The
refresh spider saves those links with the words around them (page_links, kind 'portal'); the words are the quote.
Email: the university's own address on the page that is most clearly for applicants: an office or program mailbox, or a
person the page names as the graduate coordinator. "name(at)uni.de" counts as an address; the quote keeps it as written.
Pages used: CS pages, and the graduate school's general admissions pages (classify.is_university_wide).
"""

import argparse
import json
import re
import sqlite3
import sys
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from gradcrawl.classify import is_university_wide
from gradcrawl.manifest import DEFAULT_DB, connect
from gradcrawl.pagetext import content
from gradcrawl.scope import domain_of

SOURCE = "rules"  # claims.source of what this module writes

COUNT = r"(?:(?:at least )?(?:one|two|three|four|[1-4])(?: ?\([1-4]\))? )?(?:(?:professional|academic|confidential|strong) )*"
DOCUMENTS = {  # what a page can ask for; also how gradcrawl.verify tells a document from a page title
    "evaluation": r"(?:(?:foreign |international )?(?:transcript|credential)|course[- ]by[- ]course)s? evaluations?",
    "transcripts": r"(?:(?:un)?official |academic |college |university |undergraduate )*(?:transcript(?:\(s\)|s)?|academic records)(?! evaluation)",
    "letters": COUNT + r"(?:letters? of (?:recommendation|reference|support)|(?:recommendation|reference) letters?)"
               r"|(?:one|two|three|four|[1-4])(?: ?\([1-4]\))? (?:\w+ )?(?:recommendations|references|recommenders|referees)",
    "purpose": r"statements? of (?:academic |professional |career )?(?:purpose|intent|interests?|goals|objectives)"
               r"|(?:goals?|research|career|written|application|admissions?) (?:statement|essay)|letter of intent",
    "personal": r"personal (?:history )?(?:statement|essay)",
    "cv": r"(?:r[ée]sum[ée]|curriculum vitae|\bcv\b|\bvita\b)(?! (?:their|your|his|her|class|stud))"
          r"(?: ?(?:/|or|\() ?(?:r[ée]sum[ée]|curriculum vitae|cv\b|vita\b)\)?)?",
    "sample": r"writing samples?", "portfolio": r"portfolio",
    "funds": r"(?:proof|evidence) of (?:funds|financial \w+)|bank statements?|financial (?:statement|certificat\w+|affidavit)",
    "passport": r"(?:copy of (?:your |the )?)?passport",
}
CORE = {"transcripts", "letters", "purpose", "personal", "cv"}  # a real list names at least two of these
ONE_FIELD = {"sample", "portfolio"}  # on a university-wide page these are for art, writing and the like
DOCUMENT = {k: re.compile(rf"(?<![\w-])(?:{v})(?![\w-])", re.I) for k, v in DOCUMENTS.items()}
# Any wording of a document to send, for judging a list a model wrote.
NAMES_DOCUMENT = re.compile("|".join(rx.pattern for rx in DOCUMENT.values()) + r"|\b(?:statements?|essays?|letters?)\b", re.I)
NEEDED = re.compile(r"\bsubmit|\brequire[ds]?\b|requirements|\bmust\b|\bupload|\bprovide|\binclud|check-?\s?list|materials|\bfollowing\b|\bneed", re.I)
NOT_NEEDED_AFTER = re.compile(r"^[^.;:]{0,50}\b(?:not (?:be )?(?:required|accepted|needed|necessary|considered)|optional|waived)\b", re.I)
NOT_NEEDED_BEFORE = re.compile(r"(?:\bno|\bnot|\bwithout|\boptional:?|n['’]t|\bcraft(?:ing)?|\bwrit(?:e|ing)|\bprepar(?:e|ing)|\btips|\bshare|\bexcept(?:ion of)?)(?: [\w-]+:?){0,4} $", re.I)
# "Some programs may require a statement of purpose" says nothing sure about this one.
UNSURE = re.compile(r"\b(?:may|can|often) (?:also |either )?(?:have to |need |ask|requ|includ|be (?:asked|requ))|\bfor example\b|\bmight\b|\bsometimes\b|\bfor programs that\b|\b(?:some|certain) (?:\w+ ){0,3}programs?|many (?:\w+ )?programs|most (?:cases|programs)"
                    r"|\bvar(?:y|ies)\b|depending on|if (?:it is |they are )?required", re.I)
SURE = re.compile(r"\ball (?:\w+ ){0,3}(?:applicants|programs|students)\b|\bevery applicant|\bmust\b|\brequired (?:to|for|documents|materials)", re.I)
# On the graduate school's page: words of a list that is for one field's applicants only.
ONE_FIELD_LIST = re.compile(r"\b(?:nurs\w+|mba|business|psycholog\w*|counsel\w+|social work|education (?:program|applicant)s?|fine arts?|mfa"
                            r"|therapy|clinical|accounting|public health|music|theat\w+|humanities)\b", re.I)
# A list of documents for something other than admission to a graduate program.
OTHER_LIST = re.compile(
    r"teaching statement|tenure|faculty (?:position|search|candidate)|freshm[ae]n|high school|undergraduate (?:applicant|admission)"
    r"|candidacy|commencement|re-?admission|(?:assistantship|fellowship|scholarship|award|job|internship)s? (?:application|applicant)"
    r"|(?:apply|applying|applications?|considered) for (?:an? |the |any )?(?:\w+ ){0,3}(?:assistantship|fellowship|scholarship|award|position|internship)"
    r"|\bqualifications\b|how to (?:request|write|ask)|stand-?out|visiting (?:student|scholar)|non-?degree|\bi-20\b"
    r"|(?:data science|information (?:systems|technology)|(?:electrical|software|computer|mechanical|civil) engineering|cyber ?security"
    r"|mathematics|statistics) (?:\w+ )?applicants", re.I)
OTHER_PAGE = re.compile(r"accelerat|(?:fifth|5th)[ -]?year|combined|\bdual\b|joint|4 ?\+ ?1|\bb\.?s\.?[ -/]+(?:to[ -])?m\.?s|certificate|minor|undergrad|visiting"
                        r"|non-?degree|re-?admi|current|enrolled|orientation|assistantship|fellowship|scholarship|\bjobs?\b|transfer", re.I)
GRADUATE = re.compile(r"(?<!under)(?<!under-)\bgrad(?:uate)?s?\b|(?<!under)graduate|ph\.?d|doctora|\bmasters?\b|master['’]s|\bm\.?s\.?\b|\bmscs\b", re.I)
PHD = re.compile(r"\bph\.?\s?d|doctora", re.I)
MS = re.compile(r"\bmaster|\bm\.?\s?s\.?c?\b|\bmscs\b|\bmcs\b|\bm\.?eng\b", re.I)
GAP, REACH, MAX_QUOTE = 500, 2500, 390
PROGRAM_TABLE = 16  # a general page that names letters this often lists each program's own rules, not the school's


def degrees_of(url: str, title: str | None, near: str = "") -> list[str]:
    """The degrees a page's facts are about: the ones its address and title name, else the words near the fact, else both."""
    for text in (re.sub(r"[-_/]+", " ", urlsplit(url).path) + " " + (title or ""), near):
        got = [d for d, rx in (("phd", PHD), ("ms", MS)) if rx.search(text)]
        if got:
            return got
    return ["phd", "ms"]


def documents_in(text: str, university_wide: bool = False) -> tuple[str, str] | None:
    """(comma-separated documents in the page's words, quote) of the page's fullest list of required documents."""
    text = " ".join(text.split())
    if university_wide and len(DOCUMENT["letters"].findall(text)) >= PROGRAM_TABLE:
        return None
    hits = sorted((m.start(), m.end(), kind) for kind, rx in DOCUMENT.items() for m in rx.finditer(text)
                  if not (university_wide and kind in ONE_FIELD))
    hits = [h for h in hits if not NOT_NEEDED_AFTER.search(text[h[1]:h[1] + 80])
            and not NOT_NEEDED_BEFORE.search(text[max(0, h[0] - 50):h[0]]) and not unsure(text, h[0], h[1])]
    best, best_quote = [], None
    for i, first in enumerate(hits):
        if i and first[0] - hits[i - 1][1] <= GAP:
            continue  # inside the group that began earlier
        group, last = {}, first
        for h in hits[i:]:
            if h[0] - last[1] > GAP or h[1] - first[0] > REACH:
                break
            if h[0] >= last[1] or h is first:  # not two readings of the same words
                group.setdefault(h[2], h)
                last = h
        found = sorted(group.values())
        around = text[max(0, first[0] - 200):found[-1][1]]
        if university_wide and (len(found) < 3 or ONE_FIELD_LIST.search(around)):  # "Nursing applicants also submit ..."
            continue
        if (len(CORE & set(group)) < 2 or len(found) <= len(best) or not NEEDED.search(around) or OTHER_LIST.search(around)):
            continue
        quote = quote_of(text, found)
        if quote and (len(found) > 2 or " ... " not in quote):  # two words far apart may not be one list
            best, best_quote = found, quote
    return (", ".join(text[a:b] for a, b, _ in best), best_quote) if best else None


def unsure(text: str, start: int, end: int) -> bool:
    """Whether this document's own sentence is a question, or says only some programs ask for it."""
    before = re.split(r"[.;?!] ", text[max(0, start - 300):start])[-1]
    hedge = None
    for hedge in UNSURE.finditer(before):
        pass  # the last one
    after = re.match(r"[^.;?!]{0,120}[.;?!]?", text[end:])[0]
    return bool(after.endswith("?")  # a question in an FAQ asks about a document, it doesn't ask for one
                or hedge and not SURE.search(before[hedge.end():])
                or UNSURE.search(after[:60]))


def quote_of(text: str, found) -> str | None:
    """The whole stretch when it is short enough, else each document's own words joined by "..."."""
    start, end = clause_start(text, found[0][0], 120), found[-1][1]
    if end - start <= MAX_QUOTE - 20:
        return text[start:word_end(text, end)].strip()
    room, spans = MAX_QUOTE // len(found) - 8, []
    for a, b, _ in found:
        at = spans[-1][1] if spans else 0
        a, b = max(at, clause_start(text, a, max(0, min(60, room - (b - a))))), word_end(text, b)
        while len(text[a:b].split()) < 2 and b < len(text):  # the verifier wants two words in each piece
            b = word_end(text, b + 1)
        if spans and a - at <= 1:
            spans[-1] = (spans[-1][0], b)
        else:
            spans.append((a, b))
    quote = " ... ".join(text[a:b].strip() for a, b in spans)
    return quote if len(quote) <= 400 else None


def clause_start(text: str, at: int, back: int) -> int:
    """Where the sentence around `at` begins, or the first whole word at most `back` characters earlier."""
    lo = max(0, at - back)
    stop = max((m.end() for m in re.finditer(r"[.!?] ", text[lo:at])), default=None)
    if stop is not None:
        return lo + stop
    return lo if lo == 0 else min(at, text.find(" ", lo - 1, at + 1) + 1 or at)


def word_end(text: str, at: int) -> int:
    """The end of the word at `at`, or of the sentence when that is a few characters on."""
    return at + (re.match(r"[^.!?]{0,20}[.!?](?= |$)", text[at:at + 30]) or re.match(r"\S*", text[at:at + 60])).end()


# "a@x.edu", "a(at)x.de", "a [at] x.de"
ADDRESS = re.compile(r"([\w.+-]+) ?(?:@|[\[(] ?(?:at|ät) ?[\])]) ?([\w-]+(?:\.[\w-]+)+)", re.I)
FOR_APPLICANTS = re.compile(r"admi(?:t|ssion)|zulassung|bewerb|apply|applic|(?<!under)(?<!under-)grad(?!uation)|(?<!web)(?<!post)master"
                            r"|phd|doctora|(?<![a-z])msc?s?(?![a-z])", re.I)
OFFICE = re.compile(r"stud(?:y|ies|ium|ien)|info|advis|enrol|international|office|program|contact", re.I)
OTHER_OFFICE = re.compile(r"undergrad|bachelor|exam|pruef|prüf|fachschaft|fsr|web|press|librar|housing|registrar|career|alumn|bursar|fin(?:ance|ancial|aid)"
                          r"|help|support|privacy|datenschutz|disab|accessib|equal|title-?ix|recognition|scholarship|visa|hr@|jobs", re.I)
ASKED_NEAR = re.compile(r"admission|appl(?:y|ication|icant)|question|contact|advi[sc]|counsel|prospective|inquir", re.I)
COORDINATOR = re.compile(r"(?:(?<!under)(?<!under-)graduate|master['’]?s?|ph\.?d\.?|admissions?|stud(?:y|ies)|programm?e) (?:\w+ ){0,2}(?:coordinat|advis|director|manager|office)", re.I)


def addresses(text: str) -> list[tuple[int, int, str]]:
    """(start, end, address) of every email address in the text, "(at)" read as @."""
    return [(m.start(), m.end(), f"{m[1]}@{m[2]}".lower()) for m in ADDRESS.finditer(text)]


def email_in(text: str, domain: str) -> tuple[str, str] | None:
    """(address, quote) of the page's best address for applicants on the university's own domain."""
    text, best = " ".join(text.split()), None
    at = 0  # the words before an address that belong to it start after the address before
    for start, end, address in addresses(text):
        local, host = address.split("@")
        near, at = text[max(at, start - 110):start], end
        if domain_of(host) != domain or OTHER_OFFICE.search(address):
            continue
        score = (3 if FOR_APPLICANTS.search(local) else 2.5 if OFFICE.search(local) else 2 if COORDINATOR.search(near) else 0)
        score += 1 if score and ASKED_NEAR.search(near) else 0
        if score < 3 or best and score <= best[0]:
            continue
        a = clause_start(text, start, 120)
        if len(text[a:end].split()) < 6:  # the sentence before says whose address it is
            a = text.rfind(" ", 0, max(0, start - 60)) + 1
        best = (score, address, text[a:end])
    return best[1:] if best else None


# Application systems universities use. commonapp.org and the like are for undergraduates.
VENDOR = re.compile(
    r"(?:^|\.)(?:applyweb\.com|applyyourself\.com|collegenet\.com|liaisoncas\.(?:com|org)|myliaison\.com|gradcas\.org|technolutions\.net"
    r"|applytexas\.org|embark\.com|elluciancrmrecruit\.com|(?<!info\.)studielink\.nl)$", re.I)
# One field's own system on the same hosts: CSDCAS is for speech-language pathology, PTCAS for physical therapy.
FIELD_SYSTEM = re.compile(r"^(?!gradcas|engineeringcas)\w*(?:cas|caspa|sophas)\d*\.", re.I)
APPLY_HOST = re.compile(r"^(?:[\w-]*apply[\w-]*|(?:[\w-]*-)?applications?|(?:online|grad(?:uate)?)-?app\w*)$", re.I)
NOT_AN_APPLICATION = re.compile(r"/register|/portal/(?!.*appl)|/status|/inquiry|/event|/manage|/visit|/account|/fixie/|recommend|/faq|\.pdf$", re.I)
TRACKING = re.compile(r"^(?:utm_|_g|gclid|fbclid|msclkid)", re.I)
OTHER_LINK = re.compile(r"undergrad|freshm[ae]n|first-year|high school|inquir|returning|\bstatus\b|recommender|request (?:more )?info|\bvisit\b|\btour\b|\bevents?\b"
                        r"|webinar|info(?:rmation)? session|scholarship|housing|non-?degree|certificate|credential|transfer", re.I)


def is_portal(href: str, domain: str) -> bool:
    """A link to an online application: a known system, Cal State Apply, or an "apply" site of the university's own domain."""
    u = urlsplit(href)
    host = (u.hostname or "").lower()
    if u.scheme not in ("https", "http") or NOT_AN_APPLICATION.search(u.path):
        return False
    if VENDOR.search(host):
        return not FIELD_SYSTEM.match(host)
    if host.endswith(".my.site.com") and re.search(r"/(?:admissions?|apply|application)", u.path, re.I):
        return True
    if host.endswith("calstate.edu") and re.match(r"/apply\b", u.path, re.I):
        return True
    return domain_of(host) == domain and any(APPLY_HOST.match(x) for x in host.removesuffix(domain).strip(".").split("."))


def portal_links(url: str, html: str, domain: str) -> list[tuple[str, str, str]]:
    """(href, the page's words around the link, 'portal') for application links in the page's main text."""
    out = {}
    for a in content(html).css("a[href]"):
        try:
            u = urlsplit(urljoin(url, a.attrib["href"].strip()))
        except ValueError:
            continue
        keep = urlencode([(k, v) for k, v in parse_qsl(u.query) if not TRACKING.match(k)])
        href = urlunsplit((u.scheme, u.netloc.lower(), u.path, keep, ""))
        if not is_portal(href, domain):
            continue
        said = words(a)
        for box in a.xpath("ancestor::*[self::p or self::li or self::td or self::div or self::section or self::main or self::body]")[::-1]:
            if len(said.split()) >= 5:
                break
            around = words(box)
            if len(around) <= 300:
                said = around
            elif len(said.split()) < 2:
                said = near(a, box)
        if len(said.split()) >= 2 and len(said) <= 300 and not OTHER_LINK.search(f"{said} {u.path}"):
            out.setdefault(href, said)
    return [(href, said, "portal") for href, said in out.items()]


def near(a, box) -> str:
    """The link's words with up to 100 characters of the page on each side, for a one-word link inside a long text."""
    before = int(float(a.xpath("count(preceding::text())").get()) - float(box.xpath("count(preceding::text())").get()))
    texts, inside = box.xpath(".//text()").getall(), len(a.xpath(".//text()"))
    left, right = (" ".join(" ".join(t).split()) for t in (texts[:before], texts[before + inside:]))
    left = re.split(r"[.!?] ", left[-100:].partition(" ")[2] if len(left) > 100 else left)[-1]
    right = re.split(r"(?<=[.!?]) ", right[:100].rpartition(" ")[0] if len(right) > 100 else right)[0]
    return " ".join(f"{left} {words(a)} {right}".split())


def words(node) -> str:
    return " ".join(" ".join(node.xpath(".//text()").getall()).split())


def run(conn: sqlite3.Connection) -> dict:
    """Write the claims again from the pages as they are now; gradcrawl.verify decides on them. A claim that still
    says the same keeps its row, and with it a reviewer's decision; a rejected one is judged again."""
    from gradcrawl.spiders.base import now
    from gradcrawl.verify import cs_pages

    on_cs_page, counts = cs_pages(conn), {"documents": 0, "portal": 0, "email": 0}
    wanted = {}
    portals: dict[tuple, list] = {}
    for r in conn.execute("select program_id, url, href, text from page_links where kind = 'portal'"):
        portals.setdefault((r["program_id"], r["url"]), []).append((r["href"], r["text"]))
    for r in conn.execute(
            "select p.program_id, p.url, p.title, p.text, p.content_hash from pages p join programs g on g.id = p.program_id"
            " where p.text is not null and (p.tags like '%admissions%' or p.tags like '%grad%' or p.tags like '%phd%')"):
        page, name = (r["program_id"], r["url"]), f"{urlsplit(r['url']).path} {r['title'] or ''}"
        if OTHER_PAGE.search(name):
            continue
        is_cs = on_cs_page(*page, r["title"])
        if not is_cs and not is_university_wide(r["url"], r["title"]):
            continue
        facts = [("portal", href, said) for href, said in portals.get(page, []) if is_cs or not ONE_FIELD_LIST.search(said)]
        docs = documents_in(r["text"], not is_cs)
        if docs:
            facts.append(("documents", *docs))
        email = email_in(r["text"], domain_of(urlsplit(r["url"]).hostname or ""))
        if email:
            facts.append(("email", *email))
        for field, value, quote in facts:
            if not GRADUATE.search(f"{r['url']} {r['title'] or ''} {quote} {r['text'][:300]}"):
                continue
            for degree in degrees_of(r["url"], r["title"], quote):
                wanted[(*page, r["content_hash"], degree, field, value, quote)] = None
                counts[field] += 1
    with conn:
        for c in conn.execute("select * from claims where source = ? and status != 'superseded'", (SOURCE,)).fetchall():
            key = tuple(c[k] for k in ("program_id", "url", "content_hash", "subject", "field", "value", "quote"))
            if key in wanted and (c["reviewer"] or c["status"] != "rejected"):
                del wanted[key]
            elif not c["reviewer"]:
                conn.execute("delete from claims where id = ?", (c["id"],))
        conn.executemany(
            "insert into claims (program_id, url, content_hash, subject, field, value, quote, kind, value_raw, detail, status, source, created_at)"
            " values (?, ?, ?, ?, ?, ?, ?, 'program', ?, '{}', 'pending', ?, ?)",
            [(*k, k[5], SOURCE, now()) for k in wanted])
    return counts


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default=str(DEFAULT_DB))
    print(json.dumps(run(connect(ap.parse_args(argv).db))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
