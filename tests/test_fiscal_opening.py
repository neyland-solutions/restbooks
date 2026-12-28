"""The fiscal close is computed for the first morning of the year, before that day's entries."""
from datetime import date, timedelta

import pytest
from starlette.testclient import TestClient

from ledger import commands as cmd, reports
from ledger.web.app import create_app
from test_core import je


@pytest.mark.parametrize("month", [1, 7])
@pytest.mark.parametrize("profit", [7, 0, -7])
def test_opening_and_closing_by_account(conn, firm, month, profit):
    f, actor = firm
    b = cmd.create_book(conn, f, actor, "Sample", fiscal_year_start_month=month)
    books = f, b, actor
    for name, kind in [("Cash", "Bank"), ("Sales", "Income"), ("Rent", "Expense")]:
        cmd.add_account(conn, *books, name, kind)
    first = date(2026, month, 1)
    prior = first - timedelta(days=1)
    je(conn, books, "2024-02-29", ("Cash", 11), ("Sales", -11))
    je(conn, books, prior, ("Cash", 10), ("Sales", -10))
    je(conn, books, prior, ("Rent", 10 - profit), ("Cash", profit - 10))
    je(conn, books, first, ("Cash", 2), ("Sales", -2))

    # The preceding year still shows sales and rent until the year turns.
    before = reports.general_ledger(conn, f, b, prior, prior)
    assert {a["account"]: a["closing_cents"] for a in before} == {
        "Cash": (11 + profit) * 100, "Retained Earnings": -1100, "Sales": -1000, "Rent": (10 - profit) * 100}

    gl = reports.general_ledger(conn, f, b, first, first)
    earned = (11 + profit) * 100
    assert {a["account"]: a["opening_cents"] for a in gl} == {
        "Cash": earned, "Retained Earnings": -earned, "Sales": 0}
    closing = {a["account"]: a["closing_cents"] for a in gl}
    tb = reports.trial_balance(conn, f, b, first)
    assert closing == {r["account"]: r["debit_cents"] - r["credit_cents"] for r in tb["rows"]}
    assert closing == {"Cash": earned + 200, "Retained Earnings": -earned, "Sales": -200}
    assert sum(len(a["rows"]) for a in gl) == 2
    second = first + timedelta(days=1)
    assert {a["account"]: a["opening_cents"] for a in reports.general_ledger(conn, f, b, second, second)} == closing

    # A range that starts before year-end still lists only actual postings.
    spanning = reports.general_ledger(conn, f, b, prior, first)
    assert {a["account"]: a["closing_cents"] for a in spanning} == {
        "Cash": earned + 200, "Retained Earnings": -1100, "Sales": -1200, "Rent": (10 - profit) * 100}


def test_loss_and_direct_retained_earnings_postings(conn, books):
    f, b, _ = books
    cmd.update_account(conn, *books, "Retained Earnings", name="Accumulated results")
    je(conn, books, "2025-05-01", ("Checking", 3), ("Accumulated results", -3))
    je(conn, books, "2025-12-31", ("Supplies", 10.25), ("Checking", -10.25))
    void = je(conn, books, "2025-12-31", ("Checking", 20), ("Patient Revenue", -20))
    cmd.void_entry(conn, *books, void["entry_id"], "Duplicate")
    entry = je(conn, books, "2026-01-01", ("Checking", 1), ("Accumulated results", -1))
    [result] = reports.general_ledger(conn, f, b, "2026-01-01", "2026-01-31", account="Accumulated results")
    assert result["opening_cents"] == 725
    assert result["closing_cents"] == 625
    assert [(r["entry_id"], r["balance_cents"]) for r in result["rows"]] == [(entry["entry_id"], 625)]


def test_retained_earnings_only_through_web(conn, books):
    f, b, _ = books
    je(conn, books, "2025-12-31", ("Checking", 700), ("Patient Revenue", -700))
    name = conn.execute("select name from firm where id = %s", (f,)).fetchone()[0]
    with TestClient(create_app(conn, firm=name, staff="Tester"), base_url="http://127.0.0.1:8765") as web:
        params = dict(start="2026-01-01", end="2026-01-31", account="Retained Earnings")
        [gl] = web.get(f"/api/books/{b}/reports/general-ledger", params=params).json()
        register = web.get(f"/api/books/{b}/register", params=params).json()
        for result in (gl, register):
            assert result["opening_cents"] == result["closing_cents"] == -70_000
            assert result["rows"] == []
