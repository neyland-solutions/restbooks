"""The tool server answers over a real stdio connection, with made-up data."""
import asyncio
import json
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from ledger import commands as cmd, db


def _session(env, calls):
    """Run tool calls in one session. Returns tool names and, per call, (is_error, result or message)."""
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


def test_tools_over_stdio(conn):
    firm_id = cmd.create_firm(conn, "Server Test Firm")
    staff = cmd.add_actor(conn, firm_id, "staff", "Preparer")
    b = cmd.create_book(conn, firm_id, staff, "Zebra Bakery LLC")
    for n, t, num in [("Checking", "Bank", "1000"), ("Sales", "Income", "4000"), ("Rent", "Expense", "6200")]:
        cmd.add_account(conn, firm_id, b, staff, n, t, number=num)
    cmd.post_entry(conn, firm_id, b, staff, "2026-03-01", [{"account": "1000", "debit": "900.00"}, {"account": "4000", "credit": "900.00"}])

    env = {**os.environ, "LEDGER_DATABASE_URL": db.url(), "LEDGER_FIRM": "Server Test Firm", "LEDGER_AGENT": "Test Agent"}
    rent = [{"account": "Rent", "debit": "250.00", "description": "March rent"}, {"account": "1000", "credit": "250.00"}]
    names, out = _session(env, [
        ("list_books", {"text": "zebra"}),
        ("find_accounts", {"book": "Zebra", "as_of": "2026-03-31"}),
        ("post_entry", {"book": "Zebra", "date": "2026-03-05", "lines": rent}),                      # dry run by default
        ("find_entries", {"book": "Zebra", "text": "march rent"}),
        ("post_entry", {"book": "Zebra", "date": "2026-03-05", "lines": rent, "memo": "Rent", "dry_run": False}),
        ("post_entry", {"book": "Zebra", "date": "2026-03-06", "lines": [{"account": "Rent", "debit": "1.00"},
                                                                         {"account": "1000", "credit": "2.00"}], "dry_run": False}),
        ("trial_balance", {"book": "Zebra", "as_of": "2026-03-31"}),
        ("profit_loss", {"book": "Zebra", "start": "2026-03-01", "end": "2026-03-31"}),
        ("find_entries", {"book": "Zebra", "text": "march rent"}),
        ("whoami", {}),
    ])
    assert {"post_entry", "void_entry", "replace_entry", "general_ledger", "balance_sheet", "close_books"} <= set(names)
    (_, books), (_, accts), (_, dry), (_, none_yet), (err1, saved), (err2, refused), (_, tb), (_, pl), (_, found), (_, me) = out
    assert books[0]["name"] == "Zebra Bakery LLC" and books[0]["entries"] == 1
    assert {a["number"]: a["balance_cents"] for a in accts}["1000"] == 90_000
    assert dry["dry_run"] and not dry["saved"] and dry["would_return"]["total_debits"] == "$250.00"
    assert none_yet == []
    assert not err1 and saved["saved"] and saved["result"]["number"] == 2
    assert err2 and "does not balance" in refused
    assert tb["total_debit_cents"] == tb["total_credit_cents"] == 90_000      # checking 650 + rent 250
    assert pl["totals"]["Net Income"] == [65_000]
    assert found[0]["memo"] == "Rent" and found[0]["lines"][0]["description"] == "March rent"
    assert me["agent"] == "Test Agent"

    entry_id = found[0]["id"]
    _, out = _session(env, [
        ("void_entry", {"book": "Zebra", "entry_id": entry_id, "reason": "Duplicate", "dry_run": False}),
        ("get_entry", {"book": "Zebra", "entry": "2"}),
        ("audit_log", {"book": "Zebra", "limit": 5}),
        ("close_books", {"book": "Zebra", "through": "2026-03-31", "dry_run": False}),
        ("post_entry", {"book": "Zebra", "date": "2026-03-07", "lines": rent, "dry_run": True}),
    ])
    (_, voided), (_, entry), (_, log), (_, closed), (err, msg) = out
    assert voided["saved"]
    assert entry["voided_at"] and [h["action"] for h in entry["history"]] == ["post", "void"]
    assert entry["history"][1]["actor_name"] == "Test Agent" and entry["history"][1]["via"] == "mcp"
    assert log[0]["action"] == "void" and log[0]["actor"] == "Test Agent"
    assert err and "closed through 2026-03-31" in msg


