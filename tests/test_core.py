"""The double-entry core: entries balance, lines never change, closed periods hold, reports agree."""
import psycopg
import pytest

from ledger import audit, commands as cmd, reports
from ledger.errors import CommandError


def je(conn, books, d, *pairs, **kw):
    firm_id, b, actor = books
    lines = [{"account": a, "debit" if amt > 0 else "credit": f"{abs(amt):.2f}", **extra}
             for a, amt, *rest in pairs for extra in [rest[0] if rest else {}]]
    return cmd.post_entry(conn, firm_id, b, actor, d, lines, **kw)


def test_post_and_trial_balance(conn, books):
    firm_id, b, _ = books
    je(conn, books, "2026-01-05", ("Checking", 10000), ("Owner Capital", -10000), kind="deposit")
    je(conn, books, "2026-01-10", ("Supplies", 250.25), ("Card", -250.25), kind="expense")
    je(conn, books, "2026-01-31", ("Checking", 4000), ("Patient Revenue", -4000), kind="deposit")
    tb = reports.trial_balance(conn, firm_id, b, "2026-01-31")
    assert tb["total_debit_cents"] == tb["total_credit_cents"] == 1_425_025
    by = {r["account"]: r for r in tb["rows"]}
    assert by["Checking"]["debit_cents"] == 1_400_000
    assert by["Card"]["credit_cents"] == 25_025


def test_unbalanced_refused(conn, books):
    with pytest.raises(CommandError, match="does not balance"):
        je(conn, books, "2026-02-01", ("Supplies", 100), ("Checking", -99.99))


def test_database_refuses_unbalanced_even_without_commands(conn, books):
    firm_id, b, actor = books
    acct = conn.execute("select id from account where book_id = %s and name = 'Checking'", (b,)).fetchone()[0]
    with pytest.raises(psycopg.Error, match="does not balance|two lines"):
        with conn.transaction():
            e = conn.execute("insert into entry (book_id, number, txn_date, kind, created_by) values (%s, 9999, '2026-03-01', 'journal', %s) "
                             "returning id", (b, actor)).fetchone()[0]
            conn.execute("insert into line (entry_id, line_no, account_id, amount_cents) values (%s, 1, %s, 500)", (e, acct))
            conn.execute("insert into line (entry_id, line_no, account_id, amount_cents) values (%s, 2, %s, -400)", (e, acct))
        conn.commit()
    conn.rollback()


def test_lines_are_frozen(conn, books):
    r = je(conn, books, "2026-02-02", ("Supplies", 10), ("Checking", -10))
    with pytest.raises(psycopg.Error, match="cannot be changed"):
        conn.execute("update line set amount_cents = 1 where entry_id = %s", (r["entry_id"],))
    conn.rollback()
    with pytest.raises(psycopg.Error, match="cannot be deleted"):
        conn.execute("delete from entry where id = %s", (r["entry_id"],))
    conn.rollback()


def test_dry_run_writes_nothing(conn, books):
    firm_id, b, _ = books
    before = conn.execute("select count(*) from entry where book_id = %s", (b,)).fetchone()[0]
    r = je(conn, books, "2026-02-03", ("Supplies", 10), ("Checking", -10), dry_run=True)
    assert r["dry_run"] and r["total_debits"] == "$10.00"
    assert conn.execute("select count(*) from entry where book_id = %s", (b,)).fetchone()[0] == before


def test_void_and_replace(conn, books):
    firm_id, b, actor = books
    r = je(conn, books, "2026-03-01", ("Supplies", 100), ("Checking", -100))
    new = cmd.replace_entry(conn, firm_id, b, actor, r["entry_id"], "2026-03-01",
                            [{"account": "Supplies", "debit": "110.00"}, {"account": "Checking", "credit": "110.00"}],
                            reason="Receipt says 110")
    tb = {x["account"]: x for x in reports.trial_balance(conn, firm_id, b, "2026-03-31")["rows"]}
    assert tb["Supplies"]["debit_cents"] == 11_000
    old = audit.one(conn, "select voided_at, void_reason from entry where id = %s", (r["entry_id"],))
    assert old["voided_at"] and old["void_reason"] == "Receipt says 110"
    assert audit.one(conn, "select replaces_id from entry where id = %s", (new["entry_id"],))["replaces_id"] == r["entry_id"]
    with pytest.raises(CommandError, match="already void"):
        cmd.void_entry(conn, firm_id, b, actor, r["entry_id"], "again")
    assert [e["action"] for e in audit.trail(conn, "entry", r["entry_id"])] == ["post", "void"]


