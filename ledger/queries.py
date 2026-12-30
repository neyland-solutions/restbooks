"""Reads that are not reports: books, accounts, classes, contacts, entries, the audit log.
Every function takes the firm and sees only that firm's books."""
from datetime import date, timedelta

from . import audit, reports
from .commands import _date, _uuid, account_names, book as _book, resolve_account
from .errors import CommandError


def find_book(conn, firm_id, ref) -> dict:
    """A book by id or name (exact, then a unique partial match)."""
    if _uuid(ref):
        return _book(conn, firm_id, ref)
    rows = audit.rows(conn, "select * from book where firm_id = %s and lower(name) = lower(%s)", (firm_id, str(ref).strip()))
    if not rows:
        rows = audit.rows(conn, "select * from book where firm_id = %s and name ilike %s", (firm_id, f"%{str(ref).strip()}%"))
    if len(rows) > 1:
        raise CommandError(f"{len(rows)} books match {ref!r}: {', '.join(r['name'] for r in rows[:10])}. Be more specific.")
    if not rows:
        raise CommandError(f"No book matches {ref!r}.")
    return rows[0]


def list_books(conn, firm_id, text="") -> list[dict]:
    return audit.rows(conn,
        "select b.id, b.name, b.fiscal_year_start_month, b.closed_through, b.source, b.active, "
        "(select count(*) from entry e where e.book_id = b.id and e.voided_at is null) as entries, "
        "(select max(txn_date) from entry e where e.book_id = b.id and e.voided_at is null) as last_entry_date "
        "from book b where b.firm_id = %s and b.name ilike %s order by b.name", (firm_id, f"%{text}%"))


def book_summary(conn, firm_id, book_id) -> dict:
    b = _book(conn, firm_id, book_id)
    counts = audit.one(conn,
        "select (select count(*) from account where book_id = %(b)s) as accounts, "
        "(select count(*) from class where book_id = %(b)s) as classes, "
        "(select count(*) from contact where book_id = %(b)s) as contacts, "
        "(select count(*) from entry where book_id = %(b)s and voided_at is null) as entries, "
        "(select count(*) from entry where book_id = %(b)s and voided_at is not null) as voided_entries, "
        "(select min(txn_date) from entry where book_id = %(b)s and voided_at is null) as first_entry_date, "
        "(select max(txn_date) from entry where book_id = %(b)s and voided_at is null) as last_entry_date", {"b": b["id"]})
    return {**{k: b[k] for k in ("id", "name", "legal_name", "fiscal_year_start_month", "closed_through", "source", "pm_client_id")}, **counts}


@reports.consistent_read
def find_accounts(conn, firm_id, book_id, text="", type=None, include_inactive=False, as_of=None) -> list[dict]:
    """Accounts with their balance as of a date (default today), signed debit-positive, year closed into RE."""
    b = _book(conn, firm_id, book_id)
    names = account_names(conn, b["id"])
    bal = reports.balances(conn, b["id"], _date(as_of) if as_of else date.today())
    rows = audit.rows(conn,
        "select a.id, a.number, a.type, a.detail_type, a.tax_line, a.active, a.retained_earnings, k.name as default_class, t.sort "
        "from account a join account_type t on t.name = a.type left join class k on k.id = a.default_class_id "
        "where a.book_id = %s", (b["id"],))
    out = []
    for r in rows:
        r["name"] = names[r["id"]]
        if not include_inactive and not r["active"]:
            continue
        if type and r["type"].lower() != type.lower():
            continue
        if text and text.lower() not in r["name"].lower() and text != (r["number"] or ""):
            continue
        r["balance_cents"] = bal.get(r["id"], 0)
        out.append(r)
    out.sort(key=lambda r: (r.pop("sort"), r["number"] or "", r["name"].lower()))
    return out


def list_classes(conn, firm_id, book_id) -> list[dict]:
    b = _book(conn, firm_id, book_id)
    return audit.rows(conn, "select c.id, c.name, p.name as parent, c.active from class c left join class p on p.id = c.parent_id "
                            "where c.book_id = %s order by p.name nulls first, c.name", (b["id"],))


def find_contacts(conn, firm_id, book_id, text="", kind=None, limit=100) -> list[dict]:
    b = _book(conn, firm_id, book_id)
    return audit.rows(conn,
        "select id, name, kind, vendor_1099, email, active from contact where book_id = %s and name ilike %s "
        "and (%s::text is null or kind = %s) order by name limit %s", (b["id"], f"%{text}%", kind, kind, limit))


