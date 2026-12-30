"""Bank and card activity: the account tiles, the inbox, posting, matching, excluding, rules and file upload.

Every call here goes to ledger/bank.py the way the bank tools in ledger/server.py do (reads also use queries and
recon, as the tools do). Writes go through c.write, so each one has a dry run.

    GET  /bank/inbox                      bank.inbox_summary, as it is
    GET  /bank/accounts                   one row per bank or card account: balances and counts
    GET  /bank/lines                      tab=review | done | excluded, account, text, start, end, limit
    GET  /bank/lines/{line}/candidates    ledger lines an open bank line could be matched to
    GET  /bank/lines/{line}/records       Find other matches: every free ledger line on the account (bank.match_records)
    POST /bank/post                       items: post or match lines (bank.post_lines)
    POST /bank/post-suggested             everything at or above min_confidence (bank.post_suggested)
    POST /bank/lines/{line}/match         ledger_line_id, with_line_ids; or ledger_line_ids, adjustment (bank.match_line)
    POST /bank/lines/{line}/exclude       reason
    GET  /bank/lines/{line}/coding        how a posted line is in the books now (bank.line_coding)
    POST /bank/lines/{line}/undo          reason
    POST /bank/lines/{line}/recategorize  reason, account | splits, contact, class, memo (bank.recategorize_line)
    POST /bank/exclude                    line_ids, reason: several at once, all or none
    POST /bank/suggest                    work the suggestions out again (bank.suggest)
    GET  /bank/rules                      GET /bank/rules/proposed
    POST /bank/rules                      POST /bank/rules/{rule}/active
    POST /bank/import                     multipart: file, account, format, sign, opening, closing, dry_run
"""
import pathlib
import re
import tempfile
from datetime import date, timedelta

from starlette.concurrency import run_in_threadpool
from starlette.routing import Route

from ..core import Call, _run, error, get, post
from ... import bank, queries, recon
from ...errors import CommandError

routes = []

TABS = {"review": ("new",), "done": ("posted", "matched"), "excluded": ("excluded",)}
WINDOW_DAYS = 45                # how far either side of a bank line the match candidates are looked for
MAX_UPLOAD = 10 * 1024 * 1024   # bytes
STEP = 1000                     # the most lines bank.list_lines gives in one call
TOO_BIG = "That file is over 10 MB. A bank download is far smaller: check the file."


# ---- reading

@get(routes, "/api/books/{book}/bank/inbox")
def inbox(c):
    return bank.inbox_summary(c.conn, c.firm_id, c.book_id)


@get(routes, "/api/books/{book}/bank/accounts")
def accounts(c):
    """The account cards: every active Bank or Credit Card account, with its balance in the books, the bank's own
    latest balance (bank.bank_balances: the newest bank file's closing balance or the last finished reconciliation's
    ending balance, whichever is later; the same figure Home shows) and what waits for review. feed says whether the
    account has any bank lines. Balances are the account's own way round: cash in the bank positive, what is owed on
    a card positive (the screen shows a card's as negative). statement_balance_cents and statement_date are the last
    finished reconciliation alone."""
    box = {r["account"]: r for r in bank.inbox_summary(c.conn, c.firm_id, c.book_id)}
    said = bank.bank_balances(c.conn, c.book_id)
    last = {}       # by account id: two accounts may share a name under different parents
    for r in recon.list_reconciliations(c.conn, c.firm_id, c.book_id):
        if r["status"] == "finished" and (r["account_id"] not in last or r["statement_date"] > last[r["account_id"]]["statement_date"]):
            last[r["account_id"]] = r
    none = {"open": 0, "ready": 0, "no_suggestion": 0, "posted": 0, "matched": 0, "excluded": 0, "oldest_open": None, "latest": None}
    out = []
    for a in queries.find_accounts(c.conn, c.firm_id, c.book_id):
        if a["type"] not in bank.MONEY_TYPES:
            continue
        b, st = box.get(a["name"], none), last.get(a["id"])
        out.append({"id": a["id"], "number": a["number"], "name": a["name"], "type": a["type"], "feed": a["name"] in box,
                    "book_balance_cents": a["balance_cents"] if a["type"] == "Bank" else -a["balance_cents"],
                    **said.get(a["id"], {"bank_balance_cents": None, "bank_balance_date": None, "bank_balance_from": None}),
                    "statement_balance_cents": st["ending_cents"] if st else None,
                    "statement_date": st["statement_date"] if st else None,
                    "open": b["open"], "ready": b["ready"], "no_suggestion": b["no_suggestion"],
                    "done": b["posted"] + b["matched"], "excluded": b["excluded"],
                    "oldest_open": b["oldest_open"], "latest": b["latest"]})
    return out


