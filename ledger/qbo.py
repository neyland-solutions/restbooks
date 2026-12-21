"""Extract a QuickBooks Online company as an import bundle (see ledger/importer.py). Read-only.

    python -m ledger qbo-connect --realm <company id>          (once per company: stores its refresh token)
    python -m ledger extract-qbo --realm <company id> --year 2026 [--through 2026-11-30]
                                 --out <bundle.local.json> [--raw <dir>] [--offline]

What it reads, all through the QuickBooks Online Accounting API (v3), never writing:
  - CompanyInfo (name, fiscal year start), and every Account, Class, Vendor, Customer and Employee,
    inactive ones included
  - the Trial Balance the day before the fiscal year starts -> the opening entry
  - the Journal report, one month at a time -> one entry per transaction, source qbo:<Entity>:<Id>
  - the Trial Balance at every month end up to --through -> what the import must match

The Journal report is used instead of each transaction type's own API because it already gives
every posting line (invoices through their items, sales tax, bill payments...) the way QuickBooks
posts them, which is what has to tie out.

--raw saves every API response to a folder; --offline replays that folder without calling QuickBooks.
Both the bundle and the raw folder hold real client data: keep them outside the repo.

Secrets: QBO_CLIENT_ID and QBO_CLIENT_SECRET from the environment (an Intuit developer app), and one
refresh token per company in ~/.qb-clone/qbo/<realm>.json (or QBO_TOKEN_DIR), written by qbo-connect.
Intuit rotates refresh tokens; the newest one is saved back after each refresh. Nothing here prints
a token. QBO_ENV=sandbox points at Intuit's sandbox.
"""
import base64
import calendar
import getpass
import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

MINOR_VERSION = "75"
TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
API = {"production": "https://quickbooks.api.intuit.com", "sandbox": "https://sandbox-quickbooks.api.intuit.com"}
JOURNAL_COLUMNS = "tx_date,txn_type,doc_num,name,memo,account_name,klass_name,debt_amt,credit_amt"

# Journal report transaction types -> (API entity for the source id, our entry kind)
TXN = {
    "Check": ("Purchase", "check"), "Expense": ("Purchase", "expense"), "Cash Expense": ("Purchase", "expense"),
    "Credit Card Expense": ("Purchase", "expense"), "Credit Card Credit": ("Purchase", "expense"),
    "Bill Payment (Check)": ("BillPayment", "check"), "Bill Payment (Credit Card)": ("BillPayment", "card_payment"),
    "Deposit": ("Deposit", "deposit"), "Journal Entry": ("JournalEntry", "journal"), "Transfer": ("Transfer", "transfer"),
    "Credit Card Payment": ("Transfer", "card_payment"), "Payroll Check": ("Paycheck", "payroll"),
    "Paycheck": ("Paycheck", "payroll"), "Payroll Adjustment": ("Paycheck", "payroll"),
    "Tax Payment": ("TaxPayment", "check"), "Sales Tax Payment": ("SalesTaxPayment", "check"),
    "Invoice": ("Invoice", "import"), "Payment": ("Payment", "import"), "Sales Receipt": ("SalesReceipt", "deposit"),
    "Credit Memo": ("CreditMemo", "import"), "Refund": ("RefundReceipt", "import"), "Bill": ("Bill", "import"),
    "Vendor Credit": ("VendorCredit", "import"), "Inventory Qty Adjust": ("InventoryAdjustment", "journal"),
}


class QBOError(Exception):
    pass


def cents(s) -> int:
    s = (s or "").replace(",", "").strip()
    return int(Decimal(s) * 100) if s else 0


def _entity(txn_type: str) -> tuple[str, str]:
    if txn_type in TXN:
        return TXN[txn_type]
    return re.sub(r"[^A-Za-z]", "", txn_type) or "Unknown", "import"


# ---------------------------------------------------------------- talking to QuickBooks


def token_path(realm: str) -> Path:
    base = Path(os.environ.get("QBO_TOKEN_DIR") or Path.home() / ".qb-clone" / "qbo")
    return base / f"{realm}.json"


