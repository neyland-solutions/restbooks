"""The firm's logo: set, replace and remove it (commands, the web routes, the agent tools), what the session and the
shell show, and what is refused. Made-up images only."""
import base64
import os

import pytest
from starlette.testclient import TestClient

from ledger import commands as cmd, db, queries
from ledger.errors import CommandError
from ledger.web.app import create_app
from test_server import _session

BASE = "http://127.0.0.1:8765"
# A 1x1 PNG and a 1x1 GIF, made up here.
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
GIF = b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
b64 = lambda data: base64.b64encode(data).decode()


def _audit(conn, firm_id):
    return [tuple(r) for r in conn.execute(
        "select action, table_name, book_id, via from audit_event where firm_id = %s and action like 'firm_logo.%%' order by id", (firm_id,))]


def test_set_replace_and_remove(conn, firm):
    firm_id, actor = firm
    assert queries.firm_logo(conn, firm_id) is None
    assert cmd.set_firm_logo(conn, firm_id, actor, b64(PNG), via="web") == {"content_type": "image/png", "size": len(PNG), "replaced": False}
    logo = queries.firm_logo(conn, firm_id, with_data=True)
    assert (logo["content_type"], bytes(logo["data"]), logo["updated_by"]) == ("image/png", PNG, "Test Preparer")

    # a data: URL is taken too; the type comes from the bytes, not from the name it claims
    out = cmd.set_firm_logo(conn, firm_id, actor, "data:image/png;base64," + b64(GIF))
    assert out == {"content_type": "image/gif", "size": len(GIF), "replaced": True}
    assert "data" not in queries.firm_logo(conn, firm_id)

    assert cmd.remove_firm_logo(conn, firm_id, actor, via="web") == {"removed": True}
    assert queries.firm_logo(conn, firm_id) is None
    assert cmd.remove_firm_logo(conn, firm_id, actor) == {"removed": False}      # nothing there: no audit row
    assert _audit(conn, firm_id) == [("firm_logo.set", "firm", None, "web"), ("firm_logo.set", "firm", None, None),
                                     ("firm_logo.remove", "firm", None, "web")]


