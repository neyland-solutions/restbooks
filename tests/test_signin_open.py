"""Sign-in without Neon: a code sent by email, and OpenID Connect, run by this server. End to end against
a fake mail server and a fake OpenID provider that live in this file. No network. Made-up people only."""
import base64
import json
import os
import time
import uuid
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient

from ledger import commands as cmd, db, signin, upkeep
from ledger.web import auth, mail
from ledger.web.app import create_app
from test_signin import enter_code  # noqa: F401

SITE = "https://books.made-up.invalid"
ISSUER = "https://id.made-up.invalid"
CLIENT_ID = "made-up-client"
CLIENT_KEY = "made-up-client-key-0123456789"
CRON = "made-up-cron-secret-0123456789"


class FakeMail:
    """Takes the codes the server would email."""

    def __init__(self, fail: bool = False):
        self.sent, self.fail = [], fail

    def send_code(self, site, to, code, minutes):
        if self.fail:
            raise mail.MailError("made-up failure")
        self.sent.append({"site": site, "to": to, "code": code, "minutes": minutes})

    def last(self, to: str) -> str:
        return [m["code"] for m in self.sent if m["to"] == to][-1]


def _b64(n: int) -> str:
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class FakeProvider:
    """As much of an OpenID provider as the server talks to: its settings, its keys and its token endpoint.
    The authorize step happens in the browser; tests call authorize() for what the provider would send back."""

    def __init__(self):
        self.key, self.kid = rsa.generate_private_key(public_exponent=65537, key_size=2048), "k1"
        self.codes = {}         # code -> claims the ID token will carry
        self.token_posts = []
        self.issuer = ISSUER

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handle))

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == ISSUER + "/.well-known/openid-configuration":
            return httpx.Response(200, json={"issuer": self.issuer, "authorization_endpoint": ISSUER + "/authorize",
                                             "token_endpoint": ISSUER + "/token", "jwks_uri": ISSUER + "/jwks"})
        if url == ISSUER + "/jwks":
            pub = self.key.public_key().public_numbers()
            return httpx.Response(200, json={"keys": [{"kty": "RSA", "kid": self.kid, "alg": "RS256", "use": "sig",
                                                       "n": _b64(pub.n), "e": _b64(pub.e)}]})
        if url == ISSUER + "/token" and request.method == "POST":
            form = parse_qs(request.content.decode())
            self.token_posts.append(form)
            claims = self.codes.pop(form.get("code", [""])[0], None)
            if claims is None or form.get("client_" + "secret") != [CLIENT_KEY]:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(200, json={"id_token": jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": self.kid}),
                                             "token_type": "Bearer"})
        return httpx.Response(404)

    def authorize(self, location: str, sub: str, email: str, **over) -> tuple[str, str]:
        """What the provider does after the person signs in there: a code for the claims, sent back with the state.
        Returns (code, state)."""
        q = {k: v[0] for k, v in parse_qs(urlsplit(location).query).items()}
        assert q["client_id"] == CLIENT_ID and q["code_challenge_method"] == "S256" and q["redirect_uri"] == SITE + "/auth/oidc/callback"
        now = int(time.time())
        code = uuid.uuid4().hex
        self.codes[code] = {"iss": ISSUER, "aud": CLIENT_ID, "sub": sub, "email": email, "email_verified": True, "iat": now,
                            "exp": now + 600, "nonce": q["nonce"], **over}
        return code, q["state"]


def settings(**over) -> auth.Settings:
    return auth.Settings(**{"base_url": SITE, "smtp": mail.Smtp(host="smtp.made-up.invalid", port=587, sender="books@made-up.invalid"),
                            "oidc_issuer": ISSUER, "oidc_client_id": CLIENT_ID, "oidc_client_key": CLIENT_KEY,
                            "oidc_label": "Sign in with Made-up ID", "cron_secret": CRON, **over})


