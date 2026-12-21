"""Bank rules as the Rules screen keeps them: name, order, conditions, edit, move, delete. Made-up data only."""
import asyncio
import json
import os
import sys

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from starlette.testclient import TestClient

from ledger import audit, bank, commands as cmd, db, rules
from ledger.errors import CommandError
from ledger.web.app import create_app

BASE = "http://127.0.0.1:8765"
ROWS = [
    {"date": "2026-02-03", "amount": "-212.40", "description": "ACH VALLEY POWER 0042"},
    {"date": "2026-02-05", "amount": "-18.00", "description": "VALLEY POWER LATE FEE"},
    {"date": "2026-02-09", "amount": "-64.10", "description": "POS GLOVE CO #12"},
    {"date": "2026-02-11", "amount": "350.00", "description": "GLOVE CO REFUND"},
    {"date": "2026-02-14", "amount": "-25.00", "description": "MONTHLY SERVICE FEE"},
]


@pytest.fixture
def bk(conn, books):
    """(firm, book, actor) with five February bank lines waiting on Checking (1000)."""
    firm_id, b, actor = books
    cmd.add_contact(conn, firm_id, b, actor, "Valley Power Co")
    cmd.add_class(conn, firm_id, b, actor, "Main")
    cmd.post_entry(conn, firm_id, b, actor, "2026-01-31", [{"account": "1000", "debit": "1000.00"}, {"account": "3000", "credit": "1000.00"}],
                   kind="opening")
    bank.import_lines(conn, firm_id, b, actor, "1000", ROWS, source="feb.csv", opening="1000.00", closing="1030.50")
    return firm_id, b, actor


def suggested(conn, firm_id, b) -> dict:
    """{description: the account a rule suggests, or None}"""
    return {x["description"]: (x["suggestion"]["account"] if x["suggestion"] and x["suggestion"]["by"] == "rule" else None)
            for x in bank.list_lines(conn, firm_id, b)}


def test_conditions_all_any_and_amounts():
    line = {"description": "ACH Valley Power 0042", "amount_cents": -21_240}
    c = lambda field, op, value: {"field": field, "op": op, "value": value}
    assert rules.conditions_match([c("description", "contains", "valley power")], False, line)
    assert not rules.conditions_match([c("description", "contains", "power valley")], False, line)         # the words as written, in a row
    assert rules.conditions_match([c("description", "not_contains", "late fee")], False, line)
    assert rules.conditions_match([c("description", "is", "ach valley power 0042")], False, line)
    assert not rules.conditions_match([c("description", "is", "valley power")], False, line)
    assert rules.conditions_match([c("amount", "is", 21_240)], False, line)                                 # the size, whichever way it went
    assert rules.conditions_match([c("amount", "at_least", 21_240), c("amount", "at_most", 21_240)], False, line)
    assert not rules.conditions_match([c("amount", "at_least", 21_241)], False, line)
    both = [c("description", "contains", "glove"), c("amount", "at_most", 30_000)]
    assert not rules.conditions_match(both, False, line) and rules.conditions_match(both, True, line)


def test_a_rule_with_conditions_suggests_and_never_posts(conn, bk):
    firm_id, b, actor = bk
    out = rules.add_rule(conn, firm_id, b, actor, "6100", name="Valley Power money out", bank_account="1000", direction="out",
                         conditions=[{"field": "description", "op": "contains", "value": "valley power"},
                                     {"field": "description", "op": "not_contains", "value": "late fee"}],
                         contact="Valley Power Co", class_="Main", memo="Power")
    assert out["position"] == 1 and out["resuggested"]["rule"] == 1
    assert suggested(conn, firm_id, b)["ACH VALLEY POWER 0042"] == "Supplies" and suggested(conn, firm_id, b)["VALLEY POWER LATE FEE"] is None
    [r] = rules.list_rules(conn, firm_id, b)
    assert (r["name"], r["position"], r["bank_account"], r["account"], r["contact"], r["class"], r["set_memo"]) == \
        ("Valley Power money out", 1, "Checking", "Supplies", "Valley Power Co", "Main", "Power")
    assert r["conditions_text"] == 'Description contains "valley power" and Description does not contain "late fee"'
    assert r["hits_open"] == 1 and r["auto_post"] is False and r["active"] is True
    assert conn.execute("select count(*) from entry where book_id = %s", (b,)).fetchone()[0] == 1          # the opening entry only
    assert conn.execute("select auto_post from bank_rule where id = %s", (out["rule_id"],)).fetchone()[0] is False
    assert [t["action"] for t in audit.trail(conn, "bank_rule", out["rule_id"])] == ["create"]


