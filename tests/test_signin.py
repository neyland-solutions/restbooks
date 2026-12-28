"""The hosted app: settings that refuse to start, sign-in through Neon Auth, sessions, and the guards on
every request. End to end against a fake Neon Auth that lives in this file.

No network: the keys Neon Auth would publish are served through an httpx mock transport and the tokens are
signed with an Ed25519 key made here. Neon Auth keeps its users in a neon_auth schema of the same database;
the fixture makes a small stand-in for it (the two tables and the columns the server reads). Made-up people
and books only.
"""
import base64
import hashlib
import os
import re
import time
import uuid

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa
from starlette.testclient import TestClient

from ledger import commands as cmd, db, mfa, signin
from ledger.__main__ import main
from ledger.web import auth, neonauth
from ledger.web.app import create_app, serve

SITE = "https://books.made-up.invalid"
AUTH_URL = "https://ep-made-up-000000.neonauth.test/neondb/auth"
ORIGIN = "https://ep-made-up-000000.neonauth.test"      # what Neon Auth puts in 'iss' and 'aud': the origin, not the whole address
CRON = "made-up-cron-secret-0123456789"
NOT_SET_UP = "Your account is not set up for this firm. Ask the firm's administrator."
DID_NOT_COMPLETE = "Sign-in did not complete. Start again."


def settings(**over) -> auth.Settings:
    return auth.Settings(**{"neon_auth_url": AUTH_URL, "base_url": SITE, **over})


def raw_public(key) -> bytes:
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


class FakeNeon:
    """As much of Neon Auth as the server ever talks to: the published keys. Tokens are made here with the
    claims Neon documents."""

    def __init__(self):
        self.kid, self.key = str(uuid.uuid4()), ed25519.Ed25519PrivateKey.generate()
        self.jwks_fetches = 0
        self.made, self.started = 0, int(time.time())

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handle))

    def handle(self, request: httpx.Request) -> httpx.Response:
        if str(request.url) == AUTH_URL + "/.well-known/jwks.json":
            self.jwks_fetches += 1
            x = base64.urlsafe_b64encode(raw_public(self.key)).rstrip(b"=").decode()
            return httpx.Response(200, json={"keys": [{"alg": "EdDSA", "crv": "Ed25519", "kty": "OKP", "x": x, "kid": self.kid}]})
        return httpx.Response(404)

    def claims(self, user: dict, **over) -> dict:
        # An Ed25519 signature has no randomness in it, so two tokens with the same claims are the same token.
        # Each one made here is issued a second earlier than the one before, to keep them apart.
        self.made += 1
        now = self.started - self.made
        return {"iat": now, "email": user["email"], "emailVerified": user.get("verified", True), "role": "authenticated", "banned": False,
                "id": user["id"], "sub": user["id"], "exp": now + 900, "iss": ORIGIN, "aud": ORIGIN, **over}

    def token(self, user: dict, sign_with=None, algorithm="EdDSA", **over) -> str:
        kid, key = sign_with or (self.kid, self.key)
        return jwt.encode(self.claims(user, **over), key, algorithm=algorithm, headers={"kid": kid})


def neon_schema(conn) -> None:
    conn.execute('create schema if not exists neon_auth')
    conn.execute('create table if not exists neon_auth."user" (id uuid primary key, email text not null, "emailVerified" boolean not null)')
    conn.execute('create table if not exists neon_auth.account (id uuid primary key default gen_random_uuid(), '
                 '"userId" uuid not null references neon_auth."user", "providerId" text not null, "accountId" text not null)')


def neon_user(conn, email: str, verified: bool = True, providers=("google",)) -> dict:
    """A row in Neon Auth's own user table, with the accounts linked to it."""
    user = {"id": str(uuid.uuid4()), "email": email, "verified": verified}
    conn.execute('insert into neon_auth."user" (id, email, "emailVerified") values (%s, %s, %s)', (user["id"], email, verified))
    for provider in providers:
        conn.execute('insert into neon_auth.account ("userId", "providerId", "accountId") values (%s, %s, %s)', (user["id"], provider, uuid.uuid4().hex))
    return user


def make_firm(conn, label: str) -> dict:
    """A made-up firm with one book, a small chart, two entries, and one staff member who may sign in."""
    tag = uuid.uuid4().hex[:8]
    name = f"{label} Bookkeeping {tag}"
    firm_id = cmd.create_firm(conn, name)
    cli = cmd.add_actor(conn, firm_id, "system", "cli")
    email = f"{label.lower()}.{tag}@made-up.invalid"
    staff = cmd.set_staff_signin(conn, firm_id, cli, f"{label} Preparer", email=email)
    b = cmd.create_book(conn, firm_id, staff["id"], f"{label} Orchard LLC {tag}")
    accounts = {}
    for n, t, num in [("Checking", "Bank", "1000"), ("Owner Capital", "Equity", "3000"), ("Sales", "Income", "4000"), ("Rent", "Expense", "6200")]:
        accounts[n] = cmd.add_account(conn, firm_id, b, staff["id"], n, t, number=num)
    contact = cmd.add_contact(conn, firm_id, b, staff["id"], f"{label} Landlord {tag}", "vendor")
    opening = cmd.post_entry(conn, firm_id, b, staff["id"], "2026-01-02", [{"account": "1000", "debit": "5000.00"}, {"account": "3000", "credit": "5000.00"}],
                             memo=f"{label} opening {tag}")
    rent = cmd.post_entry(conn, firm_id, b, staff["id"], "2026-02-01", [{"account": "6200", "debit": "700.00"}, {"account": "1000", "credit": "700.00"}],
                          memo=f"{label} rent {tag}", contact=contact)
    return {"label": label, "tag": tag, "firm": firm_id, "firm_name": name, "book": str(b), "book_name": f"{label} Orchard LLC {tag}",
            "staff": staff["id"], "staff_name": f"{label} Preparer", "email": email, "accounts": accounts, "contact": contact,
            "entries": [str(opening["entry_id"]), str(rent["entry_id"])], "user": neon_user(conn, email)}


def clear_counters(conn) -> None:
    conn.execute("delete from signin_rate")     # every test starts with the rate limit counters at zero
    conn.execute("delete from signin_token_used")


