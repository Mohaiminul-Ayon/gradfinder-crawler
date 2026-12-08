"""Keyword tagging of candidate pages. Tags only route pages; the verifier decides what they claim."""

import re

TAGS = {
    # "application" alone is too broad ("Computing Applications"); only application requirements/deadlines count.
    "admissions": re.compile(
        r"admission|\bapply\b|how-to-apply|deadline|prospective"
        r"|application[\s_-]*(?:requirements|deadlines?|process|procedures?|materials|instructions)", re.I),
    "funding": re.compile(r"funding|financial|assistantship|fellowship|scholarship|stipend|tuition", re.I),
    "faculty": re.compile(r"faculty|professors", re.I),
    "phd": re.compile(r"\bph\.?\s?d\b|doctoral|doctorate", re.I),
}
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
FACET_QUERY = re.compile(r"(?:^|&)(?:field_[^=&]*|f\[[^=&]*|page|sort\w*|order\w*|filter\w*|keys|search|q|s|query|tag|category)=", re.I)


def is_facet(query: str) -> bool:
    return bool(FACET_QUERY.search(query))


def classify(url: str, text: str = "") -> list[str]:
    return sorted(t for t, rx in TAGS.items() if rx.search(url) or rx.search(text))


def is_hub(url: str, text: str = "") -> bool:
    return bool(HUB.search(url) or HUB.search(text))


def is_skipped(url: str) -> bool:
    return bool(SKIP.search(url))


def is_cs(url: str, text: str = "") -> bool:
    return bool(CS.search(url) or CS.search(text))


def is_nav(url: str, text: str = "") -> bool:
    return bool(NAV.search(url) or NAV.search(text))
