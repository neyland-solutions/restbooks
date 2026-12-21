"""QuickBooks Online extractor: API responses in QuickBooks' own JSON shape -> bundle -> import ties out.
Made-up company. No network: a fake opener stands in for Intuit."""
import io
import json
import urllib.parse
from datetime import date

import pytest

from ledger import importer, qbo


def col(title, key=None):
    c = {"ColTitle": title, "ColType": "String"}
    if key:
        c["MetaData"] = [{"Name": "ColKey", "Value": key}]
    return c


def cell(value="", ident=None):
    return {"value": value, **({"id": ident} if ident else {})}


ACCOUNTS = [
    {"Id": "1", "Name": "Checking", "FullyQualifiedName": "Checking", "AccountType": "Bank", "AcctNum": "1000", "Active": True},
    {"Id": "2", "Name": "Patient Revenue", "FullyQualifiedName": "Patient Revenue", "AccountType": "Income", "Active": True},
    {"Id": "3", "Name": "Rent", "FullyQualifiedName": "Rent", "AccountType": "Expense", "Active": True},
    {"Id": "5", "Name": "Office", "FullyQualifiedName": "Office", "AccountType": "Expense", "Active": True},
    {"Id": "4", "Name": "Supplies", "FullyQualifiedName": "Office:Supplies", "AccountType": "Expense", "Active": True},
    {"Id": "6", "Name": "Retained Earnings", "FullyQualifiedName": "Retained Earnings", "AccountType": "Equity",
     "AccountSubType": "RetainedEarnings", "Active": True},
    {"Id": "7", "Name": "Owner Capital", "FullyQualifiedName": "Owner Capital", "AccountType": "Equity", "Active": True},
    {"Id": "8", "Name": "Old Card", "FullyQualifiedName": "Old Card", "AccountType": "Credit Card", "Active": False},
]
QUERIES = {
    "CompanyInfo": [{"CompanyName": "Made Up Clinic", "LegalName": "Made Up Clinic PLLC", "FiscalYearStartMonth": "January"}],
    "Account": ACCOUNTS,
    "Class": [{"Id": "1", "Name": "North", "FullyQualifiedName": "North"},
              {"Id": "2", "Name": "Lab", "FullyQualifiedName": "North:Lab"}],
    "Vendor": [{"Id": "10", "DisplayName": "Landlord LLC", "Vendor1099": True}],
    "Customer": [{"Id": "10", "DisplayName": "Sam Patient", "FullyQualifiedName": "Sam Patient"}],
    "Employee": [{"Id": "20", "DisplayName": "Staff Person"}],
}


def tb(rows):
    """Trial Balance as QuickBooks returns it: titles only, a Summary for the total."""
    return {"Columns": {"Column": [{"ColTitle": "", "ColType": "Account"}, {"ColTitle": "Debit", "ColType": "Money"},
                                   {"ColTitle": "Credit", "ColType": "Money"}]},
            "Rows": {"Row": [{"type": "Data", "ColData": [cell(name, ident), cell(d), cell(c)]} for name, ident, d, c in rows]
                     + [{"type": "Section", "Summary": {"ColData": [cell("TOTAL"), cell("x"), cell("x")]}}]}}


TB = {
    ("2025-01-01", "2025-12-31"): tb([("Checking", "1", "10,000.00", ""), ("Patient Revenue", "2", "", "6,000.00"),
                                      ("Rent", "3", "2,000.00", ""), ("Retained Earnings", "6", "", "1,000.00"),
                                      ("Owner Capital", "7", "", "5,000.00")]),
    ("2026-01-01", "2026-01-31"): tb([("Checking", "1", "11,400.00", ""), ("Patient Revenue", "2", "", "3,000.00"),
                                      ("Rent", "3", "1,500.00", ""), ("Office:Supplies", "4", "100.00", ""),
                                      ("Retained Earnings", "6", "", "5,000.00"), ("Owner Capital", "7", "", "5,000.00")]),
    ("2026-01-01", "2026-02-28"): tb([("Checking", "1", "11,400.00", ""), ("Patient Revenue", "2", "", "3,000.00"),
                                      ("Rent", "3", "1,500.00", ""), ("Office:Supplies", "4", "150.00", ""),
                                      ("Old Card", "8", "", "50.00"),
                                      ("Retained Earnings", "6", "", "5,000.00"), ("Owner Capital", "7", "", "5,000.00")]),
}

