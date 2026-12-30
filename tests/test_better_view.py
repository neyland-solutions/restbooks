"""The Better view: who is offered it, each person's own choice (commands, the web routes, the agent tool), how far a month
is closed, and that both views read the same figures. Made-up data only."""
import os
import re
import shutil
import subprocess
from datetime import date
from pathlib import Path

import pytest

from ledger import agents, bank, commands as cmd, db, package, queries, recon
from ledger.errors import CommandError
from test_connector import connect
from test_mcp_http import call
from test_mfa_optional import write
from test_roles import add_staff
from test_server import _session
from test_signin import audit_rows, sign_in, site  # noqa: F401  (site is a fixture)
from test_web import web  # noqa: F401  (a fixture)

STATIC = Path(__file__).resolve().parent.parent / "ledger" / "web" / "static"


# ---- the offer and the choice

def test_better_must_be_offered_first(conn, firm):
    firm_id, actor = firm
    me = "Test Preparer"
    assert queries.staff_view(conn, firm_id, actor) == {"view": "familiar", "better_offered": False}
    with pytest.raises(CommandError, match="not offered to Test Preparer"):
        cmd.set_staff_view(conn, firm_id, actor, me, view="better")
    assert cmd.set_staff_view(conn, firm_id, actor, me, offered=True) == {"name": me, "view": "familiar", "better_offered": True}
    assert cmd.set_staff_view(conn, firm_id, actor, me, view="Better", via="web")["view"] == "better"
    cmd.set_staff_view(conn, firm_id, actor, me, view="better")                         # nothing changes: no audit row
    assert cmd.set_staff_view(conn, firm_id, actor, me, offered=False) == {"name": me, "view": "familiar", "better_offered": False}
    rows = audit_rows(conn, firm_id, "staff.view_set")
    assert [(r["before"]["view"], r["after"]["view"], r["after"]["better_offered"]) for r in rows] == [
        ("familiar", "familiar", True), ("familiar", "better", True), ("better", "familiar", False)]
    for bad, why in [({"view": "classic"}, "familiar or better"), ({}, "Say which view")]:
        with pytest.raises(CommandError, match=why):
            cmd.set_staff_view(conn, firm_id, actor, me, **bad)
    other = cmd.create_firm(conn, "Better Other Firm")
    with pytest.raises(CommandError, match="no staff member"):                          # another firm's person
        cmd.set_staff_view(conn, other, cmd.add_actor(conn, other, "staff", "Someone"), me, offered=True)


def test_the_switch_on_the_screen(web):
    client, _, ok = web
    session = lambda: client.get("/api/session").json()
    post = lambda path, body: client.post(path, json=body, headers=ok)
    assert (session()["view"], session()["better_offered"]) == ("familiar", False)
    assert post("/api/view", {"view": "better", "dry_run": False}).status_code == 400
    offer = {"name": "Web Tester", "offered": True}
    assert post("/api/firm/staff/view", {**offer, "offered": "yes"}).json()["error"] == "offered is true or false."
    assert post("/api/firm/staff/view", offer).json()["dry_run"] and session()["better_offered"] is False   # dry run by default
    assert post("/api/firm/staff/view", {**offer, "dry_run": False}).json()["saved"]
    assert next(x for x in client.get("/api/firm/staff").json() if x["me"])["better_offered"] is True
    assert post("/api/view", {"view": "better"}).json()["dry_run"] and session()["view"] == "familiar"
    assert post("/api/view", {"view": "better", "dry_run": False}).json()["result"]["view"] == "better"
    assert session()["view"] == "better"
    assert client.post("/api/view", json={"view": "familiar", "dry_run": False}).status_code == 403         # not from the page


def test_hosted_each_person_has_their_own_and_only_admins_offer_it(conn, site):
    a = site["a"]
    add_staff(conn, site)
    admin, clerk = site["browser"], site["new_browser"]()
    sign_in(site)
    sign_in(site, "a_clerk", clerk)
    post = lambda who, path, body: who.post(path, json={**body, "dry_run": False}, headers=write(who))
    clerks = site["a_clerk"]["staff_name"]
    assert post(clerk, "/api/firm/staff/view", {"name": clerks, "offered": True}).status_code == 403
    assert post(admin, "/api/firm/staff/view", {"name": clerks, "offered": True}).status_code == 200
    assert post(clerk, "/api/view", {"view": "better"}).status_code == 200
    seen = lambda who: (who.get("/api/session").json()["view"], who.get("/api/session").json()["better_offered"])
    assert seen(clerk) == ("better", True) and seen(admin) == ("familiar", False)
    assert audit_rows(conn, a["firm"], "staff.view_set")[-1]["name"] == clerks