def _entry_brief(e, bank_account) -> dict:
    """What a row says about the entry a bank line went to: its number, and the other side as a category."""
    others = list(dict.fromkeys(ln["account"] for ln in e["lines"] if ln["account"] != bank_account))
    return {"id": e["id"], "number": e["number"], "txn_date": e["txn_date"], "kind": e["kind"], "memo": e["memo"],
            "contact": e["contact"] or next((ln["contact"] for ln in e["lines"] if ln["contact"]), None),
            "total_cents": e["total_cents"], "void": bool(e["voided_at"]),
            "category": others[0] if len(others) == 1 else f"Split ({len(others)} accounts)" if others else None}


def _every_line(c, status, **filters) -> list:
    """Every bank line with this status that passes the filters. bank.list_lines gives the oldest 1,000 at most, so
    a longer list is read in steps, each starting on the last date of the step before."""
    found, start = {}, filters.pop("start", None)
    while True:
        batch = bank.list_lines(c.conn, c.firm_id, c.book_id, status=status, start=start, limit=STEP, **filters)
        new = [r for r in batch if r["id"] not in found]
        found.update((r["id"], r) for r in new)
        if len(batch) < STEP or not new:
            return list(found.values())
        start = max(r["txn_date"] for r in batch)


@get(routes, "/api/books/{book}/bank/lines")
def lines(c):
    """Bank lines for one tab, newest first: the newest `limit` of them, and more says whether older ones were left
    out. Each row carries its suggestion spelled out (account, contact, class and, for a match, the entry it points
    at) or, once decided, the entry it went to."""
    tab = c.text("tab", "review")
    if tab not in TABS:
        raise CommandError("tab is review, done or excluded.")
    limit = max(1, min(c.number("limit", 500), 1000))
    rows = []
    for status in TABS[tab]:
        rows += _every_line(c, status, account=c.text("account"), start=c.text("start"), end=c.text("end"), text=c.text("text", ""))
    rows.sort(key=lambda r: (r["txn_date"], r["amount_cents"]), reverse=True)
    more = len(rows) > limit
    rows = rows[:limit]
    seen = {}

    def entry(ref, bank_account):
        key = str(ref)
        if key not in seen:
            try:
                seen[key] = _entry_brief(queries.get_entry(c.conn, c.firm_id, c.book_id, key), bank_account)
            except CommandError:
                seen[key] = None
        return seen[key]

    if tab == "done" and rows:
        # one read for the lot: the entries on these accounts around these dates, found again by number
        days = [r["txn_date"] for r in rows]
        for name in {r["account"] for r in rows}:
            for e in queries.find_entries(c.conn, c.firm_id, c.book_id, account=name, start=min(days) - timedelta(days=WINDOW_DAYS),
                                          end=max(days) + timedelta(days=WINDOW_DAYS), include_void=True, limit=500):
                seen[f"{name}|{e['number']}"] = _entry_brief(e, name)
    together = {}
    for r in rows:
        if r["status"] == "matched":
            together.setdefault((r["account"], r["entry_number"]), []).append(r["id"])
    for r in rows:
        s = r["suggestion"]
        if r["status"] == "new":
            if s and s.get("kind") == "match" and s.get("entry_id"):
                s["entry"] = entry(s["entry_id"], r["account"])
        elif r["entry_number"] is not None:
            r["entry"] = seen.get(f"{r['account']}|{r['entry_number']}") or entry(r["entry_number"], r["account"])
            if r["status"] == "matched":
                r["matched_with"] = [i for i in together[(r["account"], r["entry_number"])] if i != r["id"]]
    return {"tab": tab, "lines": rows, "limit": limit, "more": more}