def connect(realm: str) -> str:
    """Store a company's refresh token, typed in hidden (e.g. from Intuit's OAuth 2.0 Playground)."""
    tok = getpass.getpass(f"Refresh token for company {realm} (hidden): ").strip()
    if not tok:
        raise QBOError("No token entered.")
    p = token_path(realm)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"refresh_token": tok}), encoding="utf-8")
    return str(p)


class Source:
    """GET against the API, or replay of saved responses. Every response can be saved to raw_dir."""

    def __init__(self, realm: str, *, raw_dir=None, offline=False, opener=None):
        self.realm, self.offline = realm, offline
        self.raw_dir = Path(raw_dir) if raw_dir else None
        if offline and not self.raw_dir:
            raise QBOError("--offline needs --raw, the folder a previous run saved.")
        self.base = API["sandbox" if os.environ.get("QBO_ENV") == "sandbox" else "production"]
        self._open = opener or urllib.request.urlopen
        self._access = None
        self.calls = 0

    def _key(self, path, params) -> Path:
        q = "&".join(f"{k}={v}" for k, v in sorted(params.items()) if k != "minorversion")
        digest = hashlib.sha1(f"{path}?{q}".encode()).hexdigest()[:16]
        what = params.get("query", "").split()[3] if path == "query" else path.split("/")[-1]
        return self.raw_dir / f"{what}-{params.get('end_date', '')}-{digest}.json".replace("--", "-")

    def _refresh(self):
        cid, secret = os.environ.get("QBO_CLIENT_ID"), os.environ.get("QBO_CLIENT_SECRET")
        if not (cid and secret):
            raise QBOError("QBO_CLIENT_ID and QBO_CLIENT_SECRET are not set (the Intuit developer app's keys).")
        p = token_path(self.realm)
        if not p.exists():
            raise QBOError(f"No refresh token for company {self.realm}: run python -m ledger qbo-connect --realm {self.realm}.")
        stored = json.loads(p.read_text(encoding="utf-8"))
        body = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": stored["refresh_token"]}).encode()
        auth = base64.b64encode(f"{cid}:{secret}".encode()).decode()
        req = urllib.request.Request(TOKEN_URL, data=body, method="POST", headers={
            "Authorization": f"Basic {auth}", "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded"})
        try:
            with self._open(req) as r:
                got = json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise QBOError(f"Intuit refused the refresh token ({e.code}); run qbo-connect again.") from None
        if got.get("refresh_token") and got["refresh_token"] != stored["refresh_token"]:
            p.write_text(json.dumps({"refresh_token": got["refresh_token"]}), encoding="utf-8")
        self._access = got["access_token"]

    def get(self, path: str, params: dict) -> dict:
        params = {**params, "minorversion": MINOR_VERSION}
        key = self._key(path, params) if self.raw_dir else None
        if self.offline:
            if not key.exists():
                raise QBOError(f"Offline, and the raw folder has no response for {path} {params}.")
            return json.loads(key.read_text(encoding="utf-8"))
        if self._access is None:
            self._refresh()
        url = f"{self.base}/v3/company/{self.realm}/{path}?{urllib.parse.urlencode(params)}"
        for attempt in (1, 2):
            req = urllib.request.Request(url, headers={"Authorization": f"Bearer {self._access}", "Accept": "application/json"})
            try:
                with self._open(req) as r:
                    data = json.loads(r.read())
                break
            except urllib.error.HTTPError as e:
                if e.code == 401 and attempt == 1:
                    self._refresh()
                    continue
                raise QBOError(f"QuickBooks answered {e.code} to {path}.") from None
        self.calls += 1
        if key:
            key.parent.mkdir(parents=True, exist_ok=True)
            key.write_text(json.dumps(data), encoding="utf-8")
        return data

    def query(self, entity: str, where: str = "") -> list[dict]:
        out, start = [], 1
        while True:
            sql = f"select * from {entity} {where} startposition {start} maxresults 1000".replace("  ", " ")
            page = self.get("query", {"query": sql}).get("QueryResponse", {}).get(entity, [])
            out += page
            if len(page) < 1000:
                return out
            start += 1000

    def report(self, name: str, **params) -> dict:
        return self.get(f"reports/{name}", params)


