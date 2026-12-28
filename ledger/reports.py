"""Reports: trial balance, profit and loss, balance sheet, general ledger, account register.

All amounts are integer cents. Signs follow the books: a line's amount is positive for a debit.
Reports turn them into what a reader expects (income and liabilities shown positive) and say so
in each function.

The year closes itself: profit and loss accounts start each fiscal year at zero, and everything
they earned before it shows in Retained Earnings. No closing entry is posted.
"""
import re
from collections import defaultdict
from contextvars import ContextVar
from datetime import date, timedelta
from functools import wraps

from psycopg.pq import TransactionStatus

from . import audit
from .commands import _date, account_names, book as _book, cents, resolve_account
from .errors import CommandError


_reading = ContextVar("report_connection", default=None)


def in_snapshot(conn, read):
    """Run a side-effect-free report and its subreports against one view of the ledger."""
    if _reading.get() is conn:
        return read()
    token = _reading.set(conn)
    try:
        if conn.info.transaction_status == TransactionStatus.IDLE:
            with conn.transaction():
                conn.execute("set transaction isolation level repeatable read, read only")
                return read()

        # A savepoint cannot change a caller's isolation or see a separate snapshot.
        # Keep their pending edits. Retry the whole read if visibility changed between
        # queries, even if the concurrent transaction may have touched another book.
        for _ in range(3):
            before = conn.execute("select pg_current_snapshot()::text").fetchone()[0]
            result = read()
            if before == conn.execute("select pg_current_snapshot()::text").fetchone()[0]:
                return result
        raise CommandError("The database kept changing during the report. Please try again.")
    finally:
        _reading.reset(token)


def consistent_read(fn):
    @wraps(fn)
    def read(conn, *args, **kwargs):
        return in_snapshot(conn, lambda: fn(conn, *args, **kwargs))
    return read


def fy_start(fiscal_year_start_month: int, d: date) -> date:
    """First day of the fiscal year that holds d."""
    y = d.year if d.month >= fiscal_year_start_month else d.year - 1
    return date(y, fiscal_year_start_month, 1)


def _accounts(conn, book_id) -> list[dict]:
    names = account_names(conn, book_id)
    rows = audit.rows(conn,
        "select a.id, a.number, a.name, a.type, a.parent_id, a.tax_line, a.active, a.retained_earnings, "
        "t.classification, t.statement, t.normal_sign, t.sort from account a join account_type t on t.name = a.type "
        "where a.book_id = %s", (book_id,))
    for r in rows:
        r["full_name"] = names[r["id"]]
    rows.sort(key=lambda r: (r["sort"], r["number"] or "", r["full_name"].lower()))
    return rows


def _sums(conn, book_id, start: date | None, end: date, class_id=None, statement=None) -> dict:
    sql = "select account_id, sum(amount_cents) from v_posting where book_id = %s and txn_date <= %s"
    params = [book_id, end]
    if start:
        sql += " and txn_date >= %s"
        params.append(start)
    if class_id is not None:
        sql += " and class_id = %s"
        params.append(class_id)
    if statement:
        sql += " and statement = %s"
        params.append(statement)
    return dict(conn.execute(sql + " group by account_id", params).fetchall())


@consistent_read
def balances(conn, book_id, as_of: date) -> dict:
    """Signed balance (debit positive) of every account as of a date, the year closed into Retained
    Earnings: P&L accounts hold only this fiscal year, Retained Earnings holds every year before."""
    b = audit.one(conn, "select fiscal_year_start_month from book where id = %s", (book_id,))
    return _balances(conn, book_id, as_of, fy_start(b["fiscal_year_start_month"], as_of))


def _balances(conn, book_id, through: date, year_start: date) -> dict:
    """Use postings through the cutoff, closing all P&L before the requested fiscal year."""
    out = defaultdict(int, _sums(conn, book_id, None, through, statement="BS"))
    if through >= year_start:
        out.update(_sums(conn, book_id, year_start, through, statement="PL"))
    prior = conn.execute("select coalesce(sum(amount_cents), 0) from v_posting where book_id = %s and statement = 'PL' and txn_date < %s",
                         (book_id, year_start)).fetchone()[0]
    re_id = conn.execute("select id from account where book_id = %s and retained_earnings", (book_id,)).fetchone()[0]
    out[re_id] += prior
    return out


