"""Main text of a page: what a claim can be quoted from, without menus, footers and scripts (E1-04.03)."""

import hashlib

from parsel import Selector

NOISE = "script, style, noscript, svg, nav, header, footer, aside, form, iframe, template, [role=navigation], [role=banner], [role=contentinfo], [aria-hidden=true]"


def content(html: str, unclosed_menus: bool = False) -> Selector:
    """The part of the page that main_text reads. unclosed_menus: some sites forget to close their menu, so the main part
    ends up inside it (utwente.nl); such a menu is not dropped."""
    sel = Selector(text=html)
    for node in sel.css(NOISE):
        if unclosed_menus and node.css("main, [role=main]"):
            continue
        node.drop()
    root = sel.css("main, [role=main], article")
    return root[0] if root else (sel.css("body") or [sel])[0]


def main_text(html: str, unclosed_menus: bool = False) -> str:
    root = content(html, unclosed_menus)
    return " ".join(" ".join(root.xpath(".//text()").getall()).split())


def fingerprint(text: str) -> str:
    """Content fingerprint; case and spacing changes are not changes."""
    return hashlib.sha256(" ".join(text.lower().split()).encode()).hexdigest()