def test_bank_tools_over_stdio(conn):
    firm_id = cmd.create_firm(conn, "Bank Server Firm")
    staff = cmd.add_actor(conn, firm_id, "staff", "Preparer")
    b = cmd.create_book(conn, firm_id, staff, "Quail Dental LLC")
    for n, t, num in [("Checking", "Bank", "1000"), ("Sales", "Income", "4000"), ("Supplies", "Expense", "6100")]:
        cmd.add_account(conn, firm_id, b, staff, n, t, number=num)
    env = {**os.environ, "LEDGER_DATABASE_URL": db.url(), "LEDGER_FIRM": "Bank Server Firm", "LEDGER_AGENT": "Test Agent"}
    rows = [{"date": "2026-04-01", "amount": "500.00", "description": "MOBILE DEPOSIT"},
            {"date": "2026-04-02", "amount": "-42.10", "description": "POS PURCHASE GLOVE CO #12"}]
    _, out = _session(env, [
        ("import_bank_rows", {"book": "Quail", "account": "1000", "rows": rows, "source": "april.pdf",
                              "opening": "0.00", "closing": "999.00"}),
        ("import_bank_rows", {"book": "Quail", "account": "1000", "rows": rows, "source": "april.pdf", "dry_run": False,
                              "opening": "0.00", "closing": "457.90"}),
        ("add_bank_rule", {"book": "Quail", "match_text": "glove co", "account": "Supplies", "dry_run": False}),
        ("list_bank_lines", {"book": "Quail", "needs_review": True}),
        ("bank_inbox", {"book": "Quail"}),
    ])
    (e1, untied), (_, imported), (_, rule), (_, review), (_, inbox) = out
    assert e1 and "do not tie" in untied
    assert imported["saved"] and imported["result"]["added"] == 2
    assert rule["result"]["resuggested"] == {"rule": 1, "none": 1}
    assert [r["description"] for r in review] == ["MOBILE DEPOSIT"]
    assert inbox[0]["open"] == 2 and inbox[0]["ready"] == 1
    dep = review[0]["id"]
    _, out = _session(env, [
        ("post_suggested_bank_lines", {"book": "Quail"}),
        ("post_suggested_bank_lines", {"book": "Quail", "dry_run": False}),
        ("post_bank_lines", {"book": "Quail", "items": [{"line_id": dep, "account": "Sales"}], "dry_run": False}),
        ("trial_balance", {"book": "Quail", "as_of": "2026-04-30"}),
    ])
    (_, dry), (_, done), (_, posted), (_, tb) = out
    assert dry["dry_run"] and dry["would_return"]["posted"] == 1
    assert done["result"] == {"posted": 1, "matched": 0, "left_for_review": 1}
    assert posted["result"][0]["posted"]
    tbr = {r["account"]: (r["debit_cents"], r["credit_cents"]) for r in tb["rows"]}
    assert tbr == {"Checking": (45_790, 0), "Sales": (0, 50_000), "Supplies": (4_210, 0)}


def test_edit_reconciliation_over_stdio(conn):
    from ledger import recon
    firm_id = cmd.create_firm(conn, "Recon Edit Server Firm")
    staff = cmd.add_actor(conn, firm_id, "staff", "Preparer")
    b = cmd.create_book(conn, firm_id, staff, "Heron Optical LLC")
    for n, t, num in [("Checking", "Bank", "1000"), ("Sales", "Income", "4000")]:
        cmd.add_account(conn, firm_id, b, staff, n, t, number=num)
    cmd.post_entry(conn, firm_id, b, staff, "2026-03-10", [{"account": "1000", "debit": "900.00"}, {"account": "4000", "credit": "900.00"}])
    line = recon.start(conn, firm_id, b, staff, "1000", "2026-03-31", "990.00")["uncleared"][0]["line_id"]
    recon.set_cleared(conn, firm_id, b, staff, "1000", [line])
    env = {**os.environ, "LEDGER_DATABASE_URL": db.url(), "LEDGER_FIRM": "Recon Edit Server Firm", "LEDGER_AGENT": "Test Agent"}
    names, out = _session(env, [
        ("edit_reconciliation", {"book": "Heron", "account": "1000", "ending_balance": "900.00"}),               # dry run by default
        ("reconciliation_status", {"book": "Heron", "account": "1000"}),
        ("edit_reconciliation", {"book": "Heron", "account": "1000", "ending_balance": "900.00", "dry_run": False}),
        ("edit_reconciliation", {"book": "Heron", "account": "1000", "statement_date": "2026-03-05", "dry_run": False}),
        ("edit_reconciliation", {"book": "Heron", "account": "1000", "dry_run": False}),
    ])
    assert "edit_reconciliation" in names
    (_, dry), (_, still), (_, saved), (_, earlier), (err, nothing) = out
    assert dry["dry_run"] and dry["would_return"]["ready"] and still["difference_cents"] == 9_000
    assert saved["saved"] and saved["result"]["ready"] and saved["result"]["was"]["ending_cents"] == 99_000
    assert earlier["result"]["lines_uncleared"] == 1 and earlier["result"]["statement_date"] == "2026-03-05"
    assert err and "Give the statement date" in nothing