@consistent_read
def trial_balance(conn, firm_id, book_id, as_of) -> dict:
    """Debit and credit columns per account as of a date. Totals always agree."""
    b = _book(conn, firm_id, book_id)
    as_of = _date(as_of)
    bal = balances(conn, b["id"], as_of)
    rows = []
    for a in _accounts(conn, b["id"]):
        v = bal.get(a["id"], 0)
        if v:
            rows.append({"account_id": a["id"], "number": a["number"], "account": a["full_name"], "type": a["type"],
                         "tax_line": a["tax_line"], "debit_cents": max(v, 0), "credit_cents": max(-v, 0)})
    return {"book": b["name"], "as_of": as_of, "rows": rows,
            "total_debit_cents": sum(r["debit_cents"] for r in rows), "total_credit_cents": sum(r["credit_cents"] for r in rows)}


def _months(start: date, end: date):
    d = date(start.year, start.month, 1)
    while d <= end:
        nxt = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
        yield max(d, start), min(nxt - timedelta(days=1), end), d.strftime("%b %Y")
        d = nxt


@consistent_read
def profit_loss(conn, firm_id, book_id, start, end, *, by: str = "total", class_id=None) -> dict:
    """Income, cost of goods sold and expense per account for a period. Amounts are shown the way
    a reader expects: income positive, expenses positive; net income = revenue - expenses.
    by: 'total', 'month' or 'class' (one column each, plus a Total column)."""
    b = _book(conn, firm_id, book_id)
    start, end = _date(start, "start"), _date(end, "end")
    if end < start:
        raise CommandError("The period ends before it starts.")
    if by == "month":
        cols = [(label, _sums(conn, b["id"], s, e, class_id, "PL")) for s, e, label in _months(start, end)]
    elif by == "class":
        found = conn.execute("select distinct p.class_id, c.name from v_posting p left join class c on c.id = p.class_id "
                             "where p.book_id = %s and p.statement = 'PL' and p.txn_date between %s and %s", (b["id"], start, end)).fetchall()
        cols = []
        for cid, cname in sorted(found, key=lambda r: (r[1] is None, (r[1] or "").lower())):
            sql = ("select account_id, sum(amount_cents) from v_posting where book_id = %s and statement = 'PL' "
                   "and txn_date between %s and %s and class_id is not distinct from %s group by account_id")
            cols.append((cname or "Not specified", dict(conn.execute(sql, (b["id"], start, end, cid)).fetchall())))
    elif by == "total":
        cols = []
    else:
        raise CommandError("by is 'total', 'month' or 'class'.")
    total = _sums(conn, b["id"], start, end, class_id, "PL")
    labels = [c[0] for c in cols] + ["Total"]
    data = [c[1] for c in cols] + [total]
    return {"book": b["name"], "start": start, "end": end, "columns": labels, **_pl_columns(conn, b["id"], data)}


def _statement_pl(conn, book_id, month_start, year_start, end):
    """Month and fiscal year to date in the statement package's read snapshot."""
    month = _sums(conn, book_id, month_start, end, statement="PL")
    ytd = month if month_start == year_start else _sums(conn, book_id, year_start, end, statement="PL")
    return _pl_columns(conn, book_id, [month, ytd])