def make_staff(conn, label: str) -> dict:
    tag = uuid.uuid4().hex[:8]
    firm_id = cmd.create_firm(conn, f"{label} Bookkeeping {tag}")
    cli = cmd.add_actor(conn, firm_id, "system", "cli")
    email = f"{label.lower()}.{tag}@made-up.invalid"
    staff = cmd.set_staff_signin(conn, firm_id, cli, f"{label} Preparer", email=email)
    return {"firm": firm_id, "staff": staff["id"], "email": email}


@pytest.fixture
def site(conn):
    conn.execute("delete from signin_rate")
    conn.execute("delete from signin_code")
    db.close_pool()
    s = {"mail": FakeMail(), "idp": FakeProvider(), "a": make_staff(conn, "Avocet"), "b": make_staff(conn, "Bittern")}
    s["app"] = create_app(settings=settings(), http=s["idp"].client(), mailer=s["mail"])
    s["browser"] = TestClient(s["app"], base_url=SITE, follow_redirects=False)
    yield s
    db.close_pool()
    conn.execute("delete from signin_rate")


def post(s, path, data, browser=None, origin=SITE):
    return (browser or s["browser"]).post(path, data=data, headers={"origin": origin} if origin else {})


def signed_in(s, browser=None) -> dict | None:
    r = (browser or s["browser"]).get("/api/session")
    return r.json() if r.status_code == 200 else None


# ---- settings

KEY = {"LEDGER_MFA_KEY": os.environ["LEDGER_MFA_KEY"]}
BASE = {**KEY, "LEDGER_DATABASE_URL": "postgresql://made-up-host.invalid/none", "LEDGER_BASE_URL": SITE}
SMTP = {"LEDGER_SMTP_HOST": "smtp.made-up.invalid", "LEDGER_SMTP_FROM": "books@made-up.invalid"}
OIDC = {"LEDGER_OIDC_ISSUER": ISSUER, "LEDGER_OIDC_CLIENT_ID": CLIENT_ID, "LEDGER_OIDC_CLIENT_" + "SECRET": CLIENT_KEY}


def test_settings_for_email_codes_and_openid():
    s = auth.Settings.from_env({**BASE, **SMTP, "LEDGER_SMTP_USER": "made-up", "LEDGER_SMTP_" + "PASSWORD": "made-up-login"})
    assert s.open_signin and s.email_codes and not s.dev_mode and s.neon_auth_url is None and s.oidc_issuer is None
    assert (s.smtp.port, s.smtp.security, s.smtp.user) == (587, "starttls", "made-up") and "made-up-login" not in repr(s)
    s = auth.Settings.from_env({**BASE, **OIDC, "LEDGER_OIDC_LABEL": "Sign in with Google"})
    assert s.open_signin and not s.email_codes and s.oidc_issuer == ISSUER and s.oidc_label == "Sign in with Google"
    assert CLIENT_KEY not in repr(s)
    both = auth.Settings.from_env({**BASE, **SMTP, **OIDC, "LEDGER_SMTP_SECURITY": "tls"})
    assert both.email_codes and both.oidc_issuer and both.smtp.port == 465
    trial = auth.Settings.from_env({**KEY, "LEDGER_BASE_URL": "http://localhost:8775", "LEDGER_EMAIL_CODES_TO_LOG": "1"})
    assert trial.codes_to_log and isinstance(trial.mailer(), mail.LogMailer)


@pytest.mark.parametrize("env, says", [
    ({**BASE, **SMTP, "LEDGER_NEON_AUTH_URL": "https://ep-made-up.neonauth.test/neondb/auth"}, "Choose one way to sign in"),
    ({**SMTP}, "Also set LEDGER_BASE_URL"),
    ({**BASE, "LEDGER_SMTP_HOST": "smtp.made-up.invalid"}, "LEDGER_SMTP_FROM must be"),
    ({**BASE, "LEDGER_SMTP_FROM": "books@made-up.invalid"}, "Also set LEDGER_SMTP_HOST"),
    ({**BASE, **SMTP, "LEDGER_SMTP_SECURITY": "maybe"}, "LEDGER_SMTP_SECURITY must be"),
    ({**BASE, **SMTP, "LEDGER_SMTP_SECURITY": "none", "LEDGER_SMTP_USER": "x"}, "in the clear"),
    ({**BASE, **SMTP, "LEDGER_EMAIL_CODES_TO_LOG": "1"}, "both set"),
    ({**BASE, "LEDGER_EMAIL_CODES_TO_LOG": "1"}, "this machine only"),
    ({**BASE, "LEDGER_OIDC_ISSUER": ISSUER}, "Also set LEDGER_OIDC_CLIENT_ID"),
    ({**BASE, **OIDC, "LEDGER_OIDC_ISSUER": "http://id.made-up.invalid"}, "LEDGER_OIDC_ISSUER must use https"),
    ({"LEDGER_BASE_URL": SITE}, "or set up email codes"),
])
def test_settings_that_refuse_to_start(env, says):
    with pytest.raises(auth.ConfigError, match=says):
        auth.Settings.from_env(env)


