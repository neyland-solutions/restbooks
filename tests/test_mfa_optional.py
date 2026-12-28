"""Two-step sign-in by choice (ledger/mfa.py, POLICIES): who has it off signs in as before, who turns it on needs a code
everywhere, connecting a bank needs one from anybody, and the firm's setting changes that. What a session that owes a code
can reach, and the codes themselves, are in test_mfa.py. Made-up people and data only."""
import base64
import hashlib
import re

import pytest

from ledger import commands as cmd, feeds, mfa, oauth
from ledger.__main__ import main
from ledger.errors import CommandError
from ledger.web import auth
from test_connector import connect
from test_feeds import plaid  # noqa: F401  (a fixture)
from test_mcp_http import call, rpc
from test_mfa import COOKIE, HERE, enroll, fresh_clock, send, wrong_for
from test_roles import add_staff
from test_signin import HOSTED, SITE, app_code, audit_rows, enter_code, hand_in, sessions, shown_secret, sign_in, site  # noqa: F401  (site is a fixture)


def policy(conn, s, value, who="a"):
    mfa.set_policy(conn, s[who]["firm"], cmd.add_actor(conn, s[who]["firm"], "system", "cli"), value, via="cli")


def write(browser):
    return {**HERE, "x-ledger-token": browser.get("/api/session").json()["token"]}


def two_step(browser, value, dry_run=False):
    return browser.post("/api/firm/two-step", json={"policy": value, "dry_run": dry_run}, headers=write(browser))


def off(browser, code):
    return browser.post("/mfa/off", data={"code": code}, headers=HERE)


# ---- off, and turned on by the person

def test_nobody_is_asked_for_a_code_until_they_turn_it_on(conn, site):
    a, http = site["a"], site["browser"]
    r = hand_in(site, site["neon"].token(a["user"]), next="/#/reports")
    assert r.json() == {"next": "/#/reports"} and http.get("/api/books").status_code == 200
    assert http.get("/api/session").json()["two_step"] == {"offered": True, "on": False, "policy": "bank_links"}
    assert http.get("/login").headers["location"] == "/"
    # Hours into a session they turn it on from the account menu.
    conn.execute("update staff_session set created_at = now() - interval '5 hours' where actor_id = %s", (a["staff"],))
    assert http.get("/api/books").status_code == 200
    page = http.get("/mfa")
    assert page.status_code == 200 and "Not now" in page.text and "someone else" not in page.text
    enter_code(http, a["email"])
    assert http.get("/api/session").json()["two_step"]["on"] is True
    # From then on every sign-in of theirs ends with a code; a colleague's does not.
    r = hand_in(site, site["neon"].token(a["user"]), site["new_browser"]())
    assert r.json() == {"next": "/mfa"}
    add_staff(conn, site)
    clerk = site["new_browser"]()
    assert hand_in(site, site["neon"].token(site["a_clerk"]["user"]), clerk).json() == {"next": "/"} and clerk.get("/api/books").status_code == 200


def test_turning_it_on_stops_the_persons_other_sessions_and_connectors(conn, site):
    a, other = site["a"], site["new_browser"]()
    sign_in(site, "a", other)
    client_id, tokens = connect(site)
    machine = site["new_browser"]()
    assert rpc(machine, tokens["access_token"], "tools/list").status_code == 200
    assert conn.execute("select mfa_at from oauth_grant where actor_id = %s", (a["staff"],)).fetchone() == (None,)
    assert [g["allow_again"] for g in oauth.grants(conn, a["firm"])] == [False]
    _, secret, _ = enroll(site)
    r = other.get("/api/books")
    assert r.status_code == 401 and r.json()["mfa_needed"] is True
    assert rpc(machine, tokens["access_token"], "tools/list").status_code == 401
    assert oauth.refresh(conn, client_id, tokens["refresh_token"]) is None
    assert [g["allow_again"] for g in oauth.grants(conn, a["firm"])] == [True]
    fresh_clock(conn, a)
    assert send(other, app_code(secret)).status_code == 303 and other.get("/api/books").status_code == 200


