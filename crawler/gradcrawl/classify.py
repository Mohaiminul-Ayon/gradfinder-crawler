"""Keyword tagging of candidate pages. Tags only route pages; the verifier decides what they claim."""

import re
from urllib.parse import unquote, urlsplit

from gradcrawl.scope import domain_labels

TAGS = {
    # "application" alone is too broad ("Computing Applications"); only application requirements/deadlines count.
    "admissions": re.compile(
        r"admission|\bapply\b|how-to-apply|deadline|prospective"
        r"|application[\s_-]*(?:requirements|deadlines?|process|procedures?|materials|instructions|check-?list|documents|steps|faqs?)", re.I),
    "funding": re.compile(r"funding|financial|assistantship|fellowship|scholarship|stipend|tuition", re.I),
    "faculty": re.compile(r"faculty|professors", re.I),
    "phd": re.compile(r"\bph\.?\s?d\b|doctoral|doctorate", re.I),
    "grad": re.compile(  # a master's page or graduate program page that names neither admissions nor a PhD
        r"\bmaster'?s?\b|\bm\.?s\.?c?\b|\bmscs\b|\bmcs\b|(?<!under)graduate[\s_-]+(?:programs?|studies|degrees?|handbook)", re.I),
}
# Outside the US a "faculty" is mostly a division of the university ("Faculty of Science"), and its people are "staff",
# and the language test often has a page of its own.
STAFF = re.compile(r"(?<!support )(?<!support-)\bstaff\b|\bpeople\b|professors?\b|researchers\b|\bemployees\b|faculty[\s_-]+members", re.I)
TAGS_ABROAD = {**TAGS, "faculty": STAFF, "admissions": re.compile(
    TAGS["admissions"].pattern + r"|(?:language|english)[\s_-]+(?:\w+[\s_-]+)?(?:requirements?|proficiency)", re.I)}
# Funding often sits inside the PhD/admissions page itself, not on a page of its own.
FUNDING_BODY = re.compile(r"stipend|tuition (?:waiver|scholarship|remission)|assistantship", re.I)
# Computer science context, and the navigation that leads from a university homepage to a department.
CS = re.compile(r"computer[\s_-]*science|computing|informatics|\b(?:cs|cse|eecs|cise|scs)\b", re.I)
NAV = re.compile(r"academics?|departments?|schools?|colleges?|engineering|graduate|programs?|degrees?|admissions?", re.I)
# Pages worth passing through to reach tagged pages, even if untagged themselves.
HUB = re.compile(r"graduate|ph\.?d|doctoral|people|academics|programs", re.I)
# shortcut: PDFs and other files are skipped, add a document fetcher if a deadline only lives in a PDF.
SKIP = re.compile(
    r"(?:^|[/_.\-])(news|events?|calendar|athletics?|sports?|alumni|giving|donate|login|undergrad\w*"
    r"|announcements?|tag|category|author|in-the-media)(?:$|[/_.\-?])"
    r"|/~"
    r"|\.(pdf|jpe?g|png|gif|svg|zip|docx?|xlsx?|pptx?|mp4|ics)$",
    re.I,
)


# Listing filters, sorting, paging and search results: the same page again with a different query string.
FACET_QUERY = re.compile(r"(?:^|&)(?:field_[^=&]*|f\[[^=&]*|page|sort\w*|order\w*|filter\w*|keys|search|q|s|query|tag|category|overlay|set_language)=", re.I)


GRADUATE = re.compile(r"(?<!under)graduate|prospective|degrees?|programs?", re.I)
# Pages that rarely state admissions facts but fill a department's site.
CHATTER = re.compile(r"news|blog|\bstor(?:y|ies)\b|\bevents?\b|calendar|seminar|\btalks?\b|awards?\b|honors|recognition|alumni"
                     r"|\bgiv(?:e|ing)\b|donor|publication|\bthes[ie]s\b|dissertation|qualifying|postdoc|outgoing|\bjobs?\b|hiring", re.I)
PEOPLE_LIST = re.compile(r"faculty|professors|people|directory", re.I)
# Pages that say what an application needs: "how to apply", "admission requirements", "checklist", "graduate FAQ".
HOW_TO_APPLY = re.compile(
    r"how[\s_-]*(?:to|do i|can i)?[\s_-]*apply|\bapply(?:ing)?\b|check-?\s?list|application[\s_-]*(?:\w+[\s_-]+)?"
    r"(?:requirements?|materials|process|procedures?|instructions|steps|documents)|admissions?[\s_-]*(?:\w+[\s_-]+)?"
    r"(?:requirements?|process|procedures?|faqs?)|(?:requirements?|faqs?)[\s_-]*(?:for[\s_-]*)?(?:graduate[\s_-]*)?admission", re.I)