# ---- a code sent by email

def test_a_code_by_email_signs_a_staff_member_in(site, conn):
    a = site["a"]
    page = site["browser"].get("/login")
    assert page.status_code == 200 and "Email me a code" in page.text and "Sign in with Made-up ID" in page.text
    assert "neon" not in page.text.lower() and "<script" not in page.text
    r = post(site, "/auth/email/start", {"email": a["email"].upper(), "next": "/books"})
    assert r.status_code == 200 and "a code is on its way" in r.text and 'action="/auth/email/check"' in r.text
    assert [m["to"] for m in site["mail"].sent] == [a["email"]] and site["mail"].sent[0]["site"] == "books.made-up.invalid"
    code = site["mail"].last(a["email"])
    assert conn.execute("select count(*) from signin_code where code_hash like %s", (f"%{code}%",)).fetchone()[0] == 0     # only a hash is kept
    r = post(site, "/auth/email/check", {"email": a["email"], "code": code, "next": "/books"})
    assert r.status_code == 303 and r.headers["location"] == "/mfa?next=%2Fbooks" and "__Host-ledger_session" in r.headers["set-cookie"]
    assert signed_in(site) is None                          # the code from the authenticator is still to come
    assert 'href="/books"' in enter_code(site["browser"], a["email"], next="/books").text
    who = signed_in(site)
    assert who and who["staff"] == "Avocet Preparer"
    # Good once.
    other = TestClient(site["app"], base_url=SITE, follow_redirects=False)
    assert post(site, "/auth/email/check", {"email": a["email"], "code": code}, other).status_code == 400 and signed_in(site, other) is None
    assert site["browser"].post("/logout", headers={"origin": SITE, "x-ledger-token": who["token"]}).status_code == 200
    assert signed_in(site) is None


def test_the_page_says_the_same_for_an_address_nobody_has(site):
    r = post(site, "/auth/email/start", {"email": "nobody@made-up.invalid"})
    assert r.status_code == 200 and "a code is on its way" in r.text and site["mail"].sent == []


def test_wrong_codes_count_and_then_the_code_is_gone(site, conn):
    a = site["a"]
    post(site, "/auth/email/start", {"email": a["email"]})
    code = site["mail"].last(a["email"])
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(signin.CODE_TRIES):
        r = post(site, "/auth/email/check", {"email": a["email"], "code": wrong})
        assert r.status_code == 400 and "not right" in r.text and "set-cookie" not in r.headers
    conn.execute("delete from signin_rate")     # the address is not what stops it here: the code is spent
    assert post(site, "/auth/email/check", {"email": a["email"], "code": code}).status_code == 400 and signed_in(site) is None
    refusals = conn.execute("select count(*) from audit_event where firm_id = %s and action = 'signin.refused'", (a["firm"],)).fetchone()[0]
    assert refusals >= 1


def test_asking_again_replaces_the_code_and_mail_is_limited(site, conn):
    a = site["a"]
    post(site, "/auth/email/start", {"email": a["email"]})
    first = site["mail"].last(a["email"])
    post(site, "/auth/email/start", {"email": a["email"]})
    second = site["mail"].last(a["email"])
    if first != second:
        assert post(site, "/auth/email/check", {"email": a["email"], "code": first}).status_code == 400
    for _ in range(signin.CODE_EMAIL_LIMIT + 2):
        post(site, "/auth/email/start", {"email": a["email"]})
    assert len([m for m in site["mail"].sent if m["to"] == a["email"]]) == signin.CODE_EMAIL_LIMIT


