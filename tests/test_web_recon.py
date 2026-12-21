"""The web client's reconciliation API, with made-up data: a starting point, a statement started, lines cleared and
uncleared, finishing only at a zero difference, the kept report, and undo."""
import pytest
from starlette.testclient import TestClient

from ledger import bank, commands as cmd, recon
from ledger.web.app import create_app

BASE = "http://127.0.0.1:8765"


@pytest.fixture
def web(conn, firm):
    """(client, book id, write headers): a checking account opened at $1,000.00 on 2025-12-31, a January bank feed
    posted to the ledger (a $1,200.00 deposit, a $500.00 check, a $212.40 power bill: the statement ends at
    $1,487.60), and check 1002 for $300.00 written in January that the bank has not paid."""
    firm_id, actor = firm
    b = cmd.create_book(conn, firm_id, actor, "Recon Web Clinic")
    for name, typ, num in [("Checking", "Bank", "1010"), ("Card", "Credit Card", "2100"), ("Capital", "Equity", "3000"),
                           ("Revenue", "Income", "4000"), ("Office", "Expense", "6100"), ("Utilities", "Expense", "6200")]:
        cmd.add_account(conn, firm_id, b, actor, name, typ, number=num)
    cmd.post_entry(conn, firm_id, b, actor, "2025-12-31", [{"account": "1010", "debit": "1000.00"}, {"account": "3000", "credit": "1000.00"}],
                   kind="opening")
    bank.import_lines(conn, firm_id, b, actor, "1010", [
        {"date": "2026-01-05", "amount": "1200.00", "description": "DEPOSIT"},
        {"date": "2026-01-09", "amount": "-500.00", "description": "CHECK 1001", "check_number": "1001"},
        {"date": "2026-01-12", "amount": "-212.40", "description": "VALLEY POWER"}], source="jan.pdf", opening="1000.00", closing="1487.60")
    bank.post_lines(conn, firm_id, b, actor, [{"line_id": x["id"], "account": "4000" if x["amount_cents"] > 0 else "6200"}
                                              for x in bank.list_lines(conn, firm_id, b)])
    cmd.post_entry(conn, firm_id, b, actor, "2026-01-28", [{"account": "1010", "credit": "300.00"}, {"account": "6100", "debit": "300.00"}],
                   kind="check", doc_number="1002")
    name = conn.execute("select name from firm where id = %s", (firm_id,)).fetchone()[0]
    client = TestClient(create_app(conn, firm=name, staff="Web Tester"), base_url=BASE)
    token = client.get("/api/session").json()["token"]
    return client, str(b), {"X-Ledger-Token": token, "Origin": BASE}


def _post(web, path, **body):
    client, b, ok = web
    return client.post(f"/api/books/{b}/recon/{path}", json=body, headers=ok)


def _get(web, path="", **params):
    client, b, _ = web
    return client.get(f"/api/books/{b}/recon{path}", params=params)


def test_the_write_token_guards_reconciliation(web):
    client, b, ok = web
    body = {"account": "1010", "statement_date": "2026-01-31", "ending_balance": "1487.60", "opening_balance": "1000.00", "dry_run": False}
    url = f"/api/books/{b}/recon/start"
    assert client.post(url, json=body).status_code == 403                                             # no token
    assert client.post(url, json=body, headers={"X-Ledger-Token": "wrong"}).status_code == 403
    assert client.post(url, json=body, headers={**ok, "Origin": "http://evil.example"}).status_code == 403
    assert _get(web).json() == []                                                                     # nothing was started
    assert client.post(url, json=body, headers=ok).status_code == 200
    assert [r["status"] for r in _get(web).json()] == ["open"]


