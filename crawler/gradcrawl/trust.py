"""E1-02 trust boundaries: every request and response passes through TrustMiddleware.

A request is refused (IgnoreRequest, reason starting "trust:") unless it is HTTPS, on an approved host,
inside an approved scope prefix (or the host's robots.txt / a sitemap), and the host resolves only to
public addresses. Redirects are new requests, so they are checked again. Each host has a per-run request
budget. The per-host interval is Scrapy's own per-slot delay, which waits without holding up other hosts;
startup refuses settings that would let it drop below TRUST_MIN_INTERVAL. Responses that are not
text/HTML/XML are dropped.
"""

import ipaddress
import socket
from functools import lru_cache
from urllib.parse import urlsplit

from scrapy.exceptions import IgnoreRequest

ALLOWED_TYPES = ("text/html", "application/xhtml+xml", "text/plain", "application/xml", "text/xml",
                 "application/rss+xml", "application/gzip", "application/x-gzip")


class BudgetExceeded(Exception):
    pass


class HostBudget:
    """Per-host request budget for one run."""

    def __init__(self, max_requests: int):
        if max_requests < 1:
            raise ValueError("TRUST_MAX_REQUESTS_PER_HOST must be >= 1")
        self.max_requests = max_requests
        self._count: dict[str, int] = {}

    def take(self, host: str) -> None:
        if self._count.get(host, 0) >= self.max_requests:
            raise BudgetExceeded(host)
        self._count[host] = self._count.get(host, 0) + 1


def check_rate_settings(s) -> None:
    """The per-host floor: one request at a time per host, a fixed delay of at least TRUST_MIN_INTERVAL.
    Scrapy randomizes delays to 0.5–1.5× by default, which would undercut a site's Crawl-delay."""
    floor = s.getfloat("TRUST_MIN_INTERVAL")
    if floor < 0:
        raise ValueError("TRUST_MIN_INTERVAL must be >= 0")
    if s.getfloat("DOWNLOAD_DELAY") < floor:
        raise ValueError(f"DOWNLOAD_DELAY must be at least TRUST_MIN_INTERVAL ({floor} s)")
    if floor and s.getbool("RANDOMIZE_DOWNLOAD_DELAY"):
        raise ValueError("RANDOMIZE_DOWNLOAD_DELAY must be False so the delay never drops below the floor")
    if s.getint("CONCURRENT_REQUESTS_PER_DOMAIN") != 1:
        raise ValueError("CONCURRENT_REQUESTS_PER_DOMAIN must be 1")


@lru_cache(maxsize=256)
def public_host(host: str) -> bool:
    """True only if the host is, or resolves only to, globally routable addresses."""
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        pass
    try:
        # shortcut: blocking DNS lookup on the reactor thread, cached per host; fine at 1 request/10 s per host.
        addrs = {ai[4][0] for ai in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
    except OSError:
        return False
    return bool(addrs) and all(ipaddress.ip_address(a.split("%")[0]).is_global for a in addrs)


def check_request(url: str, seeds, sitemap: bool = False, is_public=public_host) -> str | None:
    """Why this URL may not be fetched, or None if it may."""
    p = urlsplit(url)
    if p.scheme != "https":
        return "trust: not HTTPS"
    host = p.hostname or ""
    if not seeds.host_allowed(host):
        return "trust: unapproved host"
    if not (seeds.dept_for(url) or p.path == "/robots.txt" or sitemap):
        return "trust: outside approved scope"
    if not is_public(host):
        return "trust: non-public address"
    return None


def check_response(url: str, status: int, content_type: str) -> str | None:
    ctype = content_type.split(";")[0].strip().lower()
    if status != 200 or ctype.startswith(ALLOWED_TYPES):
        return None
    if ctype == "application/octet-stream" and url.endswith(".xml.gz"):
        return None  # gzipped sitemaps are often served without a proper type
    return f"trust: unsupported media {ctype or '(none)'}"


class TrustMiddleware:
    def __init__(self, crawler):
        self.crawler = crawler
        s = crawler.settings
        check_rate_settings(s)
        self.budget = HostBudget(s.getint("TRUST_MAX_REQUESTS_PER_HOST"))
        self.is_public = public_host

    @classmethod
    def from_crawler(cls, crawler):
        return cls(crawler)

    def process_request(self, request):
        reason = check_request(request.url, self.crawler.spider.seeds, sitemap=bool(request.meta.get("sitemap")),
                               is_public=self.is_public)
        if reason:
            raise IgnoreRequest(reason)
        try:
            self.budget.take(urlsplit(request.url).hostname)
        except BudgetExceeded:
            raise IgnoreRequest("trust: host request budget reached") from None

    def process_response(self, request, response):
        ctype = response.headers.get(b"Content-Type", b"").decode("latin-1")
        reason = check_response(response.url, response.status, ctype)
        if reason:
            raise IgnoreRequest(reason)
        return response
