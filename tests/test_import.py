"""Importing a book from a source-neutral bundle, and tying it out. Made-up data."""
import copy
import json

import pytest

from ledger import __main__ as cli
from ledger import audit, commands as cmd, importer, reports
from ledger.errors import CommandError

BUNDLE = {
    "book": {"name": "Imported Clinic PLC", "fiscal_year_start_month": 1, "source": "qbd:test-clinic"},
    "accounts": [
        {"ref": "A1", "full_name": "Operating Checking", "type": "Bank", "number": "1000", "label": "1000"},
        {"ref": "A2", "full_name": "Payroll", "type": "Expense", "label": "Payroll"},
        {"ref": "A3", "full_name": "Payroll:Staff Wages", "type": "Expense", "label": "Payroll:Staff Wages"},
        {"ref": "A4", "full_name": "Patient Revenue", "type": "Income", "label": "Revenue"},
        {"ref": "A5", "full_name": "Retained Earnings", "type": "Equity", "retained_earnings": True, "label": "RE"},
        {"ref": "A6", "full_name": "Member Capital", "type": "Equity", "label": "Capital"},
        {"ref": "A7", "full_name": "Old Savings", "type": "Bank", "active": False, "label": "Old Savings"},
        {"ref": "A8", "full_name": "Estimates", "type": "NonPosting", "label": "Estimates"},
    ],
    "classes": [{"ref": "C1", "full_name": "Clinic"}, {"ref": "C2", "full_name": "Clinic:Lab"}],
    "contacts": [{"ref": "V1", "name": "Lab Supply Co", "kind": "vendor", "vendor_1099": True},
                 {"ref": "E1", "name": "Staff Member", "kind": "employee"}],
    "opening": {"date": "2025-12-31", "lines": [
        {"account": "A1", "amount_cents": 1_000_000}, {"account": "A7", "amount_cents": 50_000},
        {"account": "A4", "amount_cents": -600_000}, {"account": "A3", "amount_cents": 200_000},
        {"account": "A5", "amount_cents": -150_000}, {"account": "A6", "amount_cents": -500_000}]},
    "entries": [
        {"source": "qbd:Deposit:1", "date": "2026-01-05", "kind": "deposit", "lines": [
            {"account": "A1", "amount_cents": 300_000}, {"account": "A4", "amount_cents": -300_000, "class": "C2"}]},
        {"source": "qbd:Paycheck:2", "date": "2026-01-15", "kind": "payroll", "contact": "E1", "lines": [
            {"account": "A3", "amount_cents": 120_000, "class": "C1"}, {"account": "A1", "amount_cents": -120_000}]},
        {"source": "qbd:Check:3", "date": "2026-02-02", "kind": "check", "doc_number": "1001", "contact": "V1", "lines": [
            {"account": "A7", "amount_cents": -50_000}, {"account": "A1", "amount_cents": 50_000}, {"account": "A3", "amount_cents": 0}]},
        {"source": "qbd:Check:4", "date": "2026-02-03", "kind": "check", "lines": [
            {"account": "A1", "amount_cents": 0}, {"account": "A3", "amount_cents": 0}]},
    ],
    "expected": {
        "2026-01-31": {"A1": 1_180_000, "A7": 50_000, "A4": -300_000, "A3": 120_000, "A5": -550_000, "A6": -500_000},
        "2026-02-28": {"A1": 1_230_000, "A4": -300_000, "A3": 120_000, "A5": -550_000, "A6": -500_000},
    },
}


def test_import_ties_out_and_reruns_cleanly(conn, firm):
    firm_id, actor = firm
    r = importer.load(conn, firm_id, actor, BUNDLE)
    assert r["posted"] == 3 and r["opening"] == 1 and r["skipped: under two non-zero lines"] == 1
    assert r["accounts_skipped"] == ["Estimates"]
    ties = importer.tie_out(conn, firm_id, r["book_id"], BUNDLE["expected"])
    assert [t["differences"] for t in ties] == [[], []]
    # 2025 P&L landed in Retained Earnings: 150,000 + 600,000 - 200,000
    re = audit.one(conn, "select id from account where book_id = %s and retained_earnings", (r["book_id"],))["id"]
    assert reports.balances(conn, r["book_id"], reports.date(2026, 1, 1))[re] == -550_000
    # sub-accounts, inactive accounts and classes came across
    names = {x["account"] for x in reports.trial_balance(conn, firm_id, r["book_id"], "2026-01-31")["rows"]}
    assert "Payroll:Staff Wages" in names and "Old Savings" in names
    assert not audit.one(conn, "select active from account where book_id = %s and source_ref = 'A7'", (r["book_id"],))["active"]
    by_class = reports.profit_loss(conn, firm_id, r["book_id"], "2026-01-01", "2026-01-31", by="class")
    assert by_class["columns"] == ["Clinic", "Lab", "Total"]
    # running it again posts nothing new
    again = importer.load(conn, firm_id, actor, BUNDLE)
    assert again["book_id"] == r["book_id"] and again.get("posted", 0) == 0 and again["already posted"] == 3