def test_a_starting_point_is_previewed_then_saved(web):
    assert _get(web).json() == []
    # the wrong balance is refused, and says by how much
    r = _post(web, "baseline", account="1010", as_of="2025-12-31", balance="900.00")
    assert r.status_code == 400 and "off by" in r.json()["error"]
    # a dry run (the default) answers in full and keeps nothing
    r = _post(web, "baseline", account="1010", as_of="2025-12-31", balance="1000.00").json()
    assert r["dry_run"] and not r["saved"]
    assert r["would_return"]["cleared_lines"] == 1 and r["would_return"]["outstanding"] == []
    assert _get(web).json() == []
    r = _post(web, "baseline", account="1010", as_of="2025-12-31", balance="1000.00", dry_run=False).json()
    assert r["saved"] and r["result"]["balance_cents"] == 100_000
    rows = _get(web, account="1010").json()
    assert [(x["kind"], x["status"], x["statement_date"], x["ending_cents"], x["cleared_lines"]) for x in rows] == \
        [("baseline", "finished", "2025-12-31", 100_000, 1)]
    assert rows[0]["account_id"] and rows[0]["account"] == "Checking"
    rep = _get(web, f"/report/{rows[0]['id']}").json()
    assert rep["kind"] == "baseline" and rep["finished_by"] == "Web Tester" and rep["finished_at"]
    # only the first: a second starting point is refused
    assert "already has reconciliations" in _post(web, "baseline", account="1010", as_of="2025-12-31", balance="1000.00").json()["error"]


def test_a_starting_point_names_what_was_outstanding(web, conn):
    client, b, _ = web
    lines = [(e["txn_date"], ln) for e in client.get(f"/api/books/{b}/entries", params={"account": "1010", "end": "2026-01-31"}).json()
             for ln in e["lines"] if ln["account"] == "Checking"]
    check = next(ln["line_id"] for d, ln in lines if ln["amount_cents"] == -30_000)
    # January's feed is all dated by 01-31, so nothing is found outstanding on its own: the unpaid check must be named
    assert "off by" in _post(web, "baseline", account="1010", as_of="2026-01-31", balance="1487.60").json()["error"]
    r = _post(web, "baseline", account="1010", as_of="2026-01-31", balance="1487.60", outstanding_line_ids=[check], dry_run=False).json()
    assert r["saved"] and r["result"]["cleared_lines"] == 4 and [o["doc_number"] for o in r["result"]["outstanding"]] == ["1002"]
    assert _post(web, "baseline", account="1010", as_of="2026-01-31", balance="1", outstanding_line_ids="x").status_code == 400