@get(routes, "/api/books/{book}/bank/lines/{line}/candidates")
def candidates(c):
    """Ledger lines an open bank line could be matched to, nearest in date first. how says which kind of match:
    same (this account, this amount), part (one line of an entry that books several bank items as one), or group and
    group_part (the ledger line is bigger: other bank lines must be matched with this one to add up to it).
    open_lines are the other open lines on the account that could make up a group."""
    wanted = c.path["line"]
    hint = c.text("date")
    pool = bank.list_lines(c.conn, c.firm_id, c.book_id, status="new", start=hint, end=hint, limit=1000)
    ln = next((r for r in pool if str(r["id"]) == wanted), None)
    if ln is None and hint:
        ln = next((r for r in bank.list_lines(c.conn, c.firm_id, c.book_id, status="new", limit=1000) if str(r["id"]) == wanted), None)
    if ln is None:
        raise CommandError("That bank line is not open in this book.")
    amount, day, name = ln["amount_cents"], ln["txn_date"], ln["account"]
    start, end = day - timedelta(days=WINDOW_DAYS), day + timedelta(days=WINDOW_DAYS)
    others = [{k: r[k] for k in ("id", "txn_date", "amount_cents", "description", "check_number")}
              for r in bank.list_lines(c.conn, c.firm_id, c.book_id, status="new", account=name, start=start, end=end, limit=1000)
              if r["id"] != ln["id"] and (r["amount_cents"] > 0) == (amount > 0)]
    found = []
    for e in queries.find_entries(c.conn, c.firm_id, c.book_id, account=name, start=start, end=end, text=c.text("text", ""), limit=300):
        own = [x for x in e["lines"] if x["account"] == name]
        other = [x for x in e["lines"] if x["account"] != name]
        targets = [(x, x["amount_cents"], False) for x in own]
        if len(own) == 1 and len(other) > 1 and (own[0]["amount_cents"] > 0) == (amount > 0):
            targets += [(x, -x["amount_cents"], True) for x in other]      # a lumped entry: each other line is one bank item
        for x, need, part in targets:
            if not need or (need > 0) != (amount > 0) or abs(need) < abs(amount):
                continue
            how = ("part" if part else "same") if need == amount else ("group_part" if part else "group")
            if need != amount:
                # a bigger ledger line is offered only when the open lines could add up to it, and it is dated
                # as a lumped entry would be (the same window the suggestions use)
                reach = abs(amount) + sum(abs(o["amount_cents"]) for o in others if abs(o["amount_cents"]) < abs(need))
                if reach < abs(need) or not -bank.MATCH_DAYS <= (e["txn_date"] - day).days <= bank.LUMP_DAYS:
                    continue
            found.append({"ledger_line_id": x["line_id"], "entry_id": e["id"], "entry_number": e["number"], "txn_date": e["txn_date"],
                          "kind": e["kind"], "memo": e["memo"], "doc_number": e["doc_number"],
                          "contact": x["contact"] or e["contact"], "account": x["account"], "description": x["description"],
                          "amount_cents": x["amount_cents"], "needs_cents": need, "how": how,
                          "days_apart": abs((e["txn_date"] - day).days),
                          "suggested": bool(ln["suggestion"]) and str(ln["suggestion"].get("line_id")) == str(x["line_id"])})
    rank = {"same": 0, "part": 1, "group": 2, "group_part": 3}
    found.sort(key=lambda f: (not f["suggested"], rank[f["how"]], f["days_apart"], f["entry_number"]))
    return {"line": ln, "candidates": found, "open_lines": others, "window_days": WINDOW_DAYS}


@get(routes, "/api/books/{book}/bank/lines/{line}/records")
def records(c):
    """Find other matches: the ledger lines on the bank line's account that nothing is matched to yet
    (bank.match_records, the bank_match_records tool). start, end or all_dates, text, kind, both_ways."""
    return bank.match_records(c.conn, c.firm_id, c.book_id, c.path["line"], start=c.text("start"), end=c.text("end"),
                              all_dates=c.flag("all_dates"), text=c.text("text", ""), kind=c.text("kind", ""),
                              both_ways=c.flag("both_ways"), limit=c.number("limit", 500))


