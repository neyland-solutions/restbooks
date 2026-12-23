"""The Manage users screen's API: listing staff, adding a user, changing an email, turning someone off and on, resetting
a sign-in, and the guard that stops the signed-in person locking themselves out. Made-up people only."""
from starlette.testclient import TestClient

from ledger.web.app import create_app
from test_signin import SITE, audit_rows, sessions, sign_in, site  # noqa: F401  (site is a fixture)

BASE = "http://127.0.0.1:8765"


def local(conn, firm_id):
    name = conn.execute("select name from firm where id = %s", (firm_id,)).fetchone()[0]
    client = TestClient(create_app(conn, firm=name, staff="Web Tester"), base_url=BASE)
    return client, {"X-Ledger-Token": client.get("/api/session").json()["token"], "Origin": BASE}


def test_the_users_page_is_served_and_wired(conn, firm):
    client, _ = local(conn, firm[0])
    assert client.get("/static/pages/users.js").status_code == 200
    app_js = client.get("/static/app.js").text
    assert "path: 'users'" in app_js and "'Add user'" in app_js and "found.admin && !isAdmin()" in app_js


def test_add_a_user_from_the_screen(conn, firm):
    client, ok = local(conn, firm[0])
    new = {"name": "Made Up Bookkeeper", "email": "Made.Up@Example.invalid"}

    dry = client.post("/api/firm/staff", json=new, headers=ok).json()                    # dry run by default
    assert dry["dry_run"] and not dry["saved"] and dry["would_return"]["email"] == "made.up@example.invalid"
    assert "Made Up Bookkeeper" not in [s["name"] for s in client.get("/api/firm/staff").json()]

    saved = client.post("/api/firm/staff", json={**new, "dry_run": False}, headers=ok).json()
    assert saved["saved"] and saved["result"]["active"] is True
    row = next(s for s in client.get("/api/firm/staff").json() if s["name"] == "Made Up Bookkeeper")
    assert (row["email"], row["active"], row["linked"], row["sessions"], row["me"]) == ("made.up@example.invalid", True, False, 0, False)
    me = next(s for s in client.get("/api/firm/staff").json() if s["me"])
    assert me["name"] == "Web Tester"
    # Recorded under the person at the screen, from the web.
    rows = audit_rows(conn, firm[0], "staff.signin_set")
    assert rows[-1]["name"] == "Web Tester" and rows[-1]["via"] == "web" and rows[-1]["after"]["email"] == "made.up@example.invalid"


def test_what_the_screen_refuses(conn, firm):
    client, ok = local(conn, firm[0])
    post = lambda body: client.post("/api/firm/staff", json={**body, "dry_run": False}, headers=ok)
    assert post({"name": "Taken One", "email": "taken@example.invalid"}).status_code == 200
    r = post({"name": "Taken Two", "email": "TAKEN@example.invalid"})
    assert r.status_code == 400 and "already the sign-in email of Taken One" in r.json()["error"]
    assert post({"name": "No Email Yet"}).status_code == 400                               # a new name needs an email
    assert "not an email address" in post({"name": "Bad Email", "email": "nobody"}).json()["error"]
    assert post({"email": "x@example.invalid"}).json()["error"] == "name is needed."
    assert post({"name": "Taken One", "active": "no"}).json()["error"] == "active is true or false."
    assert client.post("/api/firm/staff", json={"name": "Sneaky", "email": "s@example.invalid", "dry_run": False}).status_code == 403   # no token


def test_edit_turn_off_and_on(conn, firm):
    client, ok = local(conn, firm[0])
    post = lambda body: client.post("/api/firm/staff", json={**body, "dry_run": False}, headers=ok).json()
    post({"name": "Made Up Reviewer", "email": "reviewer@example.invalid"})
    assert post({"name": "Made Up Reviewer", "email": "reviewer2@example.invalid"})["result"]["email"] == "reviewer2@example.invalid"
    assert post({"name": "Made Up Reviewer", "active": False})["result"]["active"] is False
    row = next(s for s in client.get("/api/firm/staff").json() if s["name"] == "Made Up Reviewer")
    assert row["active"] is False and row["email"] == "reviewer2@example.invalid"
    assert post({"name": "Made Up Reviewer", "active": True})["result"]["active"] is True


def test_hosted_staff_add_others_but_cannot_lock_themselves_out(conn, site):
    b, a = site["browser"], site["a"]
    ok = sign_in(site, "a")
    post = lambda body: b.post("/api/firm/staff", json={**body, "dry_run": False}, headers=ok)

    team = b.get("/api/firm/staff").json()
    assert [(s["name"], s["me"], s["linked"]) for s in team] == [(a["staff_name"], True, True)]
    assert team[0]["sessions"] == 1

    # Adding someone else works, and stays inside this firm.
    added = post({"name": "Avocet Junior", "email": f"junior.{a['tag']}@made-up.invalid"})
    assert added.status_code == 200 and added.json()["saved"]
    assert "Avocet Junior" in [s["name"] for s in b.get("/api/firm/staff").json()]
    other = site["new_browser"]()
    sign_in(site, "b", other)
    assert "Avocet Junior" not in [s["name"] for s in other.get("/api/firm/staff").json()]

    # The signed-in person cannot end their own session from here.
    for body in ({"active": False}, {"reset_link": True}, {"email": f"new.{a['tag']}@made-up.invalid"}):
        r = post({"name": a["staff_name"], **body})
        assert r.status_code == 400 and "your own sign-in" in r.json()["error"], body
    assert sessions(conn, a) >= 1 and b.get("/api/firm/staff").status_code == 200
    # Their own email unchanged, or turning themselves on, is harmless and allowed.
    assert post({"name": a["staff_name"], "email": a["email"].upper(), "active": True}).status_code == 200

    # Turning someone else off is allowed.
    post({"name": "Avocet Junior", "active": False})
    assert next(s for s in b.get("/api/firm/staff").json() if s["name"] == "Avocet Junior")["active"] is False
