"""Entries (journal entries and everything else in the register).

Reads: search, one entry (with the bank lines that point at it), one account's register. Writes, each through c.write so it has a dry run:
    POST /api/books/{book}/entries                     cmd.post_entry(date, lines, kind=, memo=, doc_number=, contact=)
    POST /api/books/{book}/entries/{entry}/void        cmd.void_entry(entry_id, reason)
    POST /api/books/{book}/entries/{entry}/replace     cmd.replace_entry(entry_id, date, lines, reason=, ...)
The same calls the post_entry, void_entry and replace_entry tools in ledger/server.py make. An entry is never
edited in place: replace voids it and posts the corrected one linked to it.

The Expense, Check, Bank deposit, Transfer, Credit card credit and Pay down credit card screens post through one more
route, the post_transaction tool's call (ledger/forms.py turns what the screen holds into signed lines, then posts
or replaces):
    POST /api/books/{book}/forms/{kind}                forms.post_transaction; kind: expense | check | deposit | transfer
                                                       | card_credit | card_payment
GET .../entries/{entry} also gives `form`: the entry read back in that screen's shape (forms.shape), or null.
"""
from datetime import date, timedelta

from ..core import get, post
from ... import bank, commands as cmd, forms, queries, recon, reports
from ...errors import CommandError

routes = []

LINE_KEYS = ("account", "debit", "credit", "description", "class", "contact")
PAGE = 500   # the most entries queries.find_entries gives in one call
BANK_WINDOW_DAYS = 120   # how far from an entry's date the bank lines decided into it are looked for


@get(routes, "/api/books/{book}/entries")
def find_entries(c):
    """Entries with their lines, newest first. Filters: start, end, text, account, contact, kind, min_amount,
    max_amount (dollars), include_void, limit."""
    lo, hi = c.text("min_amount"), c.text("max_amount")
    return queries.find_entries(c.conn, c.firm_id, c.book_id, start=c.text("start"), end=c.text("end"),
                                text=c.text("text", ""), account=c.text("account"), contact=c.text("contact"),
                                kind=c.text("kind"), min_cents=cmd.cents(lo) if lo else None,
                                max_cents=cmd.cents(hi) if hi else None, include_void=c.flag("include_void"),
                                limit=c.number("limit", 50))


@get(routes, "/api/books/{book}/entry-kinds")
def entry_kinds(c):
    """The kinds an entry can have, as post_entry takes them."""
    return list(cmd.KINDS)


@get(routes, "/api/books/{book}/next-entry-number")
def next_entry_number(c):
    """The number the next entry posted in this book will take: the journal entry screen shows it in its title."""
    return {"number": queries.next_entry_number(c.conn, c.firm_id, c.book_id)}


def _all_entries(c, account_id, start, end) -> dict:
    """Every posted entry touching the account in the period, by id. find_entries gives 500 at most, newest
    first, so a busy account is read in steps, each ending on the oldest date of the step before."""
    found, upto = {}, end
    while True:
        batch = queries.find_entries(c.conn, c.firm_id, c.book_id, start=start, end=upto, account=account_id, limit=PAGE)
        new = [e for e in batch if e["id"] not in found]
        found.update((e["id"], e) for e in new)
        if len(batch) < PAGE or not new:
            return found
        upto = min(e["txn_date"] for e in batch)


def _reconciled(c, account) -> tuple[callable, set]:
    """(a test for "this ledger line is in a finished reconciliation", the ids of the lines cleared so far in the
    one in progress), from what the reconciliation reports and recon.status give. A statement's report lists its
    cleared lines. A baseline cleared every line that was on the account then and dated by its date, except the
    ones it lists as outstanding."""
    if account["type"] not in bank.MONEY_TYPES:
        return (lambda line_id, txn_date, created_at: False), set()
    cleared, baselines, in_progress = set(), [], set()
    for r in recon.list_reconciliations(c.conn, c.firm_id, c.book_id, account["id"]):
        if r["status"] == "open":
            now = recon.status(c.conn, c.firm_id, c.book_id, account["id"], limit=10 ** 6)
            in_progress = {str(x["line_id"]) for x in now["cleared"]}
        if r["status"] != "finished":
            continue
        rep = recon.report(c.conn, c.firm_id, c.book_id, r["id"])
        if r["kind"] == "baseline":
            baselines.append((r["statement_date"], r["finished_at"], {str(x["line_id"]) for x in rep.get("outstanding", [])}))
        else:
            cleared.update(str(x["line_id"]) for x in rep.get("cleared", []))

    def test(line_id, txn_date, created_at):
        if str(line_id) in cleared:
            return True
        return any(txn_date <= as_of and (done is None or created_at <= done) and str(line_id) not in out
                   for as_of, done, out in baselines)
    return test, in_progress


