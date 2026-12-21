"""Reconciliation: agree a bank or card account to its statement, line by line.

start -> lines the bank feed already proves are cleared at once -> a person clears or unclears the rest ->
finish, only when opening + cleared = the statement's ending balance. The finished reconciliation is frozen with
its report; undo (the latest only) is the way back.

Balances are the account's own way round: a bank account's is what is in it, a card's is what is owed. Line
amounts are shown signed as bank lines are: + money in (a deposit, a card payment), - money out.

A converted book starts with a baseline: every line on the account up to a date counts as cleared before this
system, except what was still outstanding then. Items the bank feed shows clearing after that date are found
on their own; the balance on that date must then tie to the statement's.

A line is proven when the bank lines matched or posted to it (or, for a lumped deposit, to all of its parts) add
up to it. It is proven by the latest of their dates.
"""
from collections import defaultdict
from datetime import date

from . import audit, commands as cmd
from .bank import _money_account
from .commands import _date, _tx, _uuid, book as _book, cents
from .errors import CommandError

LIST_LIMIT = 300


def _factor(account: dict) -> int:
    return -1 if account["type"] == "Credit Card" else 1


def _evidence(conn, book_id, account_id) -> dict:
    """{ledger line on the account: (bank total, first date, last date)} from bank lines decided into the ledger.
    A bank line matched to one line of a lumped entry counts toward that entry's line on this account."""
    rows = conn.execute(
        "select bl.txn_date, bl.amount_cents - coalesce((select sum(x.amount_cents) from line x where x.id = any(bl.also_line_ids)), 0), "
        "case when l.account_id = %s then l.id else "
        " (select case when count(*) = 1 then min(x.id::text)::uuid end from line x where x.entry_id = l.entry_id and x.account_id = %s) end "
        "from bank_line bl join line l on l.id = bl.line_id "
        "where bl.book_id = %s and bl.account_id = %s and bl.status in ('posted', 'matched') "
        # a bank line matched to several ledger lines (schema 007): each of the others is proven by its own amount,
        # and the first line by what is left; the trigger keeps them adding up to the bank line
        "union all select bl.txn_date, x.amount_cents, x.id from bank_line bl join line x on x.id = any(bl.also_line_ids) "
        "where bl.book_id = %s and bl.account_id = %s and bl.status in ('posted', 'matched')",
        (account_id, account_id, book_id, account_id, book_id, account_id)).fetchall()
    ev = defaultdict(lambda: [0, date.max, date.min])
    for d, amt, side in rows:
        if side is None:
            continue
        e = ev[side]
        e[0] += amt
        e[1] = min(e[1], d)
        e[2] = max(e[2], d)
    return {k: tuple(v) for k, v in ev.items()}


def _lines(conn, account_id, *, through=None, uncleared=False, rec_id=None) -> list[dict]:
    """Ledger lines on the account (entries not void), oldest first."""
    return audit.rows(conn,
        "select l.id as line_id, l.amount_cents, e.txn_date, e.number, e.doc_number, e.kind, "
        "coalesce(l.description, e.memo) as description, c.name as contact, cl.reconciliation_id, "
        "(select case when count(*) = 1 then min(oa.name) else 'Split' end from line o join account oa on oa.id = o.account_id "
        " where o.entry_id = l.entry_id and o.account_id <> l.account_id) as other_account "
        "from line l join entry e on e.id = l.entry_id left join contact c on c.id = coalesce(l.contact_id, e.contact_id) "
        "left join cleared_line cl on cl.line_id = l.id "
        "where l.account_id = %s and e.voided_at is null and (%s::date is null or e.txn_date <= %s) "
        "and (not %s or cl.line_id is null) and (%s::uuid is null or cl.reconciliation_id = %s) "
        "order by e.txn_date, e.number, l.line_no",
        (account_id, through, through, uncleared, rec_id, rec_id))


def _open_rec(conn, book_id, account_id, lock=True) -> dict:
    r = audit.one(conn, f"select * from reconciliation where book_id = %s and account_id = %s and status = 'open'"
                        f"{' for update' if lock else ''}", (book_id, account_id))
    if r is None:
        raise CommandError("There is no reconciliation in progress on that account: start one.")
    return r