def _entries_with_lines(conn, book_id, ids) -> list[dict]:
    if not ids:
        return []
    names = account_names(conn, book_id)
    heads = audit.rows(conn,
        "select e.id, e.number, e.txn_date, e.kind, e.memo, e.doc_number, c.name as contact, e.source, e.replaces_id, "
        "e.voided_at, e.void_reason, a.name as created_by, e.created_at "
        "from entry e left join contact c on c.id = e.contact_id join actor a on a.id = e.created_by "
        "where e.id = any(%s) and e.book_id = %s order by e.txn_date, e.number", (list(ids), book_id))    # this book's only, whatever ids were asked for
    lines = audit.rows(conn,
        "select l.entry_id, l.id as line_id, l.line_no, l.account_id, l.amount_cents, l.description, k.name as class, c.name as contact "
        "from line l left join class k on k.id = l.class_id left join contact c on c.id = l.contact_id "
        "where l.entry_id = any(%s) order by l.entry_id, l.line_no", ([h["id"] for h in heads],))
    by = {}
    for ln in lines:
        ln["account"] = names[ln["account_id"]]
        by.setdefault(ln.pop("entry_id"), []).append(ln)
    for h in heads:
        h["lines"] = by.get(h["id"], [])
        h["total_cents"] = sum(x["amount_cents"] for x in h["lines"] if x["amount_cents"] > 0)
    return heads


def find_entries(conn, firm_id, book_id, *, start=None, end=None, text="", account=None, contact=None, kind=None,
                 min_cents=None, max_cents=None, include_void=False, limit=50) -> list[dict]:
    """Entries matching every filter given, newest first. text matches memo, doc number, line descriptions,
    contact names and source. Amount filters compare the entry total (sum of debits)."""
    b = _book(conn, firm_id, book_id)
    where, p = ["e.book_id = %s"], [b["id"]]
    if not include_void:
        where.append("e.voided_at is null")
    if start:
        where.append("e.txn_date >= %s"); p.append(_date(start, "start"))
    if end:
        where.append("e.txn_date <= %s"); p.append(_date(end, "end"))
    if kind:
        where.append("e.kind = %s"); p.append(kind)
    if account is not None:
        where.append("exists (select 1 from line l where l.entry_id = e.id and l.account_id = %s)")
        p.append(resolve_account(conn, b["id"], account)["id"])
    if contact:
        where.append("(exists (select 1 from contact c where c.id = e.contact_id and c.name ilike %s) or exists "
                     "(select 1 from line l join contact c on c.id = l.contact_id where l.entry_id = e.id and c.name ilike %s))")
        p += [f"%{contact}%"] * 2
    if text:
        where.append("(e.memo ilike %s or e.doc_number ilike %s or e.source ilike %s or exists (select 1 from line l "
                     "left join contact c on c.id = l.contact_id where l.entry_id = e.id and (l.description ilike %s or c.name ilike %s)) "
                     "or exists (select 1 from contact c where c.id = e.contact_id and c.name ilike %s))")
        p += [f"%{text}%"] * 6
    total = "(select sum(amount_cents) from line l where l.entry_id = e.id and l.amount_cents > 0)"
    if min_cents is not None:
        where.append(f"{total} >= %s"); p.append(min_cents)
    if max_cents is not None:
        where.append(f"{total} <= %s"); p.append(max_cents)
    ids = [r[0] for r in conn.execute(f"select e.id from entry e where {' and '.join(where)} "
                                      f"order by e.txn_date desc, e.number desc limit %s", (*p, min(int(limit), 500)))]
    return sorted(_entries_with_lines(conn, b["id"], ids), key=lambda e: (e["txn_date"], e["number"]), reverse=True)


def get_entry(conn, firm_id, book_id, entry_id) -> dict:
    b = _book(conn, firm_id, book_id)
    if _uuid(entry_id):
        found = _entries_with_lines(conn, b["id"], [_uuid(entry_id)])
    else:   # its number in the book
        row = conn.execute("select id from entry where book_id = %s and number = %s", (b["id"], int(entry_id))).fetchone() \
            if str(entry_id).isdigit() else None
        found = _entries_with_lines(conn, b["id"], [row[0]]) if row else []
    if not found:
        raise CommandError(f"There is no entry {entry_id!r} in this book.")
    e = found[0]
    e["history"] = audit.trail(conn, "entry", e["id"])
    return e


def audit_log(conn, firm_id, book_id, limit=50) -> list[dict]:
    b = _book(conn, firm_id, book_id)
    return audit.rows(conn,
        "select e.at, e.action, e.table_name, e.row_id, e.after, e.via, a.kind as actor_kind, a.name as actor "
        "from audit_event e join actor a on a.id = e.actor_id where e.book_id = %s order by e.id desc limit %s",
        (b["id"], min(int(limit), 500)))


# ---- the firm's logo

