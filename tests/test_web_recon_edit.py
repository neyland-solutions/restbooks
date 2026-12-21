"""The web client's route for editing a reconciliation in progress: a dry run by default, a save, and the write
token. Made-up data."""
import pytest
from starlette.testclient import TestClient

from ledger import bank, commands as cmd, recon
from ledger.web.app import create_app

BASE = "http://127.0.0.1:8765"


@pytest.fixture
def web(conn, firm):
    """(client, book id, write headers): checking opened at $1,000.00 with that as its starting point, January's
    feed posted (ends $1,487.60), February's water bill of $80.00 posted (ends $1,407.60), and January's statement
    started at the right balance."""
    firm_id, actor = firm
    b = cmd.create_book(conn, firm_id, actor, "Recon Edit Web Clinic")
    for name, typ, num in [("Checking", "Bank", "1010"), ("Capital", "Equity", "3000"), ("Revenue", "Income", "4000"),
                           ("Utilities", "Expense", "6200")]:
        cmd.add_account(conn, firm_id, b, actor, name, typ, number=num)
    cmd.post_entry(conn, firm_id, b, actor, "2025-12-31", [{"account": "1010", "debit": "1000.00"}, {"account": "3000", "credit": "1000.00"}],
                   kind="opening")
    recon.set_baseline(conn, firm_id, b, actor, "1010", "2025-12-31", "1000.00")
    bank.import_lines(conn, firm_id, b, actor, "1010", [
        {"date": "2026-01-05", "amount": "1200.00", "description": "DEPOSIT"},
        {"date": "2026-01-09", "amount": "-500.00", "description": "CHECK 1001", "check_number": "1001"},
        {"date": "2026-01-12", "amount": "-212.40", "description": "VALLEY POWER"}], source="jan.pdf", opening="1000.00", closing="1487.60")
    bank.import_lines(conn, firm_id, b, actor, "1010", [
        {"date": "2026-02-10", "amount": "-80.00", "description": "CITY WATER"}], source="feb.pdf", opening="1487.60", closing="1407.60")
    bank.post_lines(conn, firm_id, b, actor, [{"line_id": x["id"], "account": "4000" if x["amount_cents"] > 0 else "6200"}
                                              for x in bank.list_lines(conn, firm_id, b)])
    recon.start(conn, firm_id, b, actor, "1010", "2026-01-31", "1487.60")
    name = conn.execute("select name from firm where id = %s", (firm_id,)).fetchone()[0]
    client = TestClient(create_app(conn, firm=name, staff="Web Tester"), base_url=BASE)
    token = client.get("/api/session").json()["token"]
    return client, str(b), {"X-Ledger-Token": token, "Origin": BASE}


def _edit(web, **body):
    client, b, ok = web
    return client.post(f"/api/books/{b}/recon/edit", json=body, headers=ok)


def _status(web):
    client, b, _ = web
    return client.get(f"/api/books/{b}/recon/status", params={"account": "1010"}).json()


def test_the_write_token_guards_the_edit(web):
    client, b, ok = web
    body = {"account": "1010", "ending_balance": "1.00", "dry_run": False}
    url = f"/api/books/{b}/recon/edit"
    assert client.post(url, json=body).status_code == 403
    assert client.post(url, json=body, headers={"X-Ledger-Token": "wrong"}).status_code == 403
    assert client.post(url, json=body, headers={**ok, "Origin": "http://evil.example"}).status_code == 403
    assert _status(web)["ending_cents"] == 148_760


def test_a_dry_run_then_a_save(web, conn):
    # the default is a dry run: the answer is in full, nothing is kept
    r = _edit(web, account="1010", statement_date="2026-02-28", ending_balance="1407.60").json()
    assert r["dry_run"] and not r["saved"]
    w = r["would_return"]
    assert w["statement_date"] == "2026-02-28" and w["ending_cents"] == 140_760 and w["auto_cleared"] == 1
    assert w["lines_uncleared"] == 0 and w["difference_cents"] == 0 and w["was"]["statement_date"] == "2026-01-31"
    s = _status(web)
    assert s["statement_date"] == "2026-01-31" and s["ending_cents"] == 148_760 and len(s["cleared"]) == 3

    r = _edit(web, account="1010", statement_date="2026-02-28", ending_balance="1407.60", dry_run=False).json()
    assert r["saved"] and r["result"]["auto_cleared"] == 1
    s = _status(web)
    assert s["statement_date"] == "2026-02-28" and s["ending_cents"] == 140_760 and len(s["cleared"]) == 4 and s["ready"]
    via = conn.execute("select via, action from audit_event where row_id = %s order by id desc limit 1", (s["reconciliation_id"],)).fetchone()
    assert via == ("web", "edit")

    # back to January: the water bill goes back to not cleared; an empty field leaves that value alone
    r = _edit(web, account="1010", statement_date="2026-01-31", ending_balance="", dry_run=False).json()
    assert r["result"]["lines_uncleared"] == 1 and r["result"]["ending_cents"] == 140_760 and r["result"]["difference_cents"] == -8_000


def test_refusals_are_plain_errors(web):
    r = _edit(web, account="1010", statement_date="2025-12-31")
    assert r.status_code == 400 and "reconciled through 2025-12-31" in r.json()["error"]
    assert _edit(web, account="1010").status_code == 400                      # nothing to change
    assert _edit(web, ending_balance="5.00").status_code == 400               # the account is needed
    assert _edit(web, account="1010", ending_balance="abc").status_code == 400
    client, b, ok = web
    client.post(f"/api/books/{b}/recon/undo", json={"account": "1010", "reason": "test", "dry_run": False}, headers=ok)
    r = _edit(web, account="1010", ending_balance="5.00")
    assert r.status_code == 400 and "no reconciliation in progress" in r.json()["error"]