@get(routes, "/api/books/{book}/register")
def register(c):
    """One account's register for a period: each posted line on the account, oldest first, with the other side of
    its entry (one account, or split over several), the running balance (signed debit-positive, as the general
    ledger gives it) and whether the line is in a finished reconciliation (reconciled) or cleared in the one in
    progress (cleared). start defaults to the first day of the fiscal year, end to today."""
    return reports.in_snapshot(c.conn, lambda: _register(c))


def _register(c):
    a = cmd.resolve_account(c.conn, c.book_id, c.need("account"))
    today = date.today()
    end = cmd._date(c.text("end", today), "end")
    start = cmd._date(c.text("start") or reports.fy_start(c.book["fiscal_year_start_month"], min(end, today)), "start")
    names = cmd.account_names(c.conn, c.book_id)
    gl = reports.general_ledger(c.conn, c.firm_id, c.book_id, start, end, account=a["id"])
    gl = gl[0] if gl else {"opening_cents": 0, "closing_cents": 0, "rows": []}
    entries = _all_entries(c, a["id"], start, end) if gl["rows"] else {}
    is_reconciled, in_progress = _reconciled(c, a)
    mine = {}   # entry id -> its lines on this account still to hand out, in line order (as the general ledger lists them)
    rows = []
    for r in gl["rows"]:
        e = entries.get(r["entry_id"])
        lines = e["lines"] if e else []
        if r["entry_id"] not in mine:
            mine[r["entry_id"]] = [ln for ln in lines if ln["account_id"] == a["id"]]
        own = mine[r["entry_id"]].pop(0) if mine[r["entry_id"]] else None
        others = list(dict.fromkeys(ln["account_id"] for ln in lines if ln["account_id"] != a["id"]))
        rows.append({
            "entry_id": r["entry_id"], "line_id": own["line_id"] if own else None, "number": r["number"], "date": r["date"],
            "kind": r["kind"], "doc_number": r["doc_number"], "payee": r["contact"], "memo": r["memo"], "class": r["class"],
            "other_account_id": others[0] if len(others) == 1 else None,
            "other_account": names.get(others[0]) if len(others) == 1 else None, "split": len(others) > 1,
            "amount_cents": r["amount_cents"], "balance_cents": r["balance_cents"],
            "reconciled": bool(own and e and is_reconciled(own["line_id"], e["txn_date"], e["created_at"])),
            "cleared": bool(own and str(own["line_id"]) in in_progress),
        })
    return {"account": {"id": a["id"], "number": a["number"], "name": names[a["id"]], "type": a["type"], "active": a["active"]},
            "start": start, "end": end, "opening_cents": gl["opening_cents"], "closing_cents": gl["closing_cents"], "rows": rows}


def _bank_lines(c, e) -> list[dict]:
    """The bank lines decided into this entry (posted as it, or matched to it), from bank.list_lines: what the
    screen needs to say that voiding or correcting the entry would leave them pointing at a void entry."""
    out = []
    start, end = e["txn_date"] - timedelta(days=BANK_WINDOW_DAYS), e["txn_date"] + timedelta(days=BANK_WINDOW_DAYS)
    for account_id in dict.fromkeys(ln["account_id"] for ln in e["lines"]):
        if cmd.resolve_account(c.conn, c.book_id, account_id)["type"] not in bank.MONEY_TYPES:
            continue
        for status in ("posted", "matched"):
            for r in bank.list_lines(c.conn, c.firm_id, c.book_id, status=status, account=account_id, start=start, end=end, limit=1000):
                if r["entry_number"] == e["number"] or any(a["number"] == e["number"] for a in r["also_entries"]):
                    out.append({"id": r["id"], "status": status, "account_id": account_id, "account": r["account"],
                                "txn_date": r["txn_date"], "amount_cents": r["amount_cents"], "description": r["description"]})
    return out