def test_another_site_cannot_post_the_forms(site):
    a = site["a"]
    assert post(site, "/auth/email/start", {"email": a["email"]}, origin="https://evil.made-up.invalid").status_code == 403
    assert post(site, "/auth/email/start", {"email": a["email"]}, origin=None).status_code == 403
    assert site["mail"].sent == []


def test_a_mail_server_that_fails_says_so(conn):
    conn.execute("delete from signin_rate")
    db.close_pool()
    a = make_staff(conn, "Curlew")
    app = create_app(settings=settings(oidc_issuer=None), mailer=FakeMail(fail=True))
    browser = TestClient(app, base_url=SITE, follow_redirects=False)
    assert "Made-up ID" not in browser.get("/login").text
    r = browser.post("/auth/email/start", data={"email": a["email"]}, headers={"origin": SITE})
    assert r.status_code == 503 and "could not be sent" in r.text
    assert browser.get("/auth/oidc/start").status_code == 404      # OpenID is not set up here
    db.close_pool()


def test_an_inactive_staff_member_gets_no_code(site, conn):
    a = site["a"]
    conn.execute("update actor set active = false where id = %s", (a["staff"],))
    post(site, "/auth/email/start", {"email": a["email"]})
    assert site["mail"].sent == []


# ---- OpenID Connect

def start(site, browser=None, next="/"):
    r = (browser or site["browser"]).get("/auth/oidc/start", params={"next": next})
    assert r.status_code == 303 and r.headers["location"].startswith(ISSUER + "/authorize?")
    return r.headers["location"]


def test_openid_signs_a_staff_member_in_and_links_the_account(site, conn):
    a, idp = site["a"], site["idp"]
    code, state = idp.authorize(start(site, next="/reports"), "sub-avocet", a["email"])
    r = site["browser"].get("/auth/oidc/callback", params={"code": code, "state": state})
    assert r.status_code == 303 and r.headers["location"] == "/mfa?next=%2Freports" and signed_in(site) is None
    enter_code(site["browser"], a["email"])
    assert signed_in(site)["staff"] == "Avocet Preparer"
    assert idp.token_posts[-1]["code_verifier"][0] and idp.token_posts[-1]["redirect_uri"] == [SITE + "/auth/oidc/callback"]
    linked = conn.execute("select signin_issuer, signin_subject from actor where id = %s", (a["staff"],)).fetchone()
    assert linked == (ISSUER, "sub-avocet")
    # The state is good once.
    assert site["browser"].get("/auth/oidc/callback", params={"code": code, "state": state}).status_code == 400


def test_openid_answers_that_are_refused(site, conn):
    a, b, idp = site["a"], site["b"], site["idp"]
    # Back in a different browser than the one that set out.
    code, state = idp.authorize(start(site), "sub-a", a["email"])
    stranger = TestClient(site["app"], base_url=SITE, follow_redirects=False)
    assert stranger.get("/auth/oidc/callback", params={"code": code, "state": state}).status_code == 400 and signed_in(site, stranger) is None
    # The provider does not say the email is verified.
    code, state = idp.authorize(start(site), "sub-a", a["email"], email_verified=False)
    assert site["browser"].get("/auth/oidc/callback", params={"code": code, "state": state}).status_code == 403 and signed_in(site) is None
    # A token made for another sign-in (its nonce does not match).
    code, state = idp.authorize(start(site), "sub-a", a["email"], nonce="another")
    assert site["browser"].get("/auth/oidc/callback", params={"code": code, "state": state}).status_code == 400
    # For another application.
    code, state = idp.authorize(start(site), "sub-a", a["email"], aud="someone-else")
    assert site["browser"].get("/auth/oidc/callback", params={"code": code, "state": state}).status_code == 400
    # An address nobody here has: not set up.
    code, state = idp.authorize(start(site), "sub-z", "nobody@made-up.invalid")
    r = site["browser"].get("/auth/oidc/callback", params={"code": code, "state": state})
    assert r.status_code == 403 and "not set up" in r.text
    # Once linked, another provider account with the same address does not get in.
    code, state = idp.authorize(start(site), "sub-b", b["email"])
    assert site["browser"].get("/auth/oidc/callback", params={"code": code, "state": state}).status_code == 303
    other = TestClient(site["app"], base_url=SITE, follow_redirects=False)
    code, state = idp.authorize(start(site, other), "sub-b-second", b["email"])
    assert other.get("/auth/oidc/callback", params={"code": code, "state": state}).status_code == 403
    # The provider said no.
    location = start(site, other)
    state = parse_qs(urlsplit(location).query)["state"][0]
    assert other.get("/auth/oidc/callback", params={"error": "access_denied", "state": state}).status_code == 400


