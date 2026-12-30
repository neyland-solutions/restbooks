"""QuickBooks Desktop report exports -> a book (ledger/qbdexport.py, `python -m ledger import-qbd`). Made-up data,
laid out as QuickBooks Desktop exports it: a tips sheet, blank spacer columns, total rows, account numbers
shown as "6010 · Rent", and the Journal naming a sub-account by its own name only."""
import csv
import datetime

import pytest

from ledger import __main__ as cli, audit, qbdexport
from ledger.errors import CommandError

D = datetime.datetime
CHECKING, EQUITY, RE, FEES = "1000 · Operating Checking", "3000 · Owner Equity", "Retained Earnings", "4000 · Patient Fees"
OCC, RENT, UTIL, SUPPLIES = "6000 · Occupancy", "6000 · Occupancy:6010 · Rent", "6000 · Occupancy:6020 · Utilities", "Office Supplies"

ACCOUNTS = [(CHECKING, "Bank"), (EQUITY, "Equity"), (RE, "Equity"), (FEES, "Income"), (OCC, "Expense"),
            (RENT, "Expense"), (UTIL, "Expense"), (SUPPLIES, "Expense")]
TB_2025 = [(CHECKING, 10_000, None), (EQUITY, None, 4_000), (FEES, None, 6_000)]
TB_2026 = [(CHECKING, 10_999.5, None), (EQUITY, None, 4_000), (RE, None, 6_000), (FEES, None, 2_500),
           (RENT, 1_200, None), (UTIL, 200.25, None), (SUPPLIES, 100.25, None)]
# (trans #, type, date, num, name, [(account as the Journal shows it, debit, credit)])
T0 = (1, "General Journal", D(2025, 6, 1), None, None, [(CHECKING, 10_000, None), (EQUITY, None, 4_000), (FEES, None, 6_000)])
JOURNAL_2026 = [
    (2, "Deposit", D(2026, 1, 5), None, None, [(CHECKING, 2_500, None), (FEES, None, 2_500)]),
    (3, "Check", D(2026, 1, 10), "101", "Landlord LLC", [(CHECKING, None, 1_200), ("6010 · Rent", 1_200, None)]),
    (4, "Check", D(2026, 1, 20), "102", "City Utilities", [(CHECKING, None, 300.5), ("Utilities", 200.25, None),
                                                           (SUPPLIES, 100.25, None)]),
]


def _xlsx(path, rows):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    wb.active.title = qbdexport.TIPS_SHEET
    ws = wb.create_sheet("Sheet1")
    for r in rows:
        ws.append(list(r))
    wb.save(path)


def _csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows([["" if v is None else v for v in r] for r in rows])


def accounts_rows(accounts=ACCOUNTS):
    return [[None, None, "Account", None, "Type", None, "Balance Total", None, "Description"],
            *[[None, None, n, None, t, None, 0, None, None] for n, t in accounts]]


def tb_rows(heading, rows):
    total_d = sum(d or 0 for _, d, _ in rows)
    total_c = sum(c or 0 for _, _, c in rows)
    return [[None, None, heading, None, None], [None, None, "Debit", None, "Credit"],
            *[[None, n, d, None, c] for n, d, c in rows], ["TOTAL", None, total_d, None, total_c]]


def journal_rows(transactions, with_class=False):
    head = [None, "Trans #", None, "Type", None, "Date", None, "Num", None, "Adj", None, "Name", None, "Memo",
            None, "Account", None, "Debit", None, "Credit"] + ([None, "Class"] if with_class else [])
    out = [head]
    for trans, typ, when, num, name, lines in transactions:
        for k, (acct, d, c) in enumerate(lines):
            first = k == 0
            row = [None, trans if first else None, None, typ if first else None, None, when if first else None, None,
                   num if first else None, None, None, None, name, None, None, None, acct, None, d, None, c]
            if with_class:
                row += [None, "Clinic:Lab" if d else None]
            out.append(row)
        out.append(["", None, None, None, None, None, None, None, None, None, None, None, None, None, None, None, None,
                    sum(d or 0 for _, d, _ in lines), None, sum(c or 0 for _, _, c in lines)])
    return out


@pytest.fixture
def exports(tmp_path):
    """Account Listing, the 2026 Journal and two trial balances, as .xlsx."""
    _xlsx(tmp_path / "Account Listing.xlsx", accounts_rows())
    _xlsx(tmp_path / "journal.xlsx", journal_rows(JOURNAL_2026))
    _xlsx(tmp_path / "tb a.xlsx", tb_rows("Dec 31, 25", TB_2025))
    _xlsx(tmp_path / "tb b.xlsx", tb_rows("Jan 31, 26", TB_2026))
    return tmp_path


