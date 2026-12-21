"""Editing the statement date or ending balance of a reconciliation in progress. Made-up data."""
import psycopg
import pytest

from ledger import audit, bank, commands as cmd, recon
from ledger.errors import CommandError


@pytest.fixture
def bk(conn, firm):
    """A checking account opened at $1,000.00 and set as the starting point on 2025-12-31. January's feed (ends
    $1,487.60) and February's (a $80.00 water bill on 02-10, ends $1,407.60) are posted. Check 1002 for $300.00 is
    dated 01-28 and a $45.00 cash withdrawal 02-15; the bank feed shows neither."""
    firm_id, actor = firm
    b = cmd.create_book(conn, firm_id, actor, "Recon Edit Clinic")
    for name, typ, num in [("Checking", "Bank", "1010"), ("Savings", "Bank", "1020"), ("Capital", "Equity", "3000"),
                           ("Revenue", "Income", "4000"), ("Office", "Expense", "6100"), ("Utilities", "Expense", "6200")]:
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
    cmd.post_entry(conn, firm_id, b, actor, "2026-01-28", [{"account": "1010", "credit": "300.00"}, {"account": "6100", "debit": "300.00"}],
                   kind="check", doc_number="1002")
    cmd.post_entry(conn, firm_id, b, actor, "2026-02-15", [{"account": "1010", "credit": "45.00"}, {"account": "6100", "debit": "45.00"}],
                   memo="Cash")
    return firm_id, b, actor


def _row(conn, rid):
    return conn.execute("select statement_date::text, opening_cents, ending_cents from reconciliation where id = %s", (rid,)).fetchone()


def _cleared(conn, rid):
    return {r[0] for r in conn.execute("select line_id from cleared_line where reconciliation_id = %s", (rid,))}


def test_a_dry_run_saves_nothing(conn, bk):
    firm_id, b, actor = bk
    rid = recon.start(conn, firm_id, b, actor, "1010", "2026-01-31", "1487.60")["reconciliation_id"]
    before = (_row(conn, rid), _cleared(conn, rid), len(audit.trail(conn, "reconciliation", rid)))
    with conn.transaction() as tx:          # what the tool server and the web client do for a dry run
        out = recon.edit_statement(conn, firm_id, b, actor, "1010", statement_date="2026-02-28", ending="1407.60")
        raise psycopg.Rollback(tx)
    assert out["auto_cleared"] == 1 and out["ready"] and str(out["statement_date"]) == "2026-02-28"
    assert (_row(conn, rid), _cleared(conn, rid), len(audit.trail(conn, "reconciliation", rid))) == before


def test_the_ending_balance_alone_changes(conn, bk):
    firm_id, b, actor = bk
    s = recon.start(conn, firm_id, b, actor, "1010", "2026-01-31", "1478.60")      # mistyped
    rid = s["reconciliation_id"]
    assert s["auto_cleared"] == 3 and s["difference_cents"] == -900
    kept = _cleared(conn, rid)
    out = recon.edit_statement(conn, firm_id, b, actor, "1010", ending="1487.60")
    assert out["difference_cents"] == 0 and out["ready"] and out["auto_cleared"] == 0 and out["lines_uncleared"] == 0
    assert out["was"]["ending_cents"] == 147_860 and out["reconciliation_id"] == rid
    assert _row(conn, rid) == ("2026-01-31", 100_000, 148_760) and _cleared(conn, rid) == kept
    assert recon.finish(conn, firm_id, b, actor, "1010")["ties_to_books"]


def test_a_later_date_clears_what_the_bank_feed_proves_in_the_added_days(conn, bk):
    firm_id, b, actor = bk
    s = recon.start(conn, firm_id, b, actor, "1010", "2026-01-31", "1487.60")
    rid = s["reconciliation_id"]
    # a person unclears the January deposit: the edit must not tick it again
    dep = next(x["line_id"] for x in s["cleared"] if x["amount_cents"] == 120_000)
    recon.set_cleared(conn, firm_id, b, actor, "1010", [dep], cleared=False)
    out = recon.edit_statement(conn, firm_id, b, actor, "1010", statement_date="2026-02-28", ending="1407.60")
    assert out["auto_cleared"] == 1 and out["lines_uncleared"] == 0
    assert dep not in _cleared(conn, rid) and len(_cleared(conn, rid)) == 3
    assert out["difference_cents"] == 120_000
    # the lines dated in February are now on the list to tick
    assert {str(u["date"]) for u in out["uncleared"]} == {"2026-01-05", "2026-01-28", "2026-02-15"}