def _pl_columns(conn, book_id, data):
    """Keep an account if any displayed column has a balance, then total those same rows."""
    sections = {"Income": [], "Cost of Goods Sold": [], "Expense": [], "Other Income": [], "Other Expense": []}
    for a in _accounts(conn, book_id):
        if a["statement"] != "PL":
            continue
        sign = -1 if a["classification"] == "Revenue" else 1
        vals = [sign * d.get(a["id"], 0) for d in data]
        if any(vals):
            sections[a["type"]].append({"account_id": a["id"], "account": a["full_name"], "number": a["number"],
                                        "tax_line": a["tax_line"], "cents": vals})
    def tot(sec):
        return [sum(r["cents"][i] for r in sections[sec]) for i in range(len(data))]
    income, cogs, exp, oi, oe = (tot(s) for s in sections)
    gross = [income[i] - cogs[i] for i in range(len(data))]
    operating = [gross[i] - exp[i] for i in range(len(data))]
    net = [operating[i] + oi[i] - oe[i] for i in range(len(data))]
    return {"sections": sections,
            "totals": {"Income": income, "Cost of Goods Sold": cogs, "Gross Profit": gross, "Expense": exp,
                       "Net Operating Income": operating, "Other Income": oi, "Other Expense": oe, "Net Income": net}}


@consistent_read
def provider_summary(conn, firm_id, book_id, start, end, *, split_overhead: bool = False) -> dict:
    """What each provider (class) brought in and cost for a period, and what no provider carries, as one Practice
    column. Amounts as a reader expects: income and expenses both positive. Rows are top-level accounts, their
    sub-accounts rolled in: income (collections) first, then expenses. contribution = collections - expenses.

    split_overhead shares the Practice column's net (its expenses less its income) among the providers by their
    share of collections, as a separate block: the providers' own figures and the Total do not change."""
    b = _book(conn, firm_id, book_id)
    start, end = _date(start, "start"), _date(end, "end")
    if end < start:
        raise CommandError("The period ends before it starts.")
    accts = _accounts(conn, b["id"])
    by_id = {a["id"]: a for a in accts}

    def root(a):
        for _ in range(12):
            if a["parent_id"] is None or a["parent_id"] not in by_id:
                break
            a = by_id[a["parent_id"]]
        return a
    cls = {r["id"]: r for r in audit.rows(conn, "select id, name, parent_id from class where book_id = %s", (b["id"],))}

    def cname(cid):
        c, parts = cls[cid], []
        for _ in range(12):
            parts.insert(0, c["name"])
            if c["parent_id"] is None or c["parent_id"] not in cls:
                break
            c = cls[c["parent_id"]]
        return ":".join(parts)
    sums = conn.execute("select class_id, account_id, sum(amount_cents)::bigint from v_posting where book_id = %s and statement = 'PL' "
                        "and txn_date between %s and %s group by class_id, account_id", (b["id"], start, end)).fetchall()
    keys = sorted({cid for cid, _, _ in sums if cid is not None}, key=lambda c: cname(c).lower())
    practice = any(cid is None for cid, _, _ in sums)
    columns = [cname(c) for c in keys] + (["Practice"] if practice else []) + ["Total"]
    col = {c: i for i, c in enumerate(keys)}
    if practice:
        col[None] = len(keys)
    n = len(columns)
    order = {}
    for a in accts:                         # top-level accounts in chart order
        r = root(a)
        order.setdefault(r["id"], len(order))
    groups = {"income": {}, "expenses": {}}
    for cid, aid, amt in sums:
        a = by_id[aid]
        r = root(a)
        revenue = a["classification"] == "Revenue"
        g = groups["income" if revenue else "expenses"].setdefault(r["id"], {
            "account_id": r["id"], "account": f"{r['number']} {r['name']}" if r["number"] else r["name"], "cents": [0] * n})
        v = -amt if revenue else amt
        g["cents"][col[cid]] += v
        g["cents"][-1] += v

    def rows(kind):
        return sorted((g for g in groups[kind].values() if any(g["cents"])), key=lambda g: order[g["account_id"]])
    income, expenses = rows("income"), rows("expenses")
    coll = [sum(g["cents"][i] for g in income) for i in range(n)]
    cost = [sum(g["cents"][i] for g in expenses) for i in range(n)]
    contrib = [coll[i] - cost[i] for i in range(n)]
    out = {"book": b["name"], "start": start, "end": end, "columns": columns, "providers": [cname(c) for c in keys],
           "practice_column": practice, "income": income, "expenses": expenses,
           "totals": {"Collections": coll, "Expenses": cost, "Contribution": contrib},
           "contribution_pct": [round(100 * contrib[i] / coll[i], 1) if coll[i] > 0 else None for i in range(n)],
           "overhead_split": None}
    if split_overhead:
        out["overhead_split"] = _split_overhead(keys, practice, coll, contrib, n)
    return out


