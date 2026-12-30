"""Connectors (ledger/oauth.py, ledger/web/oauth_http.py): a staff member lets an app such as Claude use /mcp as
themselves, by signing in and saying yes. Driven in-process, the way Claude's custom connector goes through it.
Made-up firms, people and books only."""
import base64
import hashlib
import json
import re
import secrets
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from ledger import commands as cmd, oauth
from ledger.web import auth
from test_mcp_http import ACCEPT, CHALLENGE, INITIALIZE, call, rpc
from test_signin import SITE, audit_rows, sign_in, site  # noqa: F401  (site is a fixture)

CALLBACK = "https://claude.ai/api/mcp/auth_callback"
FORM = {"content-type": "application/x-www-form-urlencoded"}


def pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def register(http, uris=(CALLBACK,), name="Claude"):
    return http.post("/oauth/register", json={"client_name": name, "redirect_uris": list(uris), "token_endpoint_auth_method": "none"})


def authorize_query(client_id, challenge, state="made-up-state", **more):
    return {"response_type": "code", "client_id": client_id, "redirect_uri": CALLBACK, "state": state, "code_challenge": challenge,
            "code_challenge_method": "S256", "scope": "ledger", "resource": SITE + "/mcp", **more}


def consent(http, query) -> dict:
    """Open the consent page signed in; returns the request and write token the page's script would post."""
    page = http.get("/oauth/authorize?" + urlencode(query))
    assert page.status_code == 200, page.text
    request = json.loads(re.search(r'data-request="([^"]*)"', page.text).group(1).replace("&quot;", '"'))
    token = re.search(r'data-token="([^"]*)"', page.text).group(1)
    return {"request": request, "token": token, "page": page.text}


def allow(http, seen, yes=True, token=None):
    return http.post("/oauth/allow", json={"request": seen["request"], "allow": yes},
                     headers={"origin": SITE, "x-ledger-token": seen["token"] if token is None else token})


def exchange(http, client_id, code, verifier, **more):
    return http.post("/oauth/token", data={"grant_type": "authorization_code", "client_id": client_id, "code": code, "redirect_uri": CALLBACK,
                                           "code_verifier": verifier, "resource": SITE + "/mcp", **more}, headers=FORM)


def connect(site, who="a"):  # noqa: F811
    """The whole trip for one staff member: (client_id, tokens)."""
    http = site["new_browser"]()
    client_id = register(http).json()["client_id"]
    sign_in(site, who, http)
    verifier, challenge = pkce()
    answer = allow(http, consent(http, authorize_query(client_id, challenge)))
    code = parse_qs(urlsplit(answer.json()["redirect"]).query)["code"][0]
    tokens = exchange(site["new_browser"](), client_id, code, verifier).json()
    return client_id, tokens