def test_an_earlier_date_unclears_lines_that_no_longer_belong(conn, bk):
    firm_id, b, actor = bk
    s = recon.start(conn, firm_id, b, actor, "1010", "2026-02-28", "1407.60")      # February's date typed for January's statement
    rid = s["reconciliation_id"]
    assert s["auto_cleared"] == 4
    by_amount = {u["amount_cents"]: u["line_id"] for u in s["uncleared"]}
    recon.set_cleared(conn, firm_id, b, actor, "1010", [by_amount[-30_000], by_amount[-4_500]])     # ticked by hand
    out = recon.edit_statement(conn, firm_id, b, actor, "1010", statement_date="2026-01-31", ending="1487.60")
    # the water bill (the bank shows it 02-10) and the 02-15 cash go back; check 1002, dated 01-28, stays ticked
    assert out["lines_uncleared"] == 2 and out["auto_cleared"] == 0
    assert by_amount[-30_000] in _cleared(conn, rid) and by_amount[-4_500] not in _cleared(conn, rid)
    assert len(out["cleared"]) == 4 and out["difference_cents"] == 30_000
    assert [str(u["date"]) for u in out["uncleared"]] == []          # nothing else is dated by 01-31
    recon.set_cleared(conn, firm_id, b, actor, "1010", [by_amount[-30_000]], cleared=False)
    assert recon.finish(conn, firm_id, b, actor, "1010")["ties_to_books"]


def test_refused_with_nothing_in_progress_and_once_finished(conn, bk):
    firm_id, b, actor = bk
    with pytest.raises(CommandError, match="no reconciliation in progress"):
        recon.edit_statement(conn, firm_id, b, actor, "1010", ending="1.00")
    recon.start(conn, firm_id, b, actor, "1010", "2026-01-31", "1487.60")
    done = recon.finish(conn, firm_id, b, actor, "1010")
    with pytest.raises(CommandError, match="no reconciliation in progress"):        # a finished one stays frozen
        recon.edit_statement(conn, firm_id, b, actor, "1010", ending="1.00")
    assert _row(conn, done["reconciliation_id"]) == ("2026-01-31", 100_000, 148_760)


def test_refused_dates_and_empty_edits(conn, bk):
    firm_id, b, actor = bk
    rid = recon.start(conn, firm_id, b, actor, "1010", "2026-01-31", "1487.60")["reconciliation_id"]
    for bad in ("2025-12-31", "2025-11-30"):
        with pytest.raises(CommandError, match="reconciled through 2025-12-31"):
            recon.edit_statement(conn, firm_id, b, actor, "1010", statement_date=bad)
    with pytest.raises(CommandError, match="written YYYY-MM-DD"):
        recon.edit_statement(conn, firm_id, b, actor, "1010", statement_date="Jan 31")
    with pytest.raises(CommandError, match="Give the statement date or the ending balance"):
        recon.edit_statement(conn, firm_id, b, actor, "1010")
    with pytest.raises(CommandError, match="Nothing to change"):
        recon.edit_statement(conn, firm_id, b, actor, "1010", statement_date="2026-01-31", ending="1487.60")
    with pytest.raises(CommandError, match="must be the last reconciliation's ending"):
        recon.edit_statement(conn, firm_id, b, actor, "1010", opening="900.00")
    assert _row(conn, rid) == ("2026-01-31", 100_000, 148_760)
    assert [t["action"] for t in audit.trail(conn, "reconciliation", rid)] == ["start"]


def test_the_opening_balance_of_a_first_reconciliation_with_no_baseline(conn, bk):
    firm_id, b, actor = bk
    cmd.post_entry(conn, firm_id, b, actor, "2026-01-10", [{"account": "1020", "debit": "50.00"}, {"account": "4000", "credit": "50.00"}])
    s = recon.start(conn, firm_id, b, actor, "1020", "2026-01-31", "550.00", opening="400.00")
    line = s["uncleared"][0]["line_id"]
    recon.set_cleared(conn, firm_id, b, actor, "1020", [line])
    out = recon.edit_statement(conn, firm_id, b, actor, "1020", opening="500.00")
    assert out["opening_cents"] == 50_000 and out["ready"] and out["was"]["opening_cents"] == 40_000


def test_an_audit_row_is_written(conn, bk):
    firm_id, b, actor = bk
    rid = recon.start(conn, firm_id, b, actor, "1010", "2026-01-31", "1487.60")["reconciliation_id"]
    recon.edit_statement(conn, firm_id, b, actor, "1010", statement_date="2026-02-28", ending="1407.60", via="test")
    t = audit.trail(conn, "reconciliation", rid)[-1]
    assert t["action"] == "edit" and t["via"] == "test" and t["actor_name"] == "Test Preparer"
    assert t["before"] == {"statement_date": "2026-01-31", "opening_cents": 100_000, "ending_cents": 148_760}
    assert t["after"] == {"statement_date": "2026-02-28", "opening_cents": 100_000, "ending_cents": 140_760,
                          "auto_cleared": 1, "lines_uncleared": 0}