def test_a_yes_to_a_connector_given_before_turning_it_on_is_not_exchanged_after(conn, site):
    a = site["a"]
    cl = oauth.register(conn, "Made-up app", ["https://claude.ai/back"], ["claude.ai"])
    staff = {"actor_id": a["staff"], "firm_id": a["firm"], "mfa_at": None}
    verifier = "v" * 50
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    ask = lambda: oauth.allow(conn, staff, cl, "https://claude.ai/back", challenge, oauth.SCOPE, None)  # noqa: E731
    assert oauth.exchange_code(conn, cl["id"], ask(), None, verifier, None)
    code = ask()
    enroll(site)
    assert oauth.exchange_code(conn, cl["id"], code, None, verifier, None) is None
    with pytest.raises(CommandError, match="Enter the code"):
        ask()


def test_turning_it_off_takes_a_code(conn, site):
    a = site["a"]
    http, secret, codes = enroll(site)
    page = http.get("/mfa/off")
    assert page.status_code == 200 and "To connect a bank" in page.text
    # Not from another site, not with a wrong code, not with the code used a moment ago.
    assert http.post("/mfa/off", data={"code": codes[0]}, headers={"origin": "https://evil.made-up.invalid"}).status_code == 403
    assert off(http, wrong_for(secret)).status_code == 400 and off(http, app_code(secret)).status_code == 400
    assert http.get("/api/session").json()["two_step"]["on"] is True
    fresh_clock(conn, a)
    r = off(http, app_code(secret))
    assert r.status_code == 200 and "is off" in r.text and http.get("/api/books").status_code == 200
    assert http.get("/api/session").json()["two_step"]["on"] is False
    assert audit_rows(conn, a["firm"], "staff.mfa_turned_off")[0]["after"] == {"enrolled": False, "with": "authenticator"}
    assert conn.execute("select count(*) from mfa_recovery_code where actor_id = %s", (a["staff"],)).fetchone()[0] == 0
    assert hand_in(site, site["neon"].token(a["user"]), site["new_browser"]()).json() == {"next": "/"}
    # Off is off: nothing to turn off, and on again starts afresh with a new secret.
    assert http.get("/mfa/off").headers["location"] == "/" and off(http, codes[1]).headers["location"] == "/"
    assert shown_secret(http.get("/mfa")) != secret
    # A recovery code will do as well.
    http, _, codes = enroll(site)
    assert off(http, codes[0]).status_code == 200


def test_a_session_that_owes_its_code_cannot_turn_it_off_and_guesses_count(conn, site):
    a = site["a"]
    http, secret, codes = enroll(site)
    half = site["new_browser"]()
    hand_in(site, site["neon"].token(a["user"]), half)
    assert half.get("/mfa/off").headers["location"] == "/login" and off(half, codes[0]).headers["location"] == "/login"
    assert mfa.turn_off(conn, half.cookies.get(COOKIE), codes[0]) == "gone" and mfa.enrolled(conn, a["staff"])
    answers = [off(http, wrong_for(secret)).status_code for _ in range(mfa.SESSION_TRIES)]
    assert answers == [400] * (mfa.SESSION_TRIES - 1) + [429] and http.get("/api/books").status_code == 401
    assert mfa.enrolled(conn, a["staff"])


# ---- banks

def bank_posts(a, link):
    root = f"/api/books/{a['book']}/bank/feeds"
    return [f"{root}/link", f"{root}/{link}/reconnect", f"{root}/links/{link}/open"]


