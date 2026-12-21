"""Importing a book from a source-neutral bundle, and tying it out. Made-up data."""
import copy

import pytest

from ledger import audit, importer, reports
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


def test_bad_bundle_writes_nothing(conn, firm):
    firm_id, actor = firm
    b = copy.deepcopy(BUNDLE)
    b["book"]["source"] = "qbd:test-clinic-3"
    b["entries"][0]["lines"][1]["amount_cents"] = -299_999
    with pytest.raises(CommandError, match="does not balance"):
        importer.load(conn, firm_id, actor, b)
    assert conn.execute("select count(*) from book where source = 'qbd:test-clinic-3'").fetchone()[0] == 0
