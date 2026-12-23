"""Roles: only admins see and change the firm's users, on the screens (the API), through a connector and with an agent
token; staff keep working on the books. A firm always keeps one active admin. Made-up people only."""
import pathlib
import re

from ledger import agents, commands as cmd
from ledger.errors import CommandError
from test_connector import connect
from test_mcp_http import call
from test_signin import audit_rows, neon_user, sign_in, site  # noqa: F401  (site is a fixture)
from test_web_staff import local

import pytest


def add_staff(conn, site, who="a", role=None) -> dict:
    """A second person in firm `who`, staff unless role says otherwise, who can sign in as site[key]."""
    f = site[who]
    cli = cmd.add_actor(conn, f["firm"], "system", "cli")
    email = f"clerk.{f['tag']}@made-up.invalid"
    row = cmd.set_staff_signin(conn, f["firm"], cli, f"{f['label']} Clerk", email=email, role=role)
    key = f"{who}_clerk"
    site[key] = {"user": neon_user(conn, email), "staff_name": row["name"], "email": email}
    return row


def test_the_first_person_in_a_firm_is_its_admin_and_others_are_staff(conn, site):
    a = site["a"]
    assert conn.execute("select role from actor where id = %s", (a["staff"],)).fetchone()[0] == "admin"
    assert add_staff(conn, site)["role"] == "staff"
    cli = cmd.add_actor(conn, a["firm"], "system", "cli")
    with pytest.raises(CommandError, match="admin or staff"):
        cmd.set_staff_signin(conn, a["firm"], cli, "Avocet Clerk", role="owner")


def test_the_firm_always_keeps_an_active_admin(conn, site):
    a = site["a"]
    cli = cmd.add_actor(conn, a["firm"], "system", "cli")
    for change in ({"active": False}, {"role": "staff"}):
        with pytest.raises(CommandError, match="only active admin"):
            cmd.set_staff_signin(conn, a["firm"], cli, a["staff_name"], **change)
    add_staff(conn, site)
    cmd.set_staff_signin(conn, a["firm"], cli, "Avocet Clerk", role="admin")
    row = cmd.set_staff_signin(conn, a["firm"], cli, a["staff_name"], role="staff")     # now someone else is admin
    assert row["role"] == "staff"
    with pytest.raises(CommandError, match="only active admin"):
        cmd.set_staff_signin(conn, a["firm"], cli, "Avocet Clerk", active=False)
    last = audit_rows(conn, a["firm"], "staff.signin_set")[-1]
    assert (last["before"]["role"], last["after"]["role"]) == ("admin", "staff")


def test_staff_do_not_see_users_and_admins_do(conn, site):
    add_staff(conn, site)
    clerk = site["new_browser"]()
    ok = sign_in(site, "a_clerk", clerk)
    session = clerk.get("/api/session").json()
    assert (session["staff"], session["role"]) == ("Avocet Clerk", "staff")
    # The books are theirs to work on; the firm's users are not.
    assert clerk.get("/api/books").status_code == 200
    r = clerk.get("/api/firm/staff")
    assert r.status_code == 403 and "Only an admin" in r.json()["error"]
    for body in ({"name": "Sneaky Add", "email": f"sneaky.{site['a']['tag']}@made-up.invalid"}, {"name": site["a"]["staff_name"], "active": False},
                 {"name": "Avocet Clerk", "role": "admin"}):
        assert clerk.post("/api/firm/staff", json={**body, "dry_run": False}, headers=ok).status_code == 403, body
    assert conn.execute("select role from actor where name = 'Avocet Clerk' and firm_id = %s", (site["a"]["firm"],)).fetchone()[0] == "staff"

    # The admin makes them an admin; their very next request sees it (the role is read on every request).
    boss = site["browser"]
    bok = sign_in(site, "a", boss)
    assert boss.get("/api/session").json()["role"] == "admin"
    team = {s["name"]: s["role"] for s in boss.get("/api/firm/staff").json()}
    assert team == {site["a"]["staff_name"]: "admin", "Avocet Clerk": "staff"}
    assert boss.post("/api/firm/staff", json={"name": "Avocet Clerk", "role": "admin", "dry_run": False}, headers=bok).status_code == 200
    assert clerk.get("/api/firm/staff").status_code == 200 and clerk.get("/api/session").json()["role"] == "admin"


