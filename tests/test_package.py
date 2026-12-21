"""Monthly statement package: builds a PDF that ties, refuses when asked for a bad month, reports what is unreconciled."""
import pytest

from ledger import bank, commands as cmd, package, recon
from ledger.errors import CommandError


@pytest.fixture
def bk(conn, firm):
    firm_id, actor = firm
    b = cmd.create_book(conn, firm_id, actor, "Package Test Clinic", legal_name="Package Test Clinic, PLLC")
    for name, typ, num in [("Checking", "Bank", "1010"), ("Card", "Credit Card", "2100"), ("Capital", "Equity", "3000"),
                           ("Revenue", "Income", "4000"), ("Supplies", "Cost of Goods Sold", "5000"), ("Office", "Expense", "6100"),
                           ("Interest Income", "Other Income", "7000")]:
        cmd.add_account(conn, firm_id, b, actor, name, typ, number=num)
    for c in ("North", "South"):
        cmd.add_class(conn, firm_id, b, actor, c)
    cmd.post_entry(conn, firm_id, b, actor, "2025-12-31", [{"account": "1010", "debit": "1000.00"}, {"account": "3000", "credit": "1000.00"}],
                   kind="opening")
    for d, amt, cls in [("2026-01-10", "5000.00", "North"), ("2026-02-10", "3000.00", "South")]:
        cmd.post_entry(conn, firm_id, b, actor, d, [{"account": "1010", "debit": amt}, {"account": "4000", "credit": amt, "class": cls}],
                       kind="deposit")
    cmd.post_entry(conn, firm_id, b, actor, "2026-02-15", [{"account": "6100", "debit": "400.00", "class": "North"},
                   {"account": "5000", "debit": "100.00", "class": "South"}, {"account": "2100", "credit": "500.00"}], kind="expense")
    return firm_id, b, actor


def test_package(conn, bk, tmp_path):
    firm_id, b, actor = bk
    out = package.build(conn, firm_id, b, "2026-02", tmp_path, by_class=True)
    assert out["net_income_month_cents"] == 250_000 and out["net_income_ytd_cents"] == 750_000
    assert out["sections"] == ["Cover", "Balance Sheet", "Profit and Loss", "Profit and Loss by Class"]
    assert out["pages"] == 4 and (tmp_path / "Package Test Clinic 2026-02 statements.pdf").stat().st_size > 1000
    assert {a["account"] for a in out["not_reconciled_through_month_end"]} == {"Checking", "Card"} and not out["ready"]

    recon.set_baseline(conn, firm_id, b, actor, "1010", "2025-12-31", "1000.00")
    recon.start(conn, firm_id, b, actor, "1010", "2026-02-28", "9000.00")
    recon.set_cleared(conn, firm_id, b, actor, "1010", [u["line_id"] for u in recon.status(conn, firm_id, b, "1010")["uncleared"]])
    recon.finish(conn, firm_id, b, actor, "1010")
    bank.import_lines(conn, firm_id, b, actor, "2100", [{"date": "2026-02-15", "amount": "-500.00", "description": "SUPPLY CO"}],
                      source="card.pdf")
    out = package.build(conn, firm_id, b, "2026-02", tmp_path)
    assert [a["account"] for a in out["not_reconciled_through_month_end"]] == ["Card"] and out["bank_lines_in_inbox"] == 1
    assert out["pages"] == 3
    with pytest.raises(CommandError, match="YYYY-MM"):
        package.build(conn, firm_id, b, "Feb", tmp_path)