@get(routes, "/api/books/{book}/entries/{entry}")
def get_entry(c):
    """One entry by id or by its number in the book, with its lines and history, and bank_lines: the bank lines
    posted as it or matched to it, and form: the entry as its Expense, Check, Deposit or Transfer screen holds it
    (null when it is another kind or does not fit the screen)."""
    e = queries.get_entry(c.conn, c.firm_id, c.book_id, c.path["entry"])
    e["bank_lines"] = _bank_lines(c, e)
    e["form"] = forms.shape(c.conn, e)
    return e


# ---- writes

def _lines(c) -> list[dict]:
    """The lines as sent: [{account, debit | credit (dollar strings), description, class, contact}]. Empty strings
    count as not given. Everything else is checked by the command."""
    sent = c.body.get("lines")
    if not isinstance(sent, list) or not all(isinstance(x, dict) for x in sent):
        raise CommandError("lines must be a list of lines, each with an account and a debit or a credit.")
    out = []
    for ln in sent:
        line = {}
        for k in LINE_KEYS:
            v = ln.get(k)
            v = v.strip() if isinstance(v, str) else v
            if v not in (None, ""):
                line[k] = v
        out.append(line)
    return out


def _entry_id(c):
    return queries.get_entry(c.conn, c.firm_id, c.book_id, c.path["entry"])["id"]


@post(routes, "/api/books/{book}/entries")
def post_entry(c):
    """Post one balanced entry. Body: date, lines, and optionally kind (journal), memo, doc_number, contact."""
    return c.write(cmd.post_entry, c.need("date"), _lines(c), kind=c.text("kind", "journal"), memo=c.text("memo"),
                   doc_number=c.text("doc_number"), contact=c.text("contact"))


@post(routes, "/api/books/{book}/entries/{entry}/void")
def void_entry(c):
    """Void an entry in an open period. It stays in the book marked void. Body: reason."""
    return c.write(cmd.void_entry, _entry_id(c), c.need("reason"))


@post(routes, "/api/books/{book}/entries/{entry}/replace")
def replace_entry(c):
    """Correct an entry: void it and post the corrected one linked to it. Body: date, lines, reason, and
    optionally kind (the old one is kept when left out), memo, doc_number, contact."""
    fields = {"memo": c.text("memo"), "doc_number": c.text("doc_number"), "contact": c.text("contact")}
    if c.text("kind"):
        fields["kind"] = c.text("kind")
    return c.write(cmd.replace_entry, _entry_id(c), c.need("date"), _lines(c), reason=c.need("reason"), **fields)


# ---- the Expense, Check, Deposit and Transfer screens

@post(routes, "/api/books/{book}/forms/{kind}")
def post_form(c):
    """Post an expense, check, deposit, transfer, card_credit or card_payment from what its screen holds:
    forms.post_transaction, the call the post_transaction tool makes. expense, check, deposit, card_credit: account,
    lines (and contact, the payee, on all but a deposit); transfer: from_account, to_account, amount; card_payment:
    from_account (the bank), to_account (the card), amount, and optionally contact. All: date, and optionally
    doc_number and memo. With replaces (an entry id or number) and reason it corrects that entry instead."""
    kind = c.path["kind"]
    if kind not in forms.KINDS:
        raise CommandError(f"There is no {kind!r} screen. Use one of: {', '.join(forms.KINDS)}.")
    return c.write(forms.post_transaction, kind, c.text("date"), account=c.text("account"), lines=c.body.get("lines"),
                   contact=c.text("contact"), from_account=c.text("from_account"), to_account=c.text("to_account"),
                   amount=c.text("amount"), memo=c.text("memo"), doc_number=c.text("doc_number"), replaces=c.text("replaces"),
                   reason=c.text("reason"))
