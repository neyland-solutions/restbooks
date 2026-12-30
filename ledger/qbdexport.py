"""QuickBooks Desktop report exports -> an import bundle (see ledger/importer.py). No SDK, no add-on:
three reports any QuickBooks Desktop user can export to Excel (.xlsx) or CSV.

    Account Listing   Reports > List > Account Listing                     the chart: name and type
    Journal           Reports > Accountant & Taxes > Journal               every transaction, line by line
    Trial Balance     Reports > Accountant & Taxes > Trial Balance         one per date to check against

Put the files in one folder; names do not matter, each file is recognised by its columns. The Journal can
cover all years (the book is built from zero) or start after a trial balance date (the latest trial balance
before the Journal's first transaction becomes the opening balances). Every trial balance is a tie-out date.

What these reports do not carry: links between documents (which payment paid which invoice), cleared and
reconciled marks, attachments, items. Account numbers come across when QuickBooks shows them ("6100 · Rent",
Edit > Preferences > Accounting > Use account numbers); classes when the Journal has a Class column.

Accounts are matched by name: the exports carry no QuickBooks ids. A sub-account the Journal shows by its
own name only ("Rent" for "Occupancy:Rent") is matched when no other account has that name. An account the
Journal uses that the Account Listing leaves out (the listing skips inactive accounts) takes its parent's
type, or the type given for it; it comes across inactive.

read() never touches a database. Its problems list says what stops the import; its notes say what the
person should know.
"""
import csv
import datetime
import pathlib
import re
from collections import Counter
from decimal import Decimal, InvalidOperation

from .commands import money
from .errors import CommandError
from .importer import TYPE_MAP

TIPS_SHEET = "QuickBooks Desktop Export Tips"

# QuickBooks Desktop transaction types -> our entry kinds; anything else posts as "import".
KIND = {"Check": "check", "Deposit": "deposit", "Transfer": "transfer", "General Journal": "journal",
        "Credit Card Charge": "expense", "Credit Card Credit": "expense", "Bill Pmt -Check": "check",
        "Bill Pmt -CCard": "expense", "Paycheck": "payroll", "Liability Check": "check"}

_NUMBERED = re.compile(r"^\s*([0-9A-Za-z.\-]{1,10})\s*\u00b7\s*(.+?)\s*$")     # "6100 · Rent"


def _text(v):
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _cents(v) -> int:
    """A report amount in integer cents: numbers, or text such as "1,234.56", "(1,234.56)", "-$12.00"."""
    if v is None or v == "":
        return 0
    if isinstance(v, (int, float)):
        return int((Decimal(str(v)) * 100).quantize(Decimal(1), rounding="ROUND_HALF_UP"))
    s = str(v).strip().replace(",", "").replace("$", "")
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    if not s:
        return 0
    try:
        c = int((Decimal(s) * 100).quantize(Decimal(1), rounding="ROUND_HALF_UP"))
    except InvalidOperation:
        raise CommandError(f"{v!r} is not an amount.") from None
    return -c if neg else c


def _date(v):
    if isinstance(v, datetime.datetime):
        return v.date()
    if isinstance(v, datetime.date):
        return v
    s = _text(v)
    if not s:
        return None
    s = re.sub(r"^(as of)\s+", "", s, flags=re.I)
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%b %d, %y", "%b %d, %Y", "%B %d, %Y", "%B %d, %y"):
        try:
            return datetime.datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def split_number(name: str):
    """("6100 · Occupancy:6110 · Rent") -> ("Occupancy:Rent", "6110"): the name without QuickBooks' account
    numbers, and the last segment's number (None when it has none)."""
    parts, number = [], None
    for seg in name.split(":"):
        m = _NUMBERED.match(seg)
        if m and any(ch.isdigit() for ch in m.group(1)):
            parts.append(m.group(2))
            number = m.group(1)
        else:
            parts.append(seg.strip())
            number = None
    return ":".join(parts), number


