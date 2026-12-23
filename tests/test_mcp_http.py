"""The agent tool server over HTTP (/mcp on the hosted app): every request stands alone, carries its own
agent token, and reaches only that agent's firm. Driven in-process; made-up data only."""
import json
import threading

import pytest
from starlette.testclient import TestClient

from ledger import agents, db, queries, server
from ledger.__main__ import main
from ledger.web import auth, mcp_http
from ledger.web.app import create_app
from test_signin import SITE, audit_rows, settings, sign_in, site  # noqa: F401  (site is a fixture)

ACCEPT = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
VERSION = "2025-06-18"
CHALLENGE = f'Bearer resource_metadata="{SITE}/.well-known/oauth-protected-resource/mcp"'
INITIALIZE = {"protocolVersion": VERSION, "capabilities": {}, "clientInfo": {"name": "made-up-client", "version": "1"}}


@pytest.fixture
def door(conn, site):  # noqa: F811
    """The hosted app with one agent in each firm."""
    for f in (site["a"], site["b"]):
        f["agent"] = f"bot-{f['label']}"
        f["agent_token"] = agents.create(conn, f["firm"], f["agent"])[1]
    return site["browser"]


def bearer(token: str, **more) -> dict:
    return {**ACCEPT, "authorization": f"Bearer {token}", **more}


def rpc(http, token, method, params=None, n=[0], **headers):
    """One JSON-RPC request in one HTTP request. Returns the HTTP response."""
    n[0] += 1
    body = {"jsonrpc": "2.0", "id": n[0], "method": method}
    if params is not None:
        body["params"] = params
    return http.post(auth.MCP_PATH, headers=bearer(token, **{"mcp-protocol-version": VERSION, **headers}), json=body)


def call(http, token, tool, /, **arguments):
    """(is_error, payload) of one tool call."""
    r = rpc(http, token, "tools/call", {"name": tool, "arguments": arguments})
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    if result.get("isError"):
        return True, result["content"][0]["text"]
    sc = result.get("structuredContent")
    return False, (sc["result"] if sc and set(sc) == {"result"} else sc or json.loads(result["content"][0]["text"]))


def writes(conn, f) -> int:
    return conn.execute("select count(*) from audit_event where firm_id = %s and book_id is not null", (f["firm"],)).fetchone()[0]