def test_a_statement_from_start_to_finish_and_back(web):
    _post(web, "baseline", account="1010", as_of="2025-12-31", balance="1000.00", dry_run=False)
    # nothing is open yet
    r = _get(web, "/status", account="1010")
    assert r.status_code == 400 and "no reconciliation in progress" in r.json()["error"]
    assert _get(web, "/status").status_code == 400                                       # the account is needed

    # start: a dry run shows what would clear and keeps nothing; the wrong ending leaves a difference
    start = {"account": "1010", "statement_date": "2026-01-31", "ending_balance": "1187.60"}
    r = _post(web, "start", **start).json()
    assert r["dry_run"] and r["would_return"]["auto_cleared"] == 3 and r["would_return"]["difference_cents"] == -30_000
    assert [x["status"] for x in _get(web).json()] == ["finished"]
    r = _post(web, "start", **start, dry_run=False).json()
    assert r["saved"] and r["result"]["opening_cents"] == 100_000 and r["result"]["auto_cleared"] == 3
    assert _post(web, "start", **start, dry_run=False).status_code == 400                # one at a time

    # status: both lists, the totals and a hint
    s = _get(web, "/status", account="1010").json()
    assert s["status"] == "open" and s["statement_date"] == "2026-01-31" and s["ending_cents"] == 118_760
    assert s["cleared_in"] == {"count": 1, "total_cents": 120_000} and s["cleared_out"] == {"count": 2, "total_cents": -71_240}
    assert s["cleared_balance_cents"] == 148_760 and s["difference_cents"] == -30_000 and not s["ready"]
    assert sorted(x["amount_cents"] for x in s["cleared"]) == [-50_000, -21_240, 120_000]
    assert [(x["doc_number"], x["kind"], x["amount_cents"]) for x in s["uncleared"]] == [("1002", "check", -30_000)]
    assert any("Clearing entry" in h for h in s["hints"])
    check = s["uncleared"][0]["line_id"]

    # finish is refused while there is a difference, dry run or not
    for dry in (True, False):
        r = _post(web, "finish", account="1010", dry_run=dry)
        assert r.status_code == 400 and "off by" in r.json()["error"]

    # clear: a dry run changes nothing; a save answers with the new difference
    r = _post(web, "clear", account="1010", line_ids=[check]).json()
    assert r["dry_run"] and r["would_return"]["ready"]
    assert _get(web, "/status", account="1010").json()["difference_cents"] == -30_000
    r = _post(web, "clear", account="1010", line_ids=[check], dry_run=False).json()
    assert r["saved"] and r["result"] == {"changed": 1, "cleared_balance_cents": 118_760, "ending_cents": 118_760, "difference_cents": 0, "ready": True}
    s = _get(web, "/status", account="1010").json()
    assert s["ready"] and s["uncleared"] == [] and len(s["cleared"]) == 4 and s["cleared_out"]["count"] == 3
    assert _post(web, "clear", account="1010", line_ids=[check], dry_run=False).status_code == 400      # already cleared
    # unclear, and clear again
    r = _post(web, "clear", account="1010", line_ids=[check], cleared=False, dry_run=False).json()
    assert r["result"]["difference_cents"] == -30_000 and not r["result"]["ready"]
    assert _post(web, "clear", account="1010", line_ids=[check], cleared=False, dry_run=False).status_code == 400
    assert _post(web, "clear", account="1010", line_ids=[], dry_run=False).status_code == 400
    assert _post(web, "clear", account="1010", line_ids="nope", dry_run=False).status_code == 400
    assert _post(web, "clear", account="1010", line_ids=[check], dry_run=False).json()["result"]["ready"]

    # finish at zero: previewed, then saved
    r = _post(web, "finish", account="1010").json()
    assert r["dry_run"] and r["would_return"]["finished"] and r["would_return"]["outstanding_count"] == 0
    assert _get(web, "/status", account="1010").json()["status"] == "open"
    r = _post(web, "finish", account="1010", dry_run=False).json()
    assert r["saved"] and r["result"]["finished"] and r["result"]["ties_to_books"]
    rid = r["result"]["reconciliation_id"]
    assert _get(web, "/status", account="1010").status_code == 400                        # none in progress now
    assert _get(web, "/status", account="1010", reconciliation_id=rid).json()["status"] == "finished"

    # the kept report
    rep = _get(web, f"/report/{rid}").json()
    assert rep["status"] == "finished" and rep["kind"] == "statement" and rep["account"] == "Checking" and rep["account_id"]
    assert rep["statement_date"] == "2026-01-31" and rep["opening_cents"] == 100_000 and rep["ending_cents"] == 118_760
    assert rep["cleared_in"]["total_cents"] == 120_000 and rep["cleared_out"]["total_cents"] == -101_240
    assert len(rep["cleared"]) == 4 and rep["outstanding"] == [] and int(rep["book_balance_cents"]) == 118_760 and rep["ties_to_books"]
    assert rep["finished_by"] == "Web Tester" and rep["finished_at"] and rep["undone_at"] is None
    assert _get(web, "/report/not-an-id").status_code == 400
    assert [(x["kind"], x["status"]) for x in _get(web, account="1010").json()] == [("baseline", "finished"), ("statement", "finished")]

    # undo: needs a reason; a dry run keeps it; a save sends its lines back to uncleared and keeps the record
    assert _post(web, "undo", account="1010", dry_run=False).status_code == 400
    r = _post(web, "undo", account="1010", reason="Wrong statement").json()
    assert r["dry_run"] and r["would_return"]["lines_uncleared"] == 4 and r["would_return"]["was"] == "finished"
    assert _get(web, f"/report/{rid}").json()["status"] == "finished"
    r = _post(web, "undo", account="1010", reason="Wrong statement", dry_run=False).json()
    assert r["saved"] and r["result"]["reconciliation_id"] == rid and r["result"]["lines_uncleared"] == 4
    rep = _get(web, f"/report/{rid}").json()
    assert rep["status"] == "undone" and rep["undo_reason"] == "Wrong statement" and rep["undone_by"] == "Web Tester"
    assert [x["status"] for x in _get(web, account="1010").json()] == ["finished", "undone"]
    # the month can be done again
    assert _post(web, "start", **{**start, "ending_balance": "1487.60"}, dry_run=False).json()["result"]["ready"]


