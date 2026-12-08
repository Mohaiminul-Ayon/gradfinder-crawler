"""Main text of a page: what a claim can be quoted from, without menus, footers and scripts (E1-04.03)."""

import hashlib

from parsel import Selector

NOISE = "script, style, noscript, svg, nav, header, footer, aside, form, iframe, template, [role=navigation], [role=banner], [role=contentinfo], [aria-hidden=true]"


def main_text(html: str) -> str:
    sel = Selector(text=html)
    for node in sel.css(NOISE):
        node.drop()
    root = sel.css("main, [role=main], article")
    root = root[0] if root else (sel.css("body") or [sel])[0]
    return " ".join(" ".join(root.xpath(".//text()").getall()).split())


def fingerprint(text: str) -> str:
    """Content fingerprint; case and spacing changes are not changes."""
    return hashlib.sha256(" ".join(text.lower().split()).encode()).hexdigest()