def test_closed_period(conn, books):
    firm_id, b, actor = books
    r = je(conn, books, "2026-01-15", ("Supplies", 5), ("Checking", -5))
    cmd.close_books(conn, firm_id, b, actor, "2026-01-31")
    with pytest.raises(CommandError, match="closed through 2026-01-31"):
        je(conn, books, "2026-01-20", ("Supplies", 5), ("Checking", -5))
    with pytest.raises(CommandError, match="closed through"):
        cmd.void_entry(conn, firm_id, b, actor, r["entry_id"], "oops")
    with pytest.raises(psycopg.Error, match="closed through"):   # the database holds the line too
        conn.execute("update entry set voided_at = now(), voided_by = %s where id = %s", (actor, r["entry_id"]))
    conn.rollback()
    with pytest.raises(CommandError, match="needs a reason"):
        cmd.close_books(conn, firm_id, b, actor, "2025-12-31")
    cmd.close_books(conn, firm_id, b, actor, "2025-12-31", reason="Client found a missing receipt")
    je(conn, books, "2026-01-20", ("Supplies", 5), ("Checking", -5))


def test_year_closes_into_retained_earnings(conn, firm):
    firm_id, actor = firm
    b = cmd.create_book(conn, firm_id, actor, "July FY LLC", fiscal_year_start_month=7)
    for n, t in [("Bank", "Bank"), ("Sales", "Income"), ("Rent", "Expense")]:
        cmd.add_account(conn, firm_id, b, actor, n, t)
    post = lambda d, a, amt: cmd.post_entry(conn, firm_id, b, actor, d, [{"account": "Bank", "debit" if amt > 0 else "credit": f"{abs(amt)}"},
                                                                       {"account": a, "credit" if amt > 0 else "debit": f"{abs(amt)}"}])
    post("2026-03-01", "Sales", 1000)      # FY ending 2026-06-30
    post("2026-05-01", "Rent", -300)
    post("2026-08-01", "Sales", 50)        # next FY
    bs = reports.balance_sheet(conn, firm_id, b, "2026-08-31")
    eq = {r["account"]: r["cents"] for r in bs["sections"]["Equity"]}
    assert eq["Retained Earnings"] == 70_000
    assert bs["net_income_cents"] == 5_000
    assert bs["balanced"] and bs["total_assets_cents"] == 75_000
    tb = reports.trial_balance(conn, firm_id, b, "2026-08-31")
    assert tb["total_debit_cents"] == tb["total_credit_cents"]
    assert {r["account"] for r in tb["rows"]} == {"Bank", "Sales", "Retained Earnings"}
    pl = reports.profit_loss(conn, firm_id, b, "2025-07-01", "2026-06-30")
    assert pl["totals"]["Net Income"] == [70_000]
    for start in ("2026-07-01", "2026-07-02"):
        gl = reports.general_ledger(conn, firm_id, b, start, "2026-08-31")
        assert {r["account"]: r["opening_cents"] for r in gl} == {"Bank": 70_000, "Retained Earnings": -70_000, "Sales": 0}
        closing = {r["account"]: r["closing_cents"] for r in gl}
        assert closing == {r["account"]: r["debit_cents"] - r["credit_cents"] for r in tb["rows"]}