# ---------------------------------------------------------------- reading reports


TITLE_KEYS = {"date": "tx_date", "transaction type": "txn_type", "num": "doc_num", "no.": "doc_num", "name": "name",
              "memo/description": "memo", "memo": "memo", "description": "memo", "account": "account_name",
              "class": "klass_name", "debit": "debt_amt", "credit": "credit_amt"}


def _columns(rep: dict) -> list[str]:
    """Column keys in order: the ColKey metadata when present, else the key its title stands for,
    else the title, else the type (the Trial Balance gives only titles: Debit, Credit)."""
    keys = []
    for c in rep.get("Columns", {}).get("Column", []):
        meta = {m.get("Name"): m.get("Value") for m in c.get("MetaData", [])}
        title = (c.get("ColTitle") or "").strip()
        keys.append(meta.get("ColKey") or TITLE_KEYS.get(title.lower()) or title or c.get("ColType"))
    return keys


def _data_rows(rows: dict):
    """Every data row of a report, in order, through any nesting of sections."""
    for r in (rows or {}).get("Row", []):
        if "ColData" in r and r.get("type", "Data") == "Data":
            yield r["ColData"]
        if "Rows" in r:
            yield from _data_rows(r["Rows"])


def _cells(rep: dict):
    keys = _columns(rep)
    for cols in _data_rows(rep.get("Rows")):
        yield {k: (c.get("value") or "", c.get("id")) for k, c in zip(keys, cols)}


class Accounts:
    """A report's account cell -> account ref: by id when the report gives one, else by name."""

    def __init__(self, accts):
        self.ids = {a["ref"] for a in accts}
        self.by_name = {}
        leaf = defaultdict(list)
        for a in accts:
            self.by_name[a["full_name"]] = a["ref"]
            leaf[a["full_name"].split(":")[-1]].append(a["ref"])
            if a.get("number"):
                self.by_name.setdefault(f"{a['number']} {a['full_name']}", a["ref"])
        for name, refs in leaf.items():
            if len(refs) == 1:
                self.by_name.setdefault(name, refs[0])
        self.misses = Counter()

    def find(self, cell):
        value, ident = cell
        if ident and ident in self.ids:
            return ident
        ref = self.by_name.get(value.strip())
        if ref is None and value.strip():
            self.misses[value.strip()] += 1
        return ref


def trial_balance(src: Source, accounts: Accounts, start: date, end: date) -> dict:
    rep = src.report("TrialBalance", start_date=str(start), end_date=str(end), accounting_method="Accrual")
    keys = _columns(rep)
    if "debt_amt" not in keys or "credit_amt" not in keys:
        raise QBOError(f"The Trial Balance has no Debit and Credit columns: {keys}.")
    debit, credit = "debt_amt", "credit_amt"
    out = Counter()
    for row in _cells(rep):
        acct = row[keys[0]]
        if acct[0].strip().upper() == "TOTAL":
            continue
        ref = accounts.find(acct)
        if ref:
            out[ref] += cents(row[debit][0]) - cents(row[credit][0])
    return {k: v for k, v in out.items() if v}