def _rows(path: pathlib.Path) -> list[tuple]:
    if path.suffix.lower() == ".csv":
        raw = path.read_bytes()
        for enc in ("utf-8-sig", "cp1252"):
            try:
                return [tuple(r) for r in csv.reader(raw.decode(enc).splitlines())]
            except UnicodeDecodeError:
                continue
        raise CommandError(f"{path.name}: could not read the text.")
    try:
        import openpyxl
    except ImportError:
        raise CommandError("Reading .xlsx files needs openpyxl (pip install openpyxl), or export the reports as CSV.") from None
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        names = [n for n in wb.sheetnames if n != TIPS_SHEET]
        ws = wb["Sheet1"] if "Sheet1" in names else wb[names[0]]
        return list(ws.iter_rows(values_only=True))
    finally:
        wb.close()


def _header(rows, *need, look=8):
    """(row index, {column name: index}) of the first row within `look` rows that has every name in need."""
    for i, r in enumerate(rows[:look]):
        cols = {}
        for j, v in enumerate(r):
            t = _text(v)
            if t and t not in cols:
                cols[t] = j
        if all(n in cols for n in need):
            return i, cols
    return None, None


def kind_of(rows) -> str | None:
    if _header(rows, "Trans #", "Account", "Debit", "Credit")[0] is not None:
        return "journal"
    if _header(rows, "Account", "Type")[0] is not None:
        return "accounts"
    if _header(rows, "Debit", "Credit")[0] is not None:
        return "trial_balance"
    return None


def _cell(r, j):
    return r[j] if j is not None and j < len(r) else None


def read_accounts(rows) -> list[dict]:
    i, cols = _header(rows, "Account", "Type")
    out = []
    for r in rows[i + 1:]:
        name, typ = _text(_cell(r, cols["Account"])), _text(_cell(r, cols["Type"]))
        if not name or not typ:
            continue
        full, number = split_number(name)
        number = _text(_cell(r, cols.get("Accnt. #"))) or number
        out.append({"full_name": full, "type": typ, "number": number})
    return out


def read_trial_balance(rows, path: pathlib.Path):
    """(date, {name: signed cents}, problems). The date comes from the report's heading, or the file name
    (YYYY-MM-DD in it)."""
    i, cols = _header(rows, "Debit", "Credit")
    dc, cc = cols["Debit"], cols["Credit"]
    problems = []
    when = None
    for r in rows[:i + 1]:
        for v in r:
            when = when or _date(v)
    if when is None:
        m = re.search(r"(\d{4}-\d{2}-\d{2})", path.name)
        when = datetime.date.fromisoformat(m.group(1)) if m else None
    if when is None:
        problems.append(f"{path.name}: no date in the heading or the file name (name it like tb-2026-11-30.xlsx).")
    bal, total = {}, None
    debits = credits = 0
    for n, r in enumerate(rows[i + 1:], start=i + 2):
        if _cell(r, dc) in (None, "") and _cell(r, cc) in (None, ""):
            continue
        label = next((_text(v) for v in r[:min(dc, cc)] if _text(v)), None)
        debit, credit = _cents(_cell(r, dc)), _cents(_cell(r, cc))
        if label is None:
            if debit or credit:
                problems.append(f"{path.name} row {n}: an amount has no account name.")
            continue
        if label.upper() == "TOTAL":
            if total is not None:
                problems.append(f"{path.name}: more than one TOTAL row. Export one trial balance per file.")
            else:
                total = debit, credit
            continue
        # A single account can have rows on both sides. Count them before netting by name.
        debits += debit
        credits += credit
        name = split_number(label)[0]
        bal[name] = bal.get(name, 0) + debit - credit
    if total is None:
        problems.append(f"{path.name}: no TOTAL row; export the whole report.")
    else:
        if total[0] != total[1]:
            problems.append(f"{path.name}: the TOTAL row's debits and credits differ.")
        for side, detail, printed in (("Debit", debits, total[0]), ("Credit", credits, total[1])):
            if detail != printed:
                problems.append(f"{path.name}: {side} rows add up to {money(detail)}, "
                                f"but TOTAL shows {money(printed)}, off by {money(abs(detail - printed))}.")
    if sum(bal.values()) != 0:
        problems.append(f"{path.name}: the rows do not add up to zero.")
    return when, {k: v for k, v in bal.items() if v}, problems


