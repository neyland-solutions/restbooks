"""The authenticator code of two-step sign-in (ledger/mfa.py, ledger/web/mfa_http.py): a session that owes one is
refused everywhere, how a person enrolls and recovers, the limits on guessing, resets, and what it means for
connectors and bank links. The firms here ask everyone for a code; turning it on by choice is in test_mfa_optional.py.
Made-up people and data only."""
import re
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from ledger import db, feeds, mfa, oauth, signin
from ledger.__main__ import main
from ledger.errors import CommandError
from ledger.web import auth
from test_connector import FORM, allow, authorize_query, connect, consent, exchange, pkce, register
from test_feeds import plaid  # noqa: F401  (a fixture)
from test_hardening import BODY, QUERY, fill, leaked, state, two  # noqa: F401  (two is a fixture)
from test_mcp_http import call, rpc
from test_roles import add_staff
from test_signin import HOSTED, SITE, app_code, audit_rows, enter_code, hand_in, sessions, shown_secret, sign_in, site  # noqa: F401  (site is a fixture)

COOKIE = "__Host-ledger_session"
HERE = {"origin": SITE}


@pytest.fixture(autouse=True)
def everyone(request, conn):
    if "site" in request.fixturenames:
        s = request.getfixturevalue("site")
        conn.execute("update firm set mfa_policy = 'everyone' where id in (%s, %s)", (s["a"]["firm"], s["b"]["firm"]))


def half(s, who="a", browser=None):
    """A browser whose person has signed in with Google and not entered a code yet."""
    browser = browser or s["new_browser"]()
    r = hand_in(s, s["neon"].token(s[who]["user"]), browser)
    assert r.status_code == 200 and r.json()["next"].startswith("/mfa")
    return browser


def enroll(s, who="a"):
    """Enroll a person: (browser, secret, recovery codes)."""
    browser = s["new_browser"]()
    assert hand_in(s, s["neon"].token(s[who]["user"]), browser).status_code == 200
    secret = shown_secret(browser.get("/mfa"))
    r = browser.post("/mfa/enroll", data={"code": app_code(secret)}, headers=HERE)
    assert r.status_code == 200, r.text
    return browser, secret, re.findall(r"<li><code>([A-Z0-9]{5}-[A-Z0-9]{5})</code></li>", r.text)


def send(browser, code, **more):
    return browser.post("/mfa/check", data={"code": code, **more}, headers=HERE)


def wrong_for(secret) -> str:
    """Six digits that are no code of this secret for the next minutes."""
    near = {app_code(secret, n) for n in range(-3, 10)}
    return next(c for c in (f"{n:06d}" for n in range(100)) if c not in near)


def fresh_clock(conn, person):
    """As if the last code had been used long ago: a test signs in faster than codes change."""
    conn.execute("update actor_mfa set last_step = 0 where actor_id = %s", (person["staff"],))


# ---- the codes and the key