def _book_count(conn, firm_id):
    return audit.one(conn, "select count(*) as n from book where firm_id = %s", (firm_id,))["n"]


def test_reading_the_exports(exports):
    bundle, rep = qbdexport.read(exports, "Sample Clinic")
    assert rep["problems"] == []
    assert rep["counts"]["accounts"] == 8 and rep["counts"]["transactions"] == 3 and rep["counts"]["lines"] == 7
    assert rep["counts"]["short_name_lines"] == 2         # "6010 · Rent" and "Utilities"
    assert rep["opening"] == "2025-12-31" and rep["tie_out_dates"] == ["2025-12-31", "2026-01-31"]
    names = {a["full_name"]: a for a in bundle["accounts"]}
    assert names["Occupancy:Rent"]["number"] == "6010" and names["Office Supplies"]["number"] is None
    assert names["Retained Earnings"]["retained_earnings"]
    assert bundle["expected"]["2026-01-31"]["Occupancy:Utilities"] == 20_025
    check = next(e for e in bundle["entries"] if e["doc_number"] == "102")
    assert check["kind"] == "check" and check["source"] == "qbdx:4"
    assert [ln["account"] for ln in check["lines"]] == ["Operating Checking", "Occupancy:Utilities", "Office Supplies"]
    assert {c["name"] for c in bundle["contacts"]} == {"Landlord LLC", "City Utilities"}


def test_a_journal_from_the_first_transaction_builds_from_zero(tmp_path):
    _xlsx(tmp_path / "a.xlsx", accounts_rows())
    _xlsx(tmp_path / "j.xlsx", journal_rows([T0, *JOURNAL_2026]))
    _xlsx(tmp_path / "t1.xlsx", tb_rows("Dec 31, 25", TB_2025))
    _xlsx(tmp_path / "t2.xlsx", tb_rows("Jan 31, 26", TB_2026))
    bundle, rep = qbdexport.read(tmp_path, "Sample Clinic")
    assert rep["problems"] == [] and rep["opening"] is None and bundle["opening"] is None


def test_dry_run_saves_nothing_write_saves_and_a_rerun_posts_nothing_new(conn, firm, exports):
    firm_id, actor = firm
    bundle, _ = qbdexport.read(exports, "Sample Clinic")
    dry = qbdexport.load(conn, firm_id, actor, bundle)
    assert not dry["saved"] and dry["load"]["posted"] == 3 and dry["load"]["opening"] == 1
    assert [t["differences"] for t in dry["tie_out"]] == [[], []]
    assert _book_count(conn, firm_id) == 0
    done = qbdexport.load(conn, firm_id, actor, bundle, write=True)
    assert done["saved"] and _book_count(conn, firm_id) == 1
    again = qbdexport.load(conn, firm_id, actor, bundle, write=True)
    assert again["load"]["already posted"] == 3 and "posted" not in again["load"]
    rent = audit.one(conn, "select number, parent_id is not null as sub from account where book_id = %s and name = 'Rent'",
                     (done["load"]["book_id"],))
    assert rent == {"number": "6010", "sub": True}


def test_a_book_that_does_not_tie_is_not_saved_unless_asked(conn, firm, exports):
    firm_id, actor = firm
    wrong = [(n, (d + 1) if n == CHECKING else d, (c + 1) if n == FEES else c) for n, d, c in TB_2026]
    _xlsx(exports / "tb b.xlsx", tb_rows("Jan 31, 26", wrong))
    bundle, rep = qbdexport.read(exports, "Sample Clinic")
    assert rep["problems"] == []
    out = qbdexport.load(conn, firm_id, actor, bundle, write=True)
    assert not out["saved"] and out["tie_out"][1]["differences"] and _book_count(conn, firm_id) == 0
    assert qbdexport.load(conn, firm_id, actor, bundle, write=True, allow_differences=True)["saved"]


