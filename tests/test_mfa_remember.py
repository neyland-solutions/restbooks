"""Remember this computer (ledger/mfa.py, remember): sign-ins on it ask for no code until it runs out, what always takes
a fresh code still does, and what forgets it. The firms here ask everyone for a code. Made-up people and data only."""
from urllib.parse import parse_qs, urlsplit

import pytest

from ledger import commands as cmd, feeds, mfa, signin
from test_connector import allow, authorize_query, consent, pkce, register
from test_feeds import plaid  # noqa: F401  (a fixture)
from test_mfa import COOKIE, HERE, everyone, fresh_clock, half, send, wrong_for  # noqa: F401  (everyone is a fixture)
from test_mfa_optional import off, policy, two_step
from test_roles import add_staff
from test_signin import app_code, audit_rows, hand_in, shown_secret, site  # noqa: F401  (site is a fixture)

DEVICE = "__Host-ledger_device"


def remembered(s, who="a"):
    """Enroll with the box ticked: (browser, secret)."""
    browser = half(s, who)
    page = browser.get("/mfa")
    assert 'name="remember"' in page.text and "checked" not in page.text        # never ticked for them
    secret = shown_secret(page)
    r = browser.post("/mfa/enroll", data={"code": app_code(secret), "remember": "1"}, headers=HERE)
    assert r.status_code == 303 and browser.cookies.get(DEVICE)
    return browser, secret


def again(s, browser, who="a") -> str:
    """Sign out, sign in on the same browser: where they are sent."""
    browser.post("/logout", headers=HERE)
    browser.cookies.delete(COOKIE)
    r = hand_in(s, s["neon"].token(s[who]["user"]), browser)
    assert r.status_code == 200
    return r.json()["next"]


def test_a_remembered_computer_signs_in_without_a_code(conn, site):
    a = site["a"]
    http, _ = remembered(site)
    cookie = next(c for c in http.cookies.jar if c.name == DEVICE)
    assert cookie.secure and cookie.path == "/" and "HttpOnly" in cookie._rest
    stored = conn.execute("select token_hash, expires_at - now() > interval '89 days', expires_at - now() <= interval '90 days' from mfa_device "
                          "where actor_id = %s", (a["staff"],)).fetchall()
    assert stored == [(signin._hash(cookie.value), True, True)]                  # its hash, never the cookie
    assert again(site, http) == "/" and http.get("/api/books").status_code == 200
    assert http.get("/api/session").json()["two_step"] == {"offered": True, "on": True, "policy": "everyone"}
    assert audit_rows(conn, a["firm"], "session.signed_in")[-1]["after"] == {"with": "remembered computer"}
    assert len(audit_rows(conn, a["firm"], "staff.mfa_remembered")) == 1
    # Another browser is asked, and signing in did not push the end on.
    assert half(site).get("/api/books").status_code == 401
    assert conn.execute("select count(*) from mfa_device where actor_id = %s", (a["staff"],)).fetchone()[0] == 1


def test_only_when_ticked_and_with_a_right_code(conn, site):
    http, secret = remembered(site)
    other = half(site)
    r = other.post("/mfa/check", data={"code": wrong_for(secret), "remember": "1"}, headers=HERE)
    assert r.status_code == 400 and 'value="1" checked' in r.text and DEVICE not in other.cookies
    fresh_clock(conn, site["a"])
    assert send(other, app_code(secret)).status_code == 303 and DEVICE not in other.cookies
    assert again(site, other) == "/mfa"
    fresh_clock(conn, site["a"])
    assert send(other, app_code(secret), remember="1").status_code == 303 and again(site, other) == "/"
    # A session that entered no code cannot have a computer remembered.
    assert mfa.remember(conn, half(site).cookies.get(COOKIE)) is None and mfa.remember(conn, other.cookies.get(COOKIE)) is None


def test_it_runs_out(conn, site):
    http, secret = remembered(site)
    assert again(site, http) == "/"
    conn.execute("update mfa_device set expires_at = now() - interval '1 second' where actor_id = %s", (site["a"]["staff"],))
    assert signin.sweep(conn, 60)["remembered_computers"] == 0 and http.get("/api/books").status_code == 200      # not in the middle of the day
    assert again(site, http) == "/mfa" and http.get("/api/books").status_code == 401
    assert signin.sweep(conn, 60)["remembered_computers"] == 1


