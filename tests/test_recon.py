"""Reconciliation: baseline, auto-clearing from the bank feed, clearing by hand, finishing, undo, and the rules the
database keeps. Made-up data."""
import psycopg
import pytest

from ledger import bank, commands as cmd, recon
from ledger.errors import CommandError


@pytest.fixture
def bk(conn, firm):
    firm_id, actor = firm
    b = cmd.create_book(conn, firm_id, actor, "Recon Test Clinic")
    for name, typ, num in [("Checking", "Bank", "1010"), ("Card", "Credit Card", "2100"), ("Capital", "Equity", "3000"),
                           ("Revenue", "Income", "4000"), ("Office", "Expense", "6100"), ("Utilities", "Expense", "6200")]:
        cmd.add_account(conn, firm_id, b, actor, name, typ, number=num)
    cmd.post_entry(conn, firm_id, b, actor, "2025-12-31", [{"account": "1010", "debit": "1000.00"}, {"account": "3000", "credit": "1000.00"}],
                   kind="opening")
    return firm_id, b, actor


def _post_all(conn, firm_id, b, actor, account_for):
    items = [{"line_id": x["id"], "account": account_for(x)} for x in bank.list_lines(conn, firm_id, b) if not x["suggestion"]]
    bank.post_lines(conn, firm_id, b, actor, items)
    bank.post_suggested(conn, firm_id, b, actor, min_confidence=0.0)


def _jan(conn, firm_id, b, actor):
    bank.import_lines(conn, firm_id, b, actor, "1010", [
        {"date": "2026-01-05", "amount": "1200.00", "description": "DEPOSIT"},
        {"date": "2026-01-09", "amount": "-500.00", "description": "CHECK 1001", "check_number": "1001"},
        {"date": "2026-01-12", "amount": "-212.40", "description": "VALLEY POWER"}], source="jan.pdf", opening="1000.00", closing="1487.60")
    _post_all(conn, firm_id, b, actor, lambda x: "4000" if x["amount_cents"] > 0 else "6200")
    # written in January, cashed in February
    return cmd.post_entry(conn, firm_id, b, actor, "2026-01-28", [{"account": "1010", "credit": "300.00"}, {"account": "6100", "debit": "300.00"}],
                          kind="check", doc_number="1002")


def test_month_by_month(conn, bk):
    firm_id, b, actor = bk
    base = recon.set_baseline(conn, firm_id, b, actor, "1010", "2025-12-31", "1000.00")
    assert base["cleared_lines"] == 1 and base["outstanding"] == []
    chk = _jan(conn, firm_id, b, actor)
    s = recon.start(conn, firm_id, b, actor, "1010", "2026-01-31", "1487.60")
    assert s["auto_cleared"] == 3 and s["difference_cents"] == 0 and s["ready"]
    assert [u["doc_number"] for u in s["uncleared"]] == ["1002"]
    with pytest.raises(CommandError, match="already in progress"):
        recon.start(conn, firm_id, b, actor, "1010", "2026-02-28", "1.00")
    done = recon.finish(conn, firm_id, b, actor, "1010")
    assert done["ties_to_books"] and done["outstanding_count"] == 1 and done["book_balance_cents"] == 118_760
    jan_id = done["reconciliation_id"]
    rep = recon.report(conn, firm_id, b, jan_id)
    assert len(rep["cleared"]) == 3 and rep["outstanding"][0]["amount_cents"] == -30_000

    # what is reconciled stays put
    dep = next(x for x in bank.list_lines(conn, firm_id, b, status="all") if x["amount_cents"] == 120_000)
    with pytest.raises(CommandError, match="cleared in a reconciliation"):
        bank.undo_line(conn, firm_id, b, actor, dep["id"], "oops")
    entry_id = next(e for e in conn.execute("select e.id from entry e join line l on l.entry_id = e.id where l.amount_cents = 120000 "
                                            "and e.book_id = %s", (b,)))
    with pytest.raises(psycopg.errors.RaiseException, match="cleared in a reconciliation"):
        cmd.void_entry(conn, firm_id, b, actor, entry_id[0], "oops")
    with pytest.raises(psycopg.errors.RaiseException, match="cannot change"):
        conn.execute("update reconciliation set ending_cents = 1 where id = %s", (jan_id,))
    with pytest.raises(psycopg.errors.RaiseException, match="finished reconciliation"):
        conn.execute("delete from cleared_line where reconciliation_id = %s", (jan_id,))

    # February: the check clears with no bank feed, by hand
    with pytest.raises(CommandError, match="must be the last reconciliation's ending"):
        recon.start(conn, firm_id, b, actor, "1010", "2026-02-28", "1187.60", opening="1000.00")
    s = recon.start(conn, firm_id, b, actor, "1010", "2026-02-28", "1187.60")
    assert s["opening_cents"] == 148_760 and s["difference_cents"] == -30_000
    assert any("Clearing entry" in h for h in s["hints"])
    with pytest.raises(CommandError, match="off by"):
        recon.finish(conn, firm_id, b, actor, "1010")
    rid = s["reconciliation_id"]
    with pytest.raises(psycopg.errors.RaiseException, match="off by"):
        conn.execute("update reconciliation set status = 'finished', finished_at = now() where id = %s", (rid,))
    line = s["uncleared"][0]["line_id"]
    assert recon.set_cleared(conn, firm_id, b, actor, "1010", [line])["ready"]
    assert recon.set_cleared(conn, firm_id, b, actor, "1010", [line], cleared=False)["difference_cents"] == -30_000
    recon.set_cleared(conn, firm_id, b, actor, "1010", [line])
    assert recon.finish(conn, firm_id, b, actor, "1010")["ties_to_books"]
    assert chk["number"]

    # undo goes back one at a time, latest first
    assert recon.undo(conn, firm_id, b, actor, "1010", "redo")["statement_date"].isoformat() == "2026-02-28"
    assert recon.undo(conn, firm_id, b, actor, "1010", "redo")["lines_uncleared"] == 3
    assert [r["status"] for r in recon.list_reconciliations(conn, firm_id, b, "1010")] == ["finished", "undone", "undone"]
    cmd.void_entry(conn, firm_id, b, actor, entry_id[0], "now allowed")


