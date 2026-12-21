"""A service charge and interest earned entered when a reconciliation starts: each posts one entry, cleared in it.
Made-up data only."""
import pytest
from starlette.testclient import TestClient

from ledger import audit, commands as cmd, queries, recon
from ledger.errors import CommandError
from ledger.web.app import create_app

BASE = "http://127.0.0.1:8765"


@pytest.fixture
def bk(conn, firm):
    """Checking opened at $1,000.00 and a card that owes $200.00, both dated 2025-12-31."""
    firm_id, actor = firm
    b = cmd.create_book(conn, firm_id, actor, "Start Items Clinic")
    for name, typ, num in [("Checking", "Bank", "1010"), ("Card", "Credit Card", "2100"), ("Capital", "Equity", "3000"),
                           ("Bank Charges & Fees", "Expense", "6050"), ("Office", "Expense", "6100"), ("Interest Earned", "Other Income", "7000")]:
        cmd.add_account(conn, firm_id, b, actor, name, typ, number=num)
    cmd.post_entry(conn, firm_id, b, actor, "2025-12-31", [{"account": "1010", "debit": "1000.00"}, {"account": "3000", "credit": "1000.00"}],
                   kind="opening")
    cmd.post_entry(conn, firm_id, b, actor, "2025-12-31", [{"account": "6100", "debit": "200.00"}, {"account": "2100", "credit": "200.00"}])
    return firm_id, b, actor


def test_a_service_charge_and_interest_post_and_clear(conn, bk):
    firm_id, b, actor = bk
    s = recon.start(conn, firm_id, b, actor, "1010", "2026-01-31", "989.25", opening="0.00",
                    service_charge={"amount": "12.00", "account": "6050", "date": "2026-01-15"},
                    interest={"amount": "1.25", "account": "Interest Earned"})
    charge, interest = s["posted"]
    assert (charge["what"], charge["amount_cents"], str(charge["date"]), charge["account"]) == ("service_charge", 1_200, "2026-01-15", "Bank Charges & Fees")
    assert (interest["what"], interest["amount_cents"], str(interest["date"])) == ("interest", 125, "2026-01-31")
    assert sorted(x["amount_cents"] for x in s["cleared"]) == [-1_200, 125] and s["difference_cents"] == 100_000
    assert {x["account"] for x in s["cleared"]} == {"Bank Charges & Fees", "Interest Earned"} and not any(x["bank_cleared"] for x in s["cleared"])
    e = queries.get_entry(conn, firm_id, b, charge["entry_id"])
    assert (e["kind"], e["memo"]) == ("expense", "Service charge")
    assert {(ln["account"], ln["amount_cents"]) for ln in e["lines"]} == {("Checking", -1_200), ("Bank Charges & Fees", 1_200)}
    e = queries.get_entry(conn, firm_id, b, interest["entry_id"])
    assert e["kind"] == "deposit" and {(ln["account"], ln["amount_cents"]) for ln in e["lines"]} == {("Checking", 125), ("Interest Earned", -125)}
    assert audit.trail(conn, "reconciliation", s["reconciliation_id"])[0]["after"]["posted"] == [charge["number"], interest["number"]]
    # the opening entry is the one line left to clear; with it the statement balances
    [opening] = s["uncleared"]
    assert opening["account"] == "Capital"
    assert recon.set_cleared(conn, firm_id, b, actor, "1010", [opening["line_id"]])["ready"] is True
    assert recon.finish(conn, firm_id, b, actor, "1010")["finished"]


def test_a_finance_charge_on_a_card_adds_to_what_is_owed(conn, bk):
    firm_id, b, actor = bk
    s = recon.start(conn, firm_id, b, actor, "2100", "2026-01-31", "215.00", service_charge={"amount": "15.00", "account": "6050"})
    [charge] = s["posted"]
    e = queries.get_entry(conn, firm_id, b, charge["entry_id"])
    assert e["kind"] == "journal" and {(ln["account"], ln["amount_cents"]) for ln in e["lines"]} == {("Card", -1_500), ("Bank Charges & Fees", 1_500)}
    assert s["cleared_balance_cents"] == 1_500 and s["difference_cents"] == 20_000


def test_what_start_refuses_about_them(conn, bk):
    firm_id, b, actor = bk
    start = lambda **kw: recon.start(conn, firm_id, b, actor, "1010", "2026-01-31", "1000.00", **kw)
    for bad, says in [({"service_charge": {"amount": "12.00"}}, "Choose the expense account"),
                      ({"interest": {"amount": "1.00", "account": ""}}, "Choose the income account"),
                      ({"service_charge": {"amount": "-5.00", "account": "6050"}}, "above zero"),
                      ({"service_charge": {"amount": "5.00", "account": "1010"}}, "another account"),
                      ({"service_charge": {"amount": "5.00", "account": "6050", "date": "2026-02-01"}}, "after the statement ends"),
                      ({"interest": {"amount": "1.00", "account": "no such account"}}, "no account")]:
        with pytest.raises(CommandError, match=says):
            start(**bad)
    assert recon.list_reconciliations(conn, firm_id, b) == []                                # a refusal leaves nothing behind
    assert conn.execute("select count(*) from entry where book_id = %s", (b,)).fetchone()[0] == 2
    cmd.close_books(conn, firm_id, b, actor, "2026-01-20")
    with pytest.raises(CommandError, match="closed through"):
        start(service_charge={"amount": "5.00", "account": "6050", "date": "2026-01-15"})
    assert start(service_charge={"amount": "0.00", "account": ""}, interest={"amount": ""})["posted"] == []   # nothing entered: nothing posted


def test_start_over_the_web_previews_the_entries_first(conn, bk):
    firm_id, b, actor = bk
    name = conn.execute("select name from firm where id = %s", (firm_id,)).fetchone()[0]
    client = TestClient(create_app(conn, firm=name, staff="Web Tester"), base_url=BASE)
    ok = {"X-Ledger-Token": client.get("/api/session").json()["token"], "Origin": BASE}
    body = {"account": "1010", "statement_date": "2026-01-31", "ending_balance": "989.25", "service_charge": "12.00",
            "service_charge_account": "6050", "service_charge_date": "2026-01-15", "interest_earned": "1.25", "interest_account": "7000"}
    url = f"/api/books/{b}/recon/start"
    dry = client.post(url, json=body, headers=ok).json()
    assert dry["dry_run"] is True and [x["amount_cents"] for x in dry["would_return"]["posted"]] == [1_200, 125]
    assert client.get(f"/api/books/{b}/recon").json() == [] and conn.execute("select count(*) from entry where book_id = %s", (b,)).fetchone()[0] == 2
    assert "Choose the income account" in client.post(url, json={**body, "interest_account": ""}, headers=ok).json()["error"]
    saved = client.post(url, json={**body, "dry_run": False}, headers=ok).json()
    assert saved["saved"] is True and len(saved["result"]["posted"]) == 2
    st = client.get(f"/api/books/{b}/recon/status", params={"account": "1010"}).json()
    assert st["cleared_out"] == {"count": 1, "total_cents": -1_200} and st["cleared_in"] == {"count": 1, "total_cents": 125}
    assert all("account" in x and "bank_cleared" in x for x in st["cleared"] + st["uncleared"])
    # a start with neither still works as it did
    plain = client.post(url, json={"account": "2100", "statement_date": "2026-01-31", "ending_balance": "200.00", "dry_run": False}, headers=ok).json()
    assert plain["result"]["posted"] == [] and plain["result"]["uncleared_count"] == 1
