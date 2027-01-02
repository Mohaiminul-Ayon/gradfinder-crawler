"""Program seeds, their trust policy, and URL scope checks."""

import re
from urllib.parse import urlsplit, urlunsplit

REQUIRED = ("id", "institution", "department", "country", "program", "start_urls", "scope", "source")
# Why the crawler may fetch under a prefix: the program's own pages, its department, the whole institution,
# or an approved external scholarship's official pages.
# "institution" covers the university's whole domain (www.x.edu also allows cs.x.edu), so discovery can
# find the department from the homepage; the other purposes are exact URL prefixes.
PURPOSES = ("program", "department", "institution", "scholarship")


# Countries whose universities are registered one level down: u-tokyo.ac.jp, anu.edu.au, tuwien.ac.at
DEEP_SUFFIX = re.compile(r"\.(?:ac|edu|co|or|go|gov|gv|com|org|net|ne)\.[a-z]{2}$")


def domain_labels(host: str) -> int:
    """How many of the host's last labels are the name its owner registered."""
    return 3 if DEEP_SUFFIX.search(host) else 2


def domain_of(host: str) -> str:
    """The university's own domain: under .edu or a country's own ending, the registered name (web.mit.edu -> mit.edu,
    comp.anu.edu.au -> anu.edu.au)."""
    # shortcut: .org, .com and the like just drop a leading "www."; use a public-suffix list if one needs more.
    if re.search(r"\.(?:edu|[a-z]{2})$", host):
        return ".".join(host.split(".")[-domain_labels(host):])
    return host[4:] if host.startswith("www.") else host


def department_sites(start_urls: list[str]) -> list[tuple[str, str]]:
    """(host, folder) of each start page below a site's front page, or on a host of its own: the CS department's
    part of the web. A department on a shared host (www.x.edu/engineering/cs) owns only its folder."""
    sites = []
    for u in start_urls:
        p = urlsplit(u)
        folder = p.path if "." not in p.path.rsplit("/", 1)[-1] else p.path.rsplit("/", 1)[0]
        sites.append(((p.hostname or "").removeprefix("www."), folder.rstrip("/") + "/"))
    return sites


def on_site(url: str, sites: list[tuple[str, str]]) -> bool:
    p = urlsplit(url)
    host = (p.hostname or "").removeprefix("www.")
    return any(host == h and (p.path.rstrip("/") + "/").startswith(folder) for h, folder in sites)


def normalize(url: str) -> str:
    """Drop the fragment and lowercase scheme and host so one page is one URL."""
    p = urlsplit(url.strip())
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path or "/", p.query, ""))


class Seeds:
    """Validated programs. Each scope entry is an approved {prefix, purpose}; nothing outside them is fetched."""

    def __init__(self, depts: list[dict]):
        ids = set()
        for d in depts:
            missing = [k for k in REQUIRED if not d.get(k)]
            if missing:
                raise ValueError(f"seed {d.get('id', '?')}: missing {missing}")
            if d["id"] in ids:
                raise ValueError(f"seed {d['id']}: duplicate id")
            ids.add(d["id"])
            scope = []
            for s in d["scope"]:
                if not isinstance(s, dict) or s.get("purpose") not in PURPOSES or not s.get("prefix"):
                    raise ValueError(f"seed {d['id']}: scope entries need a prefix and a purpose in {PURPOSES}: {s}")
                entry = {"prefix": normalize(s["prefix"]), "purpose": s["purpose"]}
                if entry["purpose"] == "institution":
                    entry["domain"] = domain_of(urlsplit(entry["prefix"]).hostname or "")
                scope.append(entry)
            d["scope"] = scope
            d["start_urls"] = [normalize(u) for u in d["start_urls"]]
            for u in [s["prefix"] for s in scope] + d["start_urls"]:
                if not u.startswith("https://"):
                    raise ValueError(f"seed {d['id']}: not HTTPS: {u}")
            for u in d["start_urls"]:
                host = urlsplit(u).hostname or ""
                if not any(u.startswith(s["prefix"]) or ("domain" in s and (host == s["domain"] or host.endswith("." + s["domain"])))
                           for s in scope):
                    raise ValueError(f"seed {d['id']}: start URL outside scope: {u}")
        self.depts = depts
        self._entries = [(d["id"], s) for d in depts for s in d["scope"]]

    def start_hosts(self) -> set[str]:
        """Hosts named in scope prefixes or start pages; their robots.txt is where sitemaps are found."""
        return ({urlsplit(s["prefix"]).hostname for _, s in self._entries}
                | {urlsplit(u).hostname for d in self.depts for u in d["start_urls"]})

    def allowed_domains(self) -> set[str]:
        """For Scrapy's offsite filter, which also allows subdomains of each entry."""
        return {s.get("domain") or urlsplit(s["prefix"]).hostname for _, s in self._entries}

    def host_allowed(self, host: str | None) -> bool:
        host = (host or "").lower()
        for _, s in self._entries:
            if "domain" in s:
                if host == s["domain"] or host.endswith("." + s["domain"]):
                    return True
            elif host == urlsplit(s["prefix"]).hostname:
                return True
        return False

    def match(self, url: str) -> tuple[str, str] | None:
        """(program id, purpose) covering this URL. Exact prefixes win over whole-institution scope."""
        url = normalize(url)
        host = urlsplit(url).hostname or ""
        for pid, s in self._entries:
            if "domain" not in s and url.startswith(s["prefix"]):
                return pid, s["purpose"]
        for pid, s in self._entries:
            if "domain" in s and url.startswith("https://") and (host == s["domain"] or host.endswith("." + s["domain"])):
                return pid, s["purpose"]
        return None

    def dept_for(self, url: str) -> str | None:
        """The program whose scope covers this URL, or None if it is out of scope."""
        m = self.match(url)
        return m[0] if m else None