def crawl_value(url: str, text: str = "", abroad: bool = False) -> int:
    """How soon to fetch a CS page when time is short: admissions and funding, then degree pages, then lists of
    faculty; one professor's page, news and the like come last, so they can't use up a department's crawl."""
    tags, last = set(classify(url, text, abroad)), url.rstrip("/").rsplit("/", 1)[-1]
    if CHATTER.search(url) or CHATTER.search(text):
        return 11
    if HOW_TO_APPLY.search(url) or HOW_TO_APPLY.search(text):
        return 45
    if {"admissions", "funding"} & tags:
        return 40
    if {"phd", "grad"} & tags or GRADUATE.search(last) or GRADUATE.search(text):
        return 35
    if "faculty" in tags:
        people = STAFF if abroad else PEOPLE_LIST
        return 30 if people.search(last) or people.search(text) else 12
    return 20


def is_facet(query: str) -> bool:
    return bool(FACET_QUERY.search(query))


def classify(url: str, text: str = "", abroad: bool = False) -> list[str]:
    tags = TAGS_ABROAD if abroad else TAGS
    return sorted(t for t, rx in tags.items() if rx.search(url) or rx.search(text))


def is_hub(url: str, text: str = "") -> bool:
    return bool(HUB.search(url) or HUB.search(text))


def is_skipped(url: str) -> bool:
    return bool(SKIP.search(url))


def is_cs(url: str, text: str = "") -> bool:
    return bool(CS.search(url) or CS.search(text))


def is_nav(url: str, text: str = "") -> bool:
    return bool(NAV.search(url) or NAV.search(text))


# What one page is about, for deciding whose facts it states. Broad CS words above find pages; these judge them:
# "Health Informatics MS" and "PhD in Civil Engineering | College of Engineering and Computing" aren't CS pages.
CS_NAME = re.compile(r"computer\s*(?:[\w&,]+\s+){0,3}sciences?|computing (?:and|&) information sciences?"
                     r"|\b(?:cs|csc|mscs|mcs|eecs|cise|scs|csee)\b|\bc\.s\.", re.I)
CS_WEAK = re.compile(r"computing|artificial intelligence|\bai\b", re.I)  # counts unless another field is named beside it
OTHER_FIELD = re.compile(
    r"informatics|\bbio|genom|health|nursing|medic|cyber\s?security|\bgam(?:e|ing)|robotics|human[- ]computer|curriculum"
    r"|\binformation (?:systems|technology|science|security|assurance|management)|\bdata (?:science|analytics|engineering)"
    r"|analytics|computational|mathematic|statistic|physics|chemi|electrical|\bcivil\b|materials|business|\bmba\b|\blaw\b"
    r"|(?:computer|software|mechanical|environmental|nuclear|systems) engineering|engineering systems|psycholog"
    r"|(?:quantum|human[- ]centered|visual|image|spatial|scientific|research) computing|computing (?:systems|education)|school of education"
    r"|\bmanagement\b|\bmath\b|forensic|cyber\s?(?:defense|infrastructure)|mechatronic|aerospace|industrial|construction|kinesiolog|\bcomm\b|communication|social work|\bmsw\b|\bisat\b|\bmds\b|\bms(?:ce|ee|es|me|se|is|it|ds|n)\b|\becen?\b|\bmhci\b", re.I)
NOT_GRAD_DEGREE = re.compile(r"\bcertificates?\b|\bminors?\b|\bundergrad|\bbachelor|\bb\.?s\.? in\b", re.I)
ORG = re.compile(r"\b(?:school|college|department|faculty|institute|division|center)\b", re.I)
DEGREE = re.compile(r"\bph\.?\s?d|doctor|master|\bm\.?s\.?\b|\bmcs\b|degree|program", re.I)
# "MS in Kinesiology", "Master of Social Work", "Nutrition and Dietetics, MS": the degree's field, whatever it is.
DEGREE_WORDS = r"(?:ph\.?\s?d\.?|doctorate|m\.?\s?s\.?c?\.?|m\.?a\.?|m\.?eng\.?|(?:master|doctor)(?:['’]?s)?(?: of (?:science|arts|philosophy|engineering))?)"
DEGREE_IN = re.compile(rf"\b{DEGREE_WORDS}(?: degrees?| programs?)? in (?P<field>[^|(.;:]+)", re.I)
DEGREE_OF = re.compile(r"\bmaster of (?!science|arts|engineering|comput|comp\b|philosophy|professional)(?P<field>[^|(.;:]+)", re.I)
FIELD_DEGREE = re.compile(r"^(?P<field>[^|(.;:]+?),? \(?(?:M\.?S\.?|M\.?A\.?)\)?$")  # not PhD: that is mostly a person's name
NO_FIELD = re.compile(r"^(?:the|our|your|an?|one|two|four|five|\d|spring|fall|summer|winter|online|graduate|admission|how|apply|school|college|department|master|doctor\w*|ph\.?d)\b", re.I)