def _last_finished(conn, book_id, account_id):
    return audit.one(conn, "select * from reconciliation where book_id = %s and account_id = %s and status = 'finished' "
                           "order by statement_date desc limit 1", (book_id, account_id))


def _clear(conn, rec_id, actor_id, line_ids) -> int:
    if not line_ids:
        return 0
    return conn.execute("insert into cleared_line (line_id, reconciliation_id, cleared_by) select unnest(%s::uuid[]), %s, %s "
                        "on conflict (line_id) do nothing", (list(line_ids), rec_id, actor_id)).rowcount


def _proven(conn, book_id, account_id, by, after=None) -> list:
    """Uncleared lines the bank feed proves in full by a date (and, with after, only since that date)."""
    ev = _evidence(conn, book_id, account_id)
    return [l["line_id"] for l in _lines(conn, account_id, uncleared=True)
            if l["line_id"] in ev and ev[l["line_id"]][2] <= by and ev[l["line_id"]][0] == l["amount_cents"]
            and (after is None or ev[l["line_id"]][2] > after)]


# ---- baseline

@_tx
def set_baseline(conn, firm_id, book_id, actor_id, account, as_of, balance, *, outstanding=None, via=None) -> dict:
    """Start a converted account: every line dated on or before as_of counts as cleared, except the items still
    outstanding then, and the account's cleared balance must equal the statement balance on that date. Items the
    bank feed shows clearing after as_of are found as outstanding on their own; outstanding names any others
    (ledger line ids). Only for an account with no reconciliation yet."""
    b = _book(conn, firm_id, book_id)
    a = _money_account(conn, b["id"], account)
    f = _factor(a)
    as_of = _date(as_of, "baseline date")
    bal = cents(balance, "balance")
    if conn.execute("select 1 from reconciliation where account_id = %s and status <> 'undone'", (a["id"],)).fetchone():
        raise CommandError(f"{a['name']} already has reconciliations; a baseline is only the first.")
    lines = _lines(conn, a["id"], through=as_of)
    ev = _evidence(conn, b["id"], a["id"])
    found = {l["line_id"] for l in lines if l["line_id"] in ev and ev[l["line_id"]][1] > as_of and ev[l["line_id"]][0] == l["amount_cents"]}
    named = {_uuid(x) for x in outstanding or []}
    known = {l["line_id"] for l in lines}
    if named - known:
        raise CommandError(f"{len(named - known)} of the outstanding lines are not on {a['name']} on or before {as_of}.")
    out = found | named
    cleared = [l for l in lines if l["line_id"] not in out]
    got = f * sum(l["amount_cents"] for l in cleared)
    if got != bal:
        diff = bal - got
        hint = [l for l in cleared if -f * l["amount_cents"] == diff]
        raise CommandError(
            f"Lines on {a['name']} through {as_of} come to {cmd.money(f * sum(l['amount_cents'] for l in lines))}; less "
            f"{len(out)} outstanding item(s) ({cmd.money(f * sum(l['amount_cents'] for l in lines if l['line_id'] in out))}), "
            f"the cleared balance is {cmd.money(got)}, not the statement's {cmd.money(bal)} (off by {cmd.money(diff)}). "
            "Name the other items still outstanding on that date." +
            (f" Entry {hint[0]['number']} ({hint[0]['txn_date']}) is exactly the difference." if hint else ""))
    rid = conn.execute("insert into reconciliation (book_id, account_id, kind, statement_date, opening_cents, ending_cents, created_by) "
                       "values (%s, %s, 'baseline', %s, 0, %s, %s) returning id", (b["id"], a["id"], as_of, bal, actor_id)).fetchone()[0]
    _clear(conn, rid, actor_id, [l["line_id"] for l in cleared])
    report = {"account": a["name"], "kind": "baseline", "as_of": as_of, "balance_cents": bal, "cleared_lines": len(cleared),
              "outstanding": [_item(l) for l in lines if l["line_id"] in out]}
    conn.execute("update reconciliation set status = 'finished', finished_by = %s, finished_at = now(), report = %s where id = %s",
                 (actor_id, audit.jsonb(report), rid))
    audit.record(conn, firm_id, b["id"], actor_id, "baseline", "reconciliation", rid,
                 after={"account": a["name"], "as_of": as_of, "balance_cents": bal, "outstanding": len(out)}, via=via)
    return {"reconciliation_id": rid, **report}