def test_it_is_one_persons(conn, site):
    http, _ = remembered(site)
    add_staff(conn, site)
    assert again(site, http, "a_clerk") == "/mfa" and http.get("/api/books").status_code == 401
    assert again(site, http, "b") == "/mfa" and again(site, http) == "/"
    http.cookies.set(DEVICE, "made-up", domain="books.example.test")
    fresh = site["new_browser"]()
    fresh.cookies.set(DEVICE, "made-up")
    assert hand_in(site, site["neon"].token(site["a"]["user"]), fresh).json()["next"] == "/mfa"


def test_connecting_a_bank_and_the_setting_take_a_code_even_so(conn, site, plaid):  # noqa: F811
    a = site["a"]
    http, secret = remembered(site)
    link = str(feeds.start_link(conn, a["firm"], a["book"], a["staff"])["link_id"])
    again(site, http)
    write = {**HERE, "x-ledger-token": http.get("/api/session").json()["token"]}
    r = http.post(f"/api/books/{a['book']}/bank/feeds/links/{link}/open", json={"dry_run": False}, headers=write)
    assert r.status_code == 403 and r.json()["mfa_needed"] and plaid.calls == []
    assert two_step(http, "optional").status_code == 403
    page = http.get(f"/bank-link/{link}")
    assert page.headers["location"] == f"/mfa?next=%2Fbank-link%2F{link}"
    page = http.get(page.headers["location"])
    assert "needs a new code" in page.text and 'name="remember"' not in page.text and "Not now" in page.text
    fresh_clock(conn, a)
    assert send(http, app_code(secret), next=f"/bank-link/{link}").headers["location"] == f"/bank-link/{link}"
    assert http.get(f"/bank-link/{link}").status_code == 200 and again(site, http) == "/"       # still remembered


def test_allowing_a_connector_takes_a_code_even_so(conn, site):
    http, secret = remembered(site)
    client_id = register(http).json()["client_id"]
    again(site, http)
    query = authorize_query(client_id, pkce()[1])
    r = http.get("/oauth/authorize", params=query)
    assert r.status_code == 303
    back = parse_qs(urlsplit(r.headers["location"]).query)["next"][0]
    assert r.headers["location"].startswith("/mfa?") and back.startswith("/oauth/authorize?")
    token = http.get("/api/session").json()["token"]
    assert allow(http, {"request": query, "token": token}).status_code == 403
    fresh_clock(conn, site["a"])
    assert send(http, app_code(secret), next=back).headers["location"] == back
    assert parse_qs(urlsplit(back).query) == {k: [v] for k, v in query.items()}
    assert "code=" in allow(http, consent(http, query)).json()["redirect"]


@pytest.mark.parametrize("how", ["reset", "email", "off", "turned_off"])
def test_what_forgets_it(conn, site, how):
    a = site["a"]
    http, secret = remembered(site)
    assert again(site, http) == "/"
    cli = cmd.add_actor(conn, a["firm"], "system", "cli")
    if how == "reset":
        mfa.reset(conn, a["firm"], cli, a["staff_name"], via="cli")
    elif how == "turned_off":
        policy(conn, site, "optional")
        fresh_clock(conn, a)
        assert off(http, app_code(secret)).status_code == 200 and http.get("/api/books").status_code == 200
        policy(conn, site, "everyone")                                          # the open session owes a code again
    else:
        cmd.set_staff_signin(conn, a["firm"], cli, "Spare Admin", email=f"spare.{a['tag']}@made-up.invalid", role="admin")
        change = {"email": f"new.{a['tag']}@made-up.invalid"} if how == "email" else {"active": False}
        cmd.set_staff_signin(conn, a["firm"], cli, a["staff_name"], **change)
    assert http.get("/api/books").status_code == 401
    assert conn.execute("select count(*) from mfa_device where actor_id = %s", (a["staff"],)).fetchone()[0] == 0


def test_forgetting_one_computer_makes_its_open_session_owe_a_code(conn, site):
    http, _ = remembered(site)
    again(site, http)
    conn.execute("delete from mfa_device where actor_id = %s", (site["a"]["staff"],))
    r = http.get("/api/books")
    assert r.status_code == 401 and r.json()["mfa_needed"]