def test_recategorize_bank_line_over_stdio(conn):
    from ledger import bank
    firm_id = cmd.create_firm(conn, "Recategorize Server Firm")
    staff = cmd.add_actor(conn, firm_id, "staff", "Preparer")
    b = cmd.create_book(conn, firm_id, staff, "Osprey Vet LLC")
    for n, t, num in [("Checking", "Bank", "1000"), ("Supplies", "Expense", "6100"), ("Software", "Expense", "6400")]:
        cmd.add_account(conn, firm_id, b, staff, n, t, number=num)
    cmd.add_contact(conn, firm_id, b, staff, "Glove Co")
    cmd.add_class(conn, firm_id, b, staff, "Clinic")
    bank.import_lines(conn, firm_id, b, staff, "1000", [{"date": "2026-04-02", "amount": "-42.10", "description": "POS PURCHASE GLOVE CO #12"}],
                      source="april.pdf")
    line = str(bank.list_lines(conn, firm_id, b)[0]["id"])
    first = bank.post_lines(conn, firm_id, b, staff, [{"line_id": line, "account": "Supplies", "contact": "Glove Co", "class": "Clinic",
                                                       "memo": "Gloves"}])[0]
    env = {**os.environ, "LEDGER_DATABASE_URL": db.url(), "LEDGER_FIRM": "Recategorize Server Firm", "LEDGER_AGENT": "Test Agent"}
    names, out = _session(env, [
        ("recategorize_bank_line", {"book": "Osprey", "line_id": line, "account": "Software", "reason": "A subscription"}),   # dry run by default
        ("list_bank_lines", {"book": "Osprey", "status": "posted"}),
        ("recategorize_bank_line", {"book": "Osprey", "line_id": line, "account": "Software", "reason": "A subscription", "dry_run": False}),
        ("list_bank_lines", {"book": "Osprey", "status": "posted"}),
        ("get_entry", {"book": "Osprey", "entry": str(first["entry_number"])}),
        ("trial_balance", {"book": "Osprey", "as_of": "2026-04-30"}),
        ("recategorize_bank_line", {"book": "Osprey", "line_id": line, "account": "Software", "reason": "Again", "dry_run": False}),
        ("list_bank_lines", {"book": "Osprey", "status": "posted"}),
        ("recategorize_bank_line", {"book": "Osprey", "line_id": line, "reason": "No payee", "clear": ["contact", "class"], "dry_run": False}),
        ("recategorize_bank_line", {"book": "Osprey", "line_id": line, "reason": "x", "clear": ["payee"]}),
        ("recategorize_bank_line", {"book": "Osprey", "line_id": line, "reason": "x", "memo": "New", "clear": ["memo"]}),
    ])
    assert "recategorize_bank_line" in names
    (_, dry), (_, still), (_, saved), (_, now), (_, old), (_, tb), (err, nothing), (_, kept), (_, cleared), (err2, wrong), (err3, both) = out
    # "move it to Software" kept the payee, class and memo the entry had
    moved = saved["result"]["lines"][1]
    assert moved["account"] == "Software" and moved["class_id"] and moved["contact_id"] and moved["description"] == "Gloves"
    assert kept[0]["entry_number"] == saved["result"]["entry_number"]
    after = cleared["result"]["lines"][1]
    assert cleared["saved"] and after["account"] == "Software" and after["class_id"] is None and after["contact_id"] is None
    assert after["description"] == "Gloves"                                   # the memo was not named in clear
    assert err2 and "clear takes contact, class or memo" in wrong and err3 and "both given and in clear" in both
    assert dry["dry_run"] and not dry["saved"] and dry["would_return"]["replaced_entry_number"] == first["entry_number"]
    assert still[0]["entry_number"] == first["entry_number"]
    assert saved["saved"] and saved["result"]["recategorized"] and now[0]["entry_number"] == saved["result"]["entry_number"]
    assert old["voided_at"] and old["void_reason"] == "Bank line recategorized: A subscription"
    assert {r["account"]: (r["debit_cents"], r["credit_cents"]) for r in tb["rows"]} == {"Checking": (0, 4_210), "Software": (4_210, 0)}
    assert err and "Nothing would change" in nothing