# ---- a statement

@_tx
def start(conn, firm_id, book_id, actor_id, account, statement_date, ending, *, opening=None, service_charge=None,
          interest=None, via=None) -> dict:
    """Begin reconciling an account to a statement. The opening balance is the last reconciliation's ending (give
    opening only for an account's first, when it has no baseline). Lines the bank feed proves by the statement
    date are cleared at once.

    service_charge and interest, each {amount, account, date} (date defaults to the statement date), post what the
    statement shows and the books do not have yet: a service charge to an expense account, interest earned to an
    income account. Each is one entry through post_entry, cleared in this reconciliation; the result lists them
    under posted. Leave them out when the charge is already in the books (it came in with the bank feed)."""
    b = _book(conn, firm_id, book_id)
    a = _money_account(conn, b["id"], account)
    sd = _date(statement_date, "statement date")
    end = cents(ending, "ending balance")
    if audit.one(conn, "select 1 as x from reconciliation where account_id = %s and status = 'open'", (a["id"],)):
        raise CommandError(f"A reconciliation of {a['name']} is already in progress: finish or undo it first.")
    last = _last_finished(conn, b["id"], a["id"])
    if last:
        if sd <= last["statement_date"]:
            raise CommandError(f"{a['name']} is reconciled through {last['statement_date']}; the next statement ends after that.")
        if opening is not None and cents(opening, "opening balance") != last["ending_cents"]:
            raise CommandError(f"The opening balance must be the last reconciliation's ending, {cmd.money(last['ending_cents'])} "
                               f"({last['statement_date']}). If the statement says otherwise, undo that reconciliation and redo it.")
        op = last["ending_cents"]
    else:
        op = cents(opening, "opening balance") if opening is not None else 0
    rid = conn.execute("insert into reconciliation (book_id, account_id, kind, statement_date, opening_cents, ending_cents, created_by) "
                       "values (%s, %s, 'statement', %s, %s, %s, %s) returning id", (b["id"], a["id"], sd, op, end, actor_id)).fetchone()[0]
    n = _clear(conn, rid, actor_id, _proven(conn, b["id"], a["id"], sd))
    posted = [x for x in (_statement_item(conn, firm_id, b, actor_id, a, rid, sd, "service_charge", service_charge, via),
                          _statement_item(conn, firm_id, b, actor_id, a, rid, sd, "interest", interest, via)) if x]
    audit.record(conn, firm_id, b["id"], actor_id, "start", "reconciliation", rid,
                 after={"account": a["name"], "statement_date": sd, "opening_cents": op, "ending_cents": end, "auto_cleared": n,
                        "posted": [x["number"] for x in posted]}, via=via)
    out = status(conn, firm_id, b["id"], a["id"])
    out["auto_cleared"] = n
    out["posted"] = posted
    return out


def _statement_item(conn, firm_id, b, actor_id, a, rec_id, sd, what, item, via):
    """Post a service charge or interest earned from the statement and clear its line in the reconciliation.
    A charge takes money out of the account (credits a bank account, adds to what a card owes); interest puts it in."""
    if not item or item.get("amount") in (None, "", "0", "0.00", 0):
        return None
    label = "Service charge" if what == "service_charge" else "Interest earned"
    amt = cents(item["amount"], label.lower())
    if amt <= 0:
        raise CommandError(f"The {label.lower()} is an amount above zero.")
    if not item.get("account"):
        raise CommandError(f"Choose the {'expense' if what == 'service_charge' else 'income'} account for the {label.lower()}.")
    other = cmd.resolve_account(conn, b["id"], item["account"])
    if other["id"] == a["id"]:
        raise CommandError(f"The {label.lower()} goes to another account than {a['name']}.")
    d = _date(item["date"], f"{label.lower()} date") if item.get("date") else sd
    if d > sd:
        raise CommandError(f"The {label.lower()} is dated {d}, after the statement ends ({sd}).")
    mine, theirs = ("credit", "debit") if what == "service_charge" else ("debit", "credit")
    e = cmd.post_entry(conn, firm_id, b["id"], actor_id, d,
                       [{"account": str(a["id"]), mine: cmd.money(amt)[1:], "description": label},
                        {"account": str(other["id"]), theirs: cmd.money(amt)[1:], "description": label}],
                       kind=("expense" if what == "service_charge" else "deposit") if a["type"] == "Bank" else "journal",
                       memo=label, via=via)
    line = conn.execute("select id from line where entry_id = %s and account_id = %s", (e["entry_id"], a["id"])).fetchone()[0]
    _clear(conn, rec_id, actor_id, [line])
    return {"what": what, "entry_id": e["entry_id"], "number": e["number"], "date": d, "amount_cents": amt, "account": other["name"]}