def test_connecting_a_bank_needs_a_code_from_anybody(conn, site, plaid):  # noqa: F811
    a, http = site["a"], site["browser"]
    link = str(feeds.start_link(conn, a["firm"], a["book"], a["staff"])["link_id"])
    ok = sign_in(site)
    for path in bank_posts(a, link):
        for dry in (True, False):
            r = http.post(path, json={"dry_run": dry}, headers=ok)
            assert r.status_code == 403 and r.json()["mfa_needed"] is True and "signed_out" not in r.json(), path
    page = http.get(f"/bank-link/{link}")
    assert page.status_code == 303 and page.headers["location"] == f"/mfa?next=%2Fbank-link%2F{link}"
    assert plaid.calls == [] and conn.execute("select count(*) from bank_link_request where book_id = %s", (a["book"],)).fetchone()[0] == 1
    # The list, and everything else, needs none.
    assert http.get(f"/api/books/{a['book']}/bank/feeds").status_code == 200
    # They set one up on the way and come back to the link.
    assert "Connecting a bank needs this" in http.get(page.headers["location"]).text
    assert f'href="/bank-link/{link}"' in enter_code(http, a["email"], next=f"/bank-link/{link}").text
    page = http.get(f"/bank-link/{link}")
    ok = {**HERE, "x-ledger-token": re.search(r'data-token="([^"]+)"', page.text).group(1)}
    made = http.post(bank_posts(a, link)[2], json={"dry_run": False}, headers=ok)
    assert made.json()["result"]["url"] == "https://hosted.plaid.example/1"


def test_turning_it_off_shuts_the_bank_links_again(conn, site, plaid):  # noqa: F811
    a = site["a"]
    link = str(feeds.start_link(conn, a["firm"], a["book"], a["staff"])["link_id"])
    http, _, codes = enroll(site)
    second = site["new_browser"]()
    sign_in(site, "a", second)
    assert http.get(f"/bank-link/{link}").status_code == second.get(f"/bank-link/{link}").status_code == 200
    assert off(http, codes[0]).status_code == 200
    for browser in (http, second):
        assert browser.get(f"/bank-link/{link}").status_code == 303
        assert browser.post(bank_posts(a, link)[2], json={"dry_run": False}, headers=write(browser)).status_code == 403
    assert plaid.calls == []


def test_a_connector_allowed_without_a_code_gets_no_plaid_address(conn, site, plaid):  # noqa: F811
    a = site["a"]
    _, tokens = connect(site)
    machine, access = site["new_browser"](), tokens["access_token"]
    error, made = call(machine, access, "start_bank_link", book=a["book"], dry_run=False)
    assert not error and "plaid.example" not in str(made) and made["result"]["open_at"].startswith(f"{SITE}/bank-link/") and plaid.calls == []


# ---- the firm's setting

def test_optional_asks_for_a_code_nowhere(conn, site, plaid):  # noqa: F811
    a, http = site["a"], site["browser"]
    policy(conn, site, "optional")
    ok = sign_in(site)
    made = http.post(f"/api/books/{a['book']}/bank/feeds/link", json={"dry_run": False}, headers=ok).json()["result"]
    assert http.get(f"/bank-link/{made['link_id']}").status_code == 200
    assert http.post(bank_posts(a, made["link_id"])[2], json={"dry_run": False}, headers=ok).json()["result"]["url"].startswith("https://hosted.plaid.example/")


def test_everyone_reaches_open_sessions_and_connectors_at_once(conn, site):
    a, b = site["a"], site["b"]
    http, other_firm = site["browser"], site["new_browser"]()
    sign_in(site)
    sign_in(site, "b", other_firm)
    _, tokens = connect(site)
    policy(conn, site, "everyone")
    assert http.get("/api/books").json()["mfa_needed"] is True and http.get("/").headers["location"].startswith("/mfa")
    assert rpc(site["new_browser"](), tokens["access_token"], "tools/list").status_code == 401
    assert other_firm.get("/api/books").status_code == 200 and b["firm"] != a["firm"]           # one firm's setting is its own
    page = http.get("/mfa")
    assert "Your firm asks everyone" in page.text and "Not now" not in page.text
    enter_code(http, a["email"])
    assert http.get("/api/books").status_code == 200
    # Nobody turns it off for themselves now.
    assert http.get("/mfa/off").status_code == 403
    secret = mfa._unseal(conn.execute("select secret_enc from actor_mfa where actor_id = %s", (a["staff"],)).fetchone()[0], a["staff"])
    fresh_clock(conn, a)
    assert off(http, app_code(secret)).status_code == 403 and mfa.enrolled(conn, a["staff"])