def test_what_a_rule_refuses(conn, bk):
    firm_id, b, actor = bk
    add = lambda **kw: rules.add_rule(conn, firm_id, b, actor, "6100", **kw)
    cond = [{"field": "description", "op": "contains", "value": "glove"}]
    for bad, says in [({}, "needs conditions"), ({"conditions": []}, "at least one condition"),
                      ({"conditions": [{"field": "payee", "op": "contains", "value": "x"}]}, "description or amount"),
                      ({"conditions": [{"field": "amount", "op": "contains", "value": "5.00"}]}, "at_least"),
                      ({"conditions": [{"field": "description", "op": "contains", "value": "  "}]}, "text to look for"),
                      ({"conditions": [{"field": "amount", "op": "is", "value": "five"}]}, "not a number"),
                      ({"conditions": cond, "match_text": "glove"}, "not both"),
                      ({"conditions": cond, "direction": "sideways"}, "direction"),
                      ({"conditions": cond, "bank_account": "6100"}, "")]:
        with pytest.raises(CommandError) as e:
            add(**bad)
        assert says in str(e.value)
    add(name="Gloves", conditions=cond)
    with pytest.raises(CommandError, match="already a rule called"):
        add(name="gloves", conditions=cond)
    assert len(rules.list_rules(conn, firm_id, b)) == 1


def test_the_first_rule_that_matches_wins_and_moving_changes_it(conn, bk):
    firm_id, b, actor = bk
    old = bank.add_rule(conn, firm_id, b, actor, "glove co", "6100")["rule_id"]            # the older call: no name, no priority
    new = rules.add_rule(conn, firm_id, b, actor, "4000", name="Glove refunds", direction="in",
                         conditions=[{"field": "description", "op": "contains", "value": "glove"}])["rule_id"]
    listed = rules.list_rules(conn, firm_id, b)
    assert [(r["id"], r["position"]) for r in listed] == [(old, 1), (new, 2)]
    assert listed[0]["name"] == "glove co money in or out" and listed[0]["conditions"] == [{"field": "description", "op": "contains", "value": "glove co"}]
    assert suggested(conn, firm_id, b)["GLOVE CO REFUND"] == "Supplies"                    # the older rule is tried first
    moved = rules.move_rule(conn, firm_id, b, actor, new, 1)
    assert (moved["was"], moved["position"]) == (2, 1)
    assert [r["id"] for r in rules.list_rules(conn, firm_id, b)] == [new, old]
    assert suggested(conn, firm_id, b)["GLOVE CO REFUND"] == "Patient Revenue" and suggested(conn, firm_id, b)["POS GLOVE CO #12"] == "Supplies"
    for bad in (0, 3, "1", True):
        with pytest.raises(CommandError, match="whole number from 1 to 2"):
            rules.move_rule(conn, firm_id, b, actor, new, bad)
    with pytest.raises(CommandError, match="does not exist"):
        rules.move_rule(conn, firm_id, b, actor, "00000000-0000-0000-0000-000000000000", 1)


