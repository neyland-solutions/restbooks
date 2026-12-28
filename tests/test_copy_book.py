"""copy-book: one made-up book copied from one throwaway database to another, ids, voids, matches and all.

The source is the session's throwaway database (conftest.conn), with the full-book scenario (tests/full_book_scenario.py)
kept in it, plus a reconciliation undone and one left open. Each target is a second database in the same throwaway
Postgres. Made-up data only.
"""
import json
import urllib.parse
import uuid

import psycopg
import pytest

from ledger import commands as cmd, copybook, db, reports, server
from ledger.errors import CommandError

from full_book_scenario import ACCOUNTS, BOOK, CONTACTS, LEGAL, build

SOURCE_FIRM = "Copy Source Firm"
TARGET_FIRM = "Copy Target Firm"
AGENT = "Copy Book Agent"
STAFF = "Made Up Preparer"
ENV = "LEDGER_TEST_COPY_TARGET"


def _new_database(conn, migrated=True):
    """A fresh database in the throwaway Postgres; its address and an open connection on the ledger schema."""
    name = f"copy_{uuid.uuid4().hex[:10]}"
    conn.execute(f"create database {name}")
    base = urllib.parse.urlsplit(db.url())          # postgresql://user@host:port/postgres, local throwaway
    where = urllib.parse.urlunsplit(base._replace(path=f"/{name}"))
    c = psycopg.connect(where, autocommit=True)
    c.execute(f"create schema {db.SCHEMA}")
    c.execute(f"set search_path = {db.SCHEMA}, public")
    if migrated:
        db.migrate(c)
    return where, c


def _all_counts(c) -> dict:
    tables = [r[0] for r in c.execute("select table_name from information_schema.tables where table_schema = %s "
                                      "and table_type = 'BASE TABLE' order by 1", (db.SCHEMA,))]
    return {t: c.execute(f"select count(*) from {t}").fetchone()[0] for t in tables}


@pytest.fixture(scope="module")
def source(conn, tmp_path_factory):
    firm_id = cmd.create_firm(conn, SOURCE_FIRM)
    actor = cmd.add_actor(conn, firm_id, "agent", AGENT)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(server, "_state", {"conn": conn, "who": (firm_id, actor, SOURCE_FIRM)})
        seen = build(conn, firm_id, tmp_path_factory.mktemp("copy_pdf"))
        # one reconciliation undone, then started again and left open (with lines cleared into it)
        server.undo_reconciliation(book=BOOK, account="1010", reason="Recheck March savings", dry_run=False)
        server.start_reconciliation(book=BOOK, account="1010", statement_date="2026-03-31", ending_balance="8008.90",
                                    dry_run=False)
    book_id = conn.execute("select id from book where firm_id = %s and name = %s", (firm_id, BOOK)).fetchone()[0]
    # a staff member who is not in the target firm posts an entry and voids it
    staff = cmd.add_actor(conn, firm_id, "staff", STAFF, email="made-up-preparer@example.com")
    e = cmd.post_entry(conn, firm_id, book_id, staff, "2026-03-15", [{"account": "6200", "debit": "25.00"},
                                                                     {"account": "1000", "credit": "25.00"}], memo="Wrong month")
    cmd.void_entry(conn, firm_id, book_id, staff, e["entry_id"], "Belongs to April")
    return {"firm_id": firm_id, "actor": actor, "book_id": book_id, "seen": seen}


@pytest.fixture
def target(conn, monkeypatch):
    """A migrated target database with the target firm, and one person in it who is also on the source book."""
    where, c = _new_database(conn)
    firm_id = cmd.create_firm(c, TARGET_FIRM)
    known = cmd.add_actor(c, firm_id, "agent", AGENT)
    monkeypatch.setenv(ENV, where)
    yield {"conn": c, "firm_id": firm_id, "known_actor": known, "where": where}
    c.close()


def run(conn, tgt, out, **kw):
    kw.setdefault("source_firm", SOURCE_FIRM)
    kw.setdefault("firm", TARGET_FIRM)
    return copybook.copy_book(conn, tgt, BOOK, out=out.append, **kw)