def _split_overhead(keys, practice, coll, contrib, n) -> dict:
    """The Practice column's net shared among the providers by share of collections, cents kept whole: the
    remainder goes to the providers with the largest fractions."""
    k = len(keys)
    base = sum(max(coll[i], 0) for i in range(k))
    if not practice or not k or base <= 0:
        return {"basis": "share of collections", "applied": False,
                "reason": "Nothing to share: there is no Practice column." if not practice or not k
                else "Nothing to share by: the providers have no collections in this period."}
    net = -contrib[k]                       # what the practice column costs (positive) or brings in (negative)
    raw = [net * max(coll[i], 0) / base for i in range(k)]
    share = [int(x) for x in raw]           # toward zero
    left = net - sum(share)
    step = 1 if left > 0 else -1
    for i in sorted(range(k), key=lambda i: -abs(raw[i] - share[i]))[:abs(left)]:
        share[i] += step
    allocated = [-x for x in share] + [net, 0]
    return {"basis": "share of collections", "applied": True,
            "share_pct": [round(100 * max(coll[i], 0) / base, 1) for i in range(k)] + [None, None],
            "allocated": allocated, "net_after": [contrib[i] + allocated[i] for i in range(n)]}

@consistent_read
def balance_sheet(conn, firm_id, book_id, as_of) -> dict:
    """Assets, liabilities and equity as of a date. Assets shown debit-positive, liabilities and
    equity credit-positive. Equity carries this fiscal year's Net Income as its own line, and
    Retained Earnings includes every year before it."""
    b = _book(conn, firm_id, book_id)
    as_of = _date(as_of)
    bal = balances(conn, b["id"], as_of)
    start = fy_start(b["fiscal_year_start_month"], as_of)
    sections = {"Asset": [], "Liability": [], "Equity": []}
    for a in _accounts(conn, b["id"]):
        if a["statement"] != "BS":
            continue
        v = bal.get(a["id"], 0)
        if v:
            sections[a["classification"]].append({"account_id": a["id"], "account": a["full_name"], "number": a["number"],
                                                  "type": a["type"], "tax_line": a["tax_line"],
                                                  "cents": v if a["classification"] == "Asset" else -v})
    net_income = -sum(v for k, v in _sums(conn, b["id"], start, as_of, statement="PL").items())
    assets = sum(r["cents"] for r in sections["Asset"])
    liabilities = sum(r["cents"] for r in sections["Liability"])
    equity = sum(r["cents"] for r in sections["Equity"]) + net_income
    return {"book": b["name"], "as_of": as_of, "sections": sections, "net_income_cents": net_income,
            "total_assets_cents": assets, "total_liabilities_cents": liabilities, "total_equity_cents": equity,
            "balanced": assets == liabilities + equity}