def read_journal(rows, path: pathlib.Path):
    """(entries, problems). A row with a Trans # starts a transaction, a row with an account adds a line to
    it, and a row without an account (QuickBooks' total row, a blank) ends it."""
    i, cols = _header(rows, "Trans #", "Account", "Debit", "Credit")
    problems = []
    if "Date" not in cols:
        return [], [f"{path.name}: the Journal needs its Date column."]
    g = lambda r, k: _cell(r, cols.get(k))
    entries, cur = [], None
    for n, r in enumerate(rows[i + 1:], start=i + 2):
        account = _text(g(r, "Account"))
        trans = _text(g(r, "Trans #"))
        if account is None:
            if cur:
                entries.append(cur)
            cur = None
            continue
        if trans is not None:
            if cur:
                entries.append(cur)
            when = _date(g(r, "Date"))
            if when is None:
                problems.append(f"{path.name} row {n}: no date.")
            typ = _text(g(r, "Type")) or ""
            cur = {"source": f"qbdx:{trans.removesuffix('.0')}", "date": when.isoformat() if when else None,
                   "kind": KIND.get(typ, "import"), "doc_number": _text(g(r, "Num")), "memo": _text(g(r, "Memo")),
                   "contact": _text(g(r, "Name")), "lines": [], "qbd_type": typ}
        elif cur is None:
            problems.append(f"{path.name} row {n}: a line outside any transaction.")
            continue
        cur["lines"].append({"account": account, "amount_cents": _cents(g(r, "Debit")) - _cents(g(r, "Credit")),
                             "description": _text(g(r, "Memo")), "contact": _text(g(r, "Name")),
                             "class": _text(g(r, "Class"))})
    if cur:
        entries.append(cur)
    return entries, problems


def _activity_dates(entries):
    """Dates of Journal transactions with enough nonzero lines for importer.load, including replays."""
    return [e["date"] for e in entries if e["date"] and sum(bool(ln["amount_cents"]) for ln in e["lines"]) >= 2]