def test_the_door_is_not_there_unless_the_setting_opens_it(conn, site, door):  # noqa: F811
    a = site["a"]
    assert auth.Settings.from_env({}).mcp_http is False
    for off in (settings(mcp_http=False), ):
        http = TestClient(create_app(settings=off, http=site["neon"].client()), base_url=SITE, follow_redirects=False)
        r = http.post(auth.MCP_PATH, headers=bearer(a["agent_token"]), json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert r.status_code in (401, 404) and "result" not in r.text           # no door: the sign-in guard or no route at all
        assert http.get(auth.MCP_PATH).status_code in (303, 401, 404)
    # Local mode (no sign-in) has no door either, and asking for one there refuses to start.
    local = TestClient(create_app(conn, firm=a["firm_name"]), base_url="http://127.0.0.1:8765")
    assert local.post(auth.MCP_PATH, headers=bearer(a["agent_token"]), json={}).status_code in (403, 404, 405)
    with pytest.raises(auth.ConfigError, match="LEDGER_MCP_HTTP=1 needs sign-in"):
        auth.Settings.from_env({"LEDGER_MCP_HTTP": "1"})


def test_no_token_a_bad_token_and_a_revoked_token_get_401_and_nothing_else(conn, site, door):  # noqa: F811
    a = site["a"]
    good = a["agent_token"]
    assert good.startswith(agents.TOKEN_PREFIX)
    assert conn.execute("select count(*) from agent_token where token_hash = %s", (good,)).fetchone()[0] == 0     # only a hash is kept
    before = db.activity()
    no_query = [{}, {"authorization": ""}, {"authorization": good}, {"authorization": f"Basic {good}"}, {"authorization": "Bearer "},
                {"authorization": "Bearer not-an-agent-token"}, {"authorization": "Bearer " + agents.TOKEN_PREFIX + "x" * 300}]
    for headers in no_query:
        for send in (door.post, door.get, door.delete):
            r = send(auth.MCP_PATH, headers={**ACCEPT, **headers})
            assert r.status_code == 401 and r.headers["www-authenticate"] == CHALLENGE and r.content == b"", headers
    assert db.activity() == before              # none of those asked the database anything
    unknown = door.post(auth.MCP_PATH, headers=bearer(agents.TOKEN_PREFIX + "y" * 43), json={})
    assert unknown.status_code == 401 and unknown.headers["www-authenticate"] == CHALLENGE and unknown.content == b""

    # A staff member's session is not a way in: the door never reads the cookie or the page's write token.
    ok = sign_in(site, "a")
    assert door.get("/api/books").status_code == 200                    # the cookie is a real session
    assert rpc(door, "", "tools/list").status_code == 401
    assert door.post(auth.MCP_PATH, headers={**ACCEPT, **ok}, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 401
    door.cookies.clear()

    # Revoked between two calls: the second is refused, whatever copy of the app took the first.
    assert call(door, good, "whoami")[1]["agent"] == "bot-Avocet"
    agents.revoke(conn, a["firm"], a["agent"])
    gone = rpc(door, good, "tools/call", {"name": "whoami", "arguments": {}})
    assert gone.status_code == 401 and gone.content == b"" and gone.headers["www-authenticate"] == CHALLENGE
    assert rpc(door, good, "tools/list").status_code == 401 and rpc(door, good, "initialize", INITIALIZE).status_code == 401
    assert call(door, site["b"]["agent_token"], "whoami")[1]["agent"] == "bot-Bittern"       # the other firm's agent is untouched
    assert [r["after"]["name"] for r in audit_rows(conn, a["firm"], "agent.created")] == ["bot-Avocet"]
    assert len(audit_rows(conn, a["firm"], "agent.revoked")) == 1


def test_an_agent_initializes_lists_reads_tries_and_writes(conn, site, door):  # noqa: F811
    a = site["a"]
    token = a["agent_token"]
    hello = rpc(door, token, "initialize", INITIALIZE)
    assert hello.status_code == 200 and hello.headers["content-type"].startswith("application/json")
    assert hello.json()["result"]["serverInfo"]["name"] and "mcp-session-id" not in hello.headers       # no session is kept
    assert hello.headers["cache-control"] == "no-store"
    assert rpc(door, token, "notifications/initialized").status_code in (200, 202)
    tools = {t["name"] for t in rpc(door, token, "tools/list").json()["result"]["tools"]}
    assert {"whoami", "list_books", "post_entry", "void_entry", "trial_balance", "import_bank_rows", "start_reconciliation"} <= tools

    me = call(door, token, "whoami")[1]
    actor = conn.execute("select id, kind, name from actor where id = %s", (me["agent_id"],)).fetchone()
    assert me["firm"] == a["firm_name"] and me["firm_id"] == str(a["firm"]) and me["agent"] == "bot-Avocet"
    assert (actor[1], actor[2]) == ("agent", "bot-Avocet")
    assert [b["name"] for b in call(door, token, "list_books")[1]] == [a["book_name"]]
    assert {x["number"]: x["balance_cents"] for x in call(door, token, "find_accounts", book=a["book"], as_of="2026-12-31")[1]}["1000"] == 430_000

    # A dry run by default: the whole write runs and is rolled back.
    before = writes(conn, a)
    lines = [{"account": "6200", "debit": "55.00", "description": "Storage unit"}, {"account": "1000", "credit": "55.00"}]
    dry = call(door, token, "post_entry", book=a["book"], date="2026-03-03", lines=lines)[1]
    assert dry["dry_run"] is True and dry["saved"] is False and writes(conn, a) == before
    saved = call(door, token, "post_entry", book=a["book"], date="2026-03-03", lines=lines, memo="Storage", dry_run=False)[1]
    assert saved["saved"] is True and writes(conn, a) == before + 1
    # Recorded under the agent's own actor, as arriving by the tool server.
    row = conn.execute("select e.actor_id, e.via, e.action, e.table_name from audit_event e where e.firm_id = %s and e.book_id is not null "
                       "order by e.id desc limit 1", (a["firm"],)).fetchone()
    assert (str(row[0]), row[1], row[2], row[3]) == (me["agent_id"], "mcp", "post", "entry")
    # A refusal by a command or a database rule comes back as the tool's error, in words; nothing is saved.
    err, said = call(door, token, "post_entry", book=a["book"], date="2026-03-04", dry_run=False,
                     lines=[{"account": "6200", "debit": "1.00"}, {"account": "1000", "credit": "2.00"}])
    assert err and said and writes(conn, a) == before + 1
    # Statement lines read some other way go in as rows; reading a file on the server's machine does not.
    rows = [{"date": "2026-03-05", "amount": "-12.34", "description": "MADE UP HARDWARE"}]
    assert call(door, token, "import_bank_rows", book=a["book"], account="1000", rows=rows, source="made-up statement")[1]["dry_run"] is True
    err, said = call(door, token, "import_bank_file", book=a["book"], account="1000", path="C:/made-up/statement.csv")
    assert err and "not offered over HTTP" in said
    # The statement package comes back as a one-time link instead of a file on the server (tests/test_download_link.py).
    err, made = call(door, token, "statement_package", book=a["book"], month="2026-02")
    assert not err and made["download_url"].startswith(SITE + "/download/rbd_") and "path" not in made
    with db.pooled() as c:          # the tool calls gave their connections back clean
        assert c.autocommit and c.info.transaction_status == c.info.transaction_status.IDLE
    assert db.pool().get_stats().get("requests_waiting", 0) == 0 and server._caller.get() is None


def test_a_crash_tells_the_agent_nothing(conn, site, door, monkeypatch):  # noqa: F811
    a = site["a"]

    def broken(c, firm_id, text=""):
        raise RuntimeError(f"made-up failure with a secret detail in firm {firm_id}")
    monkeypatch.setattr(queries, "list_books", broken)
    err, said = call(door, a["agent_token"], "list_books")
    assert err and said.endswith(server.SERVER_FAILED) and "secret detail" not in said and "RuntimeError" not in said
    monkeypatch.undo()
    assert [b["name"] for b in call(door, a["agent_token"], "list_books")[1]] == [a["book_name"]]      # and the next call is fine


def test_on_a_function_host_a_tool_without_a_caller_is_refused(conn, site, door, monkeypatch):  # noqa: F811
    """Over stdio a tool acts as the process's own firm (LEDGER_FIRM, or the only firm there is) on its own
    connection, with no token. That must never be what a hosted request falls back to: on a function host a
    tool call that somehow arrives without its caller is refused before it reads anything."""
    a = site["a"]
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("LEDGER_FIRM", a["firm_name"])
    monkeypatch.setattr(server, "_state", {})
    monkeypatch.setattr(db, "connect", lambda: pytest.fail("a hosted tool call opened the process's own connection"))
    assert server._caller.get() is None
    for tool, args in ((server.whoami, ()), (server.list_books, ()), (server.book_summary, (a["book"],)), (server.get_entry, (a["book"], a["entries"][0]))):
        with pytest.raises(server.ToolError, match="over HTTP only"):
            tool(*args)
    assert server._state == {}
    # With its caller (a token), the same host answers as before.
    assert [b["name"] for b in call(door, a["agent_token"], "list_books")[1]] == [a["book_name"]]
    err, said = call(door, a["agent_token"], "whoami")
    assert not err and said["firm"] == a["firm_name"] and said["agent"] == a["agent"]


def test_two_agents_of_two_firms_at_once_never_meet(conn, site, door, monkeypatch):  # noqa: F811
    a, b = site["a"], site["b"]
    # First, on purpose: agent A's read is held in the middle while agent B's whole call runs in the same
    # process, then A's is let go. Each must still get its own firm's rows.
    inside, release, real = threading.Event(), threading.Event(), queries.list_books

    def held(c, firm_id, text=""):
        if str(firm_id) == str(a["firm"]) and not inside.is_set():
            inside.set()
            assert release.wait(20)
        return real(c, firm_id, text)
    monkeypatch.setattr(queries, "list_books", held)
    got = {}
    other_browser = site["new_browser"]()
    first = threading.Thread(target=lambda: got.update(a=call(other_browser, a["agent_token"], "list_books")))
    first.start()
    assert inside.wait(20)
    theirs = call(door, b["agent_token"], "list_books")[1]
    me = call(door, b["agent_token"], "whoami")[1]
    release.set()
    first.join(30)
    assert [x["name"] for x in theirs] == [b["book_name"]] and me["firm_id"] == str(b["firm"])
    assert [x["name"] for x in got["a"][1]] == [a["book_name"]]
    monkeypatch.setattr(queries, "list_books", real)

    # Then by weight of numbers: both agents hammer the same process from several threads. Each also asks
    # for the other firm's book by id and by name, and tries a write there.
    wrong, done = [], []

    def hammer(f, other):
        http = site["new_browser"]()
        for i in range(8):
            try:
                who = call(http, f["agent_token"], "whoami")[1]
                found = call(http, f["agent_token"], "list_books")[1]
                by_id = call(http, f["agent_token"], "book_summary", book=other["book"])
                by_name = call(http, f["agent_token"], "find_accounts", book=other["book_name"])
                entry = call(http, f["agent_token"], "get_entry", book=f["book"], entry=other["entries"][0])
                write = call(http, f["agent_token"], "post_entry", book=other["book"], date="2026-04-01", dry_run=False,
                             lines=[{"account": "6200", "debit": "9.00"}, {"account": "1000", "credit": "9.00"}])
                dry = call(http, f["agent_token"], "add_account", book=f["book"], name=f"Trial {i}", type="Expense")[1]
                seen = json.dumps([who, found, by_id, by_name, entry, write, dry])
                if who["firm_id"] != str(f["firm"]) or [x["name"] for x in found] != [f["book_name"]] or not (by_id[0] and by_name[0] and entry[0] and write[0]) \
                        or other["tag"] in seen.replace(other["book"], "").replace(other["book_name"], "").replace(other["entries"][0], "") \
                        or dry["saved"] is not False:
                    wrong.append((f["label"], seen))
            except Exception as e:      # noqa: BLE001
                wrong.append((f["label"], repr(e)))
        done.append(f["label"])
    before = writes(conn, a), writes(conn, b)
    threads = [threading.Thread(target=hammer, args=pair) for pair in ((a, b), (b, a), (a, b), (b, a))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    assert not wrong, wrong[:2]
    assert sorted(done) == ["Avocet", "Avocet", "Bittern", "Bittern"]
    assert (writes(conn, a), writes(conn, b)) == before          # the dry runs and the refused writes saved nothing in either firm
    assert server._caller.get() is None                          # nothing of any request is left behind


def test_a_web_page_cannot_drive_the_door(conn, site, door):  # noqa: F811
    token = site["a"]["agent_token"]
    for origin in ("https://elsewhere.invalid", "null", SITE.replace("https", "http"), SITE + ".elsewhere.invalid"):
        r = rpc(door, token, "tools/list", origin=origin)
        assert r.status_code == 403 and "for agents" in r.json()["error"], origin
    assert rpc(door, token, "tools/list", origin=SITE).status_code == 200         # this site's own origin is not another site
    # Only POST: there is no stream to listen on and no session to delete.
    for send in (door.get, door.delete):
        r = send(auth.MCP_PATH, headers=bearer(token))
        assert r.status_code == 405 and r.headers["allow"] == "POST"
    # Another host name does not reach the door at all.
    assert door.post(auth.MCP_PATH, headers=bearer(token, host="elsewhere.invalid"), json={}).status_code == 403


def test_a_body_over_the_cap_is_refused(conn, site, door):  # noqa: F811
    token = site["a"]["agent_token"]
    big = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_books", "arguments": {"text": "x" * (mcp_http.MAX_BODY_BYTES + 1)}}}
    r = door.post(auth.MCP_PATH, headers=bearer(token), json=big)
    assert r.status_code == 413 and "result" not in r.text
    assert call(door, token, "list_books")[0] is False


def test_bad_tokens_from_one_address_are_cut_off(conn, site, door):  # noqa: F811
    a = site["a"]
    wrong = agents.TOKEN_PREFIX + "z" * 43
    for _ in range(mcp_http.FAILED_LIMIT):
        assert rpc(door, wrong, "tools/list").status_code == 401
    cut = rpc(door, wrong, "tools/list")
    assert cut.status_code == 429 and cut.headers["retry-after"] and "result" not in cut.text
    assert rpc(door, a["agent_token"], "tools/list").status_code == 429            # that address is turned away unread, right token or wrong
    conn.execute("delete from signin_rate")
    assert rpc(door, a["agent_token"], "tools/list").status_code == 200
    # The count is of bad tokens only: good calls never add to it.
    for _ in range(3):
        call(door, a["agent_token"], "whoami")
    assert conn.execute("select count(*) from signin_rate where kind = 'mcp_failed'").fetchone()[0] == 0


def test_agent_command(conn, site, tmp_path, capsys):  # noqa: F811
    a = site["a"]
    firm = ["--firm", a["firm_name"]]
    assert main(["agent", "create", *firm, "--name", "close-bot"]) == 0
    out = capsys.readouterr().out
    shown = out.strip().splitlines()[-1]
    assert "shown this once" in out and shown.startswith(agents.TOKEN_PREFIX)
    assert call(site["browser"], shown, "whoami")[1] == {**call(site["browser"], shown, "whoami")[1], "firm": a["firm_name"], "agent": "close-bot"}
    # Into a new file instead: the token is not printed at all.
    where = tmp_path / "token.txt"
    assert main(["agent", "create", *firm, "--name", "file-bot", "--token-file", str(where)]) == 0
    out = capsys.readouterr().out
    kept = where.read_text(encoding="ascii")
    assert kept.startswith(agents.TOKEN_PREFIX) and kept not in out and agents.TOKEN_PREFIX not in out
    assert call(site["browser"], kept, "whoami")[1]["agent"] == "file-bot"
    # Refused, and no agent made: an existing file, a place inside a code repository, a folder that is not there, a name twice.
    made = conn.execute("select count(*) from agent_token").fetchone()[0]
    for args, says in ((["--name", "x-bot", "--token-file", str(where)], "already exists"),
                       (["--name", "x-bot", "--token-file", str(db.ROOT / "made-up-token.txt")], "a code repository"),
                       (["--name", "x-bot", "--token-file", str(tmp_path / "nowhere" / "t.txt")], "is not a folder that exists"),
                       (["--name", "close-bot"], "already an agent called")):
        assert main(["agent", "create", *firm, *args]) == 1 and says in capsys.readouterr().out, args
    assert conn.execute("select count(*) from agent_token").fetchone()[0] == made and not (db.ROOT / "made-up-token.txt").exists()
    assert main(["agent", "list", *firm]) == 0
    listed = capsys.readouterr().out
    assert "close-bot: live" in listed and "file-bot: live" in listed and agents.TOKEN_PREFIX not in listed
    assert main(["agent", "revoke", *firm, "--name", "close-bot"]) == 0 and "stopped working" in capsys.readouterr().out
    assert rpc(site["browser"], shown, "tools/list").status_code == 401
    assert main(["agent", "revoke", *firm, "--name", "close-bot"]) == 1 and "already revoked" in capsys.readouterr().out
    assert main(["agent", "list", *firm]) == 0 and "close-bot: revoked" in capsys.readouterr().out
    assert main(["agent", "list", "--firm", "No Such Firm"]) == 1 and "no firm called" in capsys.readouterr().out