@consistent_read
def general_ledger(conn, firm_id, book_id, start, end, *, account=None) -> list[dict]:
    """Every posted line in a period, by account, with the opening balance, a running balance and
    the closing balance. Balances are signed debit-positive. P&L accounts open at zero on the first
    day of the fiscal year. Across a year-end, running balances accumulate posted lines only."""
    b = _book(conn, firm_id, book_id)
    start, end = _date(start, "start"), _date(end, "end")
    only = resolve_account(conn, b["id"], account)["id"] if account is not None else None
    # The opening uses yesterday's postings but the fiscal year of the first day shown.
    opening = _balances(conn, b["id"], start - timedelta(days=1), fy_start(b["fiscal_year_start_month"], start))
    lines = audit.rows(conn,
        "select p.*, c.name as contact, k.name as class from v_posting p left join contact c on c.id = p.contact_id "
        "left join class k on k.id = p.class_id where p.book_id = %s and p.txn_date between %s and %s "
        + ("and p.account_id = %s " if only else "") + "order by p.txn_date, p.number, p.line_no",
        (b["id"], start, end, only) if only else (b["id"], start, end))
    by_acct = defaultdict(list)
    for ln in lines:
        by_acct[ln["account_id"]].append(ln)
    out = []
    for a in _accounts(conn, b["id"]):
        if only and a["id"] != only:
            continue
        open_bal = opening.get(a["id"], 0)
        if not by_acct.get(a["id"]) and not open_bal:
            continue
        run = open_bal
        rows = []
        for ln in by_acct.get(a["id"], []):
            run += ln["amount_cents"]
            rows.append({"date": ln["txn_date"], "number": ln["number"], "kind": ln["kind"], "doc_number": ln["doc_number"],
                         "contact": ln["contact"], "class": ln["class"], "memo": ln["description"] or ln["memo"],
                         "amount_cents": ln["amount_cents"], "balance_cents": run, "entry_id": ln["entry_id"]})
        out.append({"account_id": a["id"], "account": a["full_name"], "type": a["type"], "opening_cents": open_bal,
                    "rows": rows, "closing_cents": run})
    return out


# ---- 1099

PAYMENT_TYPES = ("Expense", "Cost of Goods Sold", "Other Expense", "Accounts Payable")
RENT_LINES = {"1120S:L11", "1120:L16", "1065:L13", "SchC:20a", "SchC:20b", "SchE:19"}
# payroll is run elsewhere: its funding often lands as plain checks to a payroll account, with no name
PAYROLL_LINES = {"1120S:L7", "1120S:L8", "1120:L12", "1120:L13", "1065:L9", "1065:L10", "SchC:26"}
PAYROLL_NAMES = re.compile(r"payroll|wage|salar|officer.{0,4}comp", re.I)
# paid for these only, a vendor is not worth reviewing: never on a 1099
NEVER_1099 = re.compile(r"insurance|interest|bank.{0,10}(charge|fee)|merchant|utilit|phone|internet|postage|\btax|licen[cs]e|permit|dues", re.I)


def threshold_1099(year: int) -> int:
    """The NEC/MISC reporting threshold in cents: $600 for payments through 2025, $2,000 from 2026 (the 2025 tax
    law). It is indexed for inflation after 2026: confirm the figure for each later year."""
    return 60_000 if year <= 2025 else 200_000