def test_tie_out_reports_differences(conn, firm):
    firm_id, actor = firm
    b = copy.deepcopy(BUNDLE)
    b["book"]["source"] = "qbd:test-clinic-2"
    b["expected"]["2026-01-31"]["A1"] += 1
    r = importer.load(conn, firm_id, actor, b)
    jan = importer.tie_out(conn, firm_id, r["book_id"], b["expected"], {"A1": "1000"})[0]
    assert jan["differences"] == [{"account": "1000", "ours_cents": 1_180_000, "theirs_cents": 1_180_001, "diff_cents": -1}]


def _run_bundle(command, data, name, tmp_path, capsys):
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    status = cli.main([command, str(path), "--firm", name])
    return status, capsys.readouterr().out


@pytest.mark.parametrize("missing", [True, False])
def test_no_comparison_dates(conn, firm, tmp_path, capsys, missing):
    data = copy.deepcopy(BUNDLE)
    if missing:
        del data["expected"]
    else:
        data["expected"] = {}
    name = conn.execute("select name from firm where id=%s", (firm[0],)).fetchone()[0]
    status, message = _run_bundle("import", data, name, tmp_path, capsys)
    assert status == 2 and "Import saved" in message and "Unverified" in message and "0 dates" in message
    assert importer.load(conn, *firm, data)["already posted"] == 3
    for target in (name, name + " unknown"):
        status, message = _run_bundle("tieout", data, target, tmp_path, capsys)
        assert status == 2 and "Unverified" in message and "0 dates" in message and "saved" not in message
    assert not conn.execute("select id from firm where name=%s", (name + " unknown",)).fetchone()


def test_comparison_counts_dates_including_zero_balances(conn, firm, tmp_path, capsys):
    data = copy.deepcopy(BUNDLE)
    name = conn.execute("select name from firm where id=%s", (firm[0],)).fetchone()[0]
    status, message = _run_bundle("import", data, name, tmp_path, capsys)
    assert status == 0 and "Dates compared: 2. Matched: 2." in message
    data["expected"]["2026-01-31"]["A1"] -= 1
    status, message = _run_bundle("tieout", data, name, tmp_path, capsys)
    assert status == 1 and "Dates compared: 2. Matched: 1." in message and "0.01" in message
    data["expected"] = {"2025-12-30": {}}  # before the opening
    status, message = _run_bundle("tieout", data, name, tmp_path, capsys)
    assert status == 0 and "Dates compared: 1. Matched: 1." in message
    data["expected"] = {"2026-01-31": {}}
    status, message = _run_bundle("tieout", data, name, tmp_path, capsys)
    assert status == 1 and "Dates compared: 1. Matched: 0." in message


@pytest.mark.parametrize("expected", [None, [], {"2026-01-31": None}])
def test_invalid_comparison_map_stops_before_import(conn, firm, tmp_path, capsys, expected):
    name = "Invalid " + str(firm[0])
    status, message = _run_bundle("import", dict(BUNDLE, expected=expected), name, tmp_path, capsys)
    assert status == 2 and "expected" in message and "Nothing saved" in message
    assert not conn.execute("select id from firm where name=%s", (name,)).fetchone()


@pytest.mark.parametrize("field, location", [
    ("parent", "parent"), ("class", "Entry 1, line 2"), ("line", "Entry 1, line 2"),
    ("header", "Entry 2"), ("opening", "Opening, line 1"),
])
def test_unresolved_reference_rolls_back_then_retries(conn, firm, field, location):
    data = copy.deepcopy(BUNDLE)
    data["entries"][0]["lines"][1]["contact"] = "V1"
    bad = copy.deepcopy(data)
    target, key = {
        "parent": (bad["classes"][1], "full_name"),
        "class": (bad["entries"][0]["lines"][1], "class"),
        "line": (bad["entries"][0]["lines"][1], "contact"),
        "header": (bad["entries"][1], "contact"),
        "opening": (bad["opening"]["lines"][0], "class"),
    }[field]
    target[key] = "Private:Lab" if field == "parent" else "Private"
    with pytest.raises(CommandError, match=location) as error:
        importer.load(conn, *firm, bad)
    assert "Private" not in str(error.value)
    assert not conn.execute("select id from book where firm_id=%s", (firm[0],)).fetchone()
    result = importer.load(conn, *firm, data)
    book = result["book_id"]
    assert result["opening"] == 1 and result["posted"] == 3
    assert importer.load(conn, *firm, data)["already posted"] == 3
    assert conn.execute("select v.source_ref, c.source_ref, p.source_ref from entry e "
                        "join line l on l.entry_id=e.id join contact v on v.id=l.contact_id "
                        "join class c on c.id=l.class_id join class p on p.id=c.parent_id "
                        "where e.book_id=%s and e.source='qbd:Deposit:1'", (book,)).fetchall() == [("V1", "C2", "C1")]
    assert conn.execute("select v.source_ref from entry e join contact v on v.id=e.contact_id "
                        "where e.book_id=%s and e.source='qbd:Paycheck:2'", (book,)).fetchall() == [("E1",)]
    assert [r["differences"] for r in importer.tie_out(conn, firm[0], book, data["expected"])] == [[], []]