def book_rows(c, book_id) -> dict:
    """Every row of the book, table by table, as JSON (audit numbers left out: they are new in the target)."""
    p = copybook.plan(c)
    c.execute("set time zone 0")
    try:
        out = {}
        for t in p["order"]:
            rows = copybook._rows(c, p, t, book_id)
            out[t] = sorted(json.dumps({k: v for k, v in r.items() if not (t == "audit_event" and k == "id")}, sort_keys=True)
                            for r in rows)
        return out
    finally:
        c.execute("reset time zone")


# ---- the schema

def test_every_table_is_known(conn):
    p = copybook.plan(conn)
    assert set(p["scope"]) == copybook.BOOK_TABLES
    assert p["order"][0] == "book" and p["order"][-2:] == ["reconciliation", "cleared_line"]
    assert set(p["actor_cols"]["entry"]) == {"created_by", "voided_by"}
    assert p["firm_cols"]["audit_event"] == ["firm_id"]


def test_new_table_with_a_book_is_refused(conn):
    """A table added later that holds book rows stops the copy until copybook.py knows it."""
    _, c = _new_database(conn)
    try:
        c.execute("create table attachment (id uuid primary key, book_id uuid not null references book, name text)")
        with pytest.raises(CommandError, match="does not know how to treat.*attachment"):
            copybook.plan(c)
    finally:
        c.close()


def test_new_reference_outside_the_book_is_refused(conn):
    _, c = _new_database(conn)
    try:
        c.execute("alter table bank_rule add column session_id uuid references staff_session")
        with pytest.raises(CommandError, match="bank_rule points at staff_session"):
            copybook.plan(c)
    finally:
        c.close()


# ---- the copy

def test_scenario_has_every_kind_of_row(conn, source):
    b = source["book_id"]
    one = lambda q: conn.execute(q, (b,)).fetchone()[0]
    assert one("select count(*) from entry where book_id = %s and voided_at is not null") >= 1
    assert one("select count(*) from entry where book_id = %s and replaces_id is not null") >= 1
    assert one("select count(*) from bank_line where book_id = %s and also_line_ids <> '{}'") >= 1
    assert one("select count(*) from bank_line where book_id = %s and status = 'excluded'") >= 1
    assert one("select count(*) from bank_rule where book_id = %s") >= 1
    assert one("select count(*) from class where book_id = %s and parent_id is not null") >= 1
    assert one("select count(*) from account where book_id = %s and parent_id is not null") >= 1
    assert one("select count(*) from reconciliation where book_id = %s and kind = 'baseline'") >= 1
    assert {r[0] for r in conn.execute("select distinct status from reconciliation where book_id = %s", (b,))} == {"finished", "undone", "open"}
    assert one("select count(*) from cleared_line c join reconciliation r on r.id = c.reconciliation_id "
               "where r.book_id = %s and r.status = 'open'") >= 1
    assert one("select closed_through from book where id = %s") is not None


def test_dry_run_writes_nothing(conn, source, target):
    before = _all_counts(target["conn"])
    out = []
    result = run(conn, target["conn"], out)
    assert result["written"] is False
    assert _all_counts(target["conn"]) == before
    text = "\n".join(out)
    assert "Dry run" in text and "DIFFER" not in text
    assert text.count("same in target") == 4            # the opening at 2025-12-31, then January to March