def test_the_tool_a_person_changes_their_own_and_admins_anyones(conn, site):
    a = site["a"]
    add_staff(conn, site)
    clerks = site["a_clerk"]["staff_name"]
    machine = site["new_browser"]()
    pass_ = connect(site)[1]["access_token"]                                            # the admin's connector
    tool = lambda args, who=pass_: call(machine, who, "set_staff_view", **args)
    err, out = tool({"name": clerks, "offered": True, "dry_run": False})
    assert not err and out["result"]["better_offered"]
    err, out = tool({"offered": True, "view": "better"})                                # themselves, dry run
    assert not err and out["dry_run"] and out["would_return"] == {"name": a["staff_name"], "view": "better", "better_offered": True}
    conn.execute("update actor set role = 'admin' where firm_id = %s and name = %s", (a["firm"], clerks))
    conn.execute("update actor set role = 'staff', better_offered = true where id = %s", (a["staff"],))
    err, out = tool({"view": "better", "dry_run": False})                               # staff now: their own is fine
    assert not err and out["result"]["view"] == "better"
    for args in ({"offered": False}, {"name": clerks, "view": "better"}):
        err, said = tool(args)
        assert err and "admin" in str(said)
    err, said = tool({"name": clerks, "view": "better"}, agents.create(conn, a["firm"], "bot-view")[1])              # an agent that is no person
    assert err and "admin" in str(said)


# ---- how far a month is closed

def test_month_close(web, conn):
    client, b, ok = web
    get = lambda month: client.get(f"/api/books/{b}/month-close", params={"month": month})
    feb = get("2026-02").json()
    assert (feb["end"], feb["over"], feb["to_review"], feb["locked"], feb["closed_through"]) == ("2026-02-28", True, 0, False, None)
    assert [(x["name"], x["reconciled_through"], x["reconciled"]) for x in feb["accounts"]] == [("Checking", None, False), ("Card", None, False)]
    assert [x["name"] for x in get("2026-01").json()["accounts"]] == ["Checking"]       # nothing on the card yet
    assert get("2025-12").json()["accounts"] == []

    firm_id = conn.execute("select firm_id from book where id = %s", (b,)).fetchone()[0]
    actor = conn.execute("select id from actor where firm_id = %s and name = 'Web Tester'", (firm_id,)).fetchone()[0]
    bank.import_lines(conn, firm_id, b, actor, "1000", [{"date": "2026-02-27", "amount": "-10.00", "description": "Made up a"},
                                                      {"date": "2026-03-01", "amount": "-11.00", "description": "Made up b"}], source="made up")
    recon.set_baseline(conn, firm_id, b, actor, "1000", "2026-02-28", "14200.00")
    assert client.post(f"/api/books/{b}/close", json={"through": "2026-02-28", "dry_run": False}, headers=ok).json()["saved"]
    feb, mar = get("2026-02").json(), get("2026-03").json()
    assert (feb["to_review"], feb["locked"], mar["to_review"], mar["locked"]) == (1, True, 2, False)
    assert [(x["name"], x["reconciled_through"], x["reconciled"]) for x in feb["accounts"]] == [("Checking", "2026-02-28", True), ("Card", None, False)]
    assert [x["reconciled"] for x in mar["accounts"]] == [False, False]
    for month in (feb, mar):                                                            # the statement package asks the same questions
        r = package.readiness(conn, b, date.fromisoformat(month["end"]))
        assert r["bank_lines_in_inbox"] == month["to_review"]
        assert {x["account"] for x in r["not_reconciled_through_month_end"]} == {x["name"] for x in month["accounts"] if not x["reconciled"]}

    assert queries.month_close(conn, firm_id, b, "2026-03", today="2026-03-31")["over"] is False
    assert queries.month_close(conn, firm_id, b, "2026-03", today="2026-04-01")["over"] is True
    r = get("March")
    assert r.status_code == 400 and "YYYY-MM" in r.json()["error"] and get("").status_code == 400