# ---- deciding

def _items(c) -> list:
    items = c.body.get("items")
    if not isinstance(items, list) or not items or not all(isinstance(i, dict) and i.get("line_id") for i in items):
        raise CommandError("items is a list of {line_id, ...}, at least one.")
    return items


def _ids(c, name) -> list:
    ids = c.body.get(name)
    if ids is None:
        return None
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise CommandError(f"{name} is a list of ids.")
    return ids


@post(routes, "/api/books/{book}/bank/post")
def post_lines(c):
    """Post lines into the ledger, all or none. items: [{line_id, account?, contact?, class?, memo?, splits?}]. An item
    with no account and no splits takes the line's suggestion (a match suggestion matches instead of posting). A
    transfer already in the books from its other side is matched, not posted again."""
    return c.write(bank.post_lines, _items(c))


@post(routes, "/api/books/{book}/bank/post-suggested")
def post_suggested(c):
    """Post or match every open line whose suggestion is at least min_confidence (0 to 1; default 0.95)."""
    level = c.number("min_confidence", 0.95, float)
    if not 0 < level <= 1:
        raise CommandError("min_confidence is above 0 and at most 1 (0.95 is 95%).")
    return c.write(bank.post_suggested, min_confidence=level, account=c.text("account"), through=c.text("through"))


@post(routes, "/api/books/{book}/bank/lines/{line}/match")
def match(c):
    """This bank line is already in the ledger: ledger_line_id (or the suggested one), with_line_ids for a group of
    bank lines. Or one bank line that is several entries: ledger_line_ids (all of them), and adjustment
    {account, memo?, class?, amount?} to post what is left over to an account (bank.match_line)."""
    many = _ids(c, "ledger_line_ids") or []
    adjustment = c.body.get("adjustment")
    if adjustment is not None and not isinstance(adjustment, dict):
        raise CommandError("adjustment is {account, memo?, class?, amount?}.")
    first = c.text("ledger_line_id") or (many[0] if many else None)
    return c.write(bank.match_line, c.path["line"], first, with_lines=_ids(c, "with_line_ids"),
                   also_lines=[i for i in many if i != first] or None, adjustment=adjustment or None)


@post(routes, "/api/books/{book}/bank/lines/{line}/exclude")
def exclude(c):
    return c.write(bank.exclude_line, c.path["line"], c.need("reason"))


@post(routes, "/api/books/{book}/bank/lines/{line}/undo")
def undo(c):
    """Back to the inbox. A posted line's entry is voided; a group match goes back whole."""
    return c.write(bank.undo_line, c.path["line"], c.need("reason"))


@get(routes, "/api/books/{book}/bank/lines/{line}/coding")
def coding(c):
    """How a posted line is in the books now: account_id or splits, contact_id, class_id, memo, in the shape the
    recategorize call takes back. can_recategorize and why_not say whether it can be changed in place."""
    return bank.line_coding(c.conn, c.firm_id, c.book_id, c.path["line"])


@post(routes, "/api/books/{book}/bank/lines/{line}/recategorize")
def recategorize(c):
    """Change a posted line's category, payee, class, memo or splits in place: its entry is voided and a corrected one
    posted, and the line points at the new entry. The screen sends the whole coding again, as for /bank/post, so a
    payee, class or memo it leaves out is cleared (the recategorize_bank_line tool keeps what it is not given)."""
    splits = c.body.get("splits")
    if splits is not None and (not isinstance(splits, list) or not all(isinstance(x, dict) for x in splits)):
        raise CommandError("splits is a list of {account, amount, class?, memo?}.")
    if not c.text("account") and not splits:
        raise CommandError("Say which account the line goes to, or give the splits.")
    return c.write(bank.recategorize_line, c.path["line"], account=c.text("account"), splits=splits or None,
                   contact=c.text("contact", ""), class_=c.text("class", ""), memo=c.text("memo", ""), reason=c.need("reason"))