def test_an_admin_cannot_change_their_own_role_from_the_screen(conn, site):
    add_staff(conn, site, role="admin")
    b = site["browser"]
    ok = sign_in(site, "a", b)
    r = b.post("/api/firm/staff", json={"name": site["a"]["staff_name"], "role": "staff", "dry_run": False}, headers=ok)
    assert r.status_code == 400 and "your own sign-in" in r.json()["error"]
    assert b.post("/api/firm/staff", json={"name": site["a"]["staff_name"], "role": "admin", "dry_run": False}, headers=ok).status_code == 200  # no change
    # Adding someone as an admin, and demoting another admin, are fine.
    added = b.post("/api/firm/staff", json={"name": "Avocet Partner", "email": f"partner.{site['a']['tag']}@made-up.invalid", "role": "admin",
                                            "dry_run": False}, headers=ok).json()
    assert added["result"]["role"] == "admin"
    assert b.post("/api/firm/staff", json={"name": "Avocet Clerk", "role": "staff", "dry_run": False}, headers=ok).json()["result"]["role"] == "staff"


def test_connectors_follow_the_person_and_agent_tokens_cannot_see_users(conn, site):
    add_staff(conn, site)
    _, boss = connect(site, "a")
    _, clerk = connect(site, "a_clerk")
    http = site["new_browser"]()
    err, me = call(http, clerk["access_token"], "whoami")
    assert not err and (me["staff"], me["role"]) == ("Avocet Clerk", "staff")
    assert not call(http, clerk["access_token"], "list_books")[0]
    for tool, args in (("staff_members", {}), ("set_staff_signin", {"name": "Avocet Clerk", "role": "admin", "dry_run": False})):
        err, said = call(http, clerk["access_token"], tool, **args)
        assert err and "Only an admin" in said, tool
    err, team = call(http, boss["access_token"], "staff_members")
    assert not err and {s["name"]: s["role"] for s in team}["Avocet Clerk"] == "staff"
    err, said = call(http, boss["access_token"], "set_staff_signin", name=site["a"]["staff_name"], role="staff", dry_run=False)
    assert err and "your own sign-in" in said
    err, done = call(http, boss["access_token"], "set_staff_signin", name="Avocet Clerk", role="admin", dry_run=False)
    assert not err and done["result"]["role"] == "admin"
    assert not call(http, clerk["access_token"], "staff_members")[0]                           # promoted: the next call sees it

    token = agents.create(conn, site["a"]["firm"], "bot-roles")[1]
    err, said = call(http, token, "staff_members")
    assert err and "agent token cannot" in said


def test_local_screens_are_the_owners_and_count_as_admin(conn, firm):
    client, ok = local(conn, firm[0])
    assert client.get("/api/session").json()["role"] == "admin"
    assert client.get("/api/firm/staff").status_code == 200
    added = client.post("/api/firm/staff", json={"name": "Made Up Second", "email": "second@example.invalid", "dry_run": False}, headers=ok).json()
    assert added["result"]["role"] == "staff"


def test_the_migration_gives_each_firm_one_admin(conn):
    """schema/013 promotes, in each firm with no admin, the first active staff member with an email."""
    sql = (pathlib.Path(__file__).parents[1] / "schema" / "013_roles.sql").read_text(encoding="utf-8")
    promote = re.search(r"update actor set role = 'admin'.*?;", sql, re.S).group(0)
    firm = cmd.create_firm(conn, "Made Up Migration Firm")
    first_no_email = cmd.add_actor(conn, firm, "staff", "Aaron No Email")
    off = cmd.add_actor(conn, firm, "staff", "Betty Turned Off", "betty@made-up.invalid")
    conn.execute("update actor set active = false where id = %s", (off,))
    want = cmd.add_actor(conn, firm, "staff", "Carla First Email", "carla@made-up.invalid")
    later = cmd.add_actor(conn, firm, "staff", "Dan Later", "dan@made-up.invalid")
    conn.execute(promote)
    roles = dict(conn.execute("select name, role from actor where firm_id = %s and kind = 'staff'", (firm,)).fetchall())
    assert roles == {"Aaron No Email": "staff", "Betty Turned Off": "staff", "Carla First Email": "admin", "Dan Later": "staff"}
    conn.execute(promote)                                                                        # again: nothing more
    assert conn.execute("select count(*) from actor where firm_id = %s and role = 'admin'", (firm,)).fetchone()[0] == 1
    assert first_no_email and later