def read(folder, book_name: str, account_types: dict | None = None) -> tuple[dict, dict]:
    """(bundle, report). report: {"problems": [...], "notes": [...], "counts": {...}}. Load nothing while
    there are problems."""
    folder = pathlib.Path(folder)
    account_types = {split_number(k)[0]: v for k, v in (account_types or {}).items()}
    problems, notes, counts = [], [], Counter()
    if not folder.is_dir():
        raise CommandError(f"{folder} is not a folder.")
    accounts_raw, tbs, entries = None, {}, []
    seen = {}
    for path in sorted(p for p in folder.iterdir() if p.suffix.lower() in (".xlsx", ".csv") and not p.name.startswith("~$")):
        rows = _rows(path)
        kind = kind_of(rows)
        if kind == "accounts":
            if accounts_raw is not None:
                problems.append(f"{path.name}: a second Account Listing; keep one.")
            accounts_raw = read_accounts(rows)
        elif kind == "trial_balance":
            when, bal, p = read_trial_balance(rows, path)
            problems += p
            if when in tbs:
                problems.append(f"{path.name}: a second trial balance for {when}.")
            elif when:
                tbs[when] = bal
        elif kind == "journal":
            es, p = read_journal(rows, path)
            problems += p
            for e in es:
                prior = seen.get(e["source"])
                if prior is None:
                    seen[e["source"]] = e
                    entries.append(e)
                elif prior["lines"] != e["lines"] or prior["date"] != e["date"]:
                    problems.append(f"Transaction {e['source'][5:]} appears in two Journal files, differently.")
        else:
            notes.append(f"{path.name}: not an Account Listing, Journal or Trial Balance; left out.")
    if accounts_raw is None:
        problems.append("No Account Listing (Reports > List > Account Listing).")
        accounts_raw = []
    if not tbs:
        notes.append("No trial balance: nothing to tie out to.")
    if not entries and not tbs:
        problems.append("No Journal and no trial balance: nothing to import.")

    # The chart, by name without numbers.
    chart = {}
    for a in accounts_raw:
        if a["full_name"] in chart:
            problems.append(f"Account {a['full_name']!r} is listed twice.")
        chart[a["full_name"]] = {"ref": a["full_name"], "full_name": a["full_name"], "type": a["type"],
                                 "number": a["number"], "label": a["full_name"]}
    leaves = Counter(n.split(":")[-1] for n in chart)
    by_leaf = {n.split(":")[-1]: n for n in chart if leaves[n.split(":")[-1]] == 1}

    unlisted = {}

    def resolve(name):
        clean = split_number(name)[0]
        if clean in chart:
            return clean
        if ":" not in clean and clean in by_leaf:
            counts["short_name_lines"] += 1
            return by_leaf[clean]
        if ":" not in clean and leaves[clean] > 1:
            problems.append(f"{clean!r} names {leaves[clean]} sub-accounts; the Journal must show full names "
                            "(Edit > Preferences > Accounting: turn off Show lowest subaccount only).")
            return clean
        unlisted.setdefault(clean, 0)
        unlisted[clean] += 1
        return clean

    for e in entries:
        for ln in e["lines"]:
            ln["account"] = resolve(ln["account"])
    tbs = {d: {resolve(k): v for k, v in bal.items()} for d, bal in tbs.items()}

    for name in sorted(unlisted):
        parent = name.rsplit(":", 1)[0] if ":" in name else None
        typ = account_types.get(name) or (chart[parent]["type"] if parent in chart else None)
        if typ is None:
            problems.append(f"Account {name!r} is used but not in the Account Listing (an inactive account?). "
                            f"Give its type: --account-type \"{name}=Bank\" (or Expense, Equity, ...).")
            continue
        chart[name] = {"ref": name, "full_name": name, "type": typ, "number": None, "label": name, "active": False}
        notes.append(f"Account {name!r} is not in the Account Listing; added inactive as {typ}.")
    used = {ln["account"] for e in entries for ln in e["lines"]} | {k for bal in tbs.values() for k in bal}
    for name, a in chart.items():
        if a["type"] not in TYPE_MAP:
            used_here = name in used
            (problems if used_here else notes).append(f"Account {name!r} has type {a['type']!r}, which is not a ledger "
                                                      "type" + ("." if used_here else "; left out."))
    for name in list(chart):            # a parent the listing left out
        *parents, _ = name.split(":")
        if parents and ":".join(parents) not in chart:
            problems.append(f"Account {name!r} has a parent that is not in the Account Listing.")

    re_accounts = [n for n, a in chart.items() if a["type"] == "Equity" and n.split(":")[-1].lower() == "retained earnings"]
    for n in re_accounts[:1]:
        chart[n]["retained_earnings"] = True
    if not re_accounts:
        notes.append("No equity account named Retained Earnings: the book's own one is used.")

    for e in entries:
        if sum(ln["amount_cents"] for ln in e["lines"]) != 0:
            problems.append(f"Transaction {e['source'][5:]} ({e['date']}) does not balance.")
    entries.sort(key=lambda e: (e["date"] or "", e["source"]))

    # Opening balances: the latest trial balance before the first transaction, when the Journal starts later.
    first = min(_activity_dates(entries), default=None)
    before = [d for d in tbs if first is None or d.isoformat() < first]
    opening = None
    if before:
        when = max(before)
        opening = {"date": when.isoformat(), "lines": [{"account": k, "amount_cents": v} for k, v in tbs[when].items()]}
    contacts = sorted({c for e in entries for c in [e["contact"], *(ln["contact"] for ln in e["lines"])] if c})
    classes = sorted({ln["class"] for e in entries for ln in e["lines"] if ln.get("class")})
    class_list = []
    for full in classes:                 # parents first; a parent the Journal never shows is added
        parts = full.split(":")
        for k in range(1, len(parts) + 1):
            name = ":".join(parts[:k])
            if name not in {c["ref"] for c in class_list}:
                class_list.append({"ref": name, "full_name": name})

    bundle = {
        "book": {"name": book_name, "fiscal_year_start_month": 1, "source": f"qbd-export:{book_name}"},
        "accounts": list(chart.values()),
        "classes": class_list,
        "contacts": [{"ref": c, "name": c, "kind": "other"} for c in contacts],
        "opening": opening,
        "entries": [{k: v for k, v in e.items() if k != "qbd_type"} for e in entries],
        "expected": {d.isoformat(): bal for d, bal in sorted(tbs.items())},
    }
    counts.update({
        "accounts": len(chart), "accounts not in the listing": len(unlisted), "transactions": len(entries),
        "lines": sum(len(e["lines"]) for e in entries), "contacts": len(contacts), "classes": len(class_list),
        "account numbers": sum(1 for a in chart.values() if a.get("number")), "trial balances": len(tbs)})
    report = {"problems": list(dict.fromkeys(problems)), "notes": notes, "counts": dict(counts),
              "types": dict(Counter(e["qbd_type"] for e in entries)),
              "first": min((e["date"] for e in entries if e["date"]), default=None),
              "last": max((e["date"] for e in entries if e["date"]), default=None),
              "opening": opening["date"] if opening else None, "tie_out_dates": [d.isoformat() for d in sorted(tbs)]}
    return bundle, report