def test_write_copies_the_book_exactly(conn, source, target):
    tgt, b = target["conn"], source["book_id"]
    out = []
    result = run(conn, tgt, out, write=True)
    assert result["written"] is True

    # people: the agent already in the target firm is used; the others are added turned off, without email
    src_people = {(k, n) for k, n in conn.execute(
        "select distinct a.kind, a.name from actor a where a.id in (select created_by from entry where book_id = %s "
        "union select actor_id from audit_event where book_id = %s)", (b, b))}
    assert src_people == {("agent", AGENT), ("staff", STAFF)}
    assert (result["actors_matched"], result["actors_added"]) == (1, 1)
    assert "added: staff 'Made Up Preparer'" in "\n".join(out)
    for kind, name in src_people - {("agent", AGENT)}:
        row = tgt.execute("select active, email from actor where firm_id = %s and kind = %s and name = %s",
                          (target["firm_id"], kind, name)).fetchone()
        assert row == (False, None)
    src_agent = conn.execute("select id from actor where firm_id = %s and kind = 'agent' and name = %s",
                             (source["firm_id"], AGENT)).fetchone()[0]
    to_target = {str(src_agent): str(target["known_actor"])}

    # every row, compared on its own, with the agent and the firm swapped for the target's
    want = book_rows(conn, b)
    got = book_rows(tgt, b)
    copied_audit = [r for r in got["audit_event"] if '"book.copied"' in r]
    assert len(copied_audit) == 1
    got["audit_event"] = [r for r in got["audit_event"] if r not in copied_audit]
    swap = {str(source["firm_id"]): str(target["firm_id"]), **to_target}

    def mapped(text):
        for a, z in swap.items():
            text = text.replace(f'"{a}"', f'"{z}"')
        return text
    for t in want:
        assert sorted(mapped(r) for r in want[t]) == got[t], t
        assert len(got[t]) == result["counts"][t][1]
    assert len(want["entry"]) > 30 and len(want["line"]) >= 2 * len(want["entry"]) and len(want["cleared_line"]) >= 10

    # the trial balance at every month end, by account id, from the reports themselves
    for d in ("2026-01-31", "2026-02-28", "2026-03-31"):
        s = reports.trial_balance(conn, source["firm_id"], b, d)
        t = reports.trial_balance(tgt, target["firm_id"], b, d)
        assert [(r["account_id"], r["debit_cents"], r["credit_cents"]) for r in s["rows"]] == \
               [(r["account_id"], r["debit_cents"], r["credit_cents"]) for r in t["rows"]]
        assert s["total_debit_cents"] == t["total_debit_cents"] > 0

    # the copy's audit row: who and from where, counts only
    [(action, after, kind, name)] = tgt.execute(
        "select e.action, e.after, a.kind, a.name from audit_event e join actor a on a.id = e.actor_id "
        "where e.book_id = %s and e.action = 'book.copied'", (b,)).fetchall()
    assert (kind, name) == ("system", "copy-book")
    assert after["from"] == "local dev database" and after["os_user"] and after["rows"]["entry"] == len(want["entry"])

    # the copied book still keeps its rules: closed through February, entries frozen
    with pytest.raises(CommandError, match="closed through 2026-02-28"):
        cmd.post_entry(tgt, target["firm_id"], b, target["known_actor"], "2026-02-15",
                       [{"account": "6200", "amount_cents": 1000}, {"account": "1000", "amount_cents": -1000}])
    nxt = cmd.post_entry(tgt, target["firm_id"], b, target["known_actor"], "2026-03-30",
                         [{"account": "6200", "amount_cents": 1000}, {"account": "1000", "amount_cents": -1000}], memo="After the copy")
    assert nxt["number"] == conn.execute("select next_number from entry_sequence where book_id = %s", (b,)).fetchone()[0]

    # output: counts and totals, no account, contact or legal names
    text = "\n".join(out)
    assert "Copied." in text and text.count("same in target") == 4
    for _, name, _, _ in ACCOUNTS:
        assert name not in text
    for name, _, _ in CONTACTS:
        assert name not in text
    assert LEGAL not in text


# ---- refusals: each changes nothing in the target

def refused(conn, tgt, match, **kw):
    before = _all_counts(tgt)
    with pytest.raises(CommandError, match=match):
        run(conn, tgt, [], write=True, **kw)
    assert _all_counts(tgt) == before


def test_refuses_a_book_already_there(conn, source, target):
    run(conn, target["conn"], [], write=True)
    refused(conn, target["conn"], "already has a book called")


