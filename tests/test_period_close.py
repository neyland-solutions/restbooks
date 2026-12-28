"""A book close and a ledger write must take effect in one order or the other."""
import time
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest

from ledger import bank, commands as cmd, db, reports
from ledger.errors import CommandError
from test_core import je


DAY = "2026-01-31"


def _overlap(conn, first, second, *, rollback_first=False):
    """Hold the first transaction open until PostgreSQL sees the second waiting on it."""
    with db.connect() as other, ThreadPoolExecutor(1) as pool:
        other.execute("set lock_timeout = '10s'")
        with conn.transaction(force_rollback=rollback_first):
            first(conn)
            future = pool.submit(second, other)
            deadline = time.monotonic() + 5
            while not conn.execute("select pg_backend_pid() = any(pg_blocking_pids(%s))",
                                   (other.info.backend_pid,)).fetchone()[0]:
                if future.done():
                    future.result()
                    pytest.fail("Second transaction committed before the first released the book")
                if time.monotonic() >= deadline:
                    pytest.fail("Did not observe the competing transaction waiting")
                time.sleep(.01)
        return future.result()


@pytest.mark.parametrize("close_first", [True, False])
@pytest.mark.parametrize("action, cash, events", [
    ("post", 1000, ["post"]),
    ("void", 0, ["void"]),
    ("replace", 600, ["void", "post"]),
    ("class", 500, ["reclassify"]),
    ("bank", 800, ["post", "post"]),
])
def test_period_close(conn, books, action, cash, events, close_first):
    firm, book, _ = books
    lines = (("Checking", 5), ("Patient Revenue", -5))
    entry = je(conn, books, DAY, *lines)["entry_id"]
    cmd.add_class(conn, *books, "North")
    if action == "bank":
        bank.import_lines(conn, *books, "Checking", [dict(date=DAY, amount="3.00", description="Receipt")], source="demo")
        line = bank.list_lines(conn, firm, book)[0]["id"]

    def write(c):
        if action == "post":
            return je(c, books, DAY, *lines)
        if action == "void":
            return cmd.void_entry(c, *books, entry, "Correction")
        if action == "replace":
            return cmd.replace_entry(c, *books, entry, DAY, [{"account": "Checking", "debit": "6"},
                                     {"account": "Patient Revenue", "credit": "6"}], reason="Correction")
        if action == "class":
            return cmd.reclassify_lines(c, *books, "North", account="Patient Revenue")
        return bank.post_lines(c, *books, [dict(line_id=line, account="Patient Revenue")])

    def close(c):
        cmd.close_books(c, *books, DAY)

    marker = conn.execute("select max(id) from audit_event where book_id = %s", (book,)).fetchone()[0]
    if not close_first:
        _overlap(conn, write, close)
    elif action == "class":
        result = _overlap(conn, close, write)
        assert result["lines_changed"] == 0 and result["skipped_closed_period"] == 1
    else:
        with pytest.raises(CommandError, match="closed"):
            _overlap(conn, close, write)

    assert reports.balance_sheet(conn, firm, book, DAY)["total_assets_cents"] == (500 if close_first else cash)
    audit = conn.execute("select action from audit_event where book_id = %s and id > %s order by id", (book, marker))
    assert [r[0] for r in audit] == ([] if close_first else events) + ["close"]
    if action == "bank":
        status = conn.execute("select status from bank_line where id = %s", (line,)).fetchone()[0]
        assert status == ("new" if close_first else "posted")
    if action == "class":
        tagged = conn.execute("select count(*) from line where entry_id = %s and class_id is not null", (entry,))
        assert tagged.fetchone()[0] == (0 if close_first else 1)


@pytest.mark.parametrize("action", ["post", "void", "class", "append"])
def test_database_period_guard(conn, books, action):
    """The stored guards must also wait when SQL is issued outside the commands."""
    _, book, actor = books
    entry = je(conn, books, DAY, ("Checking", 5), ("Patient Revenue", -5))["entry_id"]
    tag = cmd.add_class(conn, *books, "North")

    def write(c):
        with c.transaction():
            if action == "post":
                new = c.execute("insert into entry (book_id, number, txn_date, kind, created_by) "
                                "values (%s, 99, %s, 'journal', %s) returning id", (book, DAY, actor)).fetchone()[0]
                c.execute("insert into line (entry_id, line_no, account_id, amount_cents) "
                          "select %s, line_no, account_id, amount_cents from line where entry_id = %s", (new, entry))
            elif action == "void":
                c.execute("update entry set voided_at = now(), voided_by = %s, void_reason = 'Correction' where id = %s",
                          (actor, entry))
            elif action == "class":
                c.execute("update line set class_id = %s where entry_id = %s", (tag, entry))
            else:
                c.execute("insert into line (entry_id, line_no, account_id, amount_cents) "
                          "select entry_id, line_no + 2, account_id, amount_cents from line where entry_id = %s", (entry,))

    with pytest.raises(psycopg.errors.RaiseException, match="closed"):
        _overlap(conn, lambda c: cmd.close_books(c, *books, DAY), write)


@pytest.mark.parametrize("rollback, date", [(False, "2026-02-01"), (True, DAY)])
def test_waiting_writer_can_still_post_to_open_period(conn, books, rollback, date):
    def post(c):
        return je(c, books, date, ("Checking", 5), ("Patient Revenue", -5))

    _overlap(conn, lambda c: cmd.close_books(c, *books, DAY), post, rollback_first=rollback)
    assert reports.balance_sheet(conn, *books[:2], date)["total_assets_cents"] == 500
    cutoff = cmd.book(conn, *books[:2])["closed_through"]
    assert (cutoff.isoformat() if cutoff else None) == (None if rollback else DAY)