def firm_logo(conn, firm_id, with_data: bool = False) -> dict | None:
    """The firm's logo: {content_type, size, updated_at, updated_by} (and data, the image's bytes, with with_data),
    or None when the firm has none."""
    return audit.one(conn,
        "select l.content_type, octet_length(l.data) as size, l.updated_at, a.name as updated_by"
        + (", l.data" if with_data else "") +
        " from firm_logo l join actor a on a.id = l.updated_by where l.firm_id = %s", (firm_id,))


# ---- the firm's client list and one client's home page

MONEY_TYPES = ("Bank", "Credit Card")


def _last_month_end(today: date) -> date:
    return today.replace(day=1) - timedelta(days=1)


def firm_clients(conn, firm_id, text="", today=None) -> dict:
    """The firm's client list: one row per active book with what waits on it. Counts and dates only.

    month_end is the last month end before today. Per client: closed_through; to_review (bank and card lines
    still waiting in the inbox); money_accounts (active bank and card accounts with anything posted through
    month_end); unreconciled_accounts (those not reconciled through month_end) and never_reconciled_accounts;
    reconciled_through_oldest (the earliest date any of them is reconciled through, null when none is);
    banks_to_reconnect (bank feeds that stopped, or whose permission runs out within a week, as of now);
    last_entry_date."""
    from . import feeds
    today = _date(today, "today") if today else date.today()
    end = _last_month_end(today)
    rows = audit.rows(conn,
        "with acct as ("
        "  select a.book_id, (select max(r.statement_date) from reconciliation r "
        "                     where r.account_id = a.id and r.status = 'finished') as through "
        "  from account a join book b on b.id = a.book_id "
        "  where b.firm_id = %(firm)s and a.type = any(%(types)s) and a.active "
        "  and exists (select 1 from line l join entry e on e.id = l.entry_id "
        "              where l.account_id = a.id and e.voided_at is null and e.txn_date <= %(end)s)) "
        "select b.id, b.name, b.legal_name, b.fiscal_year_start_month, b.closed_through, "
        "(select count(*) from bank_line x where x.book_id = b.id and x.status = 'new') as to_review, "
        "(select count(*) from acct where acct.book_id = b.id) as money_accounts, "
        "(select count(*) from acct where acct.book_id = b.id and (acct.through is null or acct.through < %(end)s)) as unreconciled_accounts, "
        "(select count(*) from acct where acct.book_id = b.id and acct.through is null) as never_reconciled_accounts, "
        "(select min(acct.through) from acct where acct.book_id = b.id) as reconciled_through_oldest, "
        f"(select count(*) from bank_feed where book_id = b.id and {feeds.TO_RECONNECT}) as banks_to_reconnect, "
        "(select max(e.txn_date) from entry e where e.book_id = b.id and e.voided_at is null) as last_entry_date "
        "from book b where b.firm_id = %(firm)s and b.active and b.name ilike %(text)s order by lower(b.name)",
        {"firm": firm_id, "types": list(MONEY_TYPES), "end": end, "text": f"%{text or ''}%"})
    return {"today": today, "month_end": end, "clients": rows}