def test_post_transaction_over_stdio(conn):
    firm_id = cmd.create_firm(conn, "Forms Server Firm")
    staff = cmd.add_actor(conn, firm_id, "staff", "Preparer")
    b = cmd.create_book(conn, firm_id, staff, "Kestrel Dental LLC")
    for n, t, num in [("Checking", "Bank", "1000"), ("Card", "Credit Card", "2100"), ("Fees", "Income", "4000"), ("Supplies", "Expense", "6100")]:
        cmd.add_account(conn, firm_id, b, staff, n, t, number=num)
    cmd.add_contact(conn, firm_id, b, staff, "Glove Co")
    cmd.add_contact(conn, firm_id, b, staff, "Sam Example", "customer")
    env = {**os.environ, "LEDGER_DATABASE_URL": db.url(), "LEDGER_FIRM": "Forms Server Firm", "LEDGER_AGENT": "Test Agent"}
    slip = {"book": "Kestrel", "kind": "expense", "date": "2026-04-02", "account": "Card", "contact": "Glove Co",
            "lines": [{"account": "Supplies", "amount": "60.00", "description": "gloves"}, {"account": "Supplies", "amount": "-5.00"}]}
    names, out = _session(env, [
        ("post_transaction", slip),                                                                  # dry run by default
        ("find_entries", {"book": "Kestrel"}),
        ("post_transaction", {**slip, "dry_run": False}),
        ("get_entry", {"book": "Kestrel", "entry": "1"}),
        ("post_transaction", {"book": "Kestrel", "kind": "deposit", "date": "2026-04-03", "account": "1000", "dry_run": False,
                              "lines": [{"account": "Fees", "amount": "200.00", "contact": "Sam Example"}]}),
        ("post_transaction", {"book": "Kestrel", "kind": "transfer", "date": "2026-04-04", "from_account": "1000", "to_account": "Card",
                              "amount": "55.00", "dry_run": False}),
        ("post_transaction", {**slip, "kind": "check", "dry_run": False}),                           # a check is not written on a card
        ("post_transaction", {**slip, "account": "1000", "kind": "check", "doc_number": "1001", "replaces": "1", "reason": "It was a check",
                              "dry_run": False}),
        ("get_entry", {"book": "Kestrel", "entry": "1"}),
        ("trial_balance", {"book": "Kestrel", "as_of": "2026-04-30"}),
    ])
    assert "post_transaction" in names
    (_, dry), (_, none_yet), (_, saved), (_, first), (_, dep), (_, xfer), (err, refused), (_, fixed), (_, old), (_, tb) = out
    assert dry["dry_run"] and not dry["saved"] and none_yet == []
    assert [(x["account"], x["amount_cents"]) for x in dry["would_return"]["lines"]] == [("Card", -5_500), ("Supplies", 6_000), ("Supplies", -500)]
    assert saved["saved"] and saved["result"]["number"] == 1 and first["kind"] == "expense" and first["contact"] == "Glove Co"
    assert first["form"]["kind"] == "expense" and [x["amount_cents"] for x in first["form"]["lines"]] == [6_000, -500]
    assert first["history"][0]["via"] == "mcp" and first["created_by"] == "Test Agent"
    assert [(x["account"], x["amount_cents"]) for x in dep["result"]["lines"]] == [("Checking", 20_000), ("Fees", -20_000)]
    assert [(x["account"], x["amount_cents"]) for x in xfer["result"]["lines"]] == [("Checking", -5_500), ("Card", 5_500)]
    assert err and "A check is paid from a bank account" in refused
    assert fixed["saved"] and fixed["result"]["kind"] == "check" and old["voided_at"] and old["void_reason"] == "It was a check"
    assert {r["account"]: r["debit_cents"] - r["credit_cents"] for r in tb["rows"]} == {
        "Checking": 20_000 - 5_500 - 5_500, "Card": 5_500, "Fees": -20_000, "Supplies": 5_500}