def degree_field(text: str) -> str | None:
    """'cs' or 'other' when the text names a degree's field ("MS in Kinesiology"), else None."""
    for rx in (DEGREE_IN, DEGREE_OF, FIELD_DEGREE):
        m = rx.search(text)
        if m and not NO_FIELD.search(m["field"]):
            field, first = m["field"], re.split(r",|&|\band\b", m["field"])[0]
            weak = CS_WEAK.search(first) and not OTHER_FIELD.search(first) or CS_WEAK.search(field) and not OTHER_FIELD.search(field)
            return "cs" if CS_NAME.search(field) or weak else "other"
    return None


OTHER_DEGREE = re.compile(rf"(?:{OTHER_FIELD.pattern})\w*,? \(?{DEGREE_WORDS}(?![a-z])|{DEGREE_WORDS} (?:degrees? |programs? )?in (?:{OTHER_FIELD.pattern})", re.I)


# What European universities call computer science.
# A master's beside the CS one, with its own rules.
NEIGHBOUR = re.compile(r"artificial intelligence|\bai\b|data science|(?:cyber|computer) ?security|(?:business|medical) informatics", re.I)
NOT_MASTER = re.compile(r"/(?:bachelors?|undergraduate|bsc|pre[- ]?masters?)\b|\bnumerus[- ]fixus\b", re.I)
# "Applicants with a bachelor degree": whom a master's page is for, not a bachelor page
HAS_BACHELOR = re.compile(r"\b(?:with|has|have|having|holding) (?:an?|your)?[ \w]{0,30}\bbachelor'?s?\b(?: (?:degree|diploma))?", re.I)
CS_ABROAD = re.compile(r"(?<!business )(?<!medical )\binformati(?:cs|k|ca|que)\b|\bcomputing sciences?\b", re.I)


def quotes_other_program(quote: str, abroad: bool = False) -> bool:
    """The page covers several programs and this sentence is about another one ("Data Science MS - Fall 2027 ...")."""
    if abroad:
        quote = CS_ABROAD.sub("Computer Science", quote)
    return bool(OTHER_DEGREE.search(quote)) and not CS_NAME.search(quote)


TITLE_PARTS = re.compile(r"\s*[|»·•<]\s*|\s+[-–—:]+\s+|:\s+")


def names_cs(s: str) -> bool:
    """Whether an address or title outside the US names computer science itself, not only a field near it."""
    return bool(CS_NAME.search(CS_ABROAD.sub("Computer Science", s.replace("-", " "))))


# "for students who want to study the Master of Science in Public Policy": an award for one program
ONE_DEGREE = re.compile(r"\bstudy(?:ing)? the (?:master(?:['’]s)?(?: of (?:science|arts))?|msc|ma)(?: program(?:me)?)? in ([^.;,]{3,60})", re.I)


def for_other_degree(quote: str) -> bool:
    """Outside the US: an award whose page says it is for a master's in another field."""
    m = ONE_DEGREE.search(quote)
    return bool(m) and not names_cs(m[1]) and not NEIGHBOUR.search(m[1])


# .../masters/chemistry, .../msc-programmes/msc-nanoscience: one program's own page, not a page for them all
ONE_PROGRAM = re.compile(r"/[\w-]*(?:programmes|programs|masters)/([^/?#]+)", re.I)
FOR_ALL = re.compile(r"admission|appl(?:y|ic)|tuition|fees?\b|scholarship|deadline|requirement|language|financ|general|webinar|contact", re.I)


def other_program(url: str, listed: list[str] = ()) -> bool:
    """Outside the US: the address is one program's own page, which neither names computer science nor is a
    program of the listed pages (a university whose only master's in the field is in artificial intelligence)."""
    names = ONE_PROGRAM.findall(urlsplit(url).path)
    ours = {n for u in listed for n in ONE_PROGRAM.findall(urlsplit(u).path)}
    return bool(names) and names[-1] not in ours and not FOR_ALL.search(names[-1]) and not names_cs(names[-1]) and not re.search(r"\bm?-?cs\b", names[-1], re.I)