@reports.consistent_read
def client_home(conn, firm_id, book_id, today=None) -> dict:
    """One client's home page. money_accounts: every active bank and card account with its balance in the books and,
    when the bank gave one, the bank's own balance (bank_balance_cents, as of bank_balance_date: bank.bank_balances,
    the newest bank file's closing balance or the last finished reconciliation's ending balance), both the
    account's own way round (cash in the bank positive, what is owed on a card positive), plus to_review and
    feed_through (the date of the newest bank line). pl: last month. expenses: the last 30 days by top-level
    category, the five largest and the rest."""
    b = _book(conn, firm_id, book_id)
    today = _date(today, "today") if today else date.today()
    feed = {r["account_id"]: r for r in audit.rows(conn,
        "select a.id as account_id, "
        "(select count(*) from bank_line x where x.account_id = a.id and x.status = 'new') as to_review, "
        "(select max(x.txn_date) from bank_line x where x.account_id = a.id) as feed_through "
        "from account a where a.book_id = %s and a.type = any(%s)", (b["id"], list(MONEY_TYPES)))}
    from . import bank                       # the bank's own balance: the same figure Bank transactions shows
    said = bank.bank_balances(conn, b["id"])
    money = []
    for a in find_accounts(conn, firm_id, b["id"], as_of=today):
        if a["type"] not in MONEY_TYPES:
            continue
        f = {**feed.get(a["id"], {}), **said.get(a["id"], {})}
        money.append({"id": a["id"], "number": a["number"], "name": a["name"], "type": a["type"],
                      "book_balance_cents": a["balance_cents"] if a["type"] == "Bank" else -a["balance_cents"],
                      "bank_balance_cents": f.get("bank_balance_cents"), "bank_balance_date": f.get("bank_balance_date"),
                      "to_review": f.get("to_review", 0), "feed_through": f.get("feed_through")})
    banks = [a for a in money if a["type"] == "Bank"]
    with_feed = [a for a in banks if a["bank_balance_cents"] is not None]

    end = _last_month_end(today)
    start = end.replace(day=1)
    t = reports.profit_loss(conn, firm_id, b["id"], start, end)["totals"]
    pl = {"label": f"{start:%B %Y}", "month": f"{start:%B}", "start": start, "end": end,
          "income_cents": t["Income"][-1] + t["Other Income"][-1],
          "expense_cents": t["Cost of Goods Sold"][-1] + t["Expense"][-1] + t["Other Expense"][-1],
          "net_cents": t["Net Income"][-1]}

    since = today - timedelta(days=29)
    spent = {}
    sections = reports.profit_loss(conn, firm_id, b["id"], since, today)["sections"]
    for sec in ("Cost of Goods Sold", "Expense", "Other Expense"):
        for r in sections[sec]:
            top = r["account"].split(":")[0]
            spent[top] = spent.get(top, 0) + r["cents"][-1]
    ranked = sorted(spent.items(), key=lambda x: (-x[1], x[0].lower()))
    total = sum(spent.values())
    top5 = [{"name": n, "amount_cents": c} for n, c in ranked[:5]]
    return {"book": book_summary(conn, firm_id, b["id"]), "today": today, "money_accounts": money,
            "total_bank_balance_cents": sum(a["bank_balance_cents"] for a in with_feed) if with_feed else None,
            "total_book_balance_cents": sum(a["book_balance_cents"] for a in banks),
            "pl": pl,
            "expenses": {"start": since, "end": today, "total_cents": total, "top": top5,
                         "other_cents": total - sum(x["amount_cents"] for x in top5)}}


def staff_view(conn, firm_id, actor_id) -> dict:
    """The view a person's screens open in, and whether Better is offered to them (commands.set_staff_view)."""
    return audit.one(conn, "select screen_view as view, better_offered from actor where id = %s and firm_id = %s", (actor_id, firm_id)) \
        or {"view": "familiar", "better_offered": False}


@reports.consistent_read
def month_close(conn, firm_id, book_id, month: str, today=None) -> dict:
    """How far a month (YYYY-MM) is closed. to_review: bank and card lines dated through the month end still waiting in
    the inbox. accounts: each active bank and card account with anything posted through the month end, the date it is
    reconciled through (null: never) and whether that covers the month (reconciled). over: the month has ended. locked:
    the books are closed through its end. The same tests as the statement package's readiness, by account id."""
    b = _book(conn, firm_id, book_id)
    try:
        start = date.fromisoformat(f"{month}-01")
    except ValueError:
        raise CommandError(f"The month must be written YYYY-MM, not {month!r}.") from None
    end = date(start.year + (start.month == 12), start.month % 12 + 1, 1) - timedelta(days=1)
    today = _date(today, "today") if today else date.today()
    names = account_names(conn, b["id"])
    accounts = audit.rows(conn,
        "select a.id, a.type, (select max(r.statement_date) from reconciliation r where r.account_id = a.id and r.status = 'finished') "
        "as reconciled_through from account a where a.book_id = %s and a.type = any(%s) and a.active "
        "and exists (select 1 from line l join entry e on e.id = l.entry_id where l.account_id = a.id and e.voided_at is null "
        "and e.txn_date <= %s) order by a.number nulls last, a.name", (b["id"], list(MONEY_TYPES), end))
    for a in accounts:
        a["name"] = names[a["id"]]
        a["reconciled"] = a["reconciled_through"] is not None and a["reconciled_through"] >= end
    waiting = conn.execute("select count(*) from bank_line where book_id = %s and status = 'new' and txn_date <= %s",
                           (b["id"], end)).fetchone()[0]
    return {"month": f"{start:%Y-%m}", "end": end, "over": end < today, "to_review": waiting, "accounts": accounts,
            "closed_through": b["closed_through"], "locked": b["closed_through"] is not None and b["closed_through"] >= end}


def next_entry_number(conn, firm_id, book_id) -> int:
    """The number the next entry posted in the book will take (every kind shares one run of numbers). The journal
    entry screen shows it before the entry is saved; another entry posted first takes it instead."""
    b = _book(conn, firm_id, book_id)
    row = conn.execute("select next_number from entry_sequence where book_id = %s", (b["id"],)).fetchone()
    return row[0] if row else 1