@pytest.fixture
def site(conn):
    """Two made-up firms, the hosted app (sign-in on, agents' door open, the scheduler's secret set) wired to
    a fake Neon Auth, and a browser on it."""
    neon_schema(conn)
    clear_counters(conn)
    db.close_pool()
    s = {"neon": FakeNeon(), "a": make_firm(conn, "Avocet"), "b": make_firm(conn, "Bittern")}
    s["app"] = create_app(settings=settings(mcp_http=True, cron_secret=CRON), http=s["neon"].client())
    s["new_browser"] = lambda: TestClient(s["app"], base_url=SITE, follow_redirects=False)
    s["browser"] = s["new_browser"]()
    yield s
    db.close_pool()
    clear_counters(conn)


def hand_in(s, token, browser=None, next="/", **headers):
    """What the sign-in page's script does once Google has answered: post the token."""
    return (browser or s["browser"]).post("/auth/neon", json={"token": token, "next": next}, headers={"origin": SITE, **headers})


def app_code(secret: bytes, steps: int = 0) -> str:
    """What the app shows now, or so many 30 second steps from now."""
    return mfa.code_at(secret, int(time.time()) // mfa.STEP_SECONDS + steps)


def shown_secret(page) -> bytes:
    """The key on the set-up page, as somebody who cannot scan the QR code reads it."""
    text = re.search(r"<code>([A-Z2-7 ]+)</code>", page.text).group(1).replace(" ", "")
    return base64.b32decode(text + "=" * (-len(text) % 8))


def enter_code(browser, email, next="/", origin=SITE):
    """The second step of any sign-in: set the authenticator up the first time, enter its code after that. A test signs
    in faster than codes change, so the note of the last code taken is wiped first (test_mfa.py tests that note)."""
    page = browser.get("/mfa")
    assert page.status_code == 200, page.headers
    first = "<svg" in page.text
    if first:
        secret = shown_secret(page)
    else:
        with db.pooled() as c:
            who, sealed = c.execute("update actor_mfa m set last_step = 0 from actor a where a.id = m.actor_id and a.email = %s and a.kind = 'staff' "
                                    "returning a.id, m.secret_enc", (email,)).fetchone()
        secret = mfa._unseal(sealed, who)
    r = browser.post("/mfa/enroll" if first else "/mfa/check", data={"code": app_code(secret), "next": next}, headers={"origin": origin})
    assert r.status_code == (200 if first else 303), r.text
    return r


def _email_now(person) -> str:
    """The staff member's email on file: some tests change it after the account was linked."""
    with db.pooled() as c:
        row = c.execute("select email from actor where id = %s", (person["staff"],)).fetchone() if person.get("staff") else None
    return row[0] if row else person["user"]["email"]


def sign_in(s, who="a", browser=None, **claims) -> dict:
    """Sign a firm's staff member in, authenticator code included. Returns the headers a write from that browser's page carries."""
    browser = browser or s["browser"]
    r = hand_in(s, s["neon"].token(s[who]["user"], **claims), browser)
    assert r.status_code == 200, r.text
    enter_code(browser, _email_now(s[who]))
    return {"origin": SITE, "x-ledger-token": browser.get("/api/session").json()["token"]}


def refused(r, status=400) -> bool:
    return r.status_code == status and r.json() == {"message": NOT_SET_UP if status == 403 else DID_NOT_COMPLETE} and "set-cookie" not in r.headers


def audit_rows(conn, firm_id, action) -> list[dict]:
    cur = conn.execute("select e.after, e.before, a.kind, a.name, e.via from audit_event e join actor a on a.id = e.actor_id "
                       "where e.firm_id = %s and e.action = %s order by e.id", (firm_id, action))
    return [{"after": r[0], "before": r[1], "kind": r[2], "name": r[3], "via": r[4]} for r in cur.fetchall()]


def sessions(conn, firm) -> int:
    return conn.execute("select count(*) from staff_session where firm_id = %s", (firm["firm"],)).fetchone()[0]


# ---- the settings: what starts, and what refuses to

HOSTED = {"LEDGER_DATABASE_URL": "postgresql://made-up-host.invalid/none", "LEDGER_NEON_AUTH_URL": AUTH_URL, "LEDGER_BASE_URL": SITE, "LEDGER_MFA_KEY": os.environ["LEDGER_MFA_KEY"]}


def test_local_mode_needs_no_settings():
    s = auth.Settings.from_env({})
    assert s.dev_mode and not s.mcp_http and s.base_url is None and s.cron_secret is None
    assert auth.Settings.from_env({"LEDGER_STAFF": "Someone", "LEDGER_FIRM": "A firm", "CRON_SECRET": CRON}).dev_mode


def test_hosted_mode_from_the_environment():
    s = auth.Settings.from_env({**HOSTED, "LEDGER_BASE_URL": SITE.upper().replace("HTTPS", "https") + "/", "CRON_SECRET": CRON, "LEDGER_MCP_HTTP": "1"})
    assert not s.dev_mode and s.secure and s.base_url == SITE and s.host == "books.made-up.invalid" and s.neon_auth_url == AUTH_URL
    assert s.cookie == "__Host-ledger_session" and s.cookie_flags() == {"httponly": True, "samesite": "lax", "secure": True, "path": "/"}
    assert (s.session_hours, s.idle_minutes, s.proxy_hops, s.mcp_http, s.serverless) == (12, 60, 0, True, False)
    assert CRON not in repr(s)
    on_vercel = auth.Settings.from_env({**HOSTED, "VERCEL": "1", "LEDGER_SESSION_HOURS": "8", "LEDGER_SESSION_IDLE_MINUTES": "30"})
    assert on_vercel.serverless and (on_vercel.proxy_hops, on_vercel.session_hours, on_vercel.idle_minutes) == (1, 8, 30)
    # A trial on this machine: http is accepted for localhost, and the cookie drops the prefix https needs.
    trial = auth.Settings.from_env({"LEDGER_MFA_KEY": HOSTED["LEDGER_MFA_KEY"], "LEDGER_NEON_AUTH_URL": AUTH_URL, "LEDGER_BASE_URL": "http://localhost:8775"})
    assert not trial.secure and trial.cookie == "ledger_session" and trial.host == "localhost:8775"
    assert db.pool_sizes(HOSTED) == (0, 5) and db.pool_idle(HOSTED) == 60 and db.pool_sizes({}) == (1, 5) and db.pool_idle({}) == 600


@pytest.mark.parametrize("env, says", [
    ({"LEDGER_DATABASE_URL": HOSTED["LEDGER_DATABASE_URL"]}, "sign-in is not configured"),
    ({**HOSTED, "LEDGER_BASE_URL": ""}, "only partly configured. Also set LEDGER_BASE_URL"),
    ({**HOSTED, "LEDGER_NEON_AUTH_URL": ""}, "only partly configured. Also set LEDGER_NEON_AUTH_URL"),
    ({"LEDGER_BASE_URL": SITE}, "only partly configured"),
    ({**HOSTED, "LEDGER_BASE_URL": "http://books.made-up.invalid"}, "LEDGER_BASE_URL must use https"),
    ({**HOSTED, "LEDGER_NEON_AUTH_URL": "http://ep-made-up.neonauth.test/neondb/auth"}, "LEDGER_NEON_AUTH_URL must use https"),
    ({**HOSTED, "LEDGER_BASE_URL": "http://localhost:8775", "VERCEL": "1"}, "must use https"),
    ({**HOSTED, "LEDGER_BASE_URL": SITE + "/books"}, "with no path"),
    ({**HOSTED, "LEDGER_BASE_URL": "books.made-up.invalid"}, "full address"),
    ({**HOSTED, "LEDGER_BASE_URL": SITE + "?x=1"}, "full address"),
    ({**HOSTED, "LEDGER_BASE_URL": SITE + ":https"}, "LEDGER_BASE_URL must be a full address"),
    ({**HOSTED, "LEDGER_NEON_AUTH_URL": "https://[ep-made-up/neondb/auth"}, "LEDGER_NEON_AUTH_URL must be a full address"),
    ({"VERCEL": "1", "LEDGER_NEON_AUTH_URL": AUTH_URL, "LEDGER_BASE_URL": SITE}, "LEDGER_DATABASE_URL is not set"),
    ({"VERCEL": "1"}, "LEDGER_DATABASE_URL is not set"),
    ({"LEDGER_MCP_HTTP": "1"}, "LEDGER_MCP_HTTP=1 needs sign-in"),
    ({**HOSTED, "LEDGER_MCP_HTTP": "maybe"}, "LEDGER_MCP_HTTP must be 1"),
    ({**HOSTED, "CRON_SECRET": "short"}, "CRON_SECRET must be at least 16"),
    ({**HOSTED, "LEDGER_DB_POOL_MAX": "0"}, "LEDGER_DB_POOL_MAX must be a whole number, 1 or more"),
    ({**HOSTED, "LEDGER_DB_POOL_MIN": "few"}, "LEDGER_DB_POOL_MIN"),
    ({**HOSTED, "LEDGER_DB_POOL_IDLE_SECONDS": "0"}, "LEDGER_DB_POOL_IDLE_SECONDS"),
    ({**HOSTED, "LEDGER_SESSION_HOURS": "0"}, "LEDGER_SESSION_HOURS must be a number greater than zero"),
    ({**HOSTED, "LEDGER_PROXY_HOPS": "9"}, "LEDGER_PROXY_HOPS"),
])
def test_settings_that_refuse_to_start(env, says):
    with pytest.raises(auth.ConfigError, match=says):
        auth.Settings.from_env(env)
    assert HOSTED["LEDGER_DATABASE_URL"] not in str(pytest.raises(auth.ConfigError, auth.Settings.from_env, env).value)


def test_the_command_line_will_not_serve_a_hosted_database_without_sign_in(conn, monkeypatch, capsys):
    """python -m ledger web: --real still means "yes, the real books"; it does not mean "without sign-in"."""
    monkeypatch.setenv("LEDGER_DATABASE_URL", HOSTED["LEDGER_DATABASE_URL"])
    assert serve(port=8775) == 1 and "would open the real books (LEDGER_DATABASE_URL is set)" in capsys.readouterr().out
    assert main(["web", "--real", "--port", "8775"]) == 1
    said = capsys.readouterr().out
    assert "sign-in is not configured" in said and HOSTED["LEDGER_DATABASE_URL"] not in said
    monkeypatch.setenv("LEDGER_NEON_AUTH_URL", AUTH_URL)
    assert main(["web", "--real", "--port", "8775"]) == 1 and "Also set LEDGER_BASE_URL" in capsys.readouterr().out


# ---- nobody signed in

def test_without_a_session_nothing_but_sign_in_is_served(conn, site):
    b, a = site["browser"], site["a"]
    before = db.activity()
    r = b.get("/")
    assert r.status_code == 303 and r.headers["location"] == "/login"
    r = b.get("/somewhere?x=1")
    assert r.status_code == 303 and r.headers["location"] == "/login?next=%2Fsomewhere%3Fx%3D1"
    for path in ("/api/session", "/api/books", f"/api/books/{a['book']}", f"/api/books/{a['book']}/accounts", f"/api/books/{a['book']}/reports/trial-balance"):
        r = b.get(path)
        assert r.status_code == 401 and r.json() == {"error": "You are signed out. Sign in again.", "signed_out": True}, path
        assert r.headers["cache-control"] == "no-store"
    r = b.post(f"/api/books/{a['book']}/accounts", json={"name": "Nope", "type": "Expense", "dry_run": False}, headers={"origin": SITE})
    assert r.status_code == 401 and "nothing was saved" in r.json()["error"]
    # A made-up cookie is no session either. (That one asks the database; the ones above did not.)
    assert db.activity() == before
    b.cookies.set("__Host-ledger_session", "made-up-session-token")
    assert b.get("/api/books").status_code == 401 and db.activity() == before + 1
    b.cookies.clear()
    assert conn.execute("select count(*) from account where book_id = %s and name = 'Nope'", (a["book"],)).fetchone()[0] == 0


def test_the_sign_in_page(conn, site):
    page = site["browser"].get("/login?next=/somewhere")
    assert page.status_code == 200 and "Sign in with Google" in page.text and "RestBooks" in page.text
    assert f'data-auth-url="{AUTH_URL}"' in page.text and f'data-base-url="{SITE}"' in page.text and 'data-next="/somewhere"' in page.text
    assert 'type="password"' not in page.text.lower() and "sign up" not in page.text.lower()
    # The two small forms for the code: hidden until the script runs them, and with no address of this server to
    # submit to. What is typed goes to Neon Auth only.
    assert '<body class="signin">' in page.text
    # Back from Google: the app's frame loading shows instead of the form, so the person goes straight into the app.
    back = site["browser"].get("/login?neon_auth_session_verifier=made-up")
    assert '<body class="signin returning">' in back.text and "Sign in with Google" in back.text     # the form is there if it fails
    forms = [line.strip() for line in page.text.splitlines() if "<form" in line]
    assert forms == ['<form id="neon-code-send" class="code" hidden>', '<form id="neon-code-check" class="code" hidden>']
    assert page.text.count("<input") == 2 and "action=" not in page.text and "method=" not in page.text
    # Its scripts are this site's own files; nothing is loaded from anywhere else, and the page may talk to Neon Auth only.
    assert [line.split('"')[1] for line in page.text.splitlines() if "<script" in line] == ["/static/neon-auth.bundle.js", "/static/neon-signin.js"]
    assert "http" not in page.text.replace(AUTH_URL, "").replace(SITE, "")
    csp = page.headers["content-security-policy"]
    assert f"connect-src 'self' {ORIGIN};" in csp and "default-src 'self'" in csp and "frame-ancestors 'none'" in csp
    assert page.headers["cache-control"] == "no-store" and page.headers["x-frame-options"] == "DENY" and page.headers["referrer-policy"] == "same-origin"
    for path in ("neon-auth.bundle.js", "neon-signin.js", "signin.css", "app.css", "favicon.svg"):
        r = site["browser"].get(f"/static/{path}")
        assert r.status_code == 200 and "connect-src" not in r.headers["content-security-policy"], path
    # Where to go afterwards is a path on this site or nothing; what is typed into the address never reaches the page as markup.
    for bad in ("https://elsewhere.invalid/", "//elsewhere.invalid", "/\\elsewhere.invalid", "/login", "/api/books", '/"><script>'):
        text = site["browser"].get("/login", params={"next": bad}).text
        assert 'data-next="/"' in text or 'data-next="/&quot;&gt;&lt;script&gt;"' in text, bad
        assert "<script>" not in text
    out = site["browser"].get("/login?signed_out=1")
    assert "You are signed out." in out.text and 'data-signed-out="1"' in out.text
    assert site["neon"].jwks_fetches == 0           # showing the page asks Neon Auth nothing


# ---- signing in

def test_sign_in_end_to_end(conn, site):
    b, a, neon = site["browser"], site["a"], site["neon"]
    token = neon.token(a["user"])
    r = hand_in(site, token, next="/#/reports")
    assert r.status_code == 200 and r.json() == {"next": "/mfa?next=%2F%23%2Freports"} and r.headers["cache-control"] == "no-store"
    cookie = r.headers["set-cookie"]
    assert cookie.startswith("__Host-ledger_session=") and all(flag in cookie for flag in ("HttpOnly", "Secure", "SameSite=lax", "Path=/", "Max-Age=43200"))
    assert "Domain" not in cookie
    # Half a sign-in: the authenticator code comes next, and with it a new session token.
    half = b.cookies.get("__Host-ledger_session")
    assert b.get("/api/session").status_code == 401
    enter_code(b, a["user"]["email"])
    assert b.cookies.get("__Host-ledger_session") != half
    # The database holds the hash of the session token, never the token, and nothing of the Neon Auth token.
    value = b.cookies.get("__Host-ledger_session")
    stored = conn.execute("select token_hash, actor_id from staff_session where firm_id = %s", (a["firm"],)).fetchall()
    assert stored == [(hashlib.sha256(value.encode()).hexdigest(), a["staff"])]
    everything = str(conn.execute("select array_agg(row_to_json(e)::text) from audit_event e where firm_id = %s", (a["firm"],)).fetchone()[0])
    assert value not in everything and token not in everything
    # Who the screens act as is the signed-in person, in their own firm.
    me = b.get("/api/session").json()
    assert (me["firm"], me["staff"], me["hosted"], me["data_home"]) == (a["firm_name"], a["staff_name"], True, "hosted database")
    assert me["token"] and me["token"] != value and len(me["token"]) == 64
    assert [x["name"] for x in b.get("/api/books").json()] == [a["book_name"]]
    assert b.get("/").status_code == 200 and b.get("/login").status_code == 303           # already signed in: no sign-in page
    # The audit trail: the account was linked at this first sign-in, and a session started, both under the person.
    linked = audit_rows(conn, a["firm"], "staff.signin_linked")
    assert len(linked) == 1 and linked[0]["after"] == {"signin_issuer": ORIGIN, "signin_subject": a["user"]["id"], "email": a["email"]}
    assert [(x["kind"], x["name"], x["via"]) for x in audit_rows(conn, a["firm"], "session.signed_in")] == [("staff", a["staff_name"], "signin")]
    assert neon.jwks_fetches == 1
    # A second sign-in finds the person by the linked account, not by email, and fetches no keys again.
    conn.execute("update actor set email = 'changed-since@made-up.invalid' where id = %s", (a["staff"],))
    other = site["new_browser"]()
    sign_in(site, "a", other)
    assert other.get("/api/session").json()["staff"] == a["staff_name"] and neon.jwks_fetches == 1 and sessions(conn, a) == 2
    assert len(audit_rows(conn, a["firm"], "staff.signin_linked")) == 1


def test_a_token_is_good_once(conn, site):
    token = site["neon"].token(site["a"]["user"])
    assert hand_in(site, token).status_code == 200
    again = hand_in(site, token, site["new_browser"]())
    assert refused(again) and sessions(conn, site["a"]) == 1
    assert audit_rows(conn, site["a"]["firm"], "signin.refused")[-1]["after"] == {"reason": "invalid_token", "cause": "already used"}


def test_tokens_that_are_not_neon_auths_are_refused(conn, site):
    neon, user = site["neon"], site["a"]["user"]
    stranger = (str(uuid.uuid4()), ed25519.Ed25519PrivateKey.generate())
    rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    bad = {
        "bad signature": neon.token(user, sign_with=(neon.kid, stranger[1])),
        "signed with a key the provider does not publish": neon.token(user, sign_with=stranger),
        "signing algorithm or key id not accepted": neon.token(user, sign_with=(neon.kid, rsa_key), algorithm="RS256"),
        "issued by a different provider": neon.token(user, iss="https://elsewhere.invalid"),
        "issued for a different application": neon.token(user, aud="https://elsewhere.invalid"),
        "expired": neon.token(user, exp=int(time.time()) - 600),
        "not a signed token": "not-a-token",
    }
    unsigned = jwt.encode(neon.claims(user), None, algorithm="none", headers={"kid": neon.kid})
    assert refused(hand_in(site, unsigned)) and refused(hand_in(site, "")) and refused(hand_in(site, "x" * 5000))
    clear_counters(conn)
    for cause, token in bad.items():
        assert refused(hand_in(site, token)), cause
        assert audit_rows(conn, site["a"]["firm"], "signin.refused")[-1]["after"] == {"reason": "invalid_token", "cause": cause}, cause
        assert token not in str(audit_rows(conn, site["a"]["firm"], "signin.refused"))
    assert sessions(conn, site["a"]) == 0
    # A refusal nothing ties to a firm is written to every firm's trail, under the 'signin' system actor.
    last = audit_rows(conn, site["b"]["firm"], "signin.refused")[-1]
    assert (last["kind"], last["name"], last["via"]) == ("system", "signin", "signin")


def test_the_token_is_not_taken_at_its_word(conn, site):
    """Neon Auth's own record of the user decides: the address must be verified there and match, and the only
    linked account may be Google (or none, which is how a user made by an emailed code looks)."""
    neon, a = site["neon"], site["a"]
    cli = cmd.add_actor(conn, a["firm"], "system", "cli")

    def staff(name, **user):
        email = f"{name.lower()}.{a['tag']}@made-up.invalid"
        cmd.set_staff_signin(conn, a["firm"], cli, name, email=email)
        return neon_user(conn, email, **user)
    by_code, password, both, unproven = staff("Code"), staff("Password"), staff("Both"), staff("Unproven")
    conn.execute('delete from neon_auth.account where "userId" = %s', (by_code["id"],))
    conn.execute('update neon_auth.account set "providerId" = \'credential\' where "userId" = %s', (password["id"],))
    conn.execute('insert into neon_auth.account ("userId", "providerId", "accountId") values (%s, \'credential\', \'x\')', (both["id"],))
    conn.execute('update neon_auth."user" set "emailVerified" = false where id = %s', (unproven["id"],))
    assert hand_in(site, neon.token(by_code), site["new_browser"]()).status_code == 200            # a code that reached the mailbox
    for user, reason in ((password, "other_account_linked"), (both, "other_account_linked"), (unproven, "unverified_email")):
        assert refused(hand_in(site, neon.token(user)), 403), reason
        assert audit_rows(conn, a["firm"], "signin.refused")[-1]["after"]["reason"] == reason
    # The token says verified; Neon Auth's table has another address for that user, or no such user at all.
    assert refused(hand_in(site, neon.token({**by_code, "email": a["email"]})), 403)
    assert refused(hand_in(site, neon.token({"id": str(uuid.uuid4()), "email": a["email"]})), 400)
    assert audit_rows(conn, a["firm"], "signin.refused")[-1]["after"]["reason"] == "identity_check_failed"
    # The token itself says the address is not verified, or the user is banned.
    assert refused(hand_in(site, neon.token(a["user"], emailVerified=False)), 403)
    assert refused(hand_in(site, neon.token(a["user"], banned=True)), 403)
    assert sessions(conn, a) == 1


def test_only_staff_with_that_email_get_in_and_nobody_is_created(conn, site):
    neon, a, b = site["neon"], site["a"], site["b"]
    actors = conn.execute("select count(*) from actor").fetchone()[0]
    stranger = neon_user(conn, f"stranger.{a['tag']}@made-up.invalid")
    assert refused(hand_in(site, neon.token(stranger)), 403)
    assert audit_rows(conn, a["firm"], "signin.refused")[-1]["after"]["reason"] == "unknown_email"
    # An agent or system actor with that address is not staff.
    conn.execute("insert into actor (firm_id, kind, name, email) values (%s, 'agent', 'Not staff', %s)", (a["firm"], stranger["email"]))
    assert refused(hand_in(site, neon.token(stranger)), 403)
    # Someone turned off is refused, and the refusal is pinned to their own firm only.
    cli = cmd.add_actor(conn, b["firm"], "system", "cli")
    before = len(audit_rows(conn, a["firm"], "signin.refused"))
    cmd.set_staff_signin(conn, b["firm"], cli, "Spare Admin", email=f"spare.{b['tag']}@made-up.invalid", role="admin")   # the firm keeps an admin
    cmd.set_staff_signin(conn, b["firm"], cli, b["staff_name"], active=False)
    assert refused(hand_in(site, neon.token(b["user"])), 403)
    assert audit_rows(conn, b["firm"], "signin.refused")[-1]["after"]["reason"] == "inactive_staff"
    assert len(audit_rows(conn, a["firm"], "signin.refused")) == before
    # The address of a person linked to one Neon Auth account does not let a second account in.
    sign_in(site, "a")
    twin = neon_user(conn, a["email"])
    assert refused(hand_in(site, neon.token(twin), site["new_browser"]()), 403)
    assert audit_rows(conn, a["firm"], "signin.refused")[-1]["after"]["reason"] == "linked_to_another_account"
    assert conn.execute("select count(*) from actor").fetchone()[0] == actors + 4       # the agent row above, the spare admin, and each firm's "signin" system actor for refusals: nobody from signing in
    assert sessions(conn, a) == 1 and sessions(conn, b) == 0


def test_the_token_endpoint_only_answers_the_sign_in_page(conn, site):
    b, token = site["browser"], site["neon"].token(site["a"]["user"])
    body = {"token": token, "next": "/"}
    assert b.post("/auth/neon", json=body).status_code == 403                                                  # no Origin
    assert b.post("/auth/neon", json=body, headers={"origin": "https://elsewhere.invalid"}).status_code == 403
    assert b.post("/auth/neon", json=body, headers={"origin": SITE, "sec-fetch-site": "cross-site"}).status_code == 403
    assert b.post("/auth/neon", json=body, headers={"referer": SITE + "/login"}).status_code == 403            # a Referer alone is not enough here
    form = b.post("/auth/neon", content=f'{{"token": "{token}"}}', headers={"origin": SITE, "content-type": "text/plain"})
    assert form.status_code == 403 and "sign-in page" in form.json()["error"]
    assert sessions(conn, site["a"]) == 0 and site["neon"].jwks_fetches == 0
    assert hand_in(site, token).status_code == 200                                                             # none of those used the token up


def test_too_many_refused_tokens_from_one_address(conn, site):
    for _ in range(signin.FAILED_LIMIT):
        assert refused(hand_in(site, "not-a-token"))
    r = hand_in(site, site["neon"].token(site["a"]["user"]))        # a good one is turned away unread too, for the rest of the window
    assert r.status_code == 429 and r.headers["retry-after"] == str(signin.RATE_SECONDS) and "Too many sign-in attempts" in r.json()["message"]
    # Repeats of one refusal are thinned out in the audit trail: the 1st and the 10th are written, not all ten.
    rows = [x["after"] for x in audit_rows(conn, site["a"]["firm"], "signin.refused") if x["after"].get("cause") == "not a signed token"]
    assert rows[-1] == {"reason": "invalid_token", "cause": "not a signed token", "times_this_hour": 10} and "times_this_hour" not in rows[-2]


# ---- signed in: every request is checked

def test_writes_need_this_site_and_the_sessions_write_token(conn, site):
    b, a = site["browser"], site["a"]
    ok = sign_in(site, "a")
    url, new = f"/api/books/{a['book']}/accounts", {"name": "Lab Fees", "type": "Expense", "number": "6150", "dry_run": False}
    assert b.post(url, json=new).status_code == 403                                                    # no Origin, no token
    assert b.post(url, json=new, headers={"origin": SITE}).status_code == 403                          # this site, no write token
    assert b.post(url, json=new, headers={**ok, "x-ledger-token": "wrong"}).status_code == 403
    assert b.post(url, json=new, headers={**ok, "origin": "https://elsewhere.invalid"}).status_code == 403
    assert b.post(url, json=new, headers={**ok, "origin": "null"}).status_code == 403
    assert b.post(url, json=new, headers={"x-ledger-token": ok["x-ledger-token"], "referer": "https://elsewhere.invalid/page"}).status_code == 403
    # Another signed-in browser's write token is not this session's.
    other = site["new_browser"]()
    theirs = sign_in(site, "a", other)
    assert theirs["x-ledger-token"] != ok["x-ledger-token"] and b.post(url, json=new, headers=theirs).status_code == 403
    assert b.get(url, params={"text": "Lab Fees"}).json() == []                                        # nothing was saved
    saved = b.post(url, json=new, headers=ok)
    assert saved.status_code == 200 and saved.json()["saved"] is True
    assert b.post(url, json={**new, "name": "Lab Fees 2", "number": "6151"},
                  headers={"x-ledger-token": ok["x-ledger-token"], "referer": SITE + "/"}).status_code == 200    # no Origin: the Referer is this site's
    # Recorded under the signed-in person, from the web.
    who = conn.execute("select a.id, a.kind, e.via from audit_event e join actor a on a.id = e.actor_id where e.book_id = %s "
                       "and e.action = 'create' and e.table_name = 'account' order by e.id desc limit 1", (a["book"],)).fetchone()
    assert who == (a["staff"], "staff", "web")
    assert b.post(url, json={**new, "name": "Dry", "number": "6152", "dry_run": True}, headers=ok).json()["saved"] is False


def test_an_origin_that_cannot_be_read_is_refused_not_an_error(conn, site):
    """Origin and Referer are whatever the client sends. One with a port that is not a number, or a broken
    bracket, is another site's: refused like any other, on a write, at the token endpoint and at sign-out."""
    b, a = site["browser"], site["a"]
    ok = sign_in(site, "a")
    url, new = f"/api/books/{a['book']}/accounts", {"name": "Odd Origin", "type": "Expense", "number": "6160", "dry_run": False}
    for odd in ("https://books.made-up.invalid:https", "https://[::1", "http://[zz]", "https://books.made-up.invalid:99999"):
        assert b.post(url, json=new, headers={**ok, "origin": odd}).status_code == 403, odd
        assert b.post(url, json=new, headers={"x-ledger-token": ok["x-ledger-token"], "referer": odd + "/page"}).status_code == 403, odd
        assert b.post("/auth/neon", json={"token": site["neon"].token(a["user"])}, headers={"origin": odd}).status_code == 403, odd
        assert b.post("/logout", headers={"origin": odd}).status_code == 403, odd
        assert b.post("/mcp", json={}, headers={"origin": odd, "authorization": "Bearer qba_made_up"}).status_code == 403, odd
    assert b.get(url, params={"text": "Odd Origin"}).json() == [] and b.get("/api/books").status_code == 200     # nothing saved, still signed in


def test_only_this_sites_host_is_answered_and_other_sites_cannot_read(conn, site):
    b = site["browser"]
    sign_in(site, "a")
    for host in ("elsewhere.invalid", "books.made-up.invalid.elsewhere.invalid", "127.0.0.1:8765", "localhost", "books.made-up.invalid:8443"):
        for path in ("/api/books", "/", "/login", "/static/app.css", "/mcp"):
            r = b.get(path, headers={"host": host})
            assert r.status_code == 403 and "its own address" in r.json()["error"], (host, path)
    for how in ("cross-site", "same-site"):
        assert b.get("/api/books", headers={"sec-fetch-site": how}).status_code == 403                  # a page of another site, signed-in visitor
    assert b.get("/api/books", headers={"sec-fetch-site": "same-origin"}).status_code == 200
    assert b.get("/api/books").headers["cache-control"] == "no-store"


def test_sign_out_and_sessions_that_end(conn, site):
    b, a = site["browser"], site["a"]
    ok = sign_in(site, "a")
    assert b.post("/logout").status_code == 403 and b.get("/api/books").status_code == 200             # another site cannot sign anyone out
    out = b.post("/logout", headers={"origin": SITE})
    assert out.status_code == 200 and out.json() == {"next": "/login?signed_out=1"} and "Max-Age=0" in out.headers["set-cookie"]
    assert sessions(conn, a) == 0 and b.get("/api/books").status_code == 401
    assert [(x["kind"], x["name"]) for x in audit_rows(conn, a["firm"], "session.signed_out")] == [("staff", a["staff_name"])]
    assert b.post("/logout", headers={"origin": SITE}).status_code == 200                               # signing out twice is not an error

    # Idle too long, past its end, or the person turned off: the very next request is refused.
    for ends in ("update staff_session set last_seen_at = now() - interval '61 minutes' where firm_id = %s",
                 "update staff_session set expires_at = now() - interval '1 second' where firm_id = %s",
                 "update actor set active = false where kind = 'staff' and firm_id = %s"):
        browser = site["new_browser"]()
        sign_in(site, "a", browser)
        assert browser.get("/api/books").status_code == 200
        conn.execute(ends, (a["firm"],))
        assert browser.get("/api/books").status_code == 401 and browser.get("/").status_code == 303, ends
        conn.execute("update actor set active = true where kind = 'staff' and firm_id = %s", (a["firm"],))
        conn.execute("delete from staff_session where firm_id = %s", (a["firm"],))
    assert ok


def test_each_request_uses_one_pooled_connection_and_gives_it_back_clean(conn, site):
    b, a = site["browser"], site["a"]
    ok = sign_in(site, "a")
    before = db.activity()
    assert b.get(f"/api/books/{a['book']}/accounts").status_code == 200 and db.activity() == before + 1
    refused_write = b.post(f"/api/books/{a['book']}/entries", headers=ok,
                           json={"date": "2026-03-01", "lines": [{"account": "6200", "debit": "1.00"}, {"account": "1000", "credit": "2.00"}], "dry_run": False})
    assert refused_write.status_code == 400
    stats = db.pool().get_stats()
    assert stats.get("pool_size", 0) <= 5 and stats.get("requests_waiting", 0) == 0
    with db.pooled() as c:          # whatever the last request did, the next one starts clean
        assert c.autocommit and c.info.transaction_status == c.info.transaction_status.IDLE
        assert c.execute("show search_path").fetchone()[0].replace(" ", "") == "gl,public"
    # Several requests at once: each has its own connection, so one firm's request never rides on another's.
    import concurrent.futures
    other = site["new_browser"]()
    sign_in(site, "b", other)
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        jobs = [pool.submit(lambda br=br: [x["name"] for x in br.get("/api/books").json()]) for br in (b, other) * 12]
        seen = [j.result() for j in jobs]
    assert seen == [[a["book_name"]], [site["b"]["book_name"]]] * 12


def test_a_read_runs_on_a_connection_that_cannot_write(conn, site):
    import psycopg
    b, a = site["browser"], site["a"]
    ok = sign_in(site, "a")
    token = b.cookies.get(settings().cookie)
    assert token
    c, who = auth._session(token, 30, True)          # what the guard does for a GET
    try:
        assert who["firm_id"] == a["firm"]
        assert c.execute("show default_transaction_read_only").fetchone()[0] == "on"
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            c.execute("insert into signin_rate (kind, key, window_start, hits) values ('failed', 'made-up-read', now(), 1)")
    finally:
        db.checkin(c)
    # Back in the pool the setting is gone, so the write that follows on the same connection goes through.
    with db.pooled() as c:
        assert c.execute("show default_transaction_read_only").fetchone()[0] == "off"
    c, who = auth._session(token, 30)                # a write's connection
    try:
        assert c.execute("show default_transaction_read_only").fetchone()[0] == "off"
    finally:
        db.checkin(c)
    assert b.get(f"/api/books/{a['book']}/accounts").status_code == 200
    r = b.post(f"/api/books/{a['book']}/entries", headers=ok,
               json={"date": "2026-03-01", "lines": [{"account": "6200", "debit": "1.00"}, {"account": "1000", "credit": "1.00"}], "dry_run": False})
    assert r.status_code == 200, r.text
    assert conn.execute("select count(*) from signin_rate where key = 'made-up-read'").fetchone()[0] == 0
    # No session: nothing is checked out and nothing is set.
    assert auth._session("not-a-session", 30, True) == (None, None) and auth._session(None, 30, True) == (None, None)


# ---- the scheduler's upkeep route

def test_upkeep_route(conn, site):
    b, a = site["browser"], site["a"]
    sign_in(site, "a")
    conn.execute("insert into staff_session (firm_id, actor_id, token_hash, expires_at) values (%s, %s, 'made-up-hash', now() - interval '1 hour')",
                 (a["firm"], a["staff"]))
    conn.execute("insert into signin_rate (kind, key, window_start, hits) values ('failed', 'made-up', now() - interval '3 days', 4)")
    conn.execute("insert into signin_token_used (token_hash, expires_at) values ('made-up-old', now() - interval '1 hour')")
    go = {"authorization": f"Bearer {CRON}"}
    for header in ({}, {"authorization": ""}, {"authorization": CRON}, {"authorization": f"Bearer {CRON}x"}, {"authorization": f"Bearer {CRON[:-1]}"},
                   {"authorization": f"bearer {CRON}"}, {"authorization": "Bearer wrong"}, {"authorization": f"Basic {CRON}"}):
        r = site["new_browser"]().get(auth.UPKEEP_PATH, headers=header)
        assert r.status_code == 401 and r.json() == {"detail": "Not authorized."} and CRON not in r.text, header
    assert b.get(f"{auth.UPKEEP_PATH}?secret={CRON}").status_code == 401            # only the header counts; a staff session does not either
    assert b.post(auth.UPKEEP_PATH, headers=go).status_code in (403, 405)
    assert sessions(conn, a) == 2
    done = site["new_browser"]().get(auth.UPKEEP_PATH, headers={**go, "host": "qb-clone-made-up.vercel.invalid"})   # whatever name the scheduler calls by
    assert done.status_code == 200 and done.headers["cache-control"] == "no-store"
    assert done.json() == {"ran": True, "done": {"sessions": 1, "signin_tokens": 1, "signin_codes": 0, "signin_pending": 0, "signin_counters": 1,
                                                 "oauth_codes": 0, "oauth_tokens": 0, "oauth_clients": 0,
                                                 "bank_feeds": {"ran": False, "why": "bank feeds are not set up"}}}
    assert sessions(conn, a) == 1 and b.get("/api/books").status_code == 200        # the live session is untouched
    assert site["new_browser"]().get("/internal/anything-else").status_code == 303   # nothing else under /internal is open
    # Without the secret set, the route does not exist.
    with TestClient(create_app(settings=settings()), base_url=SITE, follow_redirects=False) as http:
        assert http.get(auth.UPKEEP_PATH).status_code == 404 and http.get(auth.UPKEEP_PATH, headers={"authorization": "Bearer None"}).status_code == 404


def test_a_second_pass_while_one_runs_does_nothing(conn, site):
    from ledger import upkeep
    with conn.transaction():
        conn.execute("select pg_advisory_xact_lock(%s)", (upkeep.LOCK,))
        r = site["browser"].get(auth.UPKEEP_PATH, headers={"authorization": f"Bearer {CRON}"})
        assert r.status_code == 200 and r.json() == {"ran": False, "why": "another pass is running"}


# ---- the command line: who may sign in

def test_staff_command(conn, site, capsys):
    a = site["a"]
    firm = ["--firm", a["firm_name"]]
    new = f"dana.{a['tag']}@made-up.invalid"
    assert main(["staff", *firm, "--name", "Dana Field", "--email", new.upper()]) == 0
    assert f"Dana Field: signs in as {new}, staff, active." in capsys.readouterr().out
    assert main(["staff", *firm]) == 0
    listed = capsys.readouterr().out
    assert f"Dana Field: {new}, staff, no authenticator yet, 0 open session(s)" in listed and f"{a['staff_name']}: {a['email']}, admin" in listed
    row = audit_rows(conn, a["firm"], "staff.signin_set")[-1]
    assert (row["kind"], row["name"], row["via"], row["before"], row["after"]) == ("system", "cli", "cli", None, {"email": new, "active": True, "role": "staff", "sessions_ended": 0})
    # Refused: not an address, an address someone else signs in with (in any firm), a name that is not there, a firm that is not there.
    for args, says in ((["--name", "Dana Field", "--email", "not-an-address"], "is not an email address"),
                       (["--name", "Dana Field", "--email", site["b"]["email"]], "already the sign-in email of"),
                       (["--name", "Nobody Here", "--off"], "no staff member called"),
                       (["--name", "Dana Field"], "Give --email, --off, --on, --reset-link, --reset-mfa or --role")):
        assert main(["staff", *firm, *args]) == 1 and says in capsys.readouterr().out, args
    assert main(["staff", "--firm", "No Such Firm", "--name", "Dana Field", "--email", new]) == 1 and "no firm called" in capsys.readouterr().out
    # A changed address forgets the linked account and ends the person's sessions; so does turning them off.
    sign_in(site, "a")
    moved = f"moved.{a['tag']}@made-up.invalid"
    assert main(["staff", *firm, "--name", a["staff_name"], "--email", moved]) == 0 and "1 session(s) ended" in capsys.readouterr().out
    assert site["browser"].get("/api/books").status_code == 401
    assert conn.execute("select signin_subject, email from actor where id = %s", (a["staff"],)).fetchone() == (None, moved)
    assert refused(hand_in(site, site["neon"].token(a["user"]), site["new_browser"]()), 403)          # the old address no longer signs in
    # --reset-link forgets the linked account and leaves the address: the account at Neon Auth was made again (or
    # the app points at another Neon Auth), so the one on file can never sign in. The next sign-in links afresh.
    first, linked = neon_user(conn, moved), site["new_browser"]()
    assert hand_in(site, site["neon"].token(first), linked).status_code == 200
    assert conn.execute("select signin_subject from actor where id = %s", (a["staff"],)).fetchone()[0] == first["id"]
    remade = neon_user(conn, moved)
    assert refused(hand_in(site, site["neon"].token(remade), site["new_browser"]()), 403)             # same address, another account: refused
    assert main(["staff", *firm, "--name", a["staff_name"], "--reset-link"]) == 0 and "1 session(s) ended" in capsys.readouterr().out
    assert conn.execute("select signin_subject, email from actor where id = %s", (a["staff"],)).fetchone() == (None, moved)
    assert linked.get("/api/books").status_code == 401
    assert hand_in(site, site["neon"].token(remade), site["new_browser"]()).status_code == 200
    assert conn.execute("select signin_subject from actor where id = %s", (a["staff"],)).fetchone()[0] == remade["id"]
    assert main(["staff", *firm, "--name", "Dana Field", "--reset-link"]) == 0 and "session(s) ended" not in capsys.readouterr().out   # nothing linked: nothing ends
    # The firm's only admin cannot be turned off; with a second admin they can.
    assert main(["staff", *firm, "--name", a["staff_name"], "--off"]) == 1 and "only active admin" in capsys.readouterr().out
    assert main(["staff", *firm, "--name", "Dana Field", "--role", "admin"]) == 0 and "admin, active" in capsys.readouterr().out
    assert main(["staff", *firm, "--name", a["staff_name"], "--off"]) == 0 and "turned off" in capsys.readouterr().out
    assert main(["staff", *firm, "--name", a["staff_name"], "--on"]) == 0 and "active" in capsys.readouterr().out
    assert main(["upkeep"]) == 0 and "sessions" in capsys.readouterr().out


def test_verifier_alone():
    """The key set is fetched once, and an unknown key id does not become a stream of fetches."""
    neon = FakeNeon()
    v = neonauth.Verifier(AUTH_URL, http=neon.client())
    user = {"id": str(uuid.uuid4()), "email": "someone@made-up.invalid"}
    assert v.issuer == ORIGIN and v.verify(neon.token(user))["sub"] == user["id"] and neon.jwks_fetches == 1
    for _ in range(5):
        with pytest.raises(neonauth.SignInError, match="does not publish"):
            v.verify(neon.token(user, sign_with=(str(uuid.uuid4()), neon.key)))
    assert neon.jwks_fetches == 1           # asked again at most once a minute
    down = neonauth.Verifier(AUTH_URL, http=httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(503))))
    with pytest.raises(neonauth.SignInError, match="provider_unreachable"):
        down.verify(neon.token(user))
    # Neon Auth goes down after its keys were read: a stream of made-up key ids is one failed fetch a minute, not
    # one each, and a token signed with a key already known still passes.
    state = {"down": False, "asked": 0}

    def sometimes(request):
        state["asked"] += 1
        return httpx.Response(503) if state["down"] else neon.handle(request)
    v = neonauth.Verifier(AUTH_URL, http=httpx.Client(transport=httpx.MockTransport(sometimes)))
    assert v.verify(neon.token(user))["sub"] == user["id"] and state["asked"] == 1
    state["down"] = True
    v._keys._fetched_at -= neonauth.KEY_REFETCH_SECONDS + 1
    with pytest.raises(neonauth.SignInError, match="provider_unreachable"):
        v.verify(neon.token(user, sign_with=(str(uuid.uuid4()), neon.key)))
    for _ in range(5):
        with pytest.raises(neonauth.SignInError, match="does not publish"):
            v.verify(neon.token(user, sign_with=(str(uuid.uuid4()), neon.key)))
    assert state["asked"] == 2 and v.verify(neon.token(user))["sub"] == user["id"]
    # An address nobody can read is no origin at all, and never an error.
    assert [neonauth.origin(x) for x in ("https://a:b", "https://[::1", "http://[zz]", "https://a.invalid:99999")] == ["", "", "", ""]
    assert [neonauth.origin(x) for x in ("null", "", None)] == ["://", "://", "://"]
    assert neonauth.origin("HTTPS://Books.Made-Up.invalid:8443/x?y") == "https://books.made-up.invalid:8443"
    assert neonauth.identity({"sub": 7, "email": "a@b.invalid", "emailVerified": True}) == ("7", "a@b.invalid", None)
    assert neonauth.identity({"sub": "x", "email": "nonsense", "emailVerified": True})[1] is None