def _coverage(bundle, checks):
    """A trial balance compares cumulative amounts through its date, including that day's activity."""
    dates = _activity_dates(bundle.get("entries", []))
    through = max((row["date"] for row in checks), default=None)
    covered = sum(d <= through for d in dates) if through else 0
    differences = any(row["differences"] for row in checks)
    return {"transactions": len(dates), "covered": covered, "through": through,
            "first": min(dates, default=None), "last": max(dates, default=None),
            "differences": differences, "verified": bool(dates) and covered == len(dates) and not differences}


def load(conn, firm_id, actor_id, bundle: dict, *, write: bool = False, allow_differences: bool = False,
         allow_unverified: bool = False, opening_only: bool = False) -> dict:
    """Load and compare in one transaction. Dry runs and refused writes roll back the book.
    Missing closing comparisons, starting balances alone and differences need separate consent."""
    import psycopg

    from . import importer
    out = {"saved": False, "refusals": []}
    with conn.transaction():
        out["load"] = importer.load(conn, firm_id, actor_id, bundle, via="import")
        labels = {a["ref"]: a.get("label") or a["ref"] for a in bundle["accounts"]}
        out["tie_out"] = importer.tie_out(conn, firm_id, out["load"]["book_id"], bundle["expected"], labels)
        coverage = out["coverage"] = _coverage(bundle, out["tie_out"])
        if coverage["transactions"]:
            if opening_only:
                out["refusals"].append("Remove --opening-only to import Journal transactions.")
            if coverage["covered"] < coverage["transactions"] and not allow_unverified:
                out["refusals"].append(f"Provide a trial balance dated {coverage['last']} or later, "
                                       "or use --allow-unverified to accept incomplete coverage.")
        elif not (bundle.get("opening") or {}).get("lines"):
            out["refusals"].append("No nonzero Journal transactions or opening balances to import.")
        elif not opening_only:
            out["refusals"].append("Provide the Journal or use --opening-only to import starting balances.")
        if coverage["differences"] and not allow_differences:
            out["refusals"].append("The book does not tie out. Fix the exports, or add --allow-differences.")
        if not write or out["refusals"]:
            raise psycopg.Rollback()
        out["saved"] = True
    return out