JCOLS = [col("Date", "tx_date"), col("Transaction Type", "txn_type"), col("Num", "doc_num"), col("Name", "name"),
         col("Memo/Description", "memo"), col("Account", "account_name"), col("Class", "klass_name"),
         col("Debit", "debt_amt"), col("Credit", "credit_amt")]


def txn(lines):
    """One transaction as a section: the first row carries date, type (with id), number and name."""
    return {"type": "Section", "Rows": {"Row": [{"type": "Data", "ColData": ln} for ln in lines]},
            "Summary": {"ColData": [cell()] * 7 + [cell("x"), cell("x")]}}


def row(dt="", typ=("", None), num="", name=("", None), memo="", acct=("", None), klass=("", None), d="", c=""):
    return [cell(dt), cell(*typ), cell(num), cell(*name), cell(memo), cell(*acct), cell(*klass), cell(d), cell(c)]


JOURNAL = {
    "2026-01": [
        txn([row("2026-01-05", ("Deposit", "101"), name=("Sam Patient", "10"), acct=("Checking", "1"), d="3,000.00"),
             row("0-00-00", ("", "101"), acct=("Patient Revenue", "2"), klass=("North:Lab", "2"), c="3,000.00")]),
        txn([row("2026-01-10", ("Check", "55"), "1001", ("Landlord LLC", "10"), acct=("Checking", "1"), c="1,500.00"),
             row(memo="January rent", acct=("Rent", "3"), klass=("North", None), d="1,500.00")]),
        txn([row("2026-01-31", ("Journal Entry", "7"), "JE-1", acct=("Office:Supplies", None), d="100.00"),
             row(acct=("Checking", "1"), c="100.00")]),
    ],
    "2026-02": [
        txn([row("2026-02-03", ("Credit Card Expense", "56"), acct=("Supplies", None), d="50.00"),
             row(acct=("Old Card", "8"), c="50.00")]),
    ],
}


class FakeIntuit:
    """Answers the token endpoint and the API the way Intuit does, and counts what it was asked."""

    def __init__(self, jcols=None):
        self.refreshes, self.api = 0, 0
        self.jcols = jcols or JCOLS

    def __call__(self, req):
        url = req.full_url
        if url == qbo.TOKEN_URL:
            self.refreshes += 1
            return io.BytesIO(json.dumps({"access_token": "a", "refresh_token": f"r{self.refreshes}"}).encode())
        assert req.headers["Authorization"] == "Bearer a"
        self.api += 1
        u = urllib.parse.urlparse(url)
        q = dict(urllib.parse.parse_qsl(u.query))
        assert q["minorversion"] == qbo.MINOR_VERSION
        if u.path.endswith("/preferences"):
            body = {"Preferences": {"AccountingInfoPrefs": {"ClassTrackingPerTxnLine": True}}}
        elif u.path.endswith("/query"):
            entity = q["query"].split()[3]
            body = {"QueryResponse": {entity: QUERIES[entity]}}
        elif u.path.endswith("/reports/TrialBalance"):
            body = TB[(q["start_date"], q["end_date"])]
        else:
            assert u.path.endswith("/reports/JournalReport") and q["columns"] == qbo.JOURNAL_COLUMNS
            body = {"Columns": {"Column": self.jcols}, "Rows": {"Row": JOURNAL.get(q["start_date"][:7], [])}}
        return io.BytesIO(json.dumps(body).encode())


@pytest.fixture
def keys(tmp_path, monkeypatch):
    monkeypatch.setenv("QBO_CLIENT_ID", "id")
    monkeypatch.setenv("QBO_CLIENT_SECRET", "secret")
    monkeypatch.setenv("QBO_TOKEN_DIR", str(tmp_path / "tokens"))
    p = qbo.token_path("123")
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"refresh_token": "r0"}))
    return p