def page_subject(url: str, title: str | None, abroad: bool = False) -> str | None:
    """'cs', 'other' (another field, a certificate, minor or undergraduate page), or None when nothing says.
    The title's first part that names a field decides; a department or site name only does when the address
    doesn't name another field ("Brown CS: Applying" under /degrees/cybersecurity/ is about cybersecurity)."""
    if abroad:
        title = CS_ABROAD.sub("Computer Science", title or "")
        url = CS_ABROAD.sub("computer science", re.sub(r"(?<=[a-z])[-_](?=[a-z])", " ", url))
        if NOT_MASTER.search(url) or NOT_MASTER.search("/" + title.lstrip()):
            return "other"
        title, url = HAS_BACHELOR.sub(" ", title), HAS_BACHELOR.sub(" ", url)
    site_is_cs = False
    for part in TITLE_PARTS.split(title or ""):
        if len(part.split()) > 12:
            continue  # a whole menu in the title
        if NOT_GRAD_DEGREE.search(part):
            return "other"
        if not site_is_cs and degree_field(part) == "other" and not CS_NAME.search(part):
            return "other"
        org, other = ORG.search(part), OTHER_FIELD.search(part)
        if CS_NAME.search(part) or CS_WEAK.search(part) and (org or not other):
            if DEGREE.search(part) and not org:
                return "cs"
            site_is_cs = True
        elif other and not site_is_cs:
            return "other"
    u = urlsplit(url)
    folders = [re.sub(r"[-_+]+", " ", re.sub(r"\.\w+$", "", s)) for s in unquote(u.path).split("/") if s]
    if any(re.search(r"\bcertificates\b", f, re.I) for f in folders):
        return "other"
    for part in [*reversed(folders), *([] if site_is_cs else [u.hostname or ""])]:  # most specific first
        if NOT_GRAD_DEGREE.search(part):
            return "other"
        if CS_NAME.search(part) or CS_WEAK.search(part):
            return "cs"
        if OTHER_FIELD.search(part):
            return "other"
    return "cs" if site_is_cs or is_cs(u.path + " " + (u.hostname or "")) or CS_WEAK.search(u.query) else None


# The graduate school's own admissions pages: every word of the address is a general one, so a page of the art department
# or the business school never counts. Matched on the letters only, since sites join words ("/graduateadmissions/").
GENERAL_HOST = re.compile(
    r"(?:www|web|graduate|grad|school|schools|studies|division|div|education|admissions?|apply|catalog|catalogue|bulletin|coursecat"
    r"|gsas|gs|ogs|oge|academics|office|of|gp)*", re.I)
GENERAL_PATH = re.compile(
    r"(?:graduates?|grad|gsas|dgs|schools?|studies|divisions?|education|admissions?|admitted|aid|financial|apply|applying|applicants?|applications?"
    r"|academics?|catalog|prospective|future|new|first|time|students?|international|domestic|doctoral|doctorate|phd|masters?|degrees?"
    r"|programs?|how|to|do|i|the|and|of|for|a|as|your|complete|online|process|procedures?|requirements?|materials|documents|required"
    r"|check|lists?|steps?|instructions?|faqs?|frequently|asked|questions|information|info|general|overview|policies|deadlines?"
    r"|index|home|default|html?|php|aspx?|cfm|jsp|shtml|www|en)*", re.I)
OTHER_UNIT = re.compile(r"\b(?:department|college|school|program|center|institute|office) (?:of|for|in) (?!the graduate|graduate|admission|professional|advanced)", re.I)


def is_university_wide(url: str, title: str | None) -> bool:
    """The graduate school's general admissions page, whose rules hold for every graduate program of the university."""
    u = urlsplit(url)
    labels = (u.hostname or "").split(".")
    host = re.sub(r"[^a-z]", "", "".join(labels[:-domain_labels(u.hostname or "")]).lower())
    path = re.sub(r"[^a-z]", "", unquote(u.path).lower())
    return bool(not u.query and GENERAL_HOST.fullmatch(host) and GENERAL_PATH.fullmatch(path)
                and re.search(r"(?<!under)grad|doctora|phd|master", f"{url} {title or ''}", re.I)
                and re.search(r"admission|appl(?:y|ic)|requirement|check-?list|prospective|future", f"{u.path} {title or ''}", re.I)
                and not OTHER_UNIT.search(title or "") and page_subject(url, title) is None)


CS_DEPARTMENT_TITLE = re.compile(r"(?<!engineering and )(?<!engineering & )(?:" + CS_NAME.pattern + ")", re.I)
CS_DEPARTMENT_FOLDER = re.compile(r"/(?:(?:department|school|dept)[-_]of[-_])?(?:computer[-_]?science|cs|cse|eecs)(?![a-z0-9])", re.I)


def in_cs_department(url: str, title: str | None) -> bool:
    """The CS department's own page on one topic, e.g. its cybersecurity faculty: wrong for the CS degree's
    deadlines, right for its professors. A "College of Engineering and Computer Science" isn't a CS department."""
    return bool(CS_DEPARTMENT_TITLE.search(title or "") or CS_DEPARTMENT_FOLDER.search(urlsplit(url).path))
