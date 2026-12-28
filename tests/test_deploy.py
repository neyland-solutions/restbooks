"""Running the web app as a function on a host (Vercel): what gets installed there is enough and no more,
what is uploaded leaves out what stays local, and the settings that differ there. Nothing here talks to a
host; made-up values only."""
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib

import pytest
from starlette.testclient import TestClient

from ledger import commands, db, reports, signin
from test_copy_book import _new_database
from test_core import je
from ledger.web import auth
from ledger.web.app import HEADERS, create_app
from test_signin import AUTH_URL, CRON, SITE, settings

ROOT = db.ROOT
HOSTED = {"LEDGER_DATABASE_URL": "postgresql://made-up-host.invalid/none", "LEDGER_NEON_AUTH_URL": AUTH_URL, "LEDGER_BASE_URL": SITE,
          "LEDGER_MFA_KEY": os.environ["LEDGER_MFA_KEY"]}
# Installed for development only. The web app must start without any of them.
LOCAL_ONLY = ("openpyxl", "pgserver", "pytest", "uvicorn")
# Parts of ledger that stay on the owner's machine and are left out of the bundle (vercel.json, .vercelignore).
NOT_SHIPPED = ("ledger/__main__.py", "ledger/demo.py", "ledger/qbo.py", "ledger/qbdexport.py", "ledger/importer.py")


def name_of(requirement: str) -> str:
    return re.split(r"[\[<>=!~; ]", requirement.strip(), maxsplit=1)[0].lower().replace("_", "-")


def test_the_dependency_lists_agree():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    runtime = project["project"]["dependencies"]
    dev = [line.split("#")[0].strip() for line in (ROOT / "requirements-dev.txt").read_text(encoding="utf-8").splitlines()]
    dev = [line for line in dev if line]
    assert set(runtime) <= set(dev), "requirements-dev.txt must repeat every line of pyproject.toml's dependencies"
    assert {name_of(r) for r in dev} - {name_of(r) for r in runtime} == set(LOCAL_ONLY)
    assert not (ROOT / "requirements.txt").exists()         # one list for the host to find, not two
    assert project["tool"]["vercel"]["entrypoint"] == "ledger.web.app:app" and project["project"]["requires-python"] == ">=3.12"


PROBE = r"""
import importlib.abc, json, sys

BLOCKED = set(sys.argv[1].split(","))
NOT_SHIPPED = set(sys.argv[2].split(","))


class Refuse(importlib.abc.MetaPathFinder):
    # As if the module were not installed (or not in the bundle) at all.
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BLOCKED or name in NOT_SHIPPED:
            raise ModuleNotFoundError(f"{name} is not available on the host", name=name)
        return None


from starlette.testclient import TestClient        # test tooling: imported before the door is shut
sys.meta_path.insert(0, Refuse())
import ledger.web.app as web
from ledger import db

site = "https://books.made-up.invalid"
with TestClient(web.app, base_url=site, follow_redirects=False) as browser:
    login = browser.get("/login")
    static = [browser.get(p).status_code for p in ("/static/app.css", "/static/signin.css", "/static/neon-auth.bundle.js", "/static/neon-signin.js", "/static/app.js")]
    page = browser.get("/")
    api = browser.get("/api/books").status_code
    write = browser.post("/api/books/x/accounts", json={}, headers={"origin": site}).status_code
    agents_door = browser.post("/mcp", json={}).status_code
    upkeep = browser.get("/internal/upkeep").status_code
loaded = sorted({m.split(".")[0] for m in sys.modules} & (BLOCKED | {"ledger", "mcp"}))
print(json.dumps({"login": login.status_code, "neon": "neon-signin.js" in login.text, "static": static, "page": page.status_code,
                  "to": page.headers.get("location"), "api": api, "write": write, "mcp": agents_door, "upkeep": upkeep, "loaded": loaded,
                  "ledger": sorted(m for m in sys.modules if m.startswith("ledger.")), "asked": db.activity(), "pool": db._pool is not None,
                  "settings": [web.app.state.auth.serverless, web.app.state.auth.proxy_hops, web.app.state.site.hosted]}))
"""