@_tx
def edit_statement(conn, firm_id, book_id, actor_id, account, *, statement_date=None, ending=None, opening=None, via=None) -> dict:
    """Change the statement date or ending balance of the reconciliation in progress, keeping what is cleared in it.
    The date still has to be after the last finished reconciliation's. Moved earlier, lines that no longer belong
    go back to uncleared: those dated after the new date with no bank line proving them by it, and those the bank
    feed shows clearing after it. Moved later, lines the bank feed proves in the newly covered days are cleared, as
    start does. The opening balance can change only on an account's first reconciliation with no baseline."""
    b = _book(conn, firm_id, book_id)
    a = _money_account(conn, b["id"], account)
    r = _open_rec(conn, b["id"], a["id"])
    if statement_date is None and ending is None and opening is None:
        raise CommandError("Give the statement date or the ending balance to change.")
    was = {"statement_date": r["statement_date"], "opening_cents": r["opening_cents"], "ending_cents": r["ending_cents"]}
    sd = _date(statement_date, "statement date") if statement_date is not None else r["statement_date"]
    end = cents(ending, "ending balance") if ending is not None else r["ending_cents"]
    op = r["opening_cents"]
    last = _last_finished(conn, b["id"], a["id"])
    if last and sd <= last["statement_date"]:
        raise CommandError(f"{a['name']} is reconciled through {last['statement_date']}; the next statement ends after that.")
    if opening is not None:
        op = cents(opening, "opening balance")
        if last and op != last["ending_cents"]:
            raise CommandError(f"The opening balance must be the last reconciliation's ending, {cmd.money(last['ending_cents'])} "
                               f"({last['statement_date']}). If the statement says otherwise, undo that reconciliation and redo it.")
    now = {"statement_date": sd, "opening_cents": op, "ending_cents": end}
    if now == was:
        raise CommandError(f"Nothing to change: the statement already ends {sd} at {cmd.money(end)}.")
    conn.execute("update reconciliation set statement_date = %s, opening_cents = %s, ending_cents = %s where id = %s",
                 (sd, op, end, r["id"]))
    gone, added = [], 0
    if sd < was["statement_date"]:
        ev = _evidence(conn, b["id"], a["id"])
        for l in _lines(conn, a["id"], rec_id=r["id"]):
            e = ev.get(l["line_id"])
            if (l["txn_date"] > sd and not (e and e[2] <= sd)) or (e and e[2] > sd and e[0] == l["amount_cents"]):
                gone.append(l["line_id"])
        if gone:
            conn.execute("delete from cleared_line where reconciliation_id = %s and line_id = any(%s)", (r["id"], gone))
    elif sd > was["statement_date"]:
        added = _clear(conn, r["id"], actor_id, _proven(conn, b["id"], a["id"], sd, after=was["statement_date"]))
    audit.record(conn, firm_id, b["id"], actor_id, "edit", "reconciliation", r["id"], before=was,
                 after={**now, "auto_cleared": added, "lines_uncleared": len(gone)}, via=via)
    out = status(conn, firm_id, b["id"], a["id"])
    out.update({"auto_cleared": added, "lines_uncleared": len(gone), "was": was})
    return out