def test_baseline_finds_outstanding_from_the_feed(conn, bk):
    firm_id, b, actor = bk
    # a check written before the conversion date that the bank paid after it
    cmd.post_entry(conn, firm_id, b, actor, "2025-12-30", [{"account": "1010", "credit": "250.00"}, {"account": "6100", "debit": "250.00"}],
                   kind="check", doc_number="999")
    bank.import_lines(conn, firm_id, b, actor, "1010", [
        {"date": "2026-01-03", "amount": "-250.00", "description": "CHECK 999", "check_number": "999"}],
        source="jan.pdf", opening="1000.00", closing="750.00")
    bank.post_suggested(conn, firm_id, b, actor, min_confidence=0.9)
    with pytest.raises(CommandError, match="off by"):
        recon.set_baseline(conn, firm_id, b, actor, "1010", "2025-12-31", "900.00")
    base = recon.set_baseline(conn, firm_id, b, actor, "1010", "2025-12-31", "1000.00")
    assert [o["doc_number"] for o in base["outstanding"]] == ["999"]
    s = recon.start(conn, firm_id, b, actor, "1010", "2026-01-31", "750.00")
    assert s["auto_cleared"] == 1 and s["ready"]
    with pytest.raises(CommandError, match="already has reconciliations"):
        recon.set_baseline(conn, firm_id, b, actor, "1010", "2025-12-31", "1000.00")


def test_card_from_zero(conn, bk):
    firm_id, b, actor = bk
    bank.import_lines(conn, firm_id, b, actor, "2100", [
        {"date": "2026-01-10", "amount": "-35.00", "description": "ACME OFFICE"},
        {"date": "2026-01-11", "amount": "-15.50", "description": "ACME OFFICE"},
        {"date": "2026-01-20", "amount": "20.00", "description": "PAYMENT THANK YOU"}], source="card.pdf", opening="0", closing="30.50")
    _post_all(conn, firm_id, b, actor, lambda x: "1010" if x["amount_cents"] > 0 else "6100")
    s = recon.start(conn, firm_id, b, actor, "2100", "2026-01-31", "30.50")
    assert s["ready"] and s["cleared_out"]["count"] == 2
    assert recon.finish(conn, firm_id, b, actor, "2100")["ties_to_books"]