def test_edit_a_rule_and_clear_what_it_sets(conn, bk):
    firm_id, b, actor = bk
    rid = bank.add_rule(conn, firm_id, b, actor, "valley power", "6100", bank_account="1000", min_amount="100.00", contact="Valley Power Co")["rule_id"]
    [was] = rules.list_rules(conn, firm_id, b)
    assert was["conditions"] == [{"field": "description", "op": "contains", "value": "valley power"}, {"field": "amount", "op": "at_least", "value": 10_000}]
    assert suggested(conn, firm_id, b)["VALLEY POWER LATE FEE"] is None
    out = rules.update_rule(conn, firm_id, b, actor, rid, name="Power", account="6500", contact="", bank_account=None, direction="out",
                            conditions=[{"field": "description", "op": "contains", "value": "VALLEY"}, {"field": "amount", "op": "at_most", "value": "20.00"}],
                            match_any=True, memo=" Utilities ")
    assert out["changed"] == sorted(["name", "set_account_id", "set_contact_id", "account_id", "direction", "conditions", "min_cents", "max_cents",
                                     "match_text", "match_any", "set_memo"])
    [now] = rules.list_rules(conn, firm_id, b)
    assert (now["name"], now["account"], now["contact"], now["bank_account"], now["direction"], now["match_any"], now["set_memo"]) == \
        ("Power", "Payroll Expenses", None, None, "out", True, "Utilities")
    assert now["conditions"][1] == {"field": "amount", "op": "at_most", "value": 2_000} and now["min_cents"] is None
    s = suggested(conn, firm_id, b)
    assert s["VALLEY POWER LATE FEE"] == s["ACH VALLEY POWER 0042"] == "Payroll Expenses" and s["POS GLOVE CO #12"] is None
    assert s["GLOVE CO REFUND"] is None                                                    # money in: not this rule's direction
    assert s["MONTHLY SERVICE FEE"] is None                                                # $25.00: over the $20.00 and not Valley
    rules.update_rule(conn, firm_id, b, actor, rid, active=False)
    assert set(suggested(conn, firm_id, b).values()) == {None}
    trail = audit.trail(conn, "bank_rule", rid)
    assert [t["action"] for t in trail] == ["create", "update", "update"] and trail[1]["before"]["name"] is None
    for bad, says in [({}, "Nothing to change"), ({"auto_post": True}, "cannot be changed"), ({"name": " "}, "Give the rule a name"),
                      ({"account": ""}, "needs a category"), ({"conditions": []}, "at least one")]:
        with pytest.raises(CommandError, match=says):
            rules.update_rule(conn, firm_id, b, actor, rid, **bad)


def test_delete_a_rule(conn, bk):
    firm_id, b, actor = bk
    a = rules.add_rule(conn, firm_id, b, actor, "6100", name="A", conditions=[{"field": "description", "op": "contains", "value": "glove"}])["rule_id"]
    z = rules.add_rule(conn, firm_id, b, actor, "6100", name="Z", conditions=[{"field": "amount", "op": "is", "value": "25.00"}])["rule_id"]
    assert suggested(conn, firm_id, b)["MONTHLY SERVICE FEE"] == "Supplies"
    out = rules.delete_rule(conn, firm_id, b, actor, a)
    assert out["deleted"] and [(r["id"], r["position"]) for r in rules.list_rules(conn, firm_id, b)] == [(z, 1)]
    assert suggested(conn, firm_id, b)["POS GLOVE CO #12"] is None and suggested(conn, firm_id, b)["MONTHLY SERVICE FEE"] == "Supplies"
    last = audit.trail(conn, "bank_rule", a)[-1]
    assert last["action"] == "delete" and last["before"]["name"] == "A"
    with pytest.raises(CommandError, match="does not exist"):
        rules.delete_rule(conn, firm_id, b, actor, a)


def test_a_rule_of_another_book_cannot_be_touched(conn, bk):
    firm_id, b, actor = bk
    other = cmd.create_book(conn, firm_id, actor, "Another Made Up Co")
    cmd.add_account(conn, firm_id, other, actor, "Fees", "Expense", number="6100")
    rid = rules.add_rule(conn, firm_id, b, actor, "6100", name="Mine", conditions=[{"field": "description", "op": "contains", "value": "fee"}])["rule_id"]
    for call in (lambda: rules.update_rule(conn, firm_id, other, actor, rid, name="Theirs"), lambda: rules.delete_rule(conn, firm_id, other, actor, rid),
                 lambda: rules.move_rule(conn, firm_id, other, actor, rid, 1)):
        with pytest.raises(CommandError, match="does not exist"):
            call()
    assert rules.list_rules(conn, firm_id, other) == [] and rules.list_rules(conn, firm_id, b)[0]["name"] == "Mine"