@pytest.mark.parametrize("agents_over_http", [False, True])
def test_the_app_starts_and_serves_sign_in_without_the_local_only_packages(agents_over_http):
    """A fresh process set up as on the host, in which the development packages and the parts of ledger that
    are not shipped cannot be imported at all. No database is reached: the address is made up, and neither
    starting nor the sign-in page nor any refusal asks it anything. With LEDGER_MCP_HTTP off the MCP package
    is not loaded at all (here it cannot be) and /mcp is no door; with it on, the tool server is part of the
    app and a request without a token is refused, still without a query. (The MCP package brings its own web
    server along, so with it on that one package is not shut out.)"""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LEDGER_", "CRON_", "VERCEL"))}
    env.update(HOSTED, VERCEL="1", CRON_SECRET=CRON, LEDGER_MCP_HTTP="1" if agents_over_http else "0")
    blocked = ("pgserver", "pytest") if agents_over_http else (*LOCAL_ONLY, "mcp")
    modules = ",".join(p[:-3].replace("/", ".") for p in NOT_SHIPPED)
    ran = subprocess.run([sys.executable, "-c", PROBE, ",".join(blocked), modules], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert ran.returncode == 0, ran.stderr[-2000:]
    seen = json.loads(ran.stdout.strip().splitlines()[-1])
    assert seen["login"] == 200 and seen["neon"] and seen["static"] == [200, 200, 200, 200, 200]
    assert seen["page"] == 303 and seen["to"].startswith("/login")              # no session: sent to sign in
    assert (seen["api"], seen["write"], seen["upkeep"]) == (401, 401, 401)
    assert seen["loaded"] == (["ledger", "mcp"] if agents_over_http else ["ledger"])     # none of the local-only packages got in
    assert seen["mcp"] == (401 if agents_over_http else 404)                    # on: no token. off: no such path
    assert ("ledger.server" in seen["ledger"]) is agents_over_http
    assert not set(seen["ledger"]) & {p[:-3].replace("/", ".") for p in NOT_SHIPPED}
    assert seen["asked"] == 0 and seen["pool"] is False                         # the database was never asked, the pool never opened
    assert seen["settings"] == [True, 1, True]


def test_importing_the_app_on_a_development_machine_opens_nothing():
    """Without a hosted database address (and off the host) the module builds no app, so nothing that
    imports it can open the default local database, which may hold real books."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LEDGER_", "CRON_", "VERCEL"))}
    ran = subprocess.run([sys.executable, "-c", "import ledger.web.app as w, sys; from ledger import db; "
                          "print(w.app is None, db._pool is None, 'pgserver' in sys.modules)"],
                         cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert ran.returncode == 0 and ran.stdout.split() == ["True", "True", "False"], ran.stderr[-2000:]
    # On the host with nothing set it refuses to start, and says what is missing without printing any value.
    ran = subprocess.run([sys.executable, "-c", "import ledger.web.app"], cwd=ROOT, env={**env, "VERCEL": "1"}, capture_output=True, text=True, timeout=120)
    assert ran.returncode != 0 and "LEDGER_DATABASE_URL is not set" in ran.stderr
    ran = subprocess.run([sys.executable, "-c", "import ledger.web.app"], cwd=ROOT, env={**env, "VERCEL": "1", "LEDGER_DATABASE_URL": HOSTED["LEDGER_DATABASE_URL"]},
                         capture_output=True, text=True, timeout=120)
    assert ran.returncode != 0 and "sign-in is not configured" in ran.stderr and HOSTED["LEDGER_DATABASE_URL"] not in ran.stderr


def test_the_bundle_leaves_out_what_stays_local():
    config = json.loads((ROOT / "vercel.json").read_text(encoding="utf-8"))
    (entry, rule), = config["functions"].items()
    assert (ROOT / entry).is_file() and entry == "ledger/web/app.py"
    excluded = rule["excludeFiles"].strip("{}").split(",")
    ignored = [line.strip() for line in (ROOT / ".vercelignore").read_text(encoding="utf-8").splitlines() if line.strip() and not line.startswith("#")]
    for folder in ("tests", "docs", "schema"):
        assert f"{folder}/**" in excluded and f"{folder}/" in ignored
    for path in NOT_SHIPPED:
        assert path in excluded and path in ignored and (ROOT / path).is_file()
    for secret_place in (".env", ".env.*", ".neon", ".vercel/", "*.local.*", ".venv/", "*.csv", "*.ofx", "*.qfx", "*.qbo", "*.xlsx", "*.pdf", "*.zip",
                         "*.db", "data/", ".claude/", ".mcp.json", "CLAUDE.md", "PROJECT.md"):
        assert secret_place in ignored, secret_place
    # Nothing the app needs is left out: its code, the sign-in page and static files, and the two files the host reads.
    kept = ["pyproject.toml", "vercel.json", "ledger/db.py", "ledger/server.py", "ledger/signin.py", "ledger/web/app.py", "ledger/web/login.html",
            "ledger/web/static/index.html", "ledger/web/static/neon-auth.bundle.js", "ledger/web/static/pages/banking.js"]
    for path in kept:
        assert (ROOT / path).is_file()
        assert not any(path == rule_ or path.startswith(rule_.rstrip("*").rstrip("/") + "/") for rule_ in excluded + ignored if not rule_.startswith("*")), path
    assert config["crons"] == [{"path": auth.UPKEEP_PATH, "schedule": "20 9 * * *"}]
    # Git never takes the host's link folder or an env file either.
    git_ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").split()
    assert {".env", ".env.*", ".vercel/", ".neon"} <= set(git_ignored)


def test_the_sign_in_bundle_is_the_file_its_notes_describe():
    """Neon's browser client is one vendored file that is never edited by hand. Its notes say where it came
    from and carry its SHA-256, so a changed bundle cannot ship unnoticed."""
    import hashlib
    static = ROOT / "ledger" / "web" / "static"
    notes = (static / "neon-auth.bundle.txt").read_text(encoding="utf-8")
    assert "@neon/auth 0.8.2" in notes and "esbuild" in notes and "practice management" in notes
    said = re.search(r"^SHA-256\s+([0-9a-f]{64})\s*$", notes, re.M).group(1)
    # Of the file with Unix line endings, as git keeps it: a Windows checkout turns them into CRLF.
    assert hashlib.sha256((static / "neon-auth.bundle.js").read_bytes().replace(b"\r\n", b"\n")).hexdigest() == said
    # The sign-in page loads that file and its own script from this site, and nothing from anywhere else.
    page = (ROOT / "ledger" / "web" / "login.html").read_text(encoding="utf-8")
    assert re.findall(r'<script[^>]*src="([^"]+)"', page) == ["/static/neon-auth.bundle.js", "/static/neon-signin.js"]
    assert "http://" not in page and "https://" not in page and "<script>" not in page


def test_the_client_address_on_vercel():
    """Vercel replaces X-Forwarded-For with the address of the client that connected to it, so there is
    one entry and it is the right one. Whatever a client sends in that header never arrives; even if it
    did, the entry counted from the right is the one Vercel wrote."""
    on_vercel = auth.Settings.from_env({**HOSTED, "VERCEL": "1"})

    class Asked:
        def __init__(self, forwarded, peer="10.1.2.3"):
            from starlette.datastructures import Headers
            self.headers = Headers(raw=[(b"x-forwarded-for", f.encode()) for f in forwarded])
            self.client = type("Peer", (), {"host": peer})()
    assert auth.client_address(Asked(["203.0.113.9"]), on_vercel) == "203.0.113.9"
    assert auth.client_address(Asked(["198.51.100.77, 203.0.113.9"]), on_vercel) == "203.0.113.9"       # a made-up entry on the left is ignored
    assert auth.client_address(Asked(["198.51.100.77", "203.0.113.9"]), on_vercel) == "203.0.113.9"
    assert auth.client_address(Asked(["2001:db8:1:2:3:4:5:6"]), on_vercel) == "2001:db8:1:2::/64"
    assert auth.client_address(Asked([]), on_vercel) == "10.1.2.3"               # no header at all: the address that connected
    # Not behind a proxy (a trial on this machine): the header is not believed at all.
    assert auth.client_address(Asked(["203.0.113.9"]), auth.Settings.from_env(HOSTED)) == "10.1.2.3"


def test_as_a_function_every_checkout_checks_the_connection(conn, monkeypatch):
    """A frozen copy's clock may not have moved, so "used a moment ago" cannot be trusted there: a
    connection the database dropped in the meantime is replaced before anyone sees it."""
    monkeypatch.setenv("LEDGER_DB_POOL_MAX", "1")
    monkeypatch.setenv("VERCEL", "1")
    db.close_pool()
    try:
        with db.pooled() as c:
            pid = c.info.backend_pid
        conn.execute("select pg_terminate_backend(%s)", (pid,))
        __import__("time").sleep(0.3)
        with db.pooled() as c:
            assert c.execute("select 1").fetchone()[0] == 1 and c.info.backend_pid != pid
    finally:
        db.close_pool()


def test_every_hosted_response_carries_the_security_headers(conn):
    db.close_pool()
    http = TestClient(create_app(settings=settings(cron_secret=CRON, mcp_http=True)), base_url=SITE, follow_redirects=False)
    answers = [http.get("/login"), http.get("/"), http.get("/static/app.css"), http.get("/nowhere"), http.get("/api/books"),
               http.post("/auth/neon", json={}, headers={"origin": "https://elsewhere.invalid"}), http.get("/internal/upkeep"),
               http.get("/", headers={"host": "elsewhere.invalid"})]
    assert [r.status_code for r in answers] == [200, 303, 200, 303, 401, 403, 401, 403]
    fixed = {k.decode(): v.decode() for k, v in HEADERS if k not in (b"content-security-policy", b"referrer-policy")}
    assert {"x-content-type-options", "x-frame-options"} <= set(fixed)
    for r in answers:
        for name, value in fixed.items():
            assert r.headers[name] == value, (str(r.url), name)
        policy = r.headers["content-security-policy"]
        assert "frame-ancestors 'none'" in policy and policy.startswith("default-src 'self';") and "script-src" not in policy    # scripts: this site's files only
        assert r.headers["referrer-policy"] == "same-origin" and "cache-control" in r.headers
    # Only the sign-in page may talk to Neon Auth, and to nothing else outside this site.
    assert "connect-src 'self' https://ep-made-up-000000.neonauth.test" in answers[0].headers["content-security-policy"]
    assert all("neonauth" not in r.headers["content-security-policy"] for r in answers[1:])
    db.close_pool()


def test_required_migrations_match_every_schema_file():
    """The hosted bundle omits schema/. Catch missing names even when a branch adds an earlier number."""
    assert db.SCHEMA_REQUIRED == tuple(sorted(p.name for p in (ROOT / "schema").glob("*.sql")))
    assert db.SCHEMA_EXPECTED == db.SCHEMA_REQUIRED[-1]


def test_no_two_schema_files_share_a_number():
    """Two branches can each add "the next" file. The same number twice runs in name order, which may not be the
    order either branch meant: give the later one the next free number when merging."""
    numbers = [p.name.split("_", 1)[0] for p in (ROOT / "schema").glob("*.sql")]
    assert len(numbers) == len(set(numbers)), sorted(n for n in numbers if numbers.count(n) > 1)


@pytest.fixture
def deployment(conn, monkeypatch):
    """Use a separate, initially empty database for the lifetime of one hosted pool."""
    url, database = _new_database(conn, migrated=False)
    db.close_pool()
    with database:
        monkeypatch.setenv("LEDGER_DATABASE_URL", url)
        try:
            yield database
        finally:
            db.close_pool()


def test_migration_gap_blocks_requests_until_repaired(deployment, monkeypatch, tmp_path):
    """An older release shipped download links before roles. Later migrations cannot stand in for roles."""
    c = deployment
    assert not db.schema_current(c)
    with pytest.raises(db.SchemaBehind, match="python -m ledger migrate"):
        with db.pooled():
            pytest.fail("Accepted an empty database")

    schema = tmp_path / "schema"
    schema.mkdir()
    for path in (ROOT / "schema").glob("*.sql"):
        if path.name != "013_roles.sql":
            shutil.copy(path, schema)
    with monkeypatch.context() as patch:
        patch.setattr(db, "ROOT", tmp_path)
        applied = db.migrate(c)
    assert "014_download_link.sql" in applied and db.SCHEMA_EXPECTED in applied
    assert not db.schema_current(c)

    firm = commands.create_firm(c, "Upgrade example")
    staff = commands.add_actor(c, firm, "staff", "Local")
    commands.add_actor(c, firm, "staff", "Owner", "owner@example.invalid")
    book = commands.create_book(c, firm, staff, "Example")
    books = firm, book, staff
    commands.add_account(c, *books, "Cash", "Bank")
    commands.add_account(c, *books, "Revenue", "Income")
    je(c, books, "2026-01-15", ("Cash", 100), ("Revenue", -100))
    before = reports.trial_balance(c, firm, book, "2026-01-31")

    http = TestClient(create_app(settings=settings(cron_secret=CRON, mcp_http=True)), base_url=SITE, follow_redirects=False)
    def signed(app):    # a browser with a session cookie: looking it up is the first use of the database
        b = TestClient(app, base_url=SITE, follow_redirects=False)
        b.cookies.set("__Host-ledger_session", "made-up")
        return b
    upkeep = {"authorization": f"Bearer {CRON}"}
    agent = {"authorization": "Bearer qba_made-up-token", "accept": "application/json, text/event-stream"}
    behind = [http.get("/internal/upkeep", headers=upkeep), http.post("/mcp", json={}, headers=agent),
              signed(http.app).get("/api/books")]
    for r in behind:
        assert r.status_code == 503 and r.json() == {"error": db.SCHEMA_BEHIND}, str(r.url)
    assert http.get("/login").status_code == 200 and http.get("/api/books").status_code == 401
    assert db.migrate(c) == ["013_roles.sql"]
    assert db.schema_current(c) and db.migrate(c) == []
    with db.pooled() as ready:
        assert {a["name"]: a["role"] for a in signin.staff_list(ready, firm)} == {"Owner": "admin", "Local": "staff"}
        assert reports.trial_balance(ready, firm, book, "2026-01-31") == before
    assert http.get("/internal/upkeep", headers=upkeep).status_code == 200      # once current, as usual
    assert http.post("/mcp", json={}, headers=agent).status_code == 401


def test_schema_readiness_matches_names_and_allows_additional_migrations(deployment):
    c = deployment
    db.migrate(c)
    assert db.schema_current(c)
    c.execute("insert into schema_migration (name) values ('999_future.sql')")
    assert db.schema_current(c)
    for name in db.SCHEMA_REQUIRED:
        with c.transaction(force_rollback=True):
            c.execute("delete from schema_migration where name = %s", (name,))
            assert not db.schema_current(c), name


def test_a_database_setting_that_is_not_an_address_stops_the_start_without_showing_it():
    """A password pasted where the whole address belongs: refused at start, and the value is not in the message
    (it would land in the host's logs)."""
    for bad in ("made-up-pass-1234", "host=x password=made-up-pass-1234 =", "postgresql://u:made-up-pass-1234@h/db?sslmode=nonsense x"):
        with pytest.raises(auth.ConfigError) as e:
            auth.Settings.from_env({**HOSTED, "LEDGER_DATABASE_URL": bad})
        assert "made-up-pass-1234" not in str(e.value) and "LEDGER_DATABASE_URL" in str(e.value)


def test_the_pool_log_never_shows_the_address_or_its_password():
    import logging
    where = "postgresql://owner:made-up-pass-1234@made-up-host.invalid/db?sslmode=require"
    record = logging.LogRecord("psycopg.pool", logging.WARNING, __file__, 1, "error connecting in %r: bad %s and %s",
                               ("ledger", "made-up-pass-1234", where), None)
    assert db._Redact(where).filter(record)
    assert "made-up-pass-1234" not in record.getMessage() and "[hidden]" in record.getMessage()