def test_profit_loss_by_month_and_class(conn, books):
    firm_id, b, actor = books
    cmd.add_class(conn, firm_id, b, actor, "Gilbert")
    cmd.add_class(conn, firm_id, b, actor, "Mesa")
    je(conn, books, "2026-04-03", ("Checking", 1000), ("Patient Revenue", -600, {"class": "Gilbert"}), ("Patient Revenue", -400, {"class": "Mesa"}))
    je(conn, books, "2026-05-03", ("Wages", 300, {"class": "Mesa"}), ("Checking", -300))
    je(conn, books, "2026-05-09", ("Checking", 12.5), ("Interest Income", -12.5))
    m = reports.profit_loss(conn, firm_id, b, "2026-04-01", "2026-05-31", by="month")
    assert m["columns"] == ["Apr 2026", "May 2026", "Total"]
    assert m["totals"]["Net Income"] == [100_000, -28_750, 71_250]
    wages = m["sections"]["Expense"][0]
    assert wages["account"] == "Payroll Expenses:Wages" and wages["cents"] == [0, 30_000, 30_000]
    c = reports.profit_loss(conn, firm_id, b, "2026-04-01", "2026-05-31", by="class")
    assert c["columns"] == ["Gilbert", "Mesa", "Not specified", "Total"]
    assert c["totals"]["Net Income"] == [60_000, 10_000, 1_250, 71_250]


def test_balance_sheet_balances_and_general_ledger_runs(conn, books):
    firm_id, b, _ = books
    je(conn, books, "2026-06-01", ("Checking", 5000), ("Loan", -5000))
    je(conn, books, "2026-06-02", ("Supplies", 120), ("Checking", -120), memo="Gloves")
    je(conn, books, "2026-06-03", ("Checking", 900), ("Patient Revenue", -900))
    bs = reports.balance_sheet(conn, firm_id, b, "2026-06-30")
    assert bs["balanced"] and bs["net_income_cents"] == 78_000
    gl = reports.general_ledger(conn, firm_id, b, "2026-06-01", "2026-06-30", account="1000")
    assert len(gl) == 1 and [r["balance_cents"] for r in gl[0]["rows"]] == [500_000, 488_000, 578_000]
    assert gl[0]["rows"][1]["memo"] == "Gloves"


def test_chart_rules(conn, books):
    firm_id, b, actor = books
    with pytest.raises(CommandError, match="not an account type"):
        cmd.add_account(conn, firm_id, b, actor, "Stuff", "Expenses")
    with pytest.raises(CommandError, match="parent's type"):
        cmd.add_account(conn, firm_id, b, actor, "Benefits", "Other Expense", parent="Payroll Expenses")
    with pytest.raises(CommandError, match="number 1000 is taken"):
        cmd.add_account(conn, firm_id, b, actor, "Savings", "Bank", number="1000")
    je(conn, books, "2026-07-01", ("Supplies", 1), ("Checking", -1))
    with pytest.raises(CommandError, match="type cannot change"):
        cmd.update_account(conn, firm_id, b, actor, "Supplies", type="Cost of Goods Sold")
    with pytest.raises(CommandError, match="has a balance"):
        cmd.update_account(conn, firm_id, b, actor, "Supplies", active=False)
    cmd.update_account(conn, firm_id, b, actor, "Supplies", tax_line="1120S:19")
    assert cmd.resolve_account(conn, b, "6100")["tax_line"] == "1120S:19"


def test_money_parsing():
    assert cmd.cents("1,500.25") == 150_025 and cmd.cents("$12") == 1_200
    for bad in ("1.005", "abc", 15):
        with pytest.raises(CommandError):
            cmd.cents(bad)


def test_another_firms_book_is_invisible(conn, books, firm):
    _, b, _ = books
    other_firm = cmd.create_firm(conn, "Other firm for isolation test")
    with pytest.raises(CommandError, match="does not exist"):
        reports.trial_balance(conn, other_firm, b, "2026-12-31")


def test_1099_flag_only_on_vendors(conn, books):
    firm_id, b, actor = books
    cmd.add_contact(conn, firm_id, b, actor, "Joe's Lawn Care", vendor_1099=True)
    with pytest.raises(CommandError, match="Only a vendor"):
        cmd.add_contact(conn, firm_id, b, actor, "A Patient", "customer", vendor_1099=True)