def test_a_new_rule_starts_from_a_bank_line(conn, bk):
    firm_id, b, actor = bk
    lines = {x["description"]: x for x in bank.list_lines(conn, firm_id, b)}
    got = rules.from_line(conn, firm_id, b, lines["POS GLOVE CO #12"]["id"])
    assert (got["bank_account"], got["direction"], got["amount_cents"], got["description"], got["account"]) == ("Checking", "out", -6_410, "POS GLOVE CO #12", None)
    bank.set_suggestion(conn, firm_id, b, actor, lines["GLOVE CO REFUND"]["id"], "4000", contact="Valley Power Co", reason="made up")
    got = rules.from_line(conn, firm_id, b, lines["GLOVE CO REFUND"]["id"])
    assert (got["direction"], got["account"], got["contact"]) == ("in", "Patient Revenue", "Valley Power Co")
    bank.post_lines(conn, firm_id, b, actor, [{"line_id": lines["MONTHLY SERVICE FEE"]["id"], "account": "6100"}])
    got = rules.from_line(conn, firm_id, b, lines["MONTHLY SERVICE FEE"]["id"])
    assert (got["status"], got["account"]) == ("posted", "Supplies")
    with pytest.raises(CommandError, match="no bank line"):
        rules.from_line(conn, firm_id, b, "00000000-0000-0000-0000-000000000000")


# ---- the web routes

@pytest.fixture
def web(conn, bk):
    firm_id, b, actor = bk
    name = conn.execute("select name from firm where id = %s", (firm_id,)).fetchone()[0]
    client = TestClient(create_app(conn, firm=name, staff="Web Tester"), base_url=BASE)
    token = client.get("/api/session").json()["token"]
    return client, str(b), {"X-Ledger-Token": token, "Origin": BASE}


def test_the_rules_routes(web):
    client, b, ok = web
    url = f"/api/books/{b}/rules"
    assert client.get(url).json() == [] and client.get(f"{url}/proposed").json() == []
    rule = {"name": "Valley Power money out", "account": "6100", "bank_account": "1000", "direction": "out", "contact": "Valley Power Co",
            "class": "Main", "conditions": [{"field": "description", "op": "contains", "value": "valley power"}]}
    assert client.post(url, json={**rule, "dry_run": False}).status_code == 403                               # no token
    assert client.post(url, json={k: v for k, v in rule.items() if k != "account"}, headers=ok).status_code == 400
    r = client.post(url, json=rule, headers=ok).json()
    assert r["dry_run"] is True and r["would_return"]["resuggested"]["rule"] == 2 and client.get(url).json() == []
    rid = client.post(url, json={**rule, "dry_run": False}, headers=ok).json()["result"]["rule_id"]
    second = client.post(url, json={"name": "Fees", "account": "6100", "dry_run": False,
                                    "conditions": [{"field": "amount", "op": "is", "value": "25.00"}, {"field": "description", "op": "contains", "value": "late fee"}],
                                    "match_any": True}, headers=ok).json()["result"]
    assert second["position"] == 2
    listed = client.get(url).json()
    assert [(x["name"], x["position"], x["hits_open"]) for x in listed] == [("Valley Power money out", 1, 2), ("Fees", 2, 1)]
    assert listed[1]["conditions_text"] == 'Amount is exactly $25.00 or Description contains "late fee"'
    # the older Banking routes still see it
    assert {x["id"] for x in client.get(f"/api/books/{b}/bank/rules").json()} == {rid, second["rule_id"]}
    # move: a dry run changes nothing
    move = f"{url}/{second['rule_id']}/move"
    assert client.post(move, json={"position": "1"}, headers=ok).status_code == 400
    assert client.post(move, json={"position": 1}, headers=ok).json()["would_return"]["was"] == 2
    assert [x["name"] for x in client.get(url).json()] == ["Valley Power money out", "Fees"]
    assert client.post(move, json={"position": 1, "dry_run": False}, headers=ok).json()["saved"] is True
    now = client.get(url).json()
    assert [(x["name"], x["hits_open"]) for x in now] == [("Fees", 2), ("Valley Power money out", 1)]         # the late fee line went to Fees
    # edit: only what is sent changes; an empty contact clears it
    edit = f"{url}/{rid}"
    assert client.post(edit, json={"dry_run": False}, headers=ok).status_code == 400
    assert client.post(edit, json={"name": "Fees", "dry_run": False}, headers=ok).status_code == 400            # the name is taken
    r = client.post(edit, json={"name": "Power", "contact": "", "active": False, "dry_run": False}, headers=ok).json()
    assert r["saved"] and r["result"]["changed"] == ["active", "name", "set_contact_id"]
    power = next(x for x in client.get(url).json() if x["id"] == rid)
    assert (power["name"], power["contact"], power["class"], power["active"], power["hits_open"]) == ("Power", None, "Main", False, 0)
    # start a rule from a bank line
    line = next(x for x in client.get(f"/api/books/{b}/bank/lines").json()["lines"] if x["description"] == "POS GLOVE CO #12")
    got = client.get(f"{url}/from-line/{line['id']}").json()
    assert got["description"] == "POS GLOVE CO #12" and got["direction"] == "out" and got["bank_account"] == "Checking"
    assert client.get(f"{url}/from-line/not-a-line").status_code == 400
    # delete
    assert client.post(f"{edit}/delete", json={}, headers=ok).json()["dry_run"] is True and len(client.get(url).json()) == 2
    assert client.post(f"{edit}/delete", json={"dry_run": False}, headers=ok).json()["result"]["deleted"] is True
    assert [(x["name"], x["position"]) for x in client.get(url).json()] == [("Fees", 1)]
    assert client.post(f"{edit}/delete", json={"dry_run": False}, headers=ok).status_code == 400