@_tx
def set_cleared(conn, firm_id, book_id, actor_id, account, line_ids, cleared: bool = True, *, via=None) -> dict:
    """Clear (or unclear) ledger lines in the reconciliation in progress. A line can be cleared if it is dated by
    the statement date, or the bank feed proves it by then."""
    b = _book(conn, firm_id, book_id)
    a = _money_account(conn, b["id"], account)
    r = _open_rec(conn, b["id"], a["id"])
    ids = list(dict.fromkeys(_uuid(x) for x in line_ids or []))
    if not ids or None in ids:
        raise CommandError("Give the ledger line ids (reconciliation_status lists them).")
    if cleared:
        ok = {l["line_id"]: l for l in _lines(conn, a["id"], uncleared=True)}
        ev = _evidence(conn, b["id"], a["id"])
        bad = [i for i in ids if i not in ok or (ok[i]["txn_date"] > r["statement_date"]
                                                 and not (i in ev and ev[i][2] <= r["statement_date"]))]
        if bad:
            raise CommandError(f"{len(bad)} of those lines cannot be cleared: not on {a['name']}, already cleared, void, or "
                               f"dated after {r['statement_date']} with no bank line proving them by then.")
        n = _clear(conn, r["id"], actor_id, ids)
    else:
        n = conn.execute("delete from cleared_line where reconciliation_id = %s and line_id = any(%s)", (r["id"], ids)).rowcount
        if n != len(ids):
            raise CommandError(f"{len(ids) - n} of those lines are not cleared in this reconciliation.")
    audit.record(conn, firm_id, b["id"], actor_id, "clear" if cleared else "unclear", "reconciliation", r["id"],
                 after={"lines": [str(i) for i in ids]}, via=via)
    s = status(conn, firm_id, b["id"], a["id"])
    return {"changed": n, **{k: s[k] for k in ("cleared_balance_cents", "ending_cents", "difference_cents", "ready")}}


def _item(l) -> dict:
    """One ledger line as the lists and the kept report show it. account: the other side of its entry (the one
    account's name, or Split)."""
    return {"line_id": l["line_id"], "date": l["txn_date"], "entry_number": l["number"], "doc_number": l["doc_number"],
            "kind": l["kind"], "description": l["description"], "contact": l["contact"], "amount_cents": l["amount_cents"],
            "account": l.get("other_account")}


def status(conn, firm_id, book_id, account, reconciliation_id=None, *, limit: int = LIST_LIMIT) -> dict:
    """Where a reconciliation stands: cleared totals, the difference, what is left uncleared by the statement date,
    the lines cleared in it so far (an open one only: its report lists them once finished), bank lines still in the
    inbox, and lines whose clearing alone would balance it. The open one by default. Each list stops at limit.
    Each line has account (the other side of its entry) and bank_cleared (the bank feed shows it by the date)."""
    b = _book(conn, firm_id, book_id)
    a = _money_account(conn, b["id"], account)
    f = _factor(a)
    if reconciliation_id:
        r = audit.one(conn, "select * from reconciliation where id = %s and account_id = %s", (_uuid(reconciliation_id), a["id"]))
        if r is None:
            raise CommandError("There is no such reconciliation of that account.")
    else:
        r = _open_rec(conn, b["id"], a["id"], lock=False)
    sd = r["statement_date"]
    cl = _lines(conn, a["id"], rec_id=r["id"])
    ins = [l for l in cl if l["amount_cents"] > 0]
    outs = [l for l in cl if l["amount_cents"] < 0]
    cleared_bal = r["opening_cents"] + f * sum(l["amount_cents"] for l in cl)
    diff = r["ending_cents"] - cleared_bal
    ev = _evidence(conn, b["id"], a["id"])
    unc = [l for l in _lines(conn, a["id"], uncleared=True)
           if l["txn_date"] <= sd or (l["line_id"] in ev and ev[l["line_id"]][2] <= sd)] if r["status"] == "open" else []
    partly = [l for l in unc if l["line_id"] in ev and ev[l["line_id"]][0] != l["amount_cents"]]
    hints = []
    if diff:
        hints += [f"Clearing entry {l['number']} ({l['txn_date']}, {cmd.money(l['amount_cents'])}) would balance it."
                  for l in unc if f * l["amount_cents"] == diff][:3]
        hints += [f"Unclearing entry {l['number']} ({l['txn_date']}, {cmd.money(l['amount_cents'])}) would balance it."
                  for l in cl if f * l["amount_cents"] == -diff][:3]
    inbox = conn.execute("select count(*) from bank_line where account_id = %s and status = 'new' and txn_date <= %s", (a["id"], sd)).fetchone()[0]
    if inbox:
        hints.insert(0, f"{inbox} bank line(s) dated by {sd} are still in the inbox: post or match them, and their lines clear.")
    for l in partly:
        hints.append(f"Entry {l['number']} ({cmd.money(l['amount_cents'])}) is only partly matched by bank lines "
                     f"({cmd.money(ev[l['line_id']][0])} so far): it lumps items, some not on this statement or still in the inbox.")

    def seen(l):    # bank_cleared: the bank feed shows the whole line by the statement date
        e = ev.get(l["line_id"])
        return {**_item(l), "bank_cleared": bool(e and e[0] == l["amount_cents"] and e[2] <= sd)}
    return {"reconciliation_id": r["id"], "account": a["name"], "kind": r["kind"], "status": r["status"], "statement_date": sd,
            "opening_cents": r["opening_cents"], "ending_cents": r["ending_cents"],
            "cleared_in": {"count": len(ins), "total_cents": sum(l["amount_cents"] for l in ins)},
            "cleared_out": {"count": len(outs), "total_cents": sum(l["amount_cents"] for l in outs)},
            "cleared_balance_cents": cleared_bal, "difference_cents": diff, "ready": diff == 0 and r["status"] == "open",
            "bank_lines_in_inbox": inbox, "hints": hints, "uncleared_count": len(unc),
            "uncleared": [seen(l) for l in unc[:limit]],
            "cleared": [seen(l) for l in cl[:limit]] if r["status"] == "open" else []}