def test_the_tools_over_stdio(conn, books):
    firm_id, b, _ = books
    firm = conn.execute("select name from firm where id = %s", (firm_id,)).fetchone()[0]
    env = {**os.environ, "LEDGER_DATABASE_URL": db.url(), "LEDGER_FIRM": firm, "LEDGER_AGENT": "Test Agent"}
    names, out = _session(env, [("month_close", {"book": str(b), "month": "2026-02"}),
                                ("set_staff_view", {"name": "Test Preparer", "offered": True, "view": "better", "dry_run": False}),
                                ("set_staff_view", {"view": "better"})])
    assert {"month_close", "set_staff_view"} <= set(names)
    assert out[0][1]["accounts"] == [] and out[1][1]["result"]["view"] == "better"
    assert out[2][0] and "name" in out[2][1]


# ---- the same figures in both

def test_both_views_read_the_same_figures(web):
    """Better adds other income to income and other expense to costs, month by month; Familiar's client overview gives the
    same three numbers for each month, and the totals over the months are the period's."""
    client, b, _ = web
    p = client.get(f"/api/books/{b}/reports/profit-loss", params={"start": "2025-04-01", "end": "2026-03-31", "by": "month"}).json()
    t = p["totals"]
    assert len(p["columns"]) == 13
    for i, month in enumerate(["2026-01", "2026-02", "2026-03"], start=9):
        theirs = client.get(f"/api/books/{b}/dashboard", params={"month": month}).json()["pl"]["month"]
        assert theirs["label"][:3] == p["columns"][i][:3]
        assert theirs["income_cents"] == t["Income"][i] + t["Other Income"][i]
        assert theirs["expense_cents"] == t["Cost of Goods Sold"][i] + t["Expense"][i] + t["Other Expense"][i]
        assert theirs["net_cents"] == t["Net Income"][i]
    for row in t.values():
        assert sum(row[:-1]) == row[-1]


# ---- the browser code

def test_the_pages_are_served_and_wired(web):
    client = web[0]
    pages = re.search(r"const BETTER = \{(.+?)\};", client.get("/static/app.js").text).group(1)
    files = re.findall(r"'([a-z]+\.js)'", pages)
    assert files == ["home.js", "profitloss.js"]
    for f in [*files, "account.js", "chart.js", "figures.js", "shell.js"]:
        r = client.get(f"/static/better/{f}")
        assert r.status_code == 200, f
        for path in re.findall(r"from '(/static/[^']+)'", r.text):                      # nothing it imports is missing
            assert client.get(path).status_code == 200, (f, path)
    assert client.get("/static/better.css").status_code == 200 and "better.css" in client.get("/").text


def test_betters_styles_cannot_reach_familiar():
    css = re.sub(r"/\*.*?\*/", "", (STATIC / "better.css").read_text(encoding="utf-8"), flags=re.S)
    selectors = [s.strip() for group in re.findall(r"([^{}]+)\{", css) for s in group.split(",") if not s.strip().startswith("@")]
    assert len(selectors) > 100
    for s in selectors:
        assert ".better" in s or ".b-" in s or ".view-switch" in s or s == ".shell.can-switch .rail", s
    # and the names Better uses are its own
    others = "".join(p.read_text(encoding="utf-8") for p in STATIC.glob("*.css") if p.name != "better.css")
    assert not re.search(r"\.(b-[a-z]|view-switch|better\b)", others)


def test_the_arithmetic(tmp_path):
    node = shutil.which("node")
    if not node or int(subprocess.check_output([node, "-p", "process.versions.node.split('.')[0]"])) < 18:
        pytest.skip("Needs Node 18 or later")
    shutil.copyfile(STATIC / "better" / "figures.js", tmp_path / "figures.mjs")
    shutil.copyfile(Path(__file__).resolve().parent / "better_figures.mjs", tmp_path / "better_figures.mjs")
    subprocess.run([node, "--test", "better_figures.mjs"], cwd=tmp_path, check=True, timeout=30)