def test_an_account_the_listing_leaves_out(conn, firm, tmp_path):
    _xlsx(tmp_path / "a.xlsx", accounts_rows())
    old = (5, "Check", D(2026, 1, 25), "103", None, [("Old Savings", None, 50), (CHECKING, 50, None)])
    back = (6, "Deposit", D(2026, 1, 26), None, None, [("Old Savings", 50, None), (CHECKING, None, 50)])
    sub = (7, "General Journal", D(2026, 1, 27), None, None, [("6000 · Occupancy:6030 · Repairs", 10, None), (CHECKING, None, 10)])
    undo = (8, "General Journal", D(2026, 1, 28), None, None, [("6000 · Occupancy:6030 · Repairs", None, 10), (CHECKING, 10, None)])
    _xlsx(tmp_path / "j.xlsx", journal_rows([*JOURNAL_2026, old, back, sub, undo]))
    _xlsx(tmp_path / "t1.xlsx", tb_rows("Dec 31, 25", TB_2025))
    _xlsx(tmp_path / "t2.xlsx", tb_rows("Jan 31, 26", TB_2026))
    _, rep = qbdexport.read(tmp_path, "Sample Clinic")
    assert len(rep["problems"]) == 1 and "'Old Savings'" in rep["problems"][0] and "--account-type" in rep["problems"][0]
    bundle, rep = qbdexport.read(tmp_path, "Sample Clinic", {"Old Savings": "Bank"})
    assert rep["problems"] == []
    added = {a["full_name"]: a for a in bundle["accounts"] if a.get("active") is False}
    assert added["Old Savings"]["type"] == "Bank"
    assert added["Occupancy:Repairs"]["type"] == "Expense"          # from its parent
    firm_id, actor = firm
    out = qbdexport.load(conn, firm_id, actor, bundle, write=True)
    assert out["saved"]
    assert not audit.one(conn, "select active from account where book_id = %s and name = 'Old Savings'", (out["load"]["book_id"],))["active"]


def test_what_stops_an_import(tmp_path):
    two = [("6000 · Occupancy:Rent", "Expense"), ("Building:Rent", "Expense"), ("Building", "Expense"), *ACCOUNTS[:4]]
    _xlsx(tmp_path / "a.xlsx", accounts_rows([a for a in two if a[0] != RENT]))
    unbalanced = (9, "Check", D(2026, 1, 3), "99", None, [(CHECKING, None, 10), (SUPPLIES, 9, None)])
    _xlsx(tmp_path / "j.xlsx", journal_rows([unbalanced, (10, "Check", D(2026, 1, 4), None, None,
                                                         [(CHECKING, None, 5), ("Rent", 5, None)])]))
    bad_tb = tb_rows("Dec 31, 25", TB_2025)
    bad_tb[-1][2] += 1
    _xlsx(tmp_path / "t.xlsx", bad_tb)
    _, rep = qbdexport.read(tmp_path, "Sample Clinic")
    text = " | ".join(rep["problems"])
    assert "Transaction 9 (2026-01-03) does not balance" in text
    assert "'Rent' names 2 sub-accounts" in text
    assert "TOTAL row's debits and credits differ" in text
    assert "'Office Supplies' is used but not in the Account Listing" in text


def test_csv_exports_and_a_class_column(conn, firm, tmp_path):
    _csv(tmp_path / "accounts.csv", accounts_rows())
    rows = journal_rows(JOURNAL_2026, with_class=True)
    for r in rows[1:]:                          # CSV carries text: dates and amounts as QuickBooks writes them
        if isinstance(r[5], datetime.datetime):
            r[5] = r[5].strftime("%m/%d/%Y")
        for j in (17, 19):
            if isinstance(r[j], (int, float)):
                r[j] = f"{r[j]:,.2f}"
    _csv(tmp_path / "journal.csv", rows)
    _csv(tmp_path / "tb-2025-12-31.csv", tb_rows("", TB_2025))           # no date in the heading: the file name gives it
    _csv(tmp_path / "tb-2026-01-31.csv", tb_rows("Jan 31, 26", TB_2026))
    bundle, rep = qbdexport.read(tmp_path, "Sample Clinic")
    assert rep["problems"] == [] and rep["tie_out_dates"] == ["2025-12-31", "2026-01-31"]
    assert [c["full_name"] for c in bundle["classes"]] == ["Clinic", "Clinic:Lab"]
    firm_id, actor = firm
    out = qbdexport.load(conn, firm_id, actor, bundle, write=True)
    assert out["saved"] and out["load"]["classes"] == 2