def test_extract_imports_and_ties_out(conn, firm, keys, tmp_path):
    fake = FakeIntuit()
    src = qbo.Source("123", raw_dir=tmp_path / "raw", opener=fake)
    bundle, checks = qbo.extract(src, 2026, today=date(2026, 3, 10))
    assert checks["ok"], checks
    assert fake.refreshes == 1 and json.loads(keys.read_text())["refresh_token"] == "r1"   # rotated token kept
    assert checks["entries"] == 4 and checks["tieout_dates"] == ["2026-01-31", "2026-02-28"]
    assert checks["opening_accounts"] == 5 and checks["opening_off_by_cents"] == 0
    by_src = {e["source"]: e for e in bundle["entries"]}
    assert set(by_src) == {"qbo:Deposit:101", "qbo:Purchase:55", "qbo:JournalEntry:7", "qbo:Purchase:56"}
    chk = by_src["qbo:Purchase:55"]
    assert chk["kind"] == "check" and chk["doc_number"] == "1001" and chk["contact"] == "Vendor:10"
    assert by_src["qbo:Deposit:101"]["contact"] == "Customer:10"              # same id in two lists, settled by name
    assert [ln["class"] for ln in chk["lines"]] == [None, "1"]               # class by name when the report has no id
    assert by_src["qbo:Purchase:56"]["lines"][0]["account"] == "4"           # sub-account by its own name
    assert by_src["qbo:Purchase:56"]["kind"] == "expense"
    assert [c["vendor_1099"] for c in bundle["contacts"]] == [True, False, False]

    firm_id, actor = firm
    r = importer.load(conn, firm_id, actor, bundle)
    assert r["posted"] == 4 and r["opening"] == 1
    assert [t["differences"] for t in importer.tie_out(conn, firm_id, r["book_id"], bundle["expected"])] == [[], []]
    assert importer.load(conn, firm_id, actor, bundle).get("posted", 0) == 0

    # the saved responses replay offline to the same bundle, without Intuit
    again, checks2 = qbo.extract(qbo.Source("123", raw_dir=tmp_path / "raw", offline=True, opener=None), 2026,
                                 today=date(2026, 3, 10))
    assert again == bundle and checks2["api_calls"] == 0


def test_refusals(tmp_path, monkeypatch, keys):
    monkeypatch.delenv("QBO_CLIENT_ID")
    with pytest.raises(qbo.QBOError, match="QBO_CLIENT_ID"):
        qbo.Source("123", opener=FakeIntuit()).get("query", {"query": "select * from Account"})
    monkeypatch.setenv("QBO_CLIENT_ID", "id")
    with pytest.raises(qbo.QBOError, match="qbo-connect"):
        qbo.Source("999", opener=FakeIntuit()).get("query", {"query": "select * from Account"})
    with pytest.raises(qbo.QBOError, match="--raw"):
        qbo.Source("123", offline=True)
    with pytest.raises(qbo.QBOError, match="no response"):
        qbo.Source("123", raw_dir=tmp_path / "empty", offline=True).get("query", {"query": "select * from Account"})


def test_unmatched_account_is_flagged(keys, tmp_path, monkeypatch):
    monkeypatch.setitem(JOURNAL, "2026-02", [txn([row("2026-02-03", ("Check", "57"), acct=("Nowhere", None), d="5.00"),
                                                  row(acct=("Checking", "1"), c="5.00")])])
    _, checks = qbo.extract(qbo.Source("123", opener=FakeIntuit()), 2026, today=date(2026, 3, 10))
    assert not checks["ok"] and checks["account_rows_not_matched"] == 1 and checks["lines_without_account"] == 1


def test_classes_missing_is_flagged(keys):
    """A book that tracks classes, and a Journal report without the class column: the bundle would lose classes."""
    no_class = [c for c in JCOLS if c["MetaData"][0]["Value"] != "klass_name"]
    fake = FakeIntuit(jcols=no_class)
    orig = {k: [dict(t) for t in v] for k, v in JOURNAL.items()}
    for v in JOURNAL.values():
        for t in v:
            t["Rows"] = {"Row": [{"type": "Data", "ColData": r["ColData"][:6] + r["ColData"][7:]} for r in t["Rows"]["Row"]]}
    try:
        _, checks = qbo.extract(qbo.Source("123", opener=fake), 2026, today=date(2026, 3, 10))
    finally:
        JOURNAL.update(orig)
    assert checks["book_tracks_classes"] and checks["classes_missing"] and not checks["ok"]
    assert checks["unbalanced"] == 0 and checks["account_rows_not_matched"] == 0