def test_codes_match_the_standards_own_examples():
    secret = b"12345678901234567890"        # RFC 6238, appendix B (SHA-1), last six digits
    for when, code in ((59, "287082"), (1111111109, "081804"), (1111111111, "050471"), (1234567890, "005924"), (2000000000, "279037"), (20000000000, "353130")):
        assert mfa.code_at(secret, when // mfa.STEP_SECONDS) == code


@pytest.mark.parametrize("value, says", [("too-short", "32 random bytes"), ("!" * 43, "32 random bytes")])
def test_the_hosted_app_does_not_start_with_a_broken_key(value, says):
    for env in (HOSTED, {"LEDGER_BASE_URL": "http://localhost:8775", "LEDGER_EMAIL_CODES_TO_LOG": "1"}):
        with pytest.raises(auth.ConfigError, match=says):
            auth.Settings.from_env({**env, "LEDGER_MFA_KEY": value})
        assert not auth.Settings.from_env({**env, "LEDGER_MFA_KEY": mfa.new_key()}).dev_mode


def test_a_secret_opens_only_for_its_person_and_with_its_key(monkeypatch):
    blob = mfa._seal(b"made-up-secret-20byt", "person-1")
    assert b"made-up-secret" not in blob and mfa._unseal(blob, "person-1") == b"made-up-secret-20byt"
    with pytest.raises(CommandError, match="cannot be read"):
        mfa._unseal(blob, "person-2")
    monkeypatch.setenv("LEDGER_MFA_KEY", mfa.new_key())
    with pytest.raises(CommandError, match="cannot be read"):
        mfa._unseal(blob, "person-1")


# ---- a session without its code

@pytest.mark.parametrize("asked, enrolled_before", [("everyone", False), ("everyone", True), ("bank_links", True), ("optional", True)])
def test_a_session_without_its_code_is_refused_by_every_route(conn, site, two, asked, enrolled_before):  # noqa: F811
    """Every route of the app, by every method, with real ids, the session's cookie and its own right write token: when
    the firm asks everyone for a code, and when only the person turned it on."""
    a, _ = two
    conn.execute("update firm set mfa_policy = %s where id = %s", (asked, a["firm"]))
    if enrolled_before:
        enroll(site)
    http = half(site)
    before, checked = state(conn, a), 0
    ok = {**HERE, "x-ledger-token": signin.csrf(http.cookies.get(COOKIE))}
    elsewhere = {"/static", "/login", "/logout", "/auth/neon", "/internal/upkeep", "/plaid/webhook", "/mcp", "/oauth/register", "/oauth/token", "/oauth/revoke",
                 "/download/{token}", *auth.MFA_PATHS}       # these read no session, or end it, or are the code page itself
    for r in site["app"].routes:
        path = getattr(r, "path", None)
        if not path or path in elsewhere or path.startswith("/.well-known/"):
            continue
        for method in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
            answer = http.request(method, fill(path, a["book"], a["ids"]), params=QUERY, headers=ok, **({} if method in ("GET", "HEAD", "OPTIONS") else {"json": BODY}))
            if answer.status_code == 303:
                assert method in ("GET", "HEAD") and not path.startswith("/api/") and answer.headers["location"].startswith("/mfa?next="), (method, path)
            else:
                assert answer.status_code == 401, (method, path, answer.status_code)
                assert method == "HEAD" or answer.json()["mfa_needed"] is True, (method, path)
            assert not leaked(answer, a), (method, path)
            checked += 1
    assert checked >= 7 * 55 and state(conn, a) == before and sessions(conn, a) == (2 if enrolled_before else 1)
    # The very same browser, once the code is in.
    if enrolled_before:
        fresh_clock(conn, a)
    enter_code(http, a["user"]["email"])
    assert http.get("/api/books").status_code == 200


def test_banks_and_connectors_are_out_of_reach_before_the_code(conn, site, plaid):  # noqa: F811
    """The routes this was built for, one by one: allowing a connector, and starting, reconnecting or opening a bank link."""
    a = site["a"]
    link = str(feeds.start_link(conn, a["firm"], a["book"], a["staff"])["link_id"])
    http, root = half(site), f"/api/books/{a['book']}/bank/feeds"
    client_id = register(http).json()["client_id"]
    query = authorize_query(client_id, pkce()[1])
    ok = {**HERE, "x-ledger-token": signin.csrf(http.cookies.get(COOKIE))}
    away = http.get("/oauth/authorize?" + urlencode(query))
    assert away.status_code == 303 and away.headers["location"].startswith("/mfa?next=%2Foauth%2Fauthorize%3F")
    page = http.get(f"/bank-link/{link}")
    assert page.status_code == 303 and page.headers["location"] == f"/mfa?next=%2Fbank-link%2F{link}"
    for path, body in (("/oauth/allow", {"request": query, "allow": True}), (f"{root}/link", {"dry_run": False}), (f"{root}/{link}/reconnect", {"dry_run": False}),
                       (f"{root}/links/{link}/open", {"dry_run": False}), (f"{root}/check", {"dry_run": False}), ("/api/firm/staff/reset-mfa", {"name": a["staff_name"], "dry_run": False})):
        r = http.post(path, json=body, headers=ok)
        assert r.status_code == 401 and r.json()["mfa_needed"] is True, path
    assert plaid.calls == [] and conn.execute("select count(*) from oauth_code where actor_id = %s", (a["staff"],)).fetchone()[0] == 0
    assert conn.execute("select count(*) from bank_link_request where book_id = %s", (a["book"],)).fetchone()[0] == 1
    # With the code, the same page opens, and Plaid's address comes only from pressing its button.
    enter_code(http, a["user"]["email"])
    page = http.get(f"/bank-link/{link}")
    assert page.status_code == 200 and a["book_name"] in page.text and "plaid.example" not in page.text and plaid.calls == []
    ok = {**HERE, "x-ledger-token": re.search(r'data-token="([^"]+)"', page.text).group(1)}
    made = http.post(re.search(r'data-action="([^"]+)"', page.text).group(1), json={"dry_run": False}, headers=ok)
    assert made.status_code == 200 and made.json()["result"]["url"] == "https://hosted.plaid.example/1"
    # Another firm's person, code and all, finds nothing there.
    other = site["new_browser"]()
    sign_in(site, "b", other)
    page = other.get(f"/bank-link/{link}")
    assert page.status_code == 404 and a["book_name"] not in page.text and "no such bank link" in page.text


def test_a_session_from_before_two_step_sign_in_must_enter_a_code_too(conn, site):
    http, _, _ = enroll(site)
    conn.execute("update staff_session set mfa_at = null where actor_id = %s", (site["a"]["staff"],))
    assert http.get("/api/books").status_code == 401 and http.get("/").headers["location"].startswith("/mfa")


def test_a_session_waits_for_its_code_only_so_long(conn, site):
    http = half(site)
    assert http.get("/mfa").status_code == 200
    conn.execute("update staff_session set created_at = now() - make_interval(mins => %s) where actor_id = %s", (signin.PENDING_MINUTES + 1, site["a"]["staff"]))
    assert http.get("/mfa").headers["location"] == "/login"
    assert http.get("/api/books").json().get("mfa_needed") is None
    signin.sweep(conn, 60)
    assert sessions(conn, site["a"]) == 0


# ---- enrolling

def test_enrolling_shows_a_qr_code_and_recovery_codes_once_and_changes_the_session(conn, site):
    a, http = site["a"], half(site)
    page = http.get("/mfa", params={"next": "/#/reports"})
    assert page.status_code == 200 and "<svg" in page.text and "<script" not in page.text and page.headers["cache-control"] == "no-store"
    assert re.search(r'<svg [^>]*viewBox="0 0 \d+ \d+"', page.text) and not re.search(r"<svg [^>]*width=", page.text)   # it scales: a cut-off code cannot be scanned
    secret, before = shown_secret(page), http.cookies.get(COOKIE)
    assert shown_secret(http.get("/mfa")) == secret                 # loading it again keeps what was scanned
    assert shown_secret(half(site).get("/mfa")) != secret           # another browser gets its own
    r = http.post("/mfa/enroll", data={"code": wrong_for(secret)}, headers=HERE)
    assert r.status_code == 400 and "not right" in r.text and shown_secret(r) == secret and http.get("/api/books").status_code == 401
    r = http.post("/mfa/enroll", data={"code": app_code(secret), "next": "/#/reports"}, headers=HERE)
    codes = re.findall(r"<code>([A-Z0-9]{5}-[A-Z0-9]{5})</code>", r.text)
    assert r.status_code == 200 and len(set(codes)) == mfa.RECOVERY_CODES and 'href="/#/reports"' in r.text and r.headers["cache-control"] == "no-store"
    cookie = r.headers["set-cookie"]
    assert all(flag in cookie for flag in ("HttpOnly", "Secure", "SameSite=lax", "Path=/"))
    after = http.cookies.get(COOKIE)
    assert after != before and http.get("/api/books").status_code == 200
    old = site["new_browser"]()
    assert old.get("/api/books", headers={"cookie": f"{COOKIE}={before}"}).status_code == 401       # a cookie seen before the code is worth nothing
    assert http.get("/mfa").headers["location"] == "/"                                                    # done: nothing more to show
    # Nothing readable is kept: not the secret, not the recovery codes, in no table a backup would hold.
    kept = str([conn.execute(f"select array_agg(row_to_json(t)::text) from {t} t").fetchone() for t in ("actor_mfa", "mfa_recovery_code", "staff_session", "audit_event")])
    for hidden in (mfa.secret_text(secret), secret.hex(), *codes, *(c.replace("-", "") for c in codes)):
        assert hidden not in kept
    assert conn.execute("select mfa_pending_enc from staff_session where actor_id = %s and mfa_at is not null", (a["staff"],)).fetchone()[0] is None
    assert audit_rows(conn, a["firm"], "staff.mfa_enrolled")[0]["after"] == {"recovery_codes": 10}
    assert audit_rows(conn, a["firm"], "session.mfa_passed")[0]["after"] == {"with": "authenticator"}


def test_only_the_first_browser_enrolls(site):
    first, second = half(site), half(site)
    one, two_ = shown_secret(first.get("/mfa")), shown_secret(second.get("/mfa"))
    assert first.post("/mfa/enroll", data={"code": app_code(one)}, headers=HERE).status_code == 200
    assert second.post("/mfa/enroll", data={"code": app_code(two_)}, headers=HERE).headers["location"] == "/mfa"
    page = second.get("/mfa")
    assert "<svg" not in page.text and "6-digit code from your authenticator app" in page.text and second.get("/api/books").status_code == 401


def test_the_code_page_is_for_this_site_only(site):
    http = half(site)
    secret = shown_secret(http.get("/mfa"))
    for headers in ({"origin": "https://evil.made-up.invalid"}, {}):
        assert http.post("/mfa/enroll", data={"code": app_code(secret)}, headers=headers).status_code == 403
    r = http.post("/mfa/enroll", data={"code": app_code(secret), "next": "https://evil.made-up.invalid/"}, headers=HERE)
    assert r.status_code == 200 and "evil" not in r.text
    assert http.get("/mfa", params={"next": "//evil.made-up.invalid"}).headers["location"] == "/"


def test_leaving_the_code_page_ends_the_session(conn, site):
    http = half(site)
    r = http.post("/mfa/leave", headers=HERE)
    assert r.status_code == 303 and r.headers["location"].startswith("/login") and sessions(conn, site["a"]) == 0


# ---- entering codes

def test_a_code_works_once(conn, site):
    _, secret, _ = enroll(site)
    fresh_clock(conn, site["a"])
    one, other, code = half(site), half(site), app_code(secret)
    assert send(one, code, next="/#/bank").headers["location"] == "/#/bank"
    r = send(other, code)
    assert r.status_code == 400 and "each works once" in r.text and other.get("/api/books").status_code == 401
    assert send(other, app_code(secret, 1)).status_code == 303 and other.get("/api/books").status_code == 200     # the next one, a clock a little ahead
    late = half(site)
    fresh_clock(conn, site["a"])
    assert send(late, app_code(secret, -4)).status_code == 400          # two minutes old


def test_wrong_codes_end_the_session_and_then_lock_the_person_for_the_hour(conn, site):
    a = site["a"]
    _, secret, codes = enroll(site)
    fresh_clock(conn, a)
    conn.execute("delete from staff_session where actor_id = %s", (a["staff"],))
    bad = wrong_for(secret)
    http = half(site)
    answers = [send(http, bad) for _ in range(mfa.SESSION_TRIES)]
    assert [r.status_code for r in answers] == [400] * (mfa.SESSION_TRIES - 1) + [429] and "has ended" in answers[-1].text
    assert sessions(conn, a) == 0 and send(http, app_code(secret)).headers["location"] == "/mfa" and http.get("/mfa").headers["location"] == "/login"
    # A new session goes on counting for the person; the tenth locks them, whatever they enter then.
    http = half(site)
    for _ in range(mfa.PERSON_TRIES - mfa.SESSION_TRIES):
        r = send(http, bad)
    assert r.status_code == 429
    http = half(site)
    for code in (app_code(secret), codes[0]):
        r = send(http, code)
        assert r.status_code == 429 and "Wait an hour" in r.text and http.get("/api/books").status_code == 401
    assert len(audit_rows(conn, a["firm"], "staff.mfa_locked")) == 1 and len(audit_rows(conn, a["firm"], "session.revoked")) >= 1
    refusals = audit_rows(conn, a["firm"], "signin.refused")
    assert refusals and all(x["after"]["reason"] == "wrong_mfa_code" for x in refusals) and bad not in str(refusals)
    # Someone else in the firm is not held up, and the hour ends.
    add_staff(conn, site)
    sign_in(site, "a_clerk", site["new_browser"]())
    conn.execute("delete from signin_rate where kind = 'mfa_failed'")
    assert send(http, app_code(secret)).status_code == 303 and http.get("/api/books").status_code == 200


def test_a_recovery_code_signs_in_once(conn, site):
    a = site["a"]
    _, _, codes = enroll(site)
    http = half(site)
    page = http.get("/mfa", params={"recovery": "1"})
    assert "Recovery code" in page.text
    assert send(http, codes[0].lower().replace("-", " "), recovery="1").status_code == 303 and http.get("/api/books").status_code == 200
    assert audit_rows(conn, a["firm"], "staff.mfa_recovery_used")[0]["after"] == {"codes_left": 9}
    assert audit_rows(conn, a["firm"], "session.mfa_passed")[0]["after"] == {"with": "recovery code"} or \
        {"with": "recovery code"} in [x["after"] for x in audit_rows(conn, a["firm"], "session.mfa_passed")]
    again = half(site)
    r = send(again, codes[0], recovery="1")
    assert r.status_code == 400 and "used before" in r.text and again.get("/api/books").status_code == 401
    assert send(again, codes[1]).status_code == 303
    # One person's recovery code is nobody else's.
    enroll(site, "b")
    other = half(site, "b")
    assert send(other, codes[2]).status_code == 400


def test_a_changed_key_refuses_and_says_who_to_ask(conn, site, monkeypatch):
    enroll(site)
    http = half(site)
    monkeypatch.setenv("LEDGER_MFA_KEY", mfa.new_key())
    r = send(http, "123456")
    assert r.status_code == 503 and "administrator" in r.text and http.get("/api/books").status_code == 401


# ---- a lost phone

def test_an_admin_resets_someone_who_then_enrolls_again(conn, site):
    a = site["a"]
    add_staff(conn, site)
    admin, clerk = site["new_browser"](), site["new_browser"]()
    ok = sign_in(site, "a", admin)
    clerk_ok = sign_in(site, "a_clerk", clerk)
    _, tokens = connect(site, "a_clerk")
    name = site["a_clerk"]["staff_name"]
    reset = lambda b, who, headers, dry=False: b.post("/api/firm/staff/reset-mfa", json={"name": who, "dry_run": dry}, headers=headers)  # noqa: E731
    assert {s["name"]: s["mfa"] for s in admin.get("/api/firm/staff").json()} == {a["staff_name"]: True, name: True}
    # Staff cannot, and nobody resets themselves with a session alone.
    assert reset(clerk, a["staff_name"], clerk_ok).status_code == 403
    r = reset(admin, a["staff_name"], ok)
    assert r.status_code == 400 and "your own authenticator" in r.json()["error"]
    # A dry run changes nothing; the real one ends their sessions and connector.
    assert reset(admin, name, ok, dry=True).status_code == 200 and clerk.get("/api/books").status_code == 200
    assert reset(admin, name, ok).json()["result"]["connectors_ended"] == 1
    assert clerk.get("/api/books").status_code == 401 and rpc(site["new_browser"](), tokens["access_token"], "tools/list").status_code == 401
    assert next(s for s in admin.get("/api/firm/staff").json() if s["name"] == name)["mfa"] is False
    row = audit_rows(conn, a["firm"], "staff.mfa_reset")[-1]
    assert row["name"] == a["staff_name"] and row["after"]["enrolled"] is False
    assert reset(admin, name, ok).status_code == 400                      # nothing left to reset
    assert reset(admin, site["b"]["staff_name"], ok).status_code == 400     # nor anyone of another firm
    again = half(site, "a_clerk")
    assert "<svg" in again.get("/mfa").text and again.get("/api/books").status_code == 401
    enter_code(again, site["a_clerk"]["email"])
    assert again.get("/api/books").status_code == 200


def test_the_command_line_resets_and_makes_a_key(conn, site, capsys):
    a = site["a"]
    http, _, _ = enroll(site)
    capsys.readouterr()
    assert main(["staff", "--firm", a["firm_name"], "--name", a["staff_name"], "--reset-mfa"]) == 0
    assert "authenticator" in capsys.readouterr().out and http.get("/api/books").status_code == 401
    assert (audit_rows(conn, a["firm"], "staff.mfa_reset")[-1]["name"], audit_rows(conn, a["firm"], "staff.mfa_reset")[-1]["via"]) == ("cli", "cli")
    assert main(["staff", "--firm", a["firm_name"], "--name", a["staff_name"], "--reset-mfa"]) == 1
    capsys.readouterr()
    assert main(["mfa-key"]) == 0
    assert len(mfa.key({"LEDGER_MFA_KEY": capsys.readouterr().out.strip()})) == 32


# ---- connectors and agents

def test_a_connector_works_for_so_many_days_after_a_code_and_then_asks_again(conn, site):
    a = site["a"]
    client_id, tokens = connect(site)
    machine, access = site["new_browser"](), tokens["access_token"]
    renew = lambda t: machine.post("/oauth/token", data={"grant_type": "refresh_token", "client_id": client_id, "refresh_token": t}, headers=FORM)  # noqa: E731
    assert rpc(machine, access, "tools/list").status_code == 200
    grant = "update oauth_grant set mfa_at = {} where actor_id = %s"
    for stale in ("null", f"now() - interval '{oauth.MFA_DAYS} days'"):       # from before two-step sign-in, or too long ago
        conn.execute(grant.format(stale), (a["staff"],))
        assert rpc(machine, access, "tools/list").status_code == 401
        assert renew(tokens["refresh_token"]).json()["error"] == "invalid_grant"
        assert [g["allow_again"] for g in oauth.grants(conn, a["firm"])] == [True]
    conn.execute(grant.format(f"now() - interval '{oauth.MFA_DAYS - 1} days'"), (a["staff"],))
    assert rpc(machine, access, "tools/list").status_code == 200
    new = renew(tokens["refresh_token"]).json()
    kept = conn.execute("select mfa_at < now() - interval '80 days' from oauth_grant where actor_id = %s", (a["staff"],)).fetchone()[0]
    assert new["access_token"] and kept                                 # refreshing does not push the date on


def test_allowing_a_connector_counts_from_the_sessions_code(conn, site):
    a, http = site["a"], site["new_browser"]()
    client_id = register(http).json()["client_id"]
    sign_in(site, "a", http)
    verifier, challenge = pkce()
    seen = consent(http, authorize_query(client_id, challenge))
    code = parse_qs(urlsplit(allow(http, seen).json()["redirect"]).query)["code"][0]
    assert exchange(site["new_browser"](), client_id, code, verifier).status_code == 200
    same = conn.execute("select g.mfa_at = s.mfa_at from oauth_grant g join staff_session s on s.actor_id = g.actor_id where g.actor_id = %s", (a["staff"],)).fetchone()
    assert same == (True,)


def test_agents_get_an_address_of_this_site_and_nothing_to_reset_with(conn, site, plaid, monkeypatch):  # noqa: F811
    a = site["a"]
    _, tokens = connect(site)
    machine, access = site["new_browser"](), tokens["access_token"]
    names = {t["name"] for t in rpc(machine, access, "tools/list").json()["result"]["tools"]}
    assert "start_bank_link" in names and not any(w in n for n in names for w in ("mfa", "authenticator", "open_bank", "open_link"))
    error, made = call(machine, access, "start_bank_link", book=a["book"], dry_run=False)
    assert not error, made
    link = made["result"]["link_id"]
    assert made["result"]["open_at"] == f"{SITE}/bank-link/{link}" and "url" not in made["result"] and "plaid.example" not in str(made)
    assert plaid.calls == []                                            # Plaid is not asked until a person opens it
    listed = call(machine, access, "list_bank_feeds", book=a["book"])[1]
    assert listed["open_links"][0]["open_at"] == f"{SITE}/bank-link/{link}" and "plaid.example" not in str(listed)
    # The connector's token is not a session: it opens nothing on the site.
    r = machine.post(f"/api/books/{a['book']}/bank/feeds/links/{link}/open", json={"dry_run": False}, headers={"authorization": f"Bearer {access}", **HERE})
    assert r.status_code == 401 and plaid.calls == []


def test_two_guesses_at_the_same_moment_count_as_two(conn, site):
    import threading
    a = site["a"]
    _, secret, _ = enroll(site)
    browsers, bad = [half(site) for _ in range(4)], wrong_for(secret)

    def guess(token):
        with db.connect() as c:
            mfa.check(c, token, bad)
    threads = [threading.Thread(target=guess, args=(b.cookies.get(COOKIE),)) for b in browsers]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert signin.hits(conn, "mfa_failed", str(a["staff"]), signin.AUDIT_SECONDS) == 4