def test_the_rules_page_is_served(web):
    client, _, _ = web
    page = client.get("/static/pages/rules.js")
    assert page.status_code == 200 and "/rules/from-line/" in page.text and "Auto-post" not in page.text
    assert "rules.css" in client.get("/").text and client.get("/static/rules.css").status_code == 200


# ---- the tools

def _session(env, calls):
    async def go():
        params = StdioServerParameters(command=sys.executable, args=["-m", "ledger.server"], env=env, cwd=str(db.ROOT))
        async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
            await s.initialize()
            names = [t.name for t in (await s.list_tools()).tools]
            out = []
            for name, args in calls:
                res = await s.call_tool(name, args)
                if res.is_error:
                    out.append((True, res.content[0].text))
                else:
                    out.append((False, res.structured_content["result"] if res.structured_content and "result" in res.structured_content
                                else res.structured_content or json.loads(res.content[0].text)))
            return names, out
    return asyncio.run(go())


def _env(firm_name):
    return {**os.environ, "LEDGER_DATABASE_URL": db.url(), "LEDGER_FIRM": firm_name, "LEDGER_AGENT": "Test Agent"}


def test_rule_tools_over_stdio(conn):
    firm_id = cmd.create_firm(conn, "Rule Server Firm")
    staff = cmd.add_actor(conn, firm_id, "staff", "Preparer")
    b = cmd.create_book(conn, firm_id, staff, "Wren Framing LLC")
    for n, t, num in [("Checking", "Bank", "1000"), ("Sales", "Income", "4000"), ("Supplies", "Expense", "6100"), ("Fees", "Expense", "6200")]:
        cmd.add_account(conn, firm_id, b, staff, n, t, number=num)
    bank.import_lines(conn, firm_id, b, staff, "1000", ROWS, source="feb.csv", opening="0.00", closing="30.50")
    env = _env("Rule Server Firm")
    names, out = _session(env, [
        ("add_bank_rule", {"book": "Wren", "match_text": "glove co", "account": "Supplies", "dry_run": False}),         # the older way still works
        ("add_bank_rule", {"book": "Wren", "account": "Fees", "name": "Bank fees", "match_any": True, "dry_run": False,
                           "conditions": [{"field": "description", "op": "contains", "value": "fee"}, {"field": "amount", "op": "is", "value": "25.00"}]}),
        ("add_bank_rule", {"book": "Wren", "name": "No category", "conditions": [{"field": "description", "op": "contains", "value": "x"}]}),
        ("list_bank_rules", {"book": "Wren"}),
    ])
    assert {"add_bank_rule", "update_bank_rule", "move_bank_rule", "delete_bank_rule", "set_bank_rule_active", "list_bank_rules"} <= set(names)
    (_, first), (_, second), (err, refused), (_, listed) = out
    assert first["result"]["resuggested"] == {"rule": 2, "none": 3} and second["result"]["position"] == 2
    assert err and "account is needed" in refused
    assert [(r["name"], r["hits_open"]) for r in listed] == [("glove co money in or out", 2), ("Bank fees", 2)]
    gloves, fees = listed[0]["id"], listed[1]["id"]
    _, out = _session(env, [
        ("move_bank_rule", {"book": "Wren", "rule_id": fees, "position": 1}),                                             # dry run by default
        ("update_bank_rule", {"book": "Wren", "rule_id": gloves, "name": "Gloves", "direction": "out", "dry_run": False}),
        ("update_bank_rule", {"book": "Wren", "rule_id": fees, "clear": ["memo", "sideways"], "dry_run": False}),
        ("move_bank_rule", {"book": "Wren", "rule_id": fees, "position": 1, "dry_run": False}),
        ("delete_bank_rule", {"book": "Wren", "rule_id": gloves}),
        ("list_bank_rules", {"book": "Wren"}),
        ("delete_bank_rule", {"book": "Wren", "rule_id": gloves, "dry_run": False}),
        ("list_bank_rules", {"book": "Wren"}),
    ])
    (_, dry_move), (_, renamed), (err, bad_clear), (_, moved), (_, dry_delete), (_, both), (_, deleted), (_, left) = out
    assert dry_move["dry_run"] and dry_move["would_return"]["position"] == 1
    assert renamed["saved"] and renamed["result"]["changed"] == ["direction", "name"]
    assert err and "clear takes" in bad_clear
    assert moved["result"]["was"] == 2 and dry_delete["dry_run"]
    assert [(r["name"], r["direction"], r["hits_open"]) for r in both] == [("Bank fees", "any", 2), ("Gloves", "out", 1)]
    assert deleted["result"]["deleted"] and [r["name"] for r in left] == ["Bank fees"]
    assert conn.execute("select count(*) from entry where book_id = %s", (b,)).fetchone()[0] == 0                           # rules never post


