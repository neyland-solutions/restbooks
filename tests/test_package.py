"""Monthly statement package: builds a PDF that ties, refuses when asked for a bad month, reports what is unreconciled."""
import pytest

from ledger import bank, commands as cmd, package, recon
from ledger.errors import CommandError
from test_core import je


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


def test_accounts_laid_out_as_a_tree():
    """Sub-accounts sit under their parent by their own names, a parent's own amount is "- Other", and the
    parent's total adds everything under it."""
    from ledger.package import _tree, _tree_total
    rows = [{"account": "Admin:Rent", "cents": [100, 1000]},
            {"account": "Supplies", "cents": [5, 50]},
            {"account": "Admin", "cents": [1, 10]},
            {"account": "Admin:Phone", "cents": [20, 200]},
            {"account": "Admin:Phone:Cell", "cents": [3, 30]}]
    tree = _tree(rows)
    assert [n[0] for n in tree] == ["Admin", "Supplies"]
    admin = tree[0]
    assert admin[1] == [1, 10]
    assert [c[0] for c in admin[2]] == ["Rent", "Phone"]
    assert _tree_total(admin, 2) == [124, 1240]
    assert _tree_total(admin[2][1], 2) == [23, 230]


@pytest.fixture
def printed(monkeypatch):
    """Record the monthly P&L rows as they go to the real PDF renderer."""
    rows = []
    render = package._Doc.row

    def record(doc, label, amounts, **kwargs):
        if doc.title_lines[0] == "Profit and Loss" and amounts[0] is not None:
            rows.append((label, list(amounts)))
        return render(doc, label, amounts, **kwargs)

    monkeypatch.setattr(package._Doc, "row", record)
    return rows


def test_monthly_refund_with_zero_year_to_date(conn, books, tmp_path, printed):
    je(conn, books, "2026-01-02", ("Supplies", 100), ("Checking", -100))
    je(conn, books, "2026-02-01", ("Checking", 100), ("Supplies", -100))
    je(conn, books, "2026-02-02", ("Checking", 25), ("Interest Income", -25))
    je(conn, books, "2026-02-02", ("Wages", 40), ("Checking", -40))
    info = package.build(conn, *books[:2], "2026-02", tmp_path)
    assert printed == [
        ("Supplies", [-10000, 0]),
        ("Wages", [4000, 4000]),
        ("Total Payroll Expenses", [4000, 4000]),
        ("Total Expenses", [-6000, 4000]),
        ("Net Operating Income", [6000, -4000]),
        ("Interest Income", [2500, 2500]),
        ("Total Other Income", [2500, 2500]),
        ("Net Income", [8500, -1500]),
    ]
    assert (info["net_income_month_cents"], info["net_income_ytd_cents"]) == (8500, -1500)


def test_monthly_detail_across_fiscal_periods(conn, firm, tmp_path, printed):
    f, actor = firm
    b = cmd.create_book(conn, f, actor, "July Books", fiscal_year_start_month=7)
    books = f, b, actor
    cmd.add_account(conn, *books, "Cash", "Bank")
    cmd.add_account(conn, *books, "Sales", "Income")
    cmd.add_account(conn, *books, "Returns", "Income", parent="Sales")
    cmd.add_account(conn, *books, "Labor", "Cost of Goods Sold")
    cmd.add_account(conn, *books, "Rent", "Expense")
    je(conn, books, "2026-06-30", ("Cash", 99), ("Sales", -99))
    je(conn, books, "2026-07-01", ("Cash", 90), ("Sales", -100), ("Returns", 10))
    je(conn, books, "2026-07-02", ("Labor", 12), ("Rent", 5), ("Cash", -17))
    je(conn, books, "2026-08-01", ("Cash", 22), ("Returns", -10), ("Labor", -12))

    package.build(conn, f, b, "2026-08", tmp_path)
    assert printed == [
        ("Sales - Other", [0, 10000]),
        ("Returns", [1000, 0]),
        ("Total Sales", [1000, 10000]),
        ("Total Income", [1000, 10000]),
        ("Labor", [-1200, 0]),
        ("Total Cost of Goods Sold", [-1200, 0]),
        ("Gross Profit", [2200, 10000]),
        ("Rent", [0, 500]),
        ("Total Expenses", [0, 500]),
        ("Net Income", [2200, 9500]),
    ]


def test_first_month_shows_each_account_once(conn, bk, tmp_path, printed):
    package.build(conn, *bk[:2], "2026-01", tmp_path, by_class=True, by_provider=True)
    assert printed == [("Revenue", [500000, 500000]), ("Total Income", [500000, 500000]),
                       ("Net Income", [500000, 500000])]