@consistent_read
def report_1099(conn, firm_id, book_id, year: int, *, threshold=None) -> dict:
    """What a book's 1099-NEC and MISC filing needs, for a calendar year, on the cash basis: payments made from a bank
    account (a check, ACH, a bill payment). Card payments are left out (the card company reports those) and so are
    payroll (run elsewhere: payroll entries, and lines on payroll and wage accounts). Only the part of a payment that is an expense, cost of goods sold or a
    bill paid counts: loan principal, tax deposits, transfers and owner draws do not.
      file: vendors marked for a 1099 and paid at least the threshold, with a box hint (MISC 1 when what they were
            paid for is rent, otherwise NEC 1).
      review: vendors not marked but paid at least the threshold: mark them, or know why not (a corporation,
            goods only). Vendors paid only for what never gets a 1099 (insurance, interest, bank charges, utilities,
            phone, postage, taxes, licenses) are left off and counted.
      unnamed: bank payments with no vendor on them, which neither list can see.
    Tax ids and addresses are not kept here: the filing service holds the W-9s."""
    b = _book(conn, firm_id, book_id)
    year = int(year)
    th = threshold_1099(year) if threshold in (None, "") else cents(threshold, "threshold")
    start, end = date(year, 1, 1), date(year, 12, 31)
    rows = audit.rows(conn,
        "select e.id as entry_id, e.number, e.txn_date, e.memo, l.amount_cents, a.name as account, a.type, a.tax_line, "
        "c.id as contact_id, c.name as contact, c.kind, c.vendor_1099 "
        "from entry e join line l on l.entry_id = e.id join account a on a.id = l.account_id "
        "left join contact c on c.id = coalesce(e.contact_id, l.contact_id) "
        "where e.book_id = %s and e.voided_at is null and e.kind not in ('payroll', 'opening') and e.txn_date between %s and %s "
        "and a.type = any(%s) "
        "and exists (select 1 from line x join account y on y.id = x.account_id where x.entry_id = e.id and y.type = 'Bank') "
        "and not exists (select 1 from line x join account y on y.id = x.account_id where x.entry_id = e.id and y.type = 'Credit Card')",
        (b["id"], start, end, list(PAYMENT_TYPES)))
    # what each vendor was paid for this year, from every entry naming them (bills included), for the box
    uses = defaultdict(set)
    for c, name, tax in conn.execute(
            "select coalesce(e.contact_id, l.contact_id), a.name, a.tax_line from entry e join line l on l.entry_id = e.id "
            "join account a on a.id = l.account_id where e.book_id = %s and e.voided_at is null and e.txn_date between %s and %s "
            "and a.type in ('Expense', 'Cost of Goods Sold', 'Other Expense') and l.amount_cents > 0", (b["id"], start, end)):
        if c:
            uses[c].add("rent" if tax in RENT_LINES or re.search(r"\brent", name, re.I) else "other")
    vendors, unnamed, payroll = {}, defaultdict(lambda: {"amount_cents": 0}), 0
    for r in rows:
        if r["tax_line"] in PAYROLL_LINES or PAYROLL_NAMES.search(r["account"]):
            payroll += r["amount_cents"]
            continue
        if r["contact_id"] is None:
            u = unnamed[r["entry_id"]]
            u.update(entry_number=r["number"], date=r["txn_date"], memo=r["memo"])
            u["amount_cents"] += r["amount_cents"]
            continue
        if r["kind"] not in ("vendor", "other"):
            continue
        v = vendors.setdefault(r["contact_id"], {"contact": r["contact"], "kind": r["kind"], "vendor_1099": r["vendor_1099"],
                                                 "paid_cents": 0, "payments": set(), "accounts": set(), "reportable": False})
        v["paid_cents"] += r["amount_cents"]
        v["payments"].add(r["entry_id"])
        if r["type"] != "Accounts Payable":
            v["accounts"].add(r["account"])
        if r["type"] == "Accounts Payable" or not NEVER_1099.search(r["account"]):
            v["reportable"] = True
    file, review, under, never = [], [], 0, 0
    for cid, v in sorted(vendors.items(), key=lambda kv: -kv[1]["paid_cents"]):
        u = uses.get(cid, set())
        v.update(payments=len(v["payments"]), accounts=sorted(v["accounts"]),
                 box=("MISC 1 (rents)" if u == {"rent"} else "NEC 1, or MISC 1 for the rent part: check" if "rent" in u else "NEC 1"))
        if v["paid_cents"] < th:
            under += v["vendor_1099"]
            continue
        if v["vendor_1099"]:
            file.append(v)
        elif v.pop("reportable"):
            review.append(v)
        else:
            never += 1
        v.pop("reportable", None)
    unnamed = sorted((u for u in unnamed.values() if u["amount_cents"] > 0), key=lambda u: -u["amount_cents"])
    return {"book": b["name"], "year": year, "threshold_cents": th,
            "threshold_note": "$600 through 2025, $2,000 from 2026; indexed for inflation after 2026, so confirm it for later years",
            "file": file, "file_total_cents": sum(v["paid_cents"] for v in file),
            "review": review, "marked_but_under_threshold": under, "unmarked_paid_only_for_never_1099": never,
            "payroll_left_out_cents": payroll,
            "unnamed": {"count": len(unnamed), "total_cents": sum(u["amount_cents"] for u in unnamed), "largest": unnamed[:15]}}
