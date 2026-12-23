"""statement_package over HTTP: the PDF comes back as a one-time download link (ledger/downloads.py), good once,
for a few minutes, for whoever holds it and no one else's firm. Made-up data only."""
from starlette.testclient import TestClient

from ledger import downloads, server
from test_mcp_http import call, door  # noqa: F401  (door is a fixture)
from test_signin import SITE, audit_rows, site  # noqa: F401  (site is a fixture)


def link_path(made: dict) -> str:
    assert made["download_url"].startswith(SITE + downloads.PATH)
    return made["download_url"][len(SITE):]


def stored(conn) -> int:
    return conn.execute("select count(*) from download_link").fetchone()[0]


def test_the_package_comes_back_as_a_link_that_works_once(conn, site, door):  # noqa: F811
    a = site["a"]
    err, made = call(door, a["agent_token"], "statement_package", book=a["book"], month="2026-02")
    assert not err, made
    assert made["filename"] == f"{a['book_name']} 2026-02 statements.pdf" and made["pages"] >= 3 and made["bytes"] > 1000
    assert "path" not in made and "not_reconciled_through_month_end" in made and made["expires_at"]
    token = link_path(made).rsplit("/", 1)[1]
    assert conn.execute("select count(*) from download_link where token_hash = %s", (token,)).fetchone()[0] == 0   # only a hash is kept

    # A fresh program with no cookie and no token: the link is the key.
    stranger = TestClient(site["app"], base_url=SITE, follow_redirects=False)
    assert stranger.head(link_path(made)).status_code == 200            # looking does not spend it
    r = stranger.get(link_path(made))
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf" and r.content.startswith(b"%PDF")
    assert len(r.content) == made["bytes"]
    assert r.headers["content-disposition"] == f'attachment; filename="{made["filename"]}"'
    assert "no-store" in r.headers["cache-control"] and "set-cookie" not in r.headers

    # Spent: a second fetch, and a look, get the same 404 as a link that never was.
    for path in (link_path(made), downloads.PATH + "rbd_made-up-token", downloads.PATH + "not-a-token"):
        again = stranger.get(path)
        assert again.status_code == 404 and "expired or was already used" in again.text and b"%PDF" not in again.content
        assert stranger.head(path).status_code == 404

    # The download is in the audit trail as the agent, arriving by the link; the file is gone from the database.
    rows = audit_rows(conn, a["firm"], "downloaded")
    assert len(rows) == 1 and rows[0]["name"] == a["agent"] and rows[0]["via"] == "mcp (link)"
    assert rows[0]["after"]["filename"] == made["filename"]
    assert conn.execute("select count(*) from download_link where firm_id = %s", (a["firm"],)).fetchone()[0] == 0


def test_an_expired_link_gives_nothing_and_is_swept(conn, site, door):  # noqa: F811
    a, b = site["a"], site["b"]
    made = call(door, a["agent_token"], "statement_package", book=a["book"], month="2026-02")[1]
    conn.execute("update download_link set expires_at = now() - interval '1 minute' where firm_id = %s", (a["firm"],))
    stranger = TestClient(site["app"], base_url=SITE, follow_redirects=False)
    assert stranger.head(link_path(made)).status_code == 404
    assert stranger.get(link_path(made)).status_code == 404 and not audit_rows(conn, a["firm"], "downloaded")

    # A link that nobody fetched is swept when the next one is made, whoever makes it.
    made = call(door, a["agent_token"], "statement_package", book=a["book"], month="2026-02")[1]
    conn.execute("update download_link set expires_at = now() - interval '1 minute' where firm_id = %s", (a["firm"],))
    call(door, b["agent_token"], "statement_package", book=b["book"], month="2026-02")
    assert conn.execute("select count(*) from download_link where firm_id = %s", (a["firm"],)).fetchone()[0] == 0
    assert conn.execute("select count(*) from download_link where firm_id = %s", (b["firm"],)).fetchone()[0] == 1


def test_one_firm_cannot_ask_for_another_firms_package(conn, site, door):  # noqa: F811
    a, b = site["a"], site["b"]
    before = stored(conn)
    err, said = call(door, b["agent_token"], "statement_package", book=a["book"], month="2026-02")
    assert err and a["book_name"] not in said and stored(conn) == before


def test_a_refused_package_makes_no_link(conn, site, door):  # noqa: F811
    a = site["a"]
    before = stored(conn)
    err, said = call(door, a["agent_token"], "statement_package", book=a["book"], month="not-a-month")
    assert err and stored(conn) == before


def test_without_the_tool_server_there_is_no_download_route(conn, site):  # noqa: F811
    from ledger.web.app import create_app
    from test_signin import settings
    off = TestClient(create_app(settings=settings(mcp_http=False), http=site["neon"].client()), base_url=SITE, follow_redirects=False)
    assert off.get(downloads.PATH + "rbd_anything").status_code in (303, 401, 404)


def test_over_stdio_the_package_is_still_a_file(conn, firm, tmp_path, monkeypatch):
    """The local tool server (Claude Code on the owner's PC) writes the PDF to a folder, as before; no link."""
    from ledger import commands as cmd
    firm_id, actor = firm
    b = cmd.create_book(conn, firm_id, actor, "Stdio Package Clinic")
    cmd.add_account(conn, firm_id, b, actor, "Checking", "Bank", number="1010")
    cmd.add_account(conn, firm_id, b, actor, "Capital", "Equity", number="3000")
    cmd.post_entry(conn, firm_id, b, actor, "2026-01-02", [{"account": "1010", "debit": "10.00"}, {"account": "3000", "credit": "10.00"}])
    monkeypatch.setattr(server, "_state", {"conn": conn, "who": (firm_id, actor, "Test firm")})
    out = server.statement_package(book="Stdio Package Clinic", month="2026-01", out_dir=str(tmp_path))
    assert "download_url" not in out and (tmp_path / "Stdio Package Clinic 2026-01 statements.pdf").stat().st_size > 1000


def test_filenames_are_safe_for_a_header_and_a_disk():
    assert downloads.safe_filename('Tilde "Ã" / Clinic: 2026-02 statements.pdf') == "Tilde ___ _ Clinic_ 2026-02 statements.pdf"
    assert downloads.safe_filename("") == "download" and downloads.safe_filename("..") == "download"