def test_a_client_finds_out_how_to_sign_in(conn, site):  # noqa: F811
    http = site["new_browser"]()
    r = http.post(auth.MCP_PATH, headers=ACCEPT, json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": INITIALIZE})
    assert r.status_code == 401 and r.headers["www-authenticate"] == CHALLENGE
    pr = http.get("/.well-known/oauth-protected-resource/mcp")
    assert pr.status_code == 200 and pr.json()["resource"] == SITE + "/mcp" and pr.json()["authorization_servers"] == [SITE]
    assert http.get("/.well-known/oauth-protected-resource").json() == pr.json()
    md = http.get("/.well-known/oauth-authorization-server").json()
    assert md["issuer"] == SITE and md["authorization_endpoint"] == SITE + "/oauth/authorize" and md["token_endpoint"] == SITE + "/oauth/token"
    assert md["registration_endpoint"] == SITE + "/oauth/register" and md["code_challenge_methods_supported"] == ["S256"]
    assert md["token_endpoint_auth_methods_supported"] == ["none"]


def test_registration_takes_only_allowed_return_addresses(conn, site):  # noqa: F811
    grants = lambda: conn.execute("select count(*) from oauth_grant").fetchone()[0]
    before = grants()                                                                   # other test files share this database
    http = site["new_browser"]()
    ok = register(http)
    assert ok.status_code == 201 and ok.json()["client_id"].startswith(oauth.CLIENT_PREFIX) and ok.json()["token_endpoint_auth_method"] == "none"
    assert register(http, ["http://127.0.0.1:33418/callback"], "Claude Code").status_code == 201        # a client running on this machine
    for bad in (["https://evil.example/callback"], ["http://claude.ai/api/mcp/auth_callback"], [CALLBACK + "#x"], [], ["javascript:alert(1)"],
                ["https://claude.ai.evil.example/cb"], [CALLBACK] * 11):
        r = register(http, bad)
        assert r.status_code == 400 and r.json()["error"] == "invalid_redirect_uri", bad
    assert http.post("/oauth/register", content=b"nope", headers={"content-type": "text/plain"}).status_code == 400
    # No Origin needed (programs post here) and no session read.
    assert grants() == before


def test_the_whole_trip_acts_as_the_person(conn, site):  # noqa: F811
    a = site["a"]
    http = site["new_browser"]()
    client_id = register(http).json()["client_id"]
    verifier, challenge = pkce()
    query = authorize_query(client_id, challenge)
    # Signed out: to the sign-in page, which comes back here afterwards.
    away = http.get("/oauth/authorize?" + urlencode(query))
    assert away.status_code == 303 and away.headers["location"].startswith("/login?next=%2Foauth%2Fauthorize%3F")
    sign_in(site, "a", http)
    seen = consent(http, query)
    assert "Claude" in seen["page"] and a["firm_name"] in seen["page"] and "claude.ai" in seen["page"]
    # The yes is a write: another browser's write token, or none, gets nowhere.
    assert allow(http, seen, token="").status_code == 403
    assert http.post("/oauth/allow", json={"request": seen["request"], "allow": True}, headers={"x-ledger-token": seen["token"]}).status_code == 403
    answer = allow(http, seen)
    back = urlsplit(answer.json()["redirect"])
    got = parse_qs(back.query)
    assert f"{back.scheme}://{back.netloc}{back.path}" == CALLBACK and got["state"] == ["made-up-state"] and got["iss"] == [SITE]
    code = got["code"][0]
    assert [r["after"]["client"] for r in audit_rows(conn, a["firm"], "connector.allowed")] == ["Claude"]

    machine = site["new_browser"]()
    assert exchange(machine, client_id, code, "x" * 50).json()["error"] == "invalid_grant"      # wrong verifier: and the code is used up
    assert exchange(machine, client_id, code, verifier).json()["error"] == "invalid_grant"
    # Again from the top, right this time.
    verifier, challenge = pkce()
    code = parse_qs(urlsplit(allow(http, consent(http, authorize_query(client_id, challenge))).json()["redirect"]).query)["code"][0]
    other = register(site["new_browser"]()).json()["client_id"]
    assert exchange(machine, other, code, verifier).json()["error"] == "invalid_grant"            # another client cannot use it
    verifier, challenge = pkce()
    code = parse_qs(urlsplit(allow(http, consent(http, authorize_query(client_id, challenge))).json()["redirect"]).query)["code"][0]
    tokens = exchange(machine, client_id, code, verifier)
    assert tokens.status_code == 200 and tokens.headers["cache-control"] == "no-store"
    tokens = tokens.json()
    assert tokens["token_type"] == "Bearer" and tokens["access_token"].startswith(oauth.ACCESS_PREFIX) and tokens["expires_in"] == 3600
    assert exchange(machine, client_id, code, verifier).json()["error"] == "invalid_grant"         # good once

    # /mcp as the person: their firm, their actor, recorded as arriving by the connector.
    access = tokens["access_token"]
    me = call(machine, access, "whoami")[1]
    assert me["firm"] == a["firm_name"] and me["staff"] == "Avocet Preparer" and me["agent"] == "Avocet Preparer via Claude"
    assert me["agent_id"] == str(a["staff"])
    assert [b["name"] for b in call(machine, access, "list_books")[1]] == [a["book_name"]]
    lines = [{"account": "6200", "debit": "12.00"}, {"account": "1000", "credit": "12.00"}]
    assert call(machine, access, "post_entry", book=a["book"], date="2026-03-03", lines=lines, dry_run=False)[1]["saved"] is True
    row = conn.execute("select actor_id, via from audit_event where firm_id = %s and book_id is not null order by id desc limit 1",
                       (a["firm"],)).fetchone()
    assert (row[0], row[1]) == (a["staff"], "connector: Claude")
    assert conn.execute("select count(*) from oauth_token where token_hash = %s", (access,)).fetchone()[0] == 0     # only hashes kept

    # Refresh: a new pair; the old refresh token used again means it was copied, and the grant ends.
    new = machine.post("/oauth/token", data={"grant_type": "refresh_token", "client_id": client_id, "refresh_token": tokens["refresh_token"]},
                       headers=FORM).json()
    assert new["access_token"] != access and call(machine, new["access_token"], "whoami")[1]["staff"] == "Avocet Preparer"
    again = machine.post("/oauth/token", data={"grant_type": "refresh_token", "client_id": client_id, "refresh_token": tokens["refresh_token"]},
                         headers=FORM)
    assert again.json()["error"] == "invalid_grant"
    assert rpc(machine, new["access_token"], "tools/list").status_code == 401
    assert audit_rows(conn, a["firm"], "connector.revoked")[0]["after"]["why"] == "a spent refresh token was used again"


def test_no_means_no_and_bad_requests_go_nowhere(conn, site):  # noqa: F811
    http = site["new_browser"]()
    client_id = register(http).json()["client_id"]
    sign_in(site, "a", http)
    verifier, challenge = pkce()
    no = allow(http, consent(http, authorize_query(client_id, challenge)), yes=False)
    assert parse_qs(urlsplit(no.json()["redirect"]).query)["error"] == ["access_denied"]
    assert conn.execute("select count(*) from oauth_code").fetchone()[0] == 0
    # A return address the client did not register, or an unknown client: an error here, never a redirect.
    for q in (authorize_query(client_id, challenge, redirect_uri="https://claude.ai/elsewhere"), authorize_query("rbk_made-up", challenge)):
        r = http.get("/oauth/authorize?" + urlencode(q))
        assert r.status_code == 400 and "location" not in r.headers
    # Sound client and address, bad request: back to the client with the error.
    for q, err in ((authorize_query(client_id, challenge, code_challenge_method="plain"), "invalid_request"),
                   (authorize_query(client_id, challenge, scope="admin"), "invalid_scope"),
                   (authorize_query(client_id, challenge, resource="https://elsewhere.example/mcp"), "invalid_target"),
                   (authorize_query(client_id, challenge, response_type="token"), "unsupported_response_type")):
        r = http.get("/oauth/authorize?" + urlencode(q))
        assert r.status_code == 303 and parse_qs(urlsplit(r.headers["location"]).query)["error"] == [err], err


def test_turning_the_person_off_stops_their_connector_and_firms_never_meet(conn, site):  # noqa: F811
    a, b = site["a"], site["b"]
    _, ta = connect(site, "a")
    _, tb = connect(site, "b")
    machine = site["new_browser"]()
    assert [x["name"] for x in call(machine, tb["access_token"], "list_books")[1]] == [b["book_name"]]
    err, said = call(machine, tb["access_token"], "book_summary", book=a["book"])
    assert err                                                          # the other firm's book is not there
    admin = cmd.add_actor(conn, a["firm"], "system", "made-up admin")
    cmd.set_staff_signin(conn, a["firm"], admin, "Spare Admin", email=f"spare.{a['tag']}@made-up.invalid", role="admin")   # the firm keeps an admin
    cmd.set_staff_signin(conn, a["firm"], admin, "Avocet Preparer", active=False)
    assert rpc(machine, ta["access_token"], "tools/list").status_code == 401
    assert machine.post("/oauth/token", data={"grant_type": "refresh_token", "client_id": "x", "refresh_token": ta["refresh_token"]},
                        headers=FORM).status_code == 401              # unknown client
    assert call(machine, tb["access_token"], "whoami")[1]["staff"] == "Bittern Preparer"     # the other firm's person is untouched
    assert audit_rows(conn, a["firm"], "connector.revoked")[0]["after"]["why"] == "sign-in turned off"


def test_bad_token_requests_from_one_address_are_cut_off(conn, site):  # noqa: F811
    http = site["new_browser"]()
    client_id = register(http).json()["client_id"]
    for _ in range(oauth.FAILED_LIMIT):
        assert exchange(http, client_id, oauth.CODE_PREFIX + "made-up", "x" * 50).status_code == 400
    assert exchange(http, client_id, oauth.CODE_PREFIX + "made-up", "x" * 50).status_code == 429


@pytest.mark.parametrize("uri,ok", [(CALLBACK, True), ("https://claude.com/api/mcp/auth_callback", True), ("http://localhost:5000/cb", True),
                                    ("http://[::1]:5000/cb", True), ("https://example.com/cb", False), ("http://claude.ai/cb", False)])
def test_return_addresses(uri, ok):
    assert oauth.redirect_allowed(uri, ("claude.ai", "claude.com")) is ok
    assert oauth.redirect_matches(["http://127.0.0.1:1111/cb"], "http://127.0.0.1:2222/cb")         # any port on this machine
    assert not oauth.redirect_matches(["http://127.0.0.1:1111/cb"], "http://127.0.0.1:2222/other")