def test_lumped_deposit_clears_when_all_its_parts_are_matched(conn, bk):
    firm_id, b, actor = bk
    recon.set_baseline(conn, firm_id, b, actor, "1010", "2025-12-31", "1000.00")
    cmd.post_entry(conn, firm_id, b, actor, "2026-01-31", [{"account": "1010", "debit": "2012.34"},
                   {"account": "4000", "credit": "1500.00"}, {"account": "4000", "credit": "512.34"}], kind="deposit")
    bank.import_lines(conn, firm_id, b, actor, "1010", [
        {"date": "2026-01-04", "amount": "700.00", "description": "TRANSFER FROM X6126"},
        {"date": "2026-01-11", "amount": "450.00", "description": "TRANSFER FROM X6126"},
        {"date": "2026-01-20", "amount": "350.00", "description": "TRANSFER FROM X6126"},
        {"date": "2026-01-25", "amount": "512.34", "description": "DDA REGULAR DEPOSIT"}], source="jan.pdf")
    single = next(x for x in bank.list_lines(conn, firm_id, b) if x["amount_cents"] == 51_234)
    grp = [x for x in bank.list_lines(conn, firm_id, b) if x["suggestion"].get("group")]
    bank.post_lines(conn, firm_id, b, actor, [{"line_id": grp[0]["id"]}])     # the group of three only
    s = recon.start(conn, firm_id, b, actor, "1010", "2026-01-31", "3012.34")
    assert s["auto_cleared"] == 0 and s["bank_lines_in_inbox"] == 1
    assert any("only partly matched" in h for h in s["hints"])
    recon.undo(conn, firm_id, b, actor, "1010", "match the rest first")
    bank.match_line(conn, firm_id, b, actor, single["id"])
    s = recon.start(conn, firm_id, b, actor, "1010", "2026-01-31", "3012.34")
    assert s["auto_cleared"] == 1 and s["ready"]


def test_status_lists_what_is_cleared_and_the_kept_report_holds_numbers(conn, bk):
    firm_id, b, actor = bk
    recon.set_baseline(conn, firm_id, b, actor, "1010", "2025-12-31", "1000.00")
    _jan(conn, firm_id, b, actor)
    s = recon.start(conn, firm_id, b, actor, "1010", "2026-01-31", "1487.60")
    # an open reconciliation lists its cleared lines beside the uncleared ones; no line is in both
    assert sorted(x["amount_cents"] for x in s["cleared"]) == [-50_000, -21_240, 120_000]
    assert {"line_id", "date", "entry_number", "doc_number", "kind", "description", "contact", "amount_cents"} <= set(s["cleared"][0])
    assert not {x["line_id"] for x in s["cleared"]} & {x["line_id"] for x in s["uncleared"]}
    one = s["cleared"][0]["line_id"]
    recon.set_cleared(conn, firm_id, b, actor, "1010", [one], cleared=False)
    again = recon.status(conn, firm_id, b, "1010")
    assert one not in {x["line_id"] for x in again["cleared"]} and one in {x["line_id"] for x in again["uncleared"]}
    assert len(recon.status(conn, firm_id, b, "1010", limit=1)["cleared"]) == 1 and again["cleared_in"]["count"] + again["cleared_out"]["count"] == 2
    recon.set_cleared(conn, firm_id, b, actor, "1010", [one])

    done = recon.finish(conn, firm_id, b, actor, "1010")
    rid = done["reconciliation_id"]
    assert type(done["book_balance_cents"]) is int and done["book_balance_cents"] == 118_760
    # a finished one keeps its cleared lines in the report, not in status
    assert recon.status(conn, firm_id, b, "1010", rid)["cleared"] == []
    kept = conn.execute("select report from reconciliation where id = %s", (rid,)).fetchone()[0]
    assert kept["book_balance_cents"] == 118_760 and type(kept["book_balance_cents"]) is int
    assert type(recon.report(conn, firm_id, b, rid)["book_balance_cents"]) is int

    # a report finished before the balance was kept as a number holds it as text: readers still get a number
    with conn.transaction() as tx:
        conn.execute("alter table reconciliation disable trigger reconciliation_guard")
        conn.execute("update reconciliation set report = jsonb_set(report, '{book_balance_cents}', '\"118760\"') where id = %s", (rid,))
        assert conn.execute("select report->>'book_balance_cents', jsonb_typeof(report->'book_balance_cents') from reconciliation "
                            "where id = %s", (rid,)).fetchone() == ("118760", "string")
        old = recon.report(conn, firm_id, b, rid)
        assert old["book_balance_cents"] == 118_760 and type(old["book_balance_cents"]) is int
        raise psycopg.Rollback(tx)