@_tx
def finish(conn, firm_id, book_id, actor_id, account, *, via=None) -> dict:
    """Finish the reconciliation in progress: only with a zero difference. Freezes it and keeps its report."""
    b = _book(conn, firm_id, book_id)
    a = _money_account(conn, b["id"], account)
    f = _factor(a)
    r = _open_rec(conn, b["id"], a["id"])
    s = status(conn, firm_id, b["id"], a["id"])
    if s["difference_cents"]:
        raise CommandError(f"The reconciliation is off by {cmd.money(s['difference_cents'])}: cleared balance "
                           f"{cmd.money(s['cleared_balance_cents'])}, statement {cmd.money(s['ending_cents'])}. " + " ".join(s["hints"]))
    sd = r["statement_date"]
    # sum() gives a numeric: keep whole cents as an int, so the kept report holds a number like every other amount
    book_bal = f * int(conn.execute("select coalesce(sum(l.amount_cents), 0) from line l join entry e on e.id = l.entry_id "
                                    "where l.account_id = %s and e.voided_at is null and e.txn_date <= %s", (a["id"], sd)).fetchone()[0])
    outstanding = [l for l in _lines(conn, a["id"], through=sd, uncleared=True)]
    early = audit.rows(conn, "select l.amount_cents from cleared_line c join line l on l.id = c.line_id join entry e on e.id = l.entry_id "
                             "where l.account_id = %s and e.txn_date > %s", (a["id"], sd))
    report = {k: s[k] for k in ("account", "statement_date", "opening_cents", "ending_cents", "cleared_in", "cleared_out",
                                "cleared_balance_cents")}
    report.update({
        "cleared": [_item(l) for l in _lines(conn, a["id"], rec_id=r["id"])],
        "outstanding": [_item(l) for l in outstanding],
        "book_balance_cents": book_bal,
        "outstanding_total_cents": f * sum(l["amount_cents"] for l in outstanding),
        "cleared_dated_after_cents": f * sum(l["amount_cents"] for l in early),
    })
    # the book balance on the statement date, less what has not cleared, plus what cleared but is dated later, is the
    # bank's balance; it holds whenever the account's history is all reconciled (a baseline, or a first statement from zero)
    report["ties_to_books"] = book_bal - report["outstanding_total_cents"] + report["cleared_dated_after_cents"] == r["ending_cents"]
    conn.execute("update reconciliation set status = 'finished', finished_by = %s, finished_at = now(), report = %s where id = %s",
                 (actor_id, audit.jsonb(report), r["id"]))
    audit.record(conn, firm_id, b["id"], actor_id, "finish", "reconciliation", r["id"],
                 after={"account": a["name"], "statement_date": sd, "ending_cents": r["ending_cents"]}, via=via)
    return {"reconciliation_id": r["id"], "finished": True, **{k: report[k] for k in (
        "statement_date", "ending_cents", "cleared_in", "cleared_out", "book_balance_cents", "outstanding_total_cents", "ties_to_books")},
        "outstanding_count": len(outstanding)}