def journal(src: Source, start: date, end: date):
    """Journal rows with the transaction's date, type, id, number and name carried down to every line."""
    rep = src.report("JournalReport", start_date=str(start), end_date=str(end), accounting_method="Accrual",
                     columns=JOURNAL_COLUMNS)
    keys = set(_columns(rep))
    journal.has_class = "klass_name" in keys
    need = {"tx_date", "txn_type", "account_name", "debt_amt", "credit_amt"}
    if not need <= keys:
        raise QBOError(f"The Journal report lacks columns {sorted(need - keys)}.")
    last = {}
    for row in _cells(rep):
        get = lambda k: row.get(k, ("", None))  # noqa: E731
        tid = get("txn_type")[1]
        prev = last.get("txn_type", ("", None))
        typ = get("txn_type")[0]
        if tid and (tid != prev[1] or (typ and typ != prev[0])):   # a new transaction (later lines repeat its id)
            last = {k: get(k) for k in ("tx_date", "txn_type", "doc_num", "name")}
        if not get("account_name")[0] and not get("debt_amt")[0] and not get("credit_amt")[0]:
            continue
        day = get("tx_date")[0]
        if day.startswith("0-00"):      # QuickBooks dates a transaction's later lines 0-00-00
            day = ""
        yield {"date": day or last.get("tx_date", ("", None))[0],
               "type": get("txn_type")[0] or last.get("txn_type", ("", None))[0],
               "id": get("txn_type")[1] or last.get("txn_type", ("", None))[1],
               "doc": get("doc_num")[0] or last.get("doc_num", ("", None))[0],
               "name": get("name") if get("name")[0] else last.get("name", ("", None)),
               "line_name": get("name"),
               "memo": get("memo")[0], "account": get("account_name"), "class": get("klass_name"),
               "amount": cents(get("debt_amt")[0]) - cents(get("credit_amt")[0])}


# ---------------------------------------------------------------- the bundle


def _month_ends(start: date, through: date):
    m = start
    while True:
        end = date(m.year, m.month, calendar.monthrange(m.year, m.month)[1])
        if end > through:
            return
        yield date(m.year, m.month, 1), end
        m = date(end.year + (end.month == 12), end.month % 12 + 1, 1)


