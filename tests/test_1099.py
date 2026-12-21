"""1099 report: bank payments only, cash basis, threshold by year, box hint. Made-up data."""
import pytest

from ledger import commands as cmd, reports


@pytest.fixture
def bk(conn, firm):
    firm_id, actor = firm
    b = cmd.create_book(conn, firm_id, actor, "1099 Test Clinic")
    for name, typ, num in [("Checking", "Bank", "1010"), ("Card", "Credit Card", "2100"), ("AP", "Accounts Payable", "2000"),
                           ("Loan", "Long Term Liability", "2500"), ("Capital", "Equity", "3000"), ("Rent", "Expense", "6100"),
                           ("Contract Labor", "Expense", "6200"), ("Office", "Expense", "6300"), ("Interest", "Other Expense", "8000"),
                           ("Wages", "Expense", "6400"), ("Payroll Expenses", "Expense", "6500"), ("Insurance - General", "Expense", "6600")]:
        cmd.add_account(conn, firm_id, b, actor, name, typ, number=num)
    for name, flag in [("Ace Contracting", True), ("Desert Landlord", True), ("Bright Cleaners", False), ("Bill Pay Vendor", True),
                       ("First Bank", False), ("Payroll Co", False), ("Small Fixes", True), ("Big Insurer", False)]:
        cmd.add_contact(conn, firm_id, b, actor, name, "vendor", vendor_1099=flag)
    return firm_id, b, actor


def _pay(conn, bk, d, contact, lines, kind="check"):
    firm_id, b, actor = bk
    total = sum(float(a) for _, a in lines)
    cmd.post_entry(conn, firm_id, b, actor, d, [{"account": acct, "debit": amt} for acct, amt in lines] +
                   [{"account": "1010", "credit": f"{total:.2f}"}], kind=kind, contact=contact)


def test_report_1099(conn, bk):
    firm_id, b, actor = bk
    _pay(conn, bk, "2026-02-01", "Ace Contracting", [("6200", "1500.00")])
    _pay(conn, bk, "2026-06-01", "Ace Contracting", [("6200", "1000.00")])
    cmd.post_entry(conn, firm_id, b, actor, "2026-03-01", [{"account": "6200", "debit": "5000.00"}, {"account": "2100", "credit": "5000.00"}],
                   kind="expense", contact="Ace Contracting")                         # by card: the card company reports it
    _pay(conn, bk, "2026-01-05", "Desert Landlord", [("6100", "3000.00")])
    _pay(conn, bk, "2026-04-01", "Bright Cleaners", [("6300", "2300.00")])
    cmd.post_entry(conn, firm_id, b, actor, "2026-05-01", [{"account": "1010", "debit": "200.00"}, {"account": "6300", "credit": "200.00"}],
                   kind="deposit", contact="Bright Cleaners")                         # a refund nets off
    # a bill, then paid from the bank: counts when paid, boxed by what the bill was for
    cmd.post_entry(conn, firm_id, b, actor, "2026-07-01", [{"account": "6200", "debit": "2200.00"}, {"account": "2000", "credit": "2200.00"}],
                   kind="journal", contact="Bill Pay Vendor")
    _pay(conn, bk, "2026-07-20", "Bill Pay Vendor", [("2000", "2200.00")])
    _pay(conn, bk, "2026-08-01", "First Bank", [("8000", "100.00"), ("2500", "3000.00")])   # only the interest is an expense
    _pay(conn, bk, "2026-08-15", "Payroll Co", [("6400", "10000.00")], kind="payroll")
    _pay(conn, bk, "2026-09-01", "Small Fixes", [("6300", "500.00")])
    _pay(conn, bk, "2026-10-01", None, [("6300", "2500.00")])
    _pay(conn, bk, "2026-10-15", None, [("6500", "40000.00")])                   # payroll funding, no name
    _pay(conn, bk, "2026-10-20", "Big Insurer", [("6600", "6000.00")])           # never a 1099
    _pay(conn, bk, "2025-11-01", "Small Fixes", [("6300", "700.00")])
    _pay(conn, bk, "2026-12-31", "Ace Contracting", [("6200", "9.99")])
    _pay(conn, bk, "2027-01-02", "Ace Contracting", [("6200", "999.00")])

    r = reports.report_1099(conn, firm_id, b, 2026)
    assert r["threshold_cents"] == 200_000
    filed = {v["contact"]: v for v in r["file"]}
    assert set(filed) == {"Ace Contracting", "Desert Landlord", "Bill Pay Vendor"}
    assert filed["Ace Contracting"]["paid_cents"] == 250_999 and filed["Ace Contracting"]["payments"] == 3
    assert filed["Ace Contracting"]["box"] == "NEC 1" and filed["Desert Landlord"]["box"] == "MISC 1 (rents)"
    assert filed["Bill Pay Vendor"]["paid_cents"] == 220_000 and filed["Bill Pay Vendor"]["box"] == "NEC 1"
    assert [v["contact"] for v in r["review"]] == ["Bright Cleaners"] and r["review"][0]["paid_cents"] == 210_000
    assert r["marked_but_under_threshold"] == 1
    assert r["unnamed"]["count"] == 1 and r["unnamed"]["total_cents"] == 250_000
    assert r["payroll_left_out_cents"] == 4_000_000 and r["unmarked_paid_only_for_never_1099"] == 1

    old = reports.report_1099(conn, firm_id, b, 2025)
    assert old["threshold_cents"] == 60_000 and [v["contact"] for v in old["file"]] == ["Small Fixes"]
    assert reports.report_1099(conn, firm_id, b, 2026, threshold="400.00")["marked_but_under_threshold"] == 0
