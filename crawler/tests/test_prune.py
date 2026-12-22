"""Only current data is kept: a changed page's old facts go, an unchanged page's stay."""

from gradcrawl.manifest import connect
from gradcrawl.prune import run

T = "2026-12-22T00:00:00+00:00"


def add(conn, url, version, status="verified", reviewer=None, program="p"):
    conn.execute("insert into claims (program_id, url, content_hash, kind, subject, field, value, value_raw, status, source,"
                 " created_at, reviewer) values (?, ?, ?, 'program', 'phd', 'gre', 'no', 'no', ?, 'gemini', ?, ?)",
                 (program, url, version, status, T, reviewer))
    conn.execute("insert or ignore into extract_queue values (?, ?, ?, ?, ?)", (url, version, program, T, T))


def test_keeps_only_current_data(tmp_path):
    conn = connect(tmp_path / "m.db")
    for program, url, version in (("p", "same", "v1"), ("p", "changed", "v2"), ("q", "changed", "v1"), ("p", "unfetched", None)):
        conn.execute("insert into pages (program_id, url, tags, first_seen, last_seen, content_hash) values (?, ?, '', ?, ?, ?)",
                     (program, url, T, T, version))
    add(conn, "same", "v1")
    add(conn, "same", "v1", "rejected")                # about the current text, so it is current data
    add(conn, "changed", "v0", "superseded")
    add(conn, "changed", "v0", "rejected")
    add(conn, "changed", "v0", "rejected", "Ayon")     # a person decided this one
    add(conn, "changed", "v1", "superseded")           # still current for program q, not for p
    add(conn, "changed", "v1", program="q")
    add(conn, "changed", "v2")
    conn.commit()

    assert run(conn) == {"claims": 3, "queue": 1}
    left = [tuple(r) for r in conn.execute("select program_id, url, content_hash, status from claims order by id")]
    assert left == [("p", "same", "v1", "verified"), ("p", "same", "v1", "rejected"), ("p", "changed", "v0", "rejected"),
                    ("q", "changed", "v1", "verified"), ("p", "changed", "v2", "verified")]
    assert [tuple(r) for r in conn.execute("select url, content_hash from extract_queue order by 1, 2")] == [
        ("changed", "v1"), ("changed", "v2"), ("same", "v1")]
    assert conn.execute("select count(*) from pages").fetchone()[0] == 4
    assert run(conn) == {"claims": 0, "queue": 0}