@_tx
def undo(conn, firm_id, book_id, actor_id, account, reason: str, *, via=None) -> dict:
    """Undo the account's latest reconciliation (the one in progress, or the last finished): its lines go back to
    uncleared. Its record and report stay, marked undone."""
    b = _book(conn, firm_id, book_id)
    a = _money_account(conn, b["id"], account)
    if not reason or not reason.strip():
        raise CommandError("Undoing a reconciliation needs a reason.")
    r = audit.one(conn, "select * from reconciliation where account_id = %s and status <> 'undone' "
                        "order by (status = 'open') desc, statement_date desc limit 1 for update", (a["id"],))
    if r is None:
        raise CommandError(f"{a['name']} has no reconciliation to undo.")
    conn.execute("update reconciliation set status = 'undone', undone_by = %s, undone_at = now(), undo_reason = %s where id = %s",
                 (actor_id, reason.strip(), r["id"]))
    n = conn.execute("delete from cleared_line where reconciliation_id = %s", (r["id"],)).rowcount
    audit.record(conn, firm_id, b["id"], actor_id, "undo", "reconciliation", r["id"], before={"status": r["status"]},
                 after={"reason": reason.strip(), "lines_uncleared": n}, via=via)
    return {"reconciliation_id": r["id"], "statement_date": r["statement_date"], "was": r["status"], "lines_uncleared": n}


def list_reconciliations(conn, firm_id, book_id, account=None) -> list[dict]:
    b = _book(conn, firm_id, book_id)
    acct = _money_account(conn, b["id"], account)["id"] if account else None
    rows = audit.rows(conn,
        "select r.id, r.account_id, a.name as account, r.kind, r.statement_date, r.opening_cents, r.ending_cents, r.status, r.finished_at, "
        "r.undo_reason, (select count(*) from cleared_line c where c.reconciliation_id = r.id) as cleared_lines "
        "from reconciliation r join account a on a.id = r.account_id where r.book_id = %s and (%s::uuid is null or r.account_id = %s) "
        "order by a.name, r.statement_date", (b["id"], acct, acct))
    return rows


def report(conn, firm_id, book_id, reconciliation_id) -> dict:
    """A finished reconciliation's kept report (an undone one's too, marked)."""
    b = _book(conn, firm_id, book_id)
    r = audit.one(conn, "select r.id, r.account_id, r.kind, r.status, r.report, r.undo_reason, r.finished_at, f.name as finished_by, "
                        "r.undone_at, u.name as undone_by from reconciliation r left join actor f on f.id = r.finished_by "
                        "left join actor u on u.id = r.undone_by where r.id = %s and r.book_id = %s",
                  (_uuid(reconciliation_id), b["id"])) if _uuid(reconciliation_id) else None
    if r is None:
        raise CommandError("There is no such reconciliation in this book.")
    if r["status"] == "open":
        raise CommandError("That reconciliation is in progress: reconciliation_status shows where it stands.")
    kept = dict(r["report"] or {})
    if isinstance(kept.get("book_balance_cents"), str):     # reports finished before this was kept as a number
        kept["book_balance_cents"] = int(kept["book_balance_cents"])
    return {"reconciliation_id": r["id"], "account_id": r["account_id"], "kind": r["kind"], "status": r["status"],
            "finished_at": r["finished_at"], "finished_by": r["finished_by"], "undone_at": r["undone_at"],
            "undone_by": r["undone_by"], "undo_reason": r["undo_reason"], **kept}