def _exclude_many(conn, firm_id, book_id, actor_id, line_ids, reason, *, via=None) -> list:
    with conn.transaction():        # all or none
        return [bank.exclude_line(conn, firm_id, book_id, actor_id, i, reason, via=via) for i in line_ids]


@post(routes, "/api/books/{book}/bank/exclude")
def exclude_many(c):
    """Exclude several lines for one reason, all or none (bank.exclude_line for each)."""
    ids = _ids(c, "line_ids")
    if not ids:
        raise CommandError("line_ids is a list of bank line ids, at least one.")
    return c.write(_exclude_many, list(dict.fromkeys(ids)), c.need("reason"))


@post(routes, "/api/books/{book}/bank/suggest")
def suggest(c):
    """Work the suggestions out again for every open line. Changes nothing in the ledger."""
    return bank.suggest(c.conn, c.firm_id, c.book_id)


# ---- rules

@get(routes, "/api/books/{book}/bank/rules")
def rules(c):
    return bank.list_rules(c.conn, c.firm_id, c.book_id)


@get(routes, "/api/books/{book}/bank/rules/proposed")
def proposed_rules(c):
    return bank.propose_rules(c.conn, c.firm_id, c.book_id, c.number("min_times", 3))


@post(routes, "/api/books/{book}/bank/rules")
def add_rule(c):
    """Lines whose description holds every word of match_text are suggested to account."""
    return c.write(bank.add_rule, c.need("match_text"), c.need("account"), bank_account=c.text("bank_account"),
                   direction=c.text("direction", "any"), min_amount=c.text("min_amount"), max_amount=c.text("max_amount"),
                   contact=c.text("contact"), class_=c.text("class"), memo=c.text("memo"))


@post(routes, "/api/books/{book}/bank/rules/{rule}/active")
def set_rule_active(c):
    if "active" not in c.body:
        raise CommandError("active is needed: true or false.")
    return c.write(bank.set_rule_active, c.path["rule"], c.flag("active"))


# ---- upload

def _import(c, filename: str, data: bytes):
    """Keep the upload in a temp folder just long enough for bank.import_file to read it."""
    name = re.sub(r"[^A-Za-z0-9._ -]", "_", pathlib.PurePath(filename.replace("\\", "/")).name).strip(" .") or "upload.csv"
    with tempfile.TemporaryDirectory(prefix="restbooks-upload-") as folder:
        path = pathlib.Path(folder) / name
        path.write_bytes(data)
        return c.write(bank.import_file, c.need("account"), str(path), format=c.text("format", ""), sign=c.text("sign", "auto"),
                       opening=c.text("opening"), closing=c.text("closing"))


async def _import_endpoint(request):
    """multipart/form-data: file (CSV, OFX or QFX), account, and optionally format, sign, opening, closing, dry_run.
    The file never leaves this machine: the page posts it to 127.0.0.1 and the temp copy is deleted at once."""
    site = request.app.state.site
    sent = request.headers.get("content-length", "")
    if not sent.isdigit():                       # a browser always says how much it sends; without it, nothing is read
        return error("The upload did not say how big it is.", 411)
    if int(sent) > MAX_UPLOAD + 64 * 1024:       # refused before any of it is read or kept (the fields add a little)
        return error(TOO_BIG, 413)
    try:
        async with request.form(max_files=1, max_fields=20) as form:
            upload = form.get("file")
            fields = {k: v for k, v in form.items() if isinstance(v, str)}
            if upload is None or isinstance(upload, str):
                return error("Choose a CSV, OFX or QFX file to upload.")
            data = await upload.read(MAX_UPLOAD + 1)
            filename = upload.filename or "upload.csv"
    except Exception:
        return error("The upload could not be read.")
    if len(data) > MAX_UPLOAD:
        return error(TOO_BIG, 413)
    if not data.strip():
        return error("That file is empty.")
    return await run_in_threadpool(_run, site, lambda c: _import(c, filename, data), Call(site, request, fields))


routes.append(Route("/api/books/{book}/bank/import", _import_endpoint, methods=["POST"], name="banking.import_file"))