def test_the_same_transaction_in_two_journal_files(tmp_path, exports):
    _xlsx(exports / "journal again.xlsx", journal_rows(JOURNAL_2026[:1]))
    bundle, rep = qbdexport.read(exports, "Sample Clinic")
    assert rep["problems"] == [] and rep["counts"]["transactions"] == 3
    changed = [(2, "Deposit", D(2026, 1, 5), None, None, [(CHECKING, 2_400, None), (FEES, None, 2_400)])]
    _xlsx(exports / "journal again.xlsx", journal_rows(changed))
    _, rep = qbdexport.read(exports, "Sample Clinic")
    assert rep["problems"] == ["Transaction 2 appears in two Journal files, differently."]


def test_amounts_as_quickbooks_writes_them():
    assert qbdexport._cents("1,234.56") == 123_456 and qbdexport._cents("(1,234.56)") == -123_456
    assert qbdexport._cents(0.1 + 0.2) == 30 and qbdexport._cents("-$12.00") == -1_200 and qbdexport._cents(None) == 0
    with pytest.raises(CommandError):
        qbdexport._cents("twelve")
    assert qbdexport.split_number("6000 · Occupancy:6010 · Rent") == ("Occupancy:Rent", "6010")
    assert qbdexport.split_number("Meals · Travel") == ("Meals · Travel", None)


def test_the_command(conn, firm, exports, capsys):
    firm_id, _ = firm
    name = audit.one(conn, "select name from firm where id = %s", (firm_id,))["name"]
    args = ["import-qbd", str(exports), "--firm", name, "--book", "Sample Clinic"]
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "Opening balances: 2025-12-31 trial balance." in out and "2026-01-31: ties (7 accounts)" in out
    assert "Dry run: nothing was saved." in out and "Landlord" not in out
    assert _book_count(conn, firm_id) == 0
    assert cli.main(args + ["--write"]) == 0 and "Saved: book 'Sample Clinic'." in capsys.readouterr().out
    assert _book_count(conn, firm_id) == 1
    assert cli.main(["import-qbd", str(exports), "--firm", "No Such Firm", "--book", "X"]) == 1
    assert "There is no firm called" in capsys.readouterr().out
    (exports / "Account Listing.xlsx").unlink()
    assert cli.main(args) == 2 and "No Account Listing" in capsys.readouterr().out


@pytest.mark.parametrize("case, covered, option", [
    ("no dates", 0, "--allow-unverified"),
    ("opening", 0, "--allow-unverified"),
    ("partial", 1, "--allow-unverified"),
    ("no journal", 0, "--opening-only"),
])
def test_incomplete_coverage_needs_an_explicit_choice(conn, firm, tmp_path, capsys, case, covered, option):
    _csv(tmp_path / "a.csv", accounts_rows())
    if case != "no journal":
        _csv(tmp_path / "j.csv", journal_rows([
            (1, "Deposit", "01/02/2026", None, None, [(CHECKING, 100, None), (FEES, None, 100)]),
            (2, "Deposit", "01/03/2026", None, None, [(CHECKING, 200, None), (FEES, None, 200)]),
        ]))
    if case != "no dates":
        _csv(tmp_path / "opening.csv", tb_rows("Jan 1, 26", [(CHECKING, 500, None), (EQUITY, None, 500)]))
    if case == "partial":
        _csv(tmp_path / "middle.csv", tb_rows("Jan 2, 26", [
            (CHECKING, 600, None), (EQUITY, None, 500), (FEES, None, 100)]))

    bundle, rep = qbdexport.read(tmp_path, "Sample Clinic")
    assert not rep["problems"]
    assert not qbdexport.load(conn, *firm, bundle, write=True)["saved"]
    assert not qbdexport.load(conn, *firm, bundle, write=True, allow_differences=True)["saved"]
    name = audit.one(conn, "select name from firm where id = %s", (firm[0],))["name"]
    args = ["import-qbd", str(tmp_path), "--firm", name, "--book", "Sample Clinic"]
    other = "--opening-only" if option == "--allow-unverified" else "--allow-unverified"
    for flags in ([], ["--write"], ["--write", other]):
        assert cli.main(args + flags) == 1
        out = capsys.readouterr().out
        assert option in out and "Saved: book" not in out
        if case == "no journal":
            assert "Opening balances only" in out and "2026-01-01" in out
        else:
            assert "Unverified" in out and f"{covered} of 2" in out and "2026-01-03" in out
            if case == "partial":
                assert "2026-01-02: ties" in out
        assert _book_count(conn, firm[0]) == 0

    assert cli.main(args + [option]) == 0
    assert _book_count(conn, firm[0]) == 0
    assert cli.main(args + ["--write", option]) == 0
    out = capsys.readouterr().out
    assert "Saved: book" in out and ("Opening balances only" if case == "no journal" else "Unverified") in out
    assert _book_count(conn, firm[0]) == 1
    counts = dict(conn.execute("""select kind, count(*) from entry where book_id in
        (select id from book where firm_id = %s) group by kind""", (firm[0],)).fetchall())
    assert counts.get("opening", 0) == int(case != "no dates")
    assert counts.get("deposit", 0) == (0 if case == "no journal" else 2)