@pytest.mark.parametrize("data, says", [
    ("", "Pick an image file"),
    ("not base64 at all!", "base64"),
    (b64(b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"), "PNG, JPEG, GIF or WebP"),
    (b64(b"%PDF-1.7 made up"), "PNG, JPEG, GIF or WebP"),
    (b64(PNG + b"\0" * cmd.LOGO_MAX_BYTES), "2 MB at most"),
])
def test_what_is_refused(conn, firm, data, says):
    firm_id, actor = firm
    with pytest.raises(CommandError, match=says):
        cmd.set_firm_logo(conn, firm_id, actor, data)
    assert queries.firm_logo(conn, firm_id) is None and _audit(conn, firm_id) == []


def test_a_logo_up_to_2_mb_is_kept(conn, firm):
    firm_id, actor = firm
    big = PNG + b"\0" * (1536 * 1024)                        # 1.5 MB: over the first limit (512 KB), under 2 MB
    assert cmd.set_firm_logo(conn, firm_id, actor, b64(big))["size"] == len(big)
    exact = PNG + b"\0" * (cmd.LOGO_MAX_BYTES - len(PNG))      # exactly 2 MB: the database's check agrees with the code
    assert cmd.set_firm_logo(conn, firm_id, actor, b64(exact))["size"] == cmd.LOGO_MAX_BYTES == 2 * 1024 * 1024
    assert queries.firm_logo(conn, firm_id)["size"] == cmd.LOGO_MAX_BYTES


def test_one_firm_never_sees_another_firms_logo(conn, firm):
    firm_id, actor = firm
    other = cmd.create_firm(conn, "Other Made Up Firm For Logos")
    cmd.set_firm_logo(conn, other, cmd.add_actor(conn, other, "staff", "Someone"), b64(PNG))
    assert queries.firm_logo(conn, firm_id) is None


@pytest.fixture
def web(conn, firm):
    firm_id, actor = firm
    name = conn.execute("select name from firm where id = %s", (firm_id,)).fetchone()[0]
    client = TestClient(create_app(conn, firm=name, staff="Web Tester"), base_url=BASE)
    token = client.get("/api/session").json()["token"]
    return client, firm_id, {"X-Ledger-Token": token, "Origin": BASE}


def test_the_screens(web, conn):
    client, firm_id, write = web
    assert client.get("/api/session").json()["logo"] is None
    assert client.get("/api/firm/logo").status_code == 404
    assert client.get("/api/firm/logo", params={"info": 1}).json() is None

    # a dry run by default: nothing saved
    r = client.post("/api/firm/logo", json={"data": b64(PNG)}, headers=write)
    assert r.status_code == 200 and r.json()["dry_run"] and r.json()["would_return"]["content_type"] == "image/png"
    assert queries.firm_logo(conn, firm_id) is None
    # a write needs the session token
    assert client.post("/api/firm/logo", json={"data": b64(PNG), "dry_run": False}, headers={"Origin": BASE}).status_code == 403

    r = client.post("/api/firm/logo", json={"data": "data:image/png;base64," + b64(PNG), "dry_run": False}, headers=write)
    assert r.status_code == 200 and r.json()["saved"]
    version = client.get("/api/session").json()["logo"]
    assert isinstance(version, int)
    img = client.get("/api/firm/logo", params={"v": version})
    assert img.status_code == 200 and img.content == PNG and img.headers["content-type"] == "image/png"
    assert img.headers["x-content-type-options"] == "nosniff"
    info = client.get("/api/firm/logo", params={"info": 1}).json()
    assert (info["content_type"], info["size"], info["updated_by"]) == ("image/png", len(PNG), "Web Tester")

    r = client.post("/api/firm/logo", json={"data": b64(b"just text"), "dry_run": False}, headers=write)
    assert r.status_code == 400 and "PNG, JPEG, GIF or WebP" in r.json()["error"]

    assert client.post("/api/firm/logo/remove", json={"dry_run": False}, headers=write).json() == {"saved": True, "result": {"removed": True}}
    assert client.get("/api/session").json()["logo"] is None and client.get("/api/firm/logo").status_code == 404
    assert [a for a, *_ in _audit(conn, firm_id)] == ["firm_logo.set", "firm_logo.remove"]


def test_the_shell_shows_the_logo_or_the_firms_letter(web):
    client = web[0]
    app_js = client.get("/static/app.js").text
    assert "'firm-settings'" in app_js and "Firm settings" in app_js and "/api/firm/logo?v=" in app_js
    assert "}, 'L')" not in app_js                       # the old fixed letter is gone
    page = client.get("/static/pages/firmsettings.js")
    assert page.status_code == 200 and "Upload logo" in page.text and "/api/firm/logo/remove" in page.text


def test_the_agent_tools_over_stdio(conn):
    firm_id = cmd.create_firm(conn, "Logo Tool Test Firm")
    env = {**os.environ, "LEDGER_DATABASE_URL": db.url(), "LEDGER_FIRM": "Logo Tool Test Firm", "LEDGER_AGENT": "Test Agent"}
    names, out = _session(env, [
        ("set_firm_logo", {"data_base64": b64(GIF)}),                       # dry run by default
        ("firm_logo", {}),
        ("set_firm_logo", {"data_base64": b64(GIF), "dry_run": False}),
        ("firm_logo", {}),
        ("set_firm_logo", {"data_base64": b64(b"nope"), "dry_run": False}),
        ("remove_firm_logo", {"dry_run": False}),
    ])
    assert {"firm_logo", "set_firm_logo", "remove_firm_logo"} <= set(names)
    (_, dry), (_, before), (_, saved), (_, after), (bad, msg), (_, removed) = out
    assert dry["dry_run"] and not dry["saved"] and not before
    assert saved["saved"] and saved["result"]["content_type"] == "image/gif"
    assert after["content_type"] == "image/gif" and after["updated_by"] == "Test Agent"
    assert bad and "PNG, JPEG, GIF or WebP" in msg
    assert removed["result"] == {"removed": True} and queries.firm_logo(conn, firm_id) is None
    assert [r[3] for r in _audit(conn, firm_id)] == ["mcp", "mcp"]