def test_refuses_ids_already_in_the_target(conn, source, target):
    run(conn, target["conn"], [], write=True)
    cmd.create_firm(target["conn"], "Another Target Firm")
    refused(conn, target["conn"], r"Ids of this book are already in the target \(book 1", firm="Another Target Firm")


def test_refuses_a_target_firm_that_is_not_there(conn, source, target):
    refused(conn, target["conn"], "no firm called 'Nobody'", firm="Nobody")


def test_refuses_a_target_behind(conn, source, target):
    target["conn"].execute("delete from schema_migration where name = %s", (db.SCHEMA_EXPECTED,))
    refused(conn, target["conn"], f"target database.*{db.SCHEMA_EXPECTED}")


def test_refuses_a_source_missing_an_earlier_migration(conn, target):
    _, src = _new_database(conn)
    with src:
        src.execute("delete from schema_migration where name = '013_roles.sql'")
        refused(src, target["conn"], "local database.*013_roles.sql")


def test_refuses_columns_that_differ(conn, source, target):
    target["conn"].execute("alter table contact add column nickname text")
    refused(conn, target["conn"], "columns differ in contact")


def test_refuses_an_unknown_or_ambiguous_book(conn, source, target):
    refused(conn, target["conn"], "no book called", source_firm="Nobody")
    other = cmd.create_firm(conn, "Copy Second Source Firm")
    actor = cmd.add_actor(conn, other, "staff", "Someone Made Up")
    cmd.create_book(conn, other, actor, BOOK)
    refused(conn, target["conn"], r"\d local firms have a book called", source_firm=None)


def test_a_difference_rolls_everything_back(conn, source, target, monkeypatch):
    real = copybook._trial_balance

    def off_by_a_cent(c, firm_id, book_id, as_of):
        t = real(c, firm_id, book_id, as_of)
        if c is target["conn"] and str(as_of) == "2026-02-28":
            t = {**t, "total_debit_cents": t["total_debit_cents"] + 1}
        return t
    monkeypatch.setattr(copybook, "_trial_balance", off_by_a_cent)
    refused(conn, target["conn"], r"trial balance differs at 2026-02-28\. Rolled back")


# ---- the command line

def test_command_line(conn, source, target, monkeypatch, capsys):
    from ledger.__main__ import main
    # LEDGER_DATABASE_URL set means the source is not the local database
    monkeypatch.setenv("LEDGER_DATABASE_URL", target["where"])
    assert main(["copy-book", "--book", BOOK, "--to-env", ENV, "--firm", TARGET_FIRM]) == 1
    assert "unset LEDGER_DATABASE_URL" in capsys.readouterr().out
    monkeypatch.delenv("LEDGER_DATABASE_URL")

    monkeypatch.setattr(db, "connect", lambda: conn)
    assert main(["copy-book", "--book", BOOK, "--to-env", "LEDGER_TEST_NOT_SET", "--firm", TARGET_FIRM]) == 1
    assert "LEDGER_TEST_NOT_SET is not set" in capsys.readouterr().out
    monkeypatch.setenv("LEDGER_TEST_BAD", "secret-looking-value")
    assert main(["copy-book", "--book", BOOK, "--to-env", "LEDGER_TEST_BAD", "--firm", TARGET_FIRM]) == 1
    said = capsys.readouterr().out
    assert "not a database address" in said and "secret-looking-value" not in said

    before = _all_counts(target["conn"])
    assert main(["copy-book", "--book", BOOK, "--to-env", ENV, "--firm", TARGET_FIRM, "--source-firm", SOURCE_FIRM]) == 0
    said = capsys.readouterr().out
    assert "Dry run" in said and target["where"] not in said
    assert _all_counts(target["conn"]) == before
    assert main(["copy-book", "--book", BOOK, "--to-env", ENV, "--firm", TARGET_FIRM, "--source-firm", SOURCE_FIRM, "--write"]) == 0
    assert "Copied." in capsys.readouterr().out
    assert target["conn"].execute("select count(*) from book where name = %s", (BOOK,)).fetchone()[0] == 1