def test_closing_date_is_inclusive_and_an_opt_in_never_excuses_a_mismatch(conn, firm, exports, capsys):
    _xlsx(exports / "tb b.xlsx", tb_rows("Jan 20, 26", TB_2026))
    bundle, rep = qbdexport.read(exports, "Sample Clinic")
    assert not rep["problems"]
    bundle["entries"].reverse()  # date coverage must be independent of input order
    dry = qbdexport.load(conn, *firm, bundle)
    assert dry["coverage"]["verified"] and dry["coverage"]["covered"] == 3
    assert not dry["saved"]
    name = audit.one(conn, "select name from firm where id = %s", (firm[0],))["name"]
    args = ["import-qbd", str(exports), "--firm", name, "--book", "Sample Clinic", "--write"]
    assert cli.main(args + ["--opening-only"]) == 1
    assert _book_count(conn, firm[0]) == 0

    wrong = [(n, (d + 1) if n == CHECKING else d, (c + 1) if n == FEES else c) for n, d, c in TB_2026]
    _xlsx(exports / "tb b.xlsx", tb_rows("Jan 20, 26", wrong))
    capsys.readouterr()
    assert cli.main(args + ["--allow-unverified"]) == 1
    out = capsys.readouterr().out
    assert "2026-01-20: 2 account(s) differ" in out and "Not saved" in out and "Verified" not in out
    assert _book_count(conn, firm[0]) == 0

    _xlsx(exports / "tb b.xlsx", tb_rows("Jan 20, 26", TB_2026))
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "Verified" in out and "3 of 3" in out and "2026-01-20" in out
    assert _book_count(conn, firm[0]) == 1


def test_zero_transactions_cannot_stand_in_for_journal_activity(conn, firm, tmp_path):
    _csv(tmp_path / "a.csv", accounts_rows())
    _csv(tmp_path / "j.csv", journal_rows([
        (1, "Deposit", "01/02/2026", None, None, [(CHECKING, 0, None), (FEES, None, 0)]),
    ]))
    _csv(tmp_path / "t.csv", tb_rows("Jan 31, 26", [(CHECKING, 500, None), (EQUITY, None, 500)]))
    bundle, rep = qbdexport.read(tmp_path, "Sample Clinic")
    assert not rep["problems"] and rep["opening"] == "2026-01-31"
    refused = qbdexport.load(conn, *firm, bundle, write=True, allow_unverified=True)
    assert not refused["saved"] and not refused["coverage"]["verified"]
    assert refused["coverage"]["transactions"] == 0
    done = qbdexport.load(conn, *firm, bundle, write=True, opening_only=True)
    assert done["saved"] and done["load"]["opening"] == 1 and not done["coverage"]["verified"]

    # On replay the existing opening entry stays in place, so changed balances must fail.
    _csv(tmp_path / "t.csv", tb_rows("Jan 31, 26", [(CHECKING, 600, None), (EQUITY, None, 600)]))
    changed, _ = qbdexport.read(tmp_path, "Sample Clinic")
    replay = qbdexport.load(conn, *firm, changed, write=True, opening_only=True)
    assert not replay["saved"] and replay["tie_out"][0]["differences"]


def test_unchecked_tail_and_differences_need_separate_consent(conn, firm, tmp_path, capsys):
    _csv(tmp_path / "a.csv", accounts_rows())
    _csv(tmp_path / "j.csv", journal_rows([
        (1, "Deposit", "01/02/2026", None, None, [(CHECKING, 100, None), (FEES, None, 100)]),
        (2, "Deposit", "01/03/2026", None, None, [(CHECKING, 200, None), (FEES, None, 200)]),
    ]))
    _csv(tmp_path / "middle.csv", tb_rows("Jan 2, 26", [(CHECKING, 101, None), (FEES, None, 101)]))
    name = audit.one(conn, "select name from firm where id = %s", (firm[0],))["name"]
    args = ["import-qbd", str(tmp_path), "--firm", name, "--book", "Sample Clinic"]
    both = ["--allow-unverified", "--allow-differences"]
    for flags in ([], both[:1], both[1:]):
        assert cli.main(args + ["--write", *flags]) == 1
        assert "Not saved" in capsys.readouterr().out
        assert _book_count(conn, firm[0]) == 0

    # A mismatch always returns 1, even if the user explicitly saves the differences.
    assert cli.main(args + both) == 1
    assert "Dry run" in capsys.readouterr().out
    assert _book_count(conn, firm[0]) == 0
    assert cli.main(args + ["--write", *both]) == 1
    out = capsys.readouterr().out
    assert "Unverified" in out and "1 of 2" in out
    assert "Saved: book" in out and "does NOT tie out" in out
    assert _book_count(conn, firm[0]) == 1