def test_start_reconciliation_posts_a_service_charge_over_stdio(conn):
    firm_id = cmd.create_firm(conn, "Recon Start Server Firm")
    staff = cmd.add_actor(conn, firm_id, "staff", "Preparer")
    b = cmd.create_book(conn, firm_id, staff, "Lark Glass LLC")
    for n, t, num in [("Checking", "Bank", "1000"), ("Sales", "Income", "4000"), ("Bank Charges & Fees", "Expense", "6050")]:
        cmd.add_account(conn, firm_id, b, staff, n, t, number=num)
    cmd.post_entry(conn, firm_id, b, staff, "2026-03-10", [{"account": "1000", "debit": "900.00"}, {"account": "4000", "credit": "900.00"}])
    args = {"book": "Lark", "account": "1000", "statement_date": "2026-03-31", "ending_balance": "888.00", "service_charge": "12.00",
            "service_charge_account": "6050"}
    _, out = _session(_env("Recon Start Server Firm"), [
        ("start_reconciliation", args),                                               # dry run by default: shows the entry, posts nothing
        ("list_reconciliations", {"book": "Lark"}),
        ("start_reconciliation", {**args, "service_charge_account": ""}),
        ("start_reconciliation", {**args, "dry_run": False}),
        ("trial_balance", {"book": "Lark", "as_of": "2026-03-31"}),
    ])
    (_, dry), (_, none), (err, refused), (_, saved), (_, tb) = out
    assert dry["dry_run"] and dry["would_return"]["posted"][0]["amount_cents"] == 1_200 and none == []
    assert err and "Choose the expense account" in refused
    assert saved["saved"] and saved["result"]["posted"][0]["account"] == "Bank Charges & Fees" and saved["result"]["difference_cents"] == 90_000
    assert {r["account"]: (r["debit_cents"], r["credit_cents"]) for r in tb["rows"]} == \
        {"Checking": (88_800, 0), "Sales": (0, 90_000), "Bank Charges & Fees": (1_200, 0)}