def test_a_first_statement_with_an_opening_balance_and_a_reconciliation_dropped(web, conn):
    # no starting point: the first statement gives its own opening balance, and December's opening entry is a line to clear
    r = _post(web, "start", account="1010", statement_date="2026-01-31", ending_balance="1487.60", opening_balance="0.00", dry_run=False).json()
    assert r["result"]["opening_cents"] == 0 and r["result"]["difference_cents"] == 100_000
    opening = next(x["line_id"] for x in r["result"]["uncleared"] if x["amount_cents"] == 100_000)
    assert _post(web, "clear", account="1010", line_ids=[opening], dry_run=False).json()["result"]["ready"]
    # dropping the one in progress is an undo too
    r = _post(web, "undo", account="1010", reason="Started on the wrong account", dry_run=False).json()
    assert r["result"]["was"] == "open" and r["result"]["lines_uncleared"] == 4
    assert [x["status"] for x in _get(web).json()] == ["undone"]
    # an account that is not a bank or card account is refused
    assert _post(web, "start", account="4000", statement_date="2026-01-31", ending_balance="1.00", dry_run=False).status_code == 400


def test_the_agent_tool_and_the_screen_see_the_same_reconciliation(web, conn):
    """The screen calls recon.status as reconciliation_status does; the tool keeps its shorter lists."""
    client, b, _ = web
    _post(web, "start", account="1010", statement_date="2026-01-31", ending_balance="1487.60", opening_balance="1000.00", dry_run=False)
    firm_id = conn.execute("select firm_id from book where id = %s", (b,)).fetchone()[0]
    tool = recon.status(conn, firm_id, b, "1010")
    screen = _get(web, "/status", account="1010").json()
    assert screen["difference_cents"] == tool["difference_cents"] == 0
    assert [x["line_id"] for x in screen["cleared"]] == [str(x["line_id"]) for x in tool["cleared"]]
    assert len(recon.status(conn, firm_id, b, "1010", limit=2)["cleared"]) == 2


def test_the_reconcile_page_is_served(web):
    client, _, _ = web
    for path in ("pages/reconcile.js", "reconcile.css"):
        assert client.get(f"/static/{path}").status_code == 200
    assert "reconcile.css" in client.get("/").text


def test_two_accounts_with_one_name_keep_their_own_reconciliations(web, conn, firm):
    """Sub-accounts may share a name under different parents: the tiles and the dashboard go by the account, not the name."""
    client, b, _ = web
    firm_id, actor = firm
    cmd.add_account(conn, firm_id, b, actor, "Savings", "Bank", number="1020")
    for parent, number in (("1010", "1011"), ("1020", "1021")):
        cmd.add_account(conn, firm_id, b, actor, "Reserve", "Bank", number=number, parent=parent)
        bank.import_lines(conn, firm_id, b, actor, number, [{"date": "2026-02-03", "amount": "5.00", "description": "MADE UP INTEREST"}],
                          source="feb.pdf")
    recon.set_baseline(conn, firm_id, b, actor, "1011", "2026-01-31", "0.00")
    tiles = {t["number"]: t for t in client.get(f"/api/books/{b}/bank/accounts").json()}
    assert (tiles["1011"]["statement_balance_cents"], tiles["1011"]["statement_date"]) == (0, "2026-01-31")
    assert tiles["1021"]["statement_balance_cents"] is None and tiles["1021"]["statement_date"] is None
    money = {a["number"]: a for a in client.get(f"/api/books/{b}/dashboard").json()["money_accounts"]}
    assert money["1011"]["reconciled_through"] == "2026-01-31" and money["1021"]["reconciled_through"] is None