def test_import_uses_prior_references_and_full_parent_path(conn, firm):
    seed = copy.deepcopy(BUNDLE)
    seed["classes"] += [{"ref": "C3", "full_name": "Other"}, {"ref": "C4", "full_name": "Other:Lab"}]
    book = importer.load(conn, *firm, dict(seed, entries=[]))["book_id"]
    cmd.add_class(conn, firm[0], book, firm[1], "Local")
    data = {"book": seed["book"], "entries": seed["entries"],
            "classes": [{"ref": "C5", "full_name": "Clinic:Lab:Bench"}]}
    data["entries"][0]["lines"][1].update({"contact": "V1", "class": "C5"})
    for path in ("Lab:Bench", "Local:Bench"):
        with pytest.raises(CommandError, match="parent"):
            importer.load(conn, *firm, dict(data, classes=[{"ref": "C5", "full_name": path}]))
    assert importer.load(conn, *firm, data)["posted"] == 3
    assert conn.execute("select p.source_ref, v.source_ref from entry e join line l on l.entry_id=e.id "
                        "join class c on c.id=l.class_id join class p on p.id=c.parent_id "
                        "join contact v on v.id=l.contact_id where e.book_id=%s and c.source_ref='C5'",
                        (book,)).fetchall() == [("C2", "V1")]


@pytest.mark.parametrize("ref", ["", False, 0, [], "unknown"])
def test_bad_class_cannot_fall_back_to_account_default(conn, firm, ref):
    book = importer.load(conn, *firm, dict(BUNDLE, entries=[]))["book_id"]
    cmd.update_account(conn, firm[0], book, firm[1], "Patient Revenue", default_class="Clinic")
    data = copy.deepcopy(BUNDLE)
    line = data["entries"][0]["lines"][1]
    line["class"] = ref
    with pytest.raises(CommandError, match="class"):
        importer.load(conn, *firm, data)
    line.update({"class": None, "contact": None})
    importer.load(conn, *firm, data)
    assert conn.execute("select c.source_ref, l.contact_id from line l join class c on c.id=l.class_id "
                        "where c.book_id=%s and l.amount_cents=-300000", (book,)).fetchall() == [("C1", None)]


def test_new_class_rejects_conflicting_parent_reference(conn, firm):
    seed = dict(BUNDLE, classes=[{"ref": "A", "full_name": "North"}, {"ref": "B", "full_name": "South"}],
                entries=[])
    book = importer.load(conn, *firm, seed)["book_id"]
    data = {"book": seed["book"], "classes": [{"ref": "C", "full_name": "South:Bench"},
                                             {"ref": "A", "full_name": "South"}]}
    with pytest.raises(CommandError, match="parent"):
        importer.load(conn, *firm, data)
    assert not conn.execute("select id from class where book_id=%s and source_ref='C'", (book,)).fetchone()
    data["classes"][1]["ref"] = "B"
    importer.load(conn, *firm, data)
    assert conn.execute("select p.source_ref from class c join class p on p.id=c.parent_id "
                        "where c.book_id=%s and c.source_ref='C'", (book,)).fetchall() == [("B",)]


def test_skipped_lines_and_replay_do_not_rewrite_references(conn, firm):
    data = copy.deepcopy(BUNDLE)
    data["entries"][2]["lines"][2].update({"class": "unknown", "contact": "unknown"})
    book = importer.load(conn, *firm, data)["book_id"]
    data["entries"][0]["lines"][1]["class"] = "unknown"
    data["entries"][1]["contact"] = "unknown"
    assert importer.load(conn, *firm, data)["already posted"] == 3
    assert conn.execute("select c.source_ref from line l join class c on c.id=l.class_id "
                        "where c.book_id=%s and l.amount_cents=-300000", (book,)).fetchall() == [("C2",)]


def test_bad_bundle_writes_nothing(conn, firm):
    firm_id, actor = firm
    b = copy.deepcopy(BUNDLE)
    b["book"]["source"] = "qbd:test-clinic-3"
    b["entries"][0]["lines"][1]["amount_cents"] = -299_999
    with pytest.raises(CommandError, match="does not balance"):
        importer.load(conn, firm_id, actor, b)
    assert conn.execute("select count(*) from book where source = 'qbd:test-clinic-3'").fetchone()[0] == 0