def test_an_agent_gives_and_takes_sign_in_access(conn):
    firm_id = cmd.create_firm(conn, "Staff Tool Firm")
    cmd.set_staff_signin(conn, firm_id, cmd.add_actor(conn, firm_id, "system", "setup"), "Owner", email="owner@made-up.invalid")
    env = {**os.environ, "LEDGER_DATABASE_URL": db.url(), "LEDGER_FIRM": "Staff Tool Firm", "LEDGER_AGENT": "Test Agent"}
    _, out = _session(env, [
        ("set_staff_signin", {"name": "Helper", "email": "helper@made-up.invalid"}),                 # dry run: nothing saved
        ("staff_members", {}),
        ("set_staff_signin", {"name": "Helper", "email": "Helper@Made-Up.invalid", "dry_run": False}),
        ("set_staff_signin", {"name": "Owner", "email": "new-owner@made-up.invalid", "dry_run": False}),
        ("set_staff_signin", {"name": "Other", "email": "helper@made-up.invalid", "dry_run": False}),   # one address, one person
        ("set_staff_signin", {"name": "Helper", "active": False, "dry_run": False}),
        ("staff_members", {}),
    ])
    assert out[0][1]["dry_run"] and [s["name"] for s in out[1][1]] == ["Owner"]
    assert out[2][1]["result"]["email"] == "helper@made-up.invalid"
    assert out[3][1]["result"]["email"] == "new-owner@made-up.invalid"
    assert out[4][0] and "already the sign-in email" in out[4][1]
    assert {s["name"]: (s["email"], s["active"]) for s in out[6][1]} == {
        "Helper": ("helper@made-up.invalid", False), "Owner": ("new-owner@made-up.invalid", True)}
    who = conn.execute("select a.name from audit_event e join actor a on a.id = e.actor_id "
                       "where e.action = 'staff.signin_set' and e.firm_id = %s order by e.at", (firm_id,)).fetchall()
    assert [r[0] for r in who] == ["setup", "Test Agent", "Test Agent", "Test Agent"]


def test_add_book_and_the_client_list_over_stdio(conn):
    firm_id = cmd.create_firm(conn, "Add Book Test Firm")
    staff = cmd.add_actor(conn, firm_id, "staff", "Preparer")
    b = cmd.create_book(conn, firm_id, staff, "Quokka Made Up Clinic")
    for n, t, num in [("Checking", "Bank", "1000"), ("Sales", "Income", "4000")]:
        cmd.add_account(conn, firm_id, b, staff, n, t, number=num)
    cmd.post_entry(conn, firm_id, b, staff, "2026-01-15", [{"account": "1000", "debit": "900.00"}, {"account": "4000", "credit": "900.00"}])

    env = {**os.environ, "LEDGER_DATABASE_URL": db.url(), "LEDGER_FIRM": "Add Book Test Firm", "LEDGER_AGENT": "Test Agent"}
    new = {"name": "Numbat Made Up Farm", "legal_name": "Numbat Made Up Farm LLC", "fiscal_year_start_month": 10}
    names, out = _session(env, [
        ("add_book", new),                                    # dry run by default
        ("list_books", {"text": "numbat"}),
        ("add_book", {**new, "dry_run": False}),
        ("add_book", {**new, "dry_run": False}),              # the name is taken
        ("add_book", {"name": "Thirteen", "fiscal_year_start_month": 13, "dry_run": False}),
        ("firm_clients", {}),
        ("client_home", {"book": "Quokka"}),
        ("book_summary", {"book": "Numbat"}),
    ])
    assert {"add_book", "firm_clients", "client_home"} <= set(names)
    (_, dry), (_, none_yet), (err, saved), (taken, msg), (bad, msg13), (_, firm), (_, home), (_, summary) = out
    assert dry["dry_run"] and not dry["saved"] and none_yet == []
    assert not err and saved["saved"]
    assert taken and "already a book" in msg
    assert bad and "1 to 12" in msg13
    assert [c["name"] for c in firm["clients"]] == ["Numbat Made Up Farm", "Quokka Made Up Clinic"]
    numbat, quokka = firm["clients"]
    assert numbat["id"] == saved["result"] and numbat["money_accounts"] == 0 and numbat["fiscal_year_start_month"] == 10
    assert quokka["money_accounts"] == 1 and quokka["unreconciled_accounts"] == 1 and quokka["last_entry_date"] == "2026-01-15"
    assert [a["book_balance_cents"] for a in home["money_accounts"]] == [90_000] and home["total_bank_balance_cents"] is None
    assert summary["fiscal_year_start_month"] == 10

    row = conn.execute("select e.action, e.table_name, e.via, a.name from audit_event e join actor a on a.id = e.actor_id "
                       "where e.book_id = %s", (saved["result"],)).fetchall()
    assert [tuple(r) for r in row] == [("create", "book", "mcp", "Test Agent")]