def test_an_admin_with_a_code_changes_the_setting_on_the_screen(conn, site):
    a, http = site["a"], site["browser"]
    now = lambda: conn.execute("select mfa_policy from firm where id = %s", (a["firm"],)).fetchone()[0]  # noqa: E731
    sign_in(site)
    r = two_step(http, "optional")                          # a session somebody left open cannot loosen it
    assert r.status_code == 403 and r.json()["mfa_needed"] is True and now() == "bank_links"
    enter_code(http, a["email"])
    add_staff(conn, site)
    seen = two_step(http, "everyone", dry_run=True).json()["would_return"]
    assert seen == {"policy": "everyone", "was": "bank_links", "people_without": 1} and now() == "bank_links"
    assert two_step(http, "everyone").status_code == 200 and now() == "everyone"
    assert two_step(http, "sometimes").status_code == 400
    assert two_step(http, "optional").status_code == 200 and now() == "optional"
    rows = [(x["name"], x["before"]["mfa_policy"], x["after"]["mfa_policy"]) for x in audit_rows(conn, a["firm"], "firm.mfa_policy")]
    assert rows == [(a["staff_name"], "bank_links", "everyone"), (a["staff_name"], "everyone", "optional")]
    # Staff who are no admin cannot, code or not.
    clerk = site["new_browser"]()
    sign_in(site, "a_clerk", clerk)
    enter_code(clerk, site["a_clerk"]["email"])
    r = two_step(clerk, "everyone")
    assert r.status_code == 403 and "mfa_needed" not in r.json() and now() == "optional"


def test_the_command_line_changes_the_setting(conn, site, capsys):
    a = site["a"]
    firm = ["staff", "--firm", a["firm_name"]]
    for given, kept, says in (("everyone", "everyone", "at every sign-in"), ("optional", "optional", "nothing needs a code"), ("bank-links", "bank_links", "connecting a bank")):
        assert main([*firm, "--two-step", given]) == 0
        assert says in capsys.readouterr().out and conn.execute("select mfa_policy from firm where id = %s", (a["firm"],)).fetchone() == (kept,)
    assert [x["via"] for x in audit_rows(conn, a["firm"], "firm.mfa_policy")] == ["cli"] * 3
    assert main([*firm, "--name", a["staff_name"], "--two-step", "optional"]) == 1 and "whole firm" in capsys.readouterr().out


def test_no_agent_tool_changes_it(conn, site):
    _, tokens = connect(site)
    names = {t["name"] for t in rpc(site["new_browser"](), tokens["access_token"], "tools/list").json()["result"]["tools"]}
    assert names and not any(w in n for n in names for w in ("mfa", "two_step", "policy", "authenticator"))


# ---- a site without a key

def test_without_a_key_the_site_runs_and_banks_stay_shut(conn, site, plaid, monkeypatch):  # noqa: F811
    a, http = site["a"], site["browser"]
    _, _, codes = enroll(site, "b")
    link = str(feeds.start_link(conn, a["firm"], a["book"], a["staff"])["link_id"])
    monkeypatch.delenv("LEDGER_MFA_KEY")
    assert not auth.Settings.from_env({**HOSTED, "LEDGER_MFA_KEY": ""}).dev_mode
    ok = sign_in(site)
    assert http.get("/api/books").status_code == 200 and http.get("/api/session").json()["two_step"]["offered"] is False
    page = http.get("/mfa")
    assert page.status_code == 503 and "LEDGER_MFA_KEY" in page.text and "<svg" not in page.text
    for path in bank_posts(a, link):
        r = http.post(path, json={"dry_run": False}, headers=ok)
        assert r.status_code == 400 and "LEDGER_MFA_KEY" in r.json()["error"] and "mfa_needed" not in r.json(), path
    page = http.get(f"/bank-link/{link}")
    assert page.status_code == 404 and "LEDGER_MFA_KEY" in page.text and a["book_name"] not in page.text and plaid.calls == []
    # Losing the key opens nothing for someone who has it on.
    other = site["new_browser"]()
    assert hand_in(site, site["neon"].token(site["b"]["user"]), other).json() == {"next": "/mfa"}
    assert send(other, codes[0]).status_code == 503 and other.get("/api/books").status_code == 401 and sessions(conn, site["b"]) == 2