def test_a_provider_that_names_another_issuer_is_not_used(site):
    site["idp"].issuer = "https://someone-else.made-up.invalid"
    r = site["browser"].get("/auth/oidc/start")
    assert r.status_code == 503 and "could not be reached" in r.text


def test_upkeep_clears_old_codes_and_pending_sign_ins(site, conn):
    post(site, "/auth/email/start", {"email": site["a"]["email"]})
    start(site)
    conn.execute("update signin_code set expires_at = now() - interval '1 minute'")
    conn.execute("update signin_oidc_pending set expires_at = now() - interval '1 minute'")
    done = signin.sweep(conn, 60)
    assert done["signin_codes"] >= 1 and done["signin_pending"] >= 1


def test_setup_command_makes_the_firm_and_first_staff_member_once(conn, capsys):
    from ledger.__main__ import main
    tag = uuid.uuid4().hex[:8]
    args = ["setup", "--firm", f"Setup Bookkeeping {tag}", "--name", "Setup Preparer", "--email", f"setup.{tag}@made-up.invalid"]
    assert main(args) == 0 and main(args) == 0
    said = capsys.readouterr().out
    assert "made." in said and "already there." in said and f"setup.{tag}@made-up.invalid" in said
    assert conn.execute("select count(*) from firm where name = %s", (f"Setup Bookkeeping {tag}",)).fetchone()[0] == 1
    assert signin.staff_email(conn, f"SETUP.{tag}@made-up.invalid") == f"setup.{tag}@made-up.invalid"


def test_blank_or_label_only_settings_set_nothing_up():
    """What the example settings file leaves blank (port, security) or fills in alone (the button's words)
    does not count as half a sign-in."""
    s = auth.Settings.from_env({**BASE, "LEDGER_EMAIL_CODES_TO_LOG": "1", "LEDGER_BASE_URL": "http://localhost:8080",
                                "LEDGER_SMTP_PORT": "", "LEDGER_SMTP_SECURITY": "", "LEDGER_OIDC_LABEL": "Sign in with Google"})
    assert s.codes_to_log and s.oidc_issuer is None and s.smtp is None
    with pytest.raises(auth.ConfigError, match="sign-in is not configured"):
        auth.Settings.from_env({**BASE, "LEDGER_BASE_URL": "", "LEDGER_OIDC_LABEL": "Sign in with Google"})


def test_home_folders_keep_the_old_name_only_where_it_is_all_there_is(tmp_path, monkeypatch):
    import pathlib
    monkeypatch.setattr(pathlib.Path, "home", classmethod(lambda cls: tmp_path))
    assert db.home_folder("restbooks-dev", "qb-clone-dev") == tmp_path / "restbooks-dev"       # neither: the new name
    (tmp_path / "qb-clone-dev").mkdir()
    assert db.home_folder("restbooks-dev", "qb-clone-dev") == tmp_path / "qb-clone-dev"        # only the old one
    (tmp_path / "restbooks-dev").mkdir()
    assert db.home_folder("restbooks-dev", "qb-clone-dev") == tmp_path / "restbooks-dev"       # both: the new one
