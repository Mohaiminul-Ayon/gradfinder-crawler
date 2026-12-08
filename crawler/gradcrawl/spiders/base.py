"""What every manifest-driven spider shares: seeds and trust policy, the database, and the review table."""

from datetime import datetime, timezone

from scrapy.exceptions import IgnoreRequest

from gradcrawl.credentials import install_redactor
from gradcrawl.manifest import connect, load_seeds


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ManifestMixin:
    def init_manifest(self, db: str, programs: str | None = None) -> None:
        self.only = set(programs.split(",")) if programs else None  # -a programs=id1,id2 crawls just those
        self.seeds = load_seeds(db, self.only)  # invalid manifest or policy raises here, before any request
        self.conn = connect(db)
        self.reviewed: set[tuple[str, str, str]] = set()
        install_redactor()

    def review(self, program: str, url: str, reason: str, parent: str | None = None) -> None:
        t = now()
        with self.conn:
            self.conn.execute(
                "insert into review (program_id, url, reason, parent, first_seen, last_seen) values (?, ?, ?, ?, ?, ?)"
                " on conflict (program_id, url, reason) do update set last_seen = excluded.last_seen",
                (program, url, reason, parent, t, t),
            )
        self.reviewed.add((program, url, reason))

    def review_refusal(self, failure) -> bool:
        """Record trust and robots.txt refusals; True if the failure was one of them."""
        if not failure.check(IgnoreRequest):
            return False
        reason, request = str(failure.value), failure.request
        if reason.startswith("trust:") or reason == "Forbidden by robots.txt":
            program = request.meta.get("program") or self.seeds.dept_for(request.url) or "-"
            self.review(program, request.url, reason, parent=request.meta.get("parent"))
        return True