def extract(src: Source, year: int, through: date | None = None, today: date | None = None) -> tuple[dict, dict]:
    """(bundle, checks). checks holds only counts and problems, safe to print."""
    info = src.query("CompanyInfo")[0]
    fy_month = list(calendar.month_name).index(info.get("FiscalYearStartMonth") or "January") or 1

    accts = []
    for i, a in enumerate(src.query("Account", "where Active in (true, false)"), 1):
        num = a.get("AcctNum") or None
        accts.append({"ref": a["Id"], "full_name": a.get("FullyQualifiedName") or a["Name"], "type": a.get("AccountType"),
                      "number": num, "active": a.get("Active", True),
                      "retained_earnings": a.get("AccountSubType") == "RetainedEarnings",
                      "label": num or f"{a.get('AccountType')} account #{i}"})
    classes = [{"ref": c["Id"], "full_name": c.get("FullyQualifiedName") or c["Name"]}
               for c in src.query("Class", "where Active in (true, false)")]
    contacts = []
    for entity, kind in (("Vendor", "vendor"), ("Customer", "customer"), ("Employee", "employee")):
        for c in src.query(entity, "where Active in (true, false)"):
            contacts.append({"ref": f"{entity}:{c['Id']}", "name": c.get("FullyQualifiedName") or c.get("DisplayName"),
                             "kind": kind, "vendor_1099": bool(c.get("Vendor1099")) and kind == "vendor"})
    by_id, by_name = defaultdict(list), defaultdict(list)
    for c in contacts:
        by_id[c["ref"].split(":", 1)[1]].append(c["ref"])
        by_name[c["name"]].append(c["ref"])

    def contact(cell):
        value, ident = cell or ("", None)
        refs = by_id.get(ident) or []
        if len(refs) > 1:  # the same id in two lists: settle it by name
            refs = [r for r in refs if r in by_name.get(value, [])]
        if not refs:
            refs = by_name.get(value, [])
        return refs[0] if len(refs) == 1 else None

    cls_ids = {c["ref"] for c in classes}
    cls_name = {c["full_name"]: c["ref"] for c in classes}
    cls_leaf = defaultdict(list)
    for c in classes:
        cls_leaf[c["full_name"].split(":")[-1]].append(c["ref"])
    class_misses = Counter()

    def klass(cell):
        value, ident = cell or ("", None)
        if ident and ident in cls_ids:
            return ident
        if not value:
            return None
        ref = cls_name.get(value) or (cls_leaf[value][0] if len(cls_leaf.get(value, [])) == 1 else None)
        if ref is None:
            class_misses[value] += 1
        return ref

    prefs = src.get("preferences", {}).get("Preferences", {}).get("AccountingInfoPrefs", {})
    tracks_classes = bool(prefs.get("ClassTrackingPerTxn") or prefs.get("ClassTrackingPerTxnLine"))

    A = Accounts(accts)
    year_start = date(year if fy_month == 1 else year - 1, fy_month, 1)
    opening_day = date.fromordinal(year_start.toordinal() - 1)
    prior_start = date(year_start.year - 1, fy_month, 1)
    opening = trial_balance(src, A, prior_start, opening_day)

    today = today or date.today()
    year_end = date.fromordinal(date(year_start.year + 1, fy_month, 1).toordinal() - 1)
    last_full = date.fromordinal(date(today.year, today.month, 1).toordinal() - 1)
    through = through or min(year_end, last_full)
    expected = {str(end): trial_balance(src, A, year_start, end) for _, end in _month_ends(year_start, through)}

    groups = defaultdict(list)
    journal.has_class = None
    this_month_end = date(today.year, today.month, calendar.monthrange(today.year, today.month)[1])
    for start, end in _month_ends(year_start, min(year_end, max(through, this_month_end))):
        for r in journal(src, start, end):
            groups[(r["type"], r["id"])].append(r)

    entries, unbalanced, no_id, types = [], 0, 0, Counter()
    for (ttype, tid), rs in groups.items():
        if not tid:
            no_id += len(rs)
            continue
        entity, kind = _entity(ttype)
        types[ttype] += 1
        lines = [{"account": A.find(r["account"]), "amount_cents": r["amount"], "description": r["memo"] or None,
                  "class": klass(r["class"]), "contact": contact(r["line_name"]) if r["line_name"][0] else None}
                 for r in rs]
        if sum(ln["amount_cents"] for ln in lines):
            unbalanced += 1
        first = rs[0]
        entries.append({"source": f"qbo:{entity}:{tid}", "date": first["date"], "kind": kind,
                        "doc_number": first["doc"] or None, "memo": None, "contact": contact(first["name"]),
                        "lines": lines})

    sources = Counter(e["source"] for e in entries)
    bundle = {"book": {"name": info.get("CompanyName"), "legal_name": info.get("LegalName") or None,
                       "fiscal_year_start_month": fy_month, "source": f"qbo:{src.realm}"},
              "accounts": accts, "classes": classes, "contacts": contacts,
              "opening": {"date": str(opening_day), "lines": [{"account": k, "amount_cents": v} for k, v in opening.items()]},
              "entries": entries, "expected": expected}
    checks = {
        "accounts": len(accts), "inactive_accounts": sum(not a["active"] for a in accts), "classes": len(classes),
        "contacts": len(contacts), "vendors_1099": sum(c["vendor_1099"] for c in contacts),
        "fiscal_year_start_month": fy_month, "opening_date": str(opening_day), "opening_accounts": len(opening),
        "opening_off_by_cents": sum(opening.values()),
        "entries": len(entries), "lines": sum(len(e["lines"]) for e in entries), "by_type": dict(types.most_common()),
        "unbalanced": unbalanced, "rows_without_id": no_id,
        "duplicate_sources": sum(1 for n in sources.values() if n > 1),
        "lines_with_class": sum(1 for e in entries for ln in e["lines"] if ln["class"]),
        "class_labels_not_matched": sum(class_misses.values()),
        "book_tracks_classes": tracks_classes,
        # QuickBooks Online may leave the class column out of the Journal report; then classes need another source
        "classes_missing": tracks_classes and journal.has_class is False,
        "account_rows_not_matched": sum(A.misses.values()),
        "lines_without_account": sum(1 for e in entries for ln in e["lines"] if not ln["account"]),
        "tieout_dates": list(expected), "api_calls": src.calls,
    }
    checks["ok"] = not (checks["opening_off_by_cents"] or unbalanced or no_id or checks["duplicate_sources"]
                        or checks["account_rows_not_matched"] or checks["lines_without_account"]
                        or checks["class_labels_not_matched"] or checks["classes_missing"])
    return bundle, checks