@pytest.mark.parametrize("ext, save", [("csv", _csv), ("xlsx", _xlsx)])
def test_trial_balance_checks_both_columns_before_netting(tmp_path, ext, save):
    _csv(tmp_path / "accounts.csv", accounts_rows())
    path = tmp_path / f"closing.{ext}"
    # Two lines on opposite sides for one account. The net balance is only 500.
    rows = tb_rows("Jan 31, 26", [(CHECKING, 925, None), (CHECKING, None, 425), (EQUITY, None, 500)])
    save(path, rows)
    bundle, report = qbdexport.read(tmp_path, "Sample")
    assert not report["problems"]
    assert bundle["expected"]["2026-01-31"] == {"Operating Checking": 50000, "Owner Equity": -50000}

    # The same net balance with 425 missing from each column must not pass.
    rows[2][2] = 500
    del rows[3]
    save(path, rows)
    _, report = qbdexport.read(tmp_path, "Sample")
    for side in ("Debit", "Credit"):
        assert any(path.name in msg and side in msg and "$500.00" in msg and "$925.00" in msg
                   and "$425.00" in msg for msg in report["problems"])


@pytest.mark.parametrize("side, column, amount", [("Debit", 2, "499.99"), ("Credit", 4, "500.01")])
def test_trial_balance_identifies_the_incorrect_column(tmp_path, side, column, amount):
    path = tmp_path / "opening.csv"
    rows = tb_rows("Jan 1, 26", [(CHECKING, 500, None), (EQUITY, None, 500)])
    rows[-1][column] = amount
    _, _, problems = qbdexport.read_trial_balance(rows, path)
    assert any("TOTAL row's debits and credits differ" in msg for msg in problems)
    differences = [msg for msg in problems if "$0.01" in msg]
    assert len(differences) == 1 and side in differences[0] and path.name in differences[0]


def test_trial_balance_rejects_amounts_without_an_account(tmp_path):
    rows = tb_rows("Jan 1, 26", [(CHECKING, 500, None), (EQUITY, None, 500)])
    rows.insert(-1, [None, None, 2, None, 2])
    _, _, problems = qbdexport.read_trial_balance(rows, tmp_path / "missing.csv")
    assert any("missing.csv row 5" in msg and "account" in msg for msg in problems)


def test_second_total_cannot_hide_an_inconsistent_trial_balance(tmp_path):
    rows = tb_rows("Jan 1, 26", [(CHECKING, 500, None), (EQUITY, None, 500)])
    rows.insert(-1, ["TOTAL", None, 925, None, 925])
    _, _, problems = qbdexport.read_trial_balance(rows, tmp_path / "duplicate.csv")
    assert any("duplicate.csv" in msg and "more than one TOTAL" in msg for msg in problems)


def test_invalid_trial_balance_cannot_be_exported_or_overridden(tmp_path, monkeypatch, capsys):
    _csv(tmp_path / "accounts.csv", accounts_rows())
    rows = tb_rows("Jan 1, 26", [(CHECKING, 500, None), (EQUITY, None, 500)])
    rows[-1][2] = rows[-1][4] = 925
    _csv(tmp_path / "opening.csv", rows)
    out = tmp_path / "bundle.json"
    out.write_text("previous export", encoding="utf-8")
    monkeypatch.setattr(cli.db, "connect", lambda: pytest.fail("invalid report reached the database"))
    args = ["import-qbd", str(tmp_path), "--firm", "Test", "--book", "Sample", "--bundle-out", str(out)]
    for flags in ([], ["--write", "--opening-only", "--allow-differences"]):
        assert cli.main(args + flags) == 2
        assert "opening.csv" in capsys.readouterr().out
        assert out.read_text(encoding="utf-8") == "previous export"
