"""Bank and card activity: import lines, suggest how each goes into the books, and post, match or exclude.

Flow: import_lines (from CSV, OFX/QFX or rows another reader produced) -> suggest -> a person (or Claude, then
a person) reviews the lines below the confidence they trust -> post_lines / match_line / exclude_line, or
post_suggested for everything above a threshold. undo_line puts a line back in the inbox;
recategorize_line changes the category of a line already posted, in place.

Amounts on a bank line are signed from the account's side: positive is money in, negative money out (a card
charge is money out). Posting puts that amount on the bank or card account and the opposite on the other side.

Suggestions, first that applies wins:
  1. match: an entry already in the ledger hits this account for the same amount within 5 days (a payroll JE,
     an imported transaction, the other side of a transfer); a check number equal to the entry's doc number is surest.
     Or one line of an entry that lumps several bank items, or several bank lines that add up to one ledger line
     (a month's deposits booked as one deposit): those are matched together, as a group.
  2. rule: the book's rules, in their order (ledger/rules.py: by priority, then oldest first).
  3. history: how lines with the same payee were coded before, or how entries for a contact named in the
     description were coded on this account.
A suggestion set by an agent or a person is never overwritten by these.

A transfer or card payment between two accounts with bank lines shows up twice, once on each. The first side decided
posts the entry; the other side is matched to it, never posted again (_transfer_in_books).
"""
import csv
import hashlib
import io
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

from . import audit, commands as cmd
from .commands import _date, _tx, _uuid, account_names, book as _book, cents, resolve_account
from .errors import CommandError

MONEY_TYPES = ("Bank", "Credit Card")
NOISE = {"POS", "PURCHASE", "DEBIT", "CREDIT", "CARD", "CHECKCARD", "ACH", "WITHDRAWAL", "DEPOSIT", "ONLINE", "RECURRING",
         "PREAUTHORIZED", "ELECTRONIC", "WEB", "PPD", "CCD", "ID", "INDN", "CO", "ENTRY", "DESCR", "VISA", "MC", "DBT",
         "TRANSACTION", "PMT", "EFT", "EXT", "XFER", "FROM", "TO", "REF", "TRN", "SQ", "TST", "PAYPAL", "INST", "BILL"}
NAME_NOISE = {"LLC", "INC", "CO", "CORP", "THE", "OF", "AND", "PLLC", "PLC", "LTD", "COMPANY", "LP", "LLP", "PC", "PA"}
MATCH_DAYS = 5
LUMP_DAYS = 35      # a lumped deposit is often dated the last day of the month
GROUP_POOL = 30     # bank lines, nearest in date, searched for a group adding up to a ledger line
GROUP_BUDGET = 200_000


# ---- reading files

def payee_key(description: str) -> str:
    """The payee in a bank description: upper case, no numbers, dates or bank words; first three words left."""
    s = re.sub(r"[^A-Z0-9 ]", " ", description.upper().replace("'", ""))
    words = [w for w in s.split() if w not in NOISE and not re.search(r"\d", w) and len(w) > 1]
    return " ".join(words[:3]) or s.strip()[:30] or "?"


def _parse_date(s: str) -> date:
    s = s.strip()
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%Y%m%d", "%m-%d-%Y", "%d-%b-%Y", "%b %d, %Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    raise CommandError(f"Could not read the date {s!r}.")


def _money(s) -> int:
    """Cents from '1,234.56', '-12.00', '(12.00)', '$5'. Blank is zero."""
    s = str(s or "").strip()
    if not s:
        return 0
    neg = s.startswith("(") and s.endswith(")")
    c = cents(s.strip("()").replace(" ", ""))
    return -c if neg else c


HEADERS = {
    "date": ("date", "posting date", "post date", "transaction date", "trans date", "posted date"),
    "description": ("description", "payee", "name", "details", "transaction description", "memo"),
    "amount": ("amount", "transaction amount"),
    "debit": ("debit", "debits", "withdrawal", "withdrawals", "debit amount", "money out"),
    "credit": ("credit", "credits", "deposit", "deposits", "credit amount", "money in"),
    "check": ("check", "check number", "check #", "check no", "check no.", "chk #", "num"),
}


def parse_csv(text: str) -> list[dict]:
    """Rows from a bank's CSV download. Finds the header row and the columns by their usual names. With
    separate debit and credit columns, credit is money in. With one amount column, its sign is the bank's."""
    rows = list(csv.reader(io.StringIO(text.lstrip("﻿"))))
    for i, row in enumerate(rows[:15]):
        low = [c.strip().lower() for c in row]
        col = {k: next((low.index(n) for n in names if n in low), None) for k, names in HEADERS.items()}
        if col["date"] is not None and col["description"] is not None and (col["amount"] is not None or col["debit"] is not None):
            break
    else:
        raise CommandError("Could not find the header row: need a date, a description and an amount (or debit and credit) column.")
    out = []
    for row in rows[i + 1:]:
        if not row or not any(c.strip() for c in row) or len(row) <= col["date"] or not row[col["date"]].strip():
            continue
        if col["amount"] is not None:
            amt = _money(row[col["amount"]])
        else:
            amt = abs(_money(row[col["credit"]] if col["credit"] is not None else "")) - abs(_money(row[col["debit"]]))
        if not amt:
            continue
        out.append({"date": _parse_date(row[col["date"]]), "amount_cents": amt, "description": row[col["description"]].strip(),
                    "check_number": (row[col["check"]].strip() or None) if col["check"] is not None and len(row) > col["check"] else None})
    return out


def parse_ofx(text: str) -> tuple[list[dict], dict]:
    """Rows from an OFX or QFX file (SGML or XML), and the statement's ledger balance when it has one.
    OFX signs amounts from the account holder's side, which is ours: a card charge is negative."""
    def tag(block, name):
        m = re.search(rf"<{name}>([^<\r\n]*)", block, re.I)
        return m.group(1).strip() if m else None
    rows = []
    for block in re.findall(r"<STMTTRN>(.*?)(?:</STMTTRN>|(?=<STMTTRN>)|(?=</BANKTRANLIST>))", text, re.S | re.I):
        amt = _money(tag(block, "TRNAMT"))
        if not amt:
            continue
        desc = " ".join(x for x in (tag(block, "NAME"), tag(block, "MEMO")) if x) or "(no description)"
        rows.append({"date": _parse_date(tag(block, "DTPOSTED")[:8]), "amount_cents": amt, "description": desc,
                     "check_number": tag(block, "CHECKNUM"), "fitid": tag(block, "FITID")})
    info = {}
    bal = re.search(r"<LEDGERBAL>(.*?)(?:</LEDGERBAL>|<AVAILBAL>|</STMTRS>|</CCSTMTRS>)", text, re.S | re.I)
    if bal and tag(bal.group(1), "BALAMT"):
        info["closing_cents"] = _money(tag(bal.group(1), "BALAMT"))
        info["closing_date"] = _parse_date(tag(bal.group(1), "DTASOF")[:8])
    return rows, info


# ---- import

def _money_account(conn, book_id, account) -> dict:
    a = resolve_account(conn, book_id, account)
    if a["type"] not in MONEY_TYPES:
        raise CommandError(f"{a['name']!r} is a {a['type']} account. Bank lines go to a Bank or Credit Card account.")
    return a


@_tx
def import_lines(conn, firm_id, book_id, actor_id, account, rows, *, source: str, format: str = "rows", sign: str = "auto",
                 opening=None, closing=None, via=None) -> dict:
    """Add bank or card lines to the inbox. rows: [{date, amount (dollars, signed from the account's side) or
    amount_cents, description, check_number?, fitid?}]. sign: as_is, flip, or auto (flips a card CSV whose
    amounts are mostly positive, as card downloads usually show charges; with statement balances given, auto uses
    whichever sign ties). opening and closing are the statement's
    balances in dollars (for a card, what is owed); given both, the lines must account for the difference exactly.
    Lines already imported are skipped."""
    b = _book(conn, firm_id, book_id)
    a = _money_account(conn, b["id"], account)
    if sign not in ("as_is", "flip", "auto"):
        raise CommandError("sign is as_is, flip or auto.")
    clean = []
    for n, r in enumerate(rows or [], 1):
        try:
            amt = r["amount_cents"] if "amount_cents" in r else _money(r["amount"])
            d = r["date"] if isinstance(r["date"], date) else _parse_date(str(r["date"]))
        except (KeyError, TypeError):
            raise CommandError(f"Row {n} needs a date, an amount and a description.") from None
        if not isinstance(amt, int) or not amt:
            continue
        clean.append({"date": d, "amount_cents": amt, "description": (r.get("description") or "").strip() or "(no description)",
                      "check_number": (str(r["check_number"]).strip() or None) if r.get("check_number") else None,
                      "fitid": r.get("fitid")})
    if not clean:
        raise CommandError("There are no lines with an amount to import.")
    if (opening is None) != (closing is None):
        raise CommandError("Give both the opening and closing balance, or neither.")
    raw = sum(r["amount_cents"] for r in clean)

    def ties(total):
        o, c = cents(opening, "opening balance"), cents(closing, "closing balance")
        return (o + total if a["type"] == "Bank" else o - total) == c
    if sign == "auto" and opening is not None and raw and ties(raw) != ties(-raw):
        flipped = ties(-raw)                     # the statement balances say which way the file signs amounts
    else:
        flipped = sign == "flip" or (sign == "auto" and a["type"] == "Credit Card" and format == "csv"
                                     and sum(r["amount_cents"] > 0 for r in clean) > 0.5 * len(clean))
    if flipped:
        for r in clean:
            r["amount_cents"] = -r["amount_cents"]
    total = sum(r["amount_cents"] for r in clean)
    if opening is not None:
        o, c = cents(opening, "opening balance"), cents(closing, "closing balance")
        expected = o + total if a["type"] == "Bank" else o - total
        if expected != c:
            raise CommandError(f"The lines do not tie to the statement: opening {cmd.money(o)} {'+' if a['type'] == 'Bank' else '-'} "
                               f"lines {cmd.money(total)} = {cmd.money(expected)}, but the closing balance is {cmd.money(c)} "
                               f"(off by {cmd.money(expected - c)}). Nothing was imported." + ("" if flipped else
                               " If this is a card file with charges shown as positive, try sign flip."))
    dates = [r["date"] for r in clean]
    batch = conn.execute(
        "insert into import_batch (book_id, account_id, source, format, period_start, period_end, opening_cents, closing_cents, created_by) "
        "values (%s, %s, %s, %s, %s, %s, %s, %s, %s) returning id",
        (b["id"], a["id"], source, format, min(dates), max(dates), None if opening is None else cents(opening),
         None if closing is None else cents(closing), actor_id)).fetchone()[0]
    seen = Counter()
    added, skipped = [], 0
    for r in clean:
        if r.get("fitid"):
            key = f"fitid:{r['fitid']}"
        else:
            base = f"{r['date']}|{r['amount_cents']}|{re.sub(r'\\s+', ' ', r['description'].upper())}|{r['check_number'] or ''}"
            seen[base] += 1
            key = "h:" + hashlib.sha1(f"{base}|{seen[base]}".encode()).hexdigest()[:20]
        row = conn.execute(
            "insert into bank_line (book_id, account_id, batch_id, dedupe_key, txn_date, amount_cents, description, payee_key, check_number) "
            "values (%s, %s, %s, %s, %s, %s, %s, %s, %s) on conflict (book_id, account_id, dedupe_key) do nothing returning id",
            (b["id"], a["id"], batch, key, r["date"], r["amount_cents"], r["description"], payee_key(r["description"]),
             r["check_number"])).fetchone()
        if row:
            added.append(row[0])
        else:
            skipped += 1
    conn.execute("update import_batch set lines_added = %s, lines_skipped = %s where id = %s", (len(added), skipped, batch))
    audit.record(conn, firm_id, b["id"], actor_id, "import", "import_batch", batch,
                 after={"account": a["name"], "source": source, "format": format, "added": len(added), "skipped": skipped,
                        "flipped": flipped, "total_cents": total}, via=via)
    counts = suggest(conn, firm_id, b["id"], added)
    return {"batch_id": batch, "account": a["name"], "added": len(added), "already_imported": skipped, "sign_flipped": flipped,
            "period": [min(dates), max(dates)], "net_cents": total, "suggested": counts}


def import_file(conn, firm_id, book_id, actor_id, account, path: str, *, format: str = "", sign: str = "auto",
                opening=None, closing=None, via=None) -> dict:
    """Import a CSV, OFX or QFX file from disk. An OFX file's own ledger balance is used as the closing balance
    when opening is given and closing is not."""
    import pathlib
    p = pathlib.Path(path)
    if not p.is_file():
        raise CommandError(f"There is no file at {path}.")
    text = p.read_text(encoding="utf-8", errors="replace")
    fmt = format or ("ofx" if p.suffix.lower() in (".ofx", ".qfx", ".qbo") or "<OFX>" in text[:2000].upper() else "csv")
    if fmt == "ofx":
        rows, info = parse_ofx(text)
        if opening is not None and closing is None and "closing_cents" in info:
            closing = f"{info['closing_cents'] / 100:.2f}"
    elif fmt == "csv":
        rows = parse_csv(text)
    else:
        raise CommandError("format is csv or ofx.")
    return import_lines(conn, firm_id, book_id, actor_id, account, rows, source=p.name, format=fmt, sign=sign,
                        opening=opening, closing=closing, via=via)


# ---- suggestions

def _offsets(conn, book_id, account_id, since: date) -> list[dict]:
    """Every posted entry on this account since a date: its contact, and its other side when that is one account."""
    rows = audit.rows(conn,
        "select e.id, e.txn_date, e.contact_id, b.amount_cents, b.contact_id as line_contact, "
        "array_agg(distinct o.account_id) filter (where o.id is not null) as others, "
        "array_agg(distinct o.class_id) filter (where o.class_id is not null) as classes "
        "from entry e join line b on b.entry_id = e.id and b.account_id = %s "
        "left join line o on o.entry_id = e.id and o.account_id <> %s "
        "where e.book_id = %s and e.voided_at is null and e.txn_date >= %s "
        "group by e.id, e.txn_date, e.contact_id, b.amount_cents, b.contact_id", (account_id, account_id, book_id, since))
    return rows


def _name_tokens(name: str) -> list[str]:
    words = [w for w in re.sub(r"[^A-Z0-9 ]", " ", name.upper()).split() if w not in NAME_NOISE and len(w) > 1]
    return words[:2]


def _subsets(amounts: list[int], target: int, limit: int = 2, budget: int = GROUP_BUDGET) -> tuple[list[list[int]], bool]:
    """Up to limit sets of two or more of the (positive) amounts that add up to target, as index lists, and whether
    the search finished (False: it gave up after budget steps, so a set found may not be the only one)."""
    order = sorted(range(len(amounts)), key=lambda i: -amounts[i])
    vals = [amounts[i] for i in order]
    rest = [0] * (len(vals) + 1)
    for i in range(len(vals) - 1, -1, -1):
        rest[i] = rest[i + 1] + vals[i]
    found, pick, steps = [], [], [0]

    def go(i, left):
        if left == 0:
            if len(pick) >= 2:
                found.append(sorted(order[j] for j in pick))
            return
        steps[0] += 1
        if i == len(vals) or rest[i] < left or steps[0] > budget or len(found) >= limit:
            return
        if vals[i] <= left:
            pick.append(i)
            go(i + 1, left - vals[i])
            pick.pop()
        go(i + 1, left)
    go(0, target)
    return found, steps[0] <= budget


def _rule_matches(rule, line) -> bool:
    if rule["account_id"] and rule["account_id"] != line["account_id"]:
        return False
    if rule["direction"] == "in" and line["amount_cents"] < 0 or rule["direction"] == "out" and line["amount_cents"] > 0:
        return False
    amt = abs(line["amount_cents"])
    if rule["min_cents"] is not None and amt < rule["min_cents"] or rule["max_cents"] is not None and amt > rule["max_cents"]:
        return False
    if rule.get("conditions") is not None:      # a rule kept as conditions (ledger/rules.py); the older test is below
        from . import rules as _rules
        return _rules.conditions_match(rule["conditions"], rule.get("match_any"), line)
    desc = line["description"].upper()
    return all(w in desc for w in rule["match_text"].upper().split())


@_tx
def suggest(conn, firm_id, book_id, line_ids=None) -> dict:
    """Work out a suggestion for each open line (all open lines when line_ids is None). Leaves alone any line
    whose suggestion an agent or a person set."""
    b = _book(conn, firm_id, book_id)
    lines = audit.rows(conn,
        "select * from bank_line where book_id = %s and status = 'new' and (%s::uuid[] is null or id = any(%s)) "
        "and (suggestion is null or suggestion->>'by' not in ('agent', 'person')) order by txn_date, amount_cents",
        (b["id"], None if line_ids is None else list(line_ids), None if line_ids is None else list(line_ids)))
    if not lines:
        return {}
    names = account_names(conn, b["id"])
    rules = audit.rows(conn, "select * from bank_rule where book_id = %s and active order by priority nulls last, created_at, id", (b["id"],))
    contacts = audit.rows(conn, "select id, name from contact where book_id = %s and active", (b["id"],))
    contact_tokens = [(c, _name_tokens(c["name"])) for c in contacts]
    contact_tokens = [(c, t) for c, t in contact_tokens if t]
    claimed = {r[0] for r in conn.execute("select line_id from bank_line where book_id = %s and line_id is not null "
                                          "union select unnest(also_line_ids) from bank_line where book_id = %s", (b["id"], b["id"]))}
    by_account = defaultdict(list)
    for ln in lines:
        by_account[ln["account_id"]].append(ln)
    counts = Counter()
    for account_id, group in by_account.items():
        since = min(ln["txn_date"] for ln in group) - timedelta(days=400)
        # candidates for matching: ledger lines on this account
        cands = audit.rows(conn,
            "select l.id as line_id, l.amount_cents, e.id as entry_id, e.txn_date, e.doc_number, e.number from line l "
            "join entry e on e.id = l.entry_id where l.account_id = %s and e.voided_at is null and e.txn_date between %s and %s",
            (account_id, min(ln["txn_date"] for ln in group) - timedelta(days=MATCH_DAYS),
             max(ln["txn_date"] for ln in group) + timedelta(days=MATCH_DAYS)))
        cands = [c for c in cands if c["line_id"] not in claimed]
        # lines of entries whose bank side is one line but whose other side has several (a lumped deposit)
        lumped = audit.rows(conn,
            "select o.id as line_id, o.amount_cents, e.id as entry_id, e.txn_date, e.number, bl.amount_cents as bank_cents "
            "from entry e join line bl on bl.entry_id = e.id and bl.account_id = %s "
            "join line o on o.entry_id = e.id and o.account_id <> %s "
            "where e.book_id = %s and e.voided_at is null and e.txn_date between %s and %s "
            "and (select count(*) from line x where x.entry_id = e.id and x.account_id = %s) = 1 "
            "and (select count(*) from line x where x.entry_id = e.id and x.account_id <> %s) > 1",
            (account_id, account_id, b["id"], min(ln["txn_date"] for ln in group) - timedelta(days=5),
             max(ln["txn_date"] for ln in group) + timedelta(days=LUMP_DAYS), account_id, account_id))
        history = _offsets(conn, b["id"], account_id, since)
        by_contact = defaultdict(Counter)
        for h in history:
            if h["others"] and len(h["others"]) == 1:
                for cid in {h["contact_id"], h["line_contact"]} - {None}:
                    by_contact[cid][(h["others"][0], (h["classes"] or [None])[0] if len(h["classes"] or []) <= 1 else None)] += 1
        past = audit.rows(conn,
            "select bl.payee_key, bl.amount_cents, o.account_id, o.class_id, coalesce(o.contact_id, e.contact_id) as contact_id "
            "from bank_line bl join entry e on e.id = bl.entry_id and e.voided_at is null "
            "join line o on o.entry_id = e.id and o.account_id <> bl.account_id "
            "where bl.book_id = %s and bl.account_id = %s and bl.status = 'posted' "
            "and (select count(*) from line x where x.entry_id = e.id and x.account_id <> bl.account_id) = 1",
            (b["id"], account_id))
        by_payee = defaultdict(Counter)
        for p in past:
            by_payee[p["payee_key"]][(p["account_id"], p["class_id"], p["contact_id"])] += 1

        sugg = {}
        for ln in group:
            s = None
            # 1. an entry already in the ledger
            hits = [c for c in cands if c["amount_cents"] == ln["amount_cents"] and abs((c["txn_date"] - ln["txn_date"]).days) <= MATCH_DAYS]
            if hits:
                hits.sort(key=lambda c: (not (ln["check_number"] and c["doc_number"] == ln["check_number"]),
                                         abs((c["txn_date"] - ln["txn_date"]).days)))
                c = hits[0]
                days = abs((c["txn_date"] - ln["txn_date"]).days)
                conf = 0.99 if ln["check_number"] and c["doc_number"] == ln["check_number"] else 0.97 if days == 0 else 0.9 if days <= 2 else 0.8
                if len(hits) > 1 and conf < 0.99:
                    conf -= 0.15
                cands.remove(c)
                claimed.add(c["line_id"])
                s = {"kind": "match", "line_id": c["line_id"], "entry_id": c["entry_id"], "confidence": round(conf, 2), "by": "match",
                     "reason": f"Entry {c['number']} on {c['txn_date']} has the same amount" + (f" and check number {c['doc_number']}"
                               if conf == 0.99 else f", {days} day(s) apart") + (f"; {len(hits) - 1} other candidate(s)" if len(hits) > 1 else "")}
            # 1b. one line of an entry that lumps several bank items, e.g. a month's deposits booked as one deposit
            if s is None:
                parts = [p for p in lumped if p["amount_cents"] == -ln["amount_cents"] and p["line_id"] not in claimed
                         and -5 <= (p["txn_date"] - ln["txn_date"]).days <= LUMP_DAYS and (p["bank_cents"] > 0) == (ln["amount_cents"] > 0)]
                if parts:
                    parts.sort(key=lambda p: abs((p["txn_date"] - ln["txn_date"]).days))
                    p = parts[0]
                    claimed.add(p["line_id"])
                    s = {"kind": "match", "line_id": p["line_id"], "entry_id": p["entry_id"], "by": "match",
                         "confidence": 0.85 if len(parts) == 1 else 0.7,
                         "reason": f"One line of entry {p['number']} on {p['txn_date']}, which books several bank items as one, "
                                   f"has the same amount" + (f"; {len(parts) - 1} other candidate(s)" if len(parts) > 1 else "")}
            sugg[ln["id"]] = s
        # 1c. several bank lines that add up to one ledger line: one line of a lumped entry, or a bank-side line
        if sum(s is None for s in sugg.values()) >= 2:
            targets = audit.rows(conn,
                "select l.id as line_id, l.account_id = %s as bank_side, l.amount_cents, e.id as entry_id, e.txn_date, e.number, "
                "(select x.amount_cents from line x where x.entry_id = e.id and x.account_id = %s limit 1) as bank_cents "
                "from line l join entry e on e.id = l.entry_id "
                "where e.book_id = %s and e.voided_at is null and e.txn_date between %s and %s and (l.account_id = %s or ("
                " (select count(*) from line x where x.entry_id = e.id and x.account_id = %s) = 1"
                " and (select count(*) from line x where x.entry_id = e.id and x.account_id <> %s) > 1))",
                (account_id, account_id, b["id"], min(ln["txn_date"] for ln in group) - timedelta(days=MATCH_DAYS),
                 max(ln["txn_date"] for ln in group) + timedelta(days=LUMP_DAYS), account_id, account_id, account_id))
            for t in sorted(targets, key=lambda t: (t["bank_side"], t["txn_date"])):
                need = t["amount_cents"] if t["bank_side"] else -t["amount_cents"]
                if t["line_id"] in claimed or not need or (t["bank_cents"] > 0) != (need > 0):
                    continue
                pool = [ln for ln in group if sugg[ln["id"]] is None and (ln["amount_cents"] > 0) == (need > 0)
                        and abs(ln["amount_cents"]) < abs(need) and -MATCH_DAYS <= (t["txn_date"] - ln["txn_date"]).days <= LUMP_DAYS]
                if len(pool) < 2:
                    continue
                pool.sort(key=lambda ln: abs((t["txn_date"] - ln["txn_date"]).days))
                pool = pool[:GROUP_POOL]
                found, finished = _subsets([abs(ln["amount_cents"]) for ln in pool], abs(need))
                if not found:
                    continue
                members = [pool[i] for i in found[0]]
                sure = len(found) == 1 and finished
                claimed.add(t["line_id"])
                ids = [str(m["id"]) for m in members]
                what = (f"entry {t['number']}" if t["bank_side"] else
                        f"one line of entry {t['number']}, which books several bank items as one,")
                for m in members:
                    sugg[m["id"]] = {"kind": "match", "line_id": t["line_id"], "entry_id": t["entry_id"], "group": ids, "by": "match",
                                     "confidence": 0.8 if sure else 0.6,
                                     "reason": f"With {len(members) - 1} other bank line(s), adds up to {what} on {t['txn_date']} "
                                               f"({cmd.money(abs(need))})" + ("" if sure else "; another combination may also add up")}
        for ln in group:
            s = sugg[ln["id"]]
            # 2. a rule
            if s is None:
                rule = next((r for r in rules if _rule_matches(r, ln)), None)
                if rule:
                    s = {"kind": "post", "account_id": rule["set_account_id"], "contact_id": rule["set_contact_id"],
                         "class_id": rule["set_class_id"], "memo": rule["set_memo"], "confidence": 0.95, "by": "rule",
                         "rule_id": rule["id"], "auto_post": rule["auto_post"],
                         "reason": f"Rule: description has \"{rule['match_text']}\""}
            # 3. history
            if s is None:
                seen = by_payee.get(ln["payee_key"])
                if seen:
                    (acct, cls, contact), n = seen.most_common(1)[0]
                    total = sum(seen.values())
                    conf = min(0.9, n / total * min(1.0, total / 3))
                    s = {"kind": "post", "account_id": acct, "class_id": cls, "contact_id": contact, "confidence": round(conf, 2),
                         "by": "history", "reason": f"\"{ln['payee_key']}\" went to {names[acct]} {n} of {total} time(s)"}
                else:
                    desc = re.sub(r"[^A-Z0-9 ]", " ", ln["description"].upper()).split()
                    found = [(c, t) for c, t in contact_tokens if all(w in desc for w in t)]
                    found.sort(key=lambda ct: -len(" ".join(ct[1])))
                    for c, _ in found:
                        seen = by_contact.get(c["id"])
                        if seen:
                            (acct, cls), n = seen.most_common(1)[0]
                            total = sum(seen.values())
                            conf = min(0.85, n / total * min(1.0, total / 3))
                            s = {"kind": "post", "account_id": acct, "class_id": cls, "contact_id": c["id"], "confidence": round(conf, 2),
                                 "by": "history", "reason": f"Names {c['name']}, whose entries went to {names[acct]} {n} of {total} time(s)"}
                            break
            conn.execute("update bank_line set suggestion = %s where id = %s", (audit.jsonb(s), ln["id"]))
            counts[s["by"] if s else "none"] += 1
    return dict(counts)


def drop_void_matches(conn, firm_id, book_id) -> None:
    """Work out again the suggestions of open lines that say to match an entry that is void now."""
    ids = [r[0] for r in conn.execute(
        "select o.id from bank_line o join entry e on e.id = (o.suggestion->>'entry_id')::uuid "
        "where o.book_id = %s and o.status = 'new' and o.suggestion->>'kind' = 'match' and e.voided_at is not null", (book_id,))]
    if ids:
        suggest(conn, firm_id, book_id, ids)


@_tx
def set_suggestion(conn, firm_id, book_id, actor_id, line_id, account=None, *, contact=None, class_=None, memo=None,
                   reason: str, confidence: float = 0.8, splits=None, by: str = "agent", via=None) -> dict:
    """Record how a line should be coded, with the reason, for a person to accept. Does not post.
    splits: [{account, amount (dollars, positive), class?, memo?}] adding up to the line; then account may be left out."""
    b = _book(conn, firm_id, book_id)
    ln = _line(conn, b["id"], line_id)
    if ln["status"] != "new":
        raise CommandError(f"That line is already {ln['status']}.")
    if not reason or not reason.strip():
        raise CommandError("Give the reason for the suggestion, so the reviewer can check it.")
    parts = []
    for sp in splits or []:
        parts.append({"account_id": resolve_account(conn, b["id"], sp["account"])["id"],
                      "amount_cents": cents(sp["amount"], "split amount"),
                      "class_id": cmd._resolve_named(conn, b["id"], "class", sp.get("class"), "class"), "memo": sp.get("memo")})
    if parts and sum(p["amount_cents"] for p in parts) != abs(ln["amount_cents"]):
        raise CommandError(f"The splits add up to {cmd.money(sum(p['amount_cents'] for p in parts))}, "
                           f"not the line's {cmd.money(abs(ln['amount_cents']))}.")
    if not parts and not account:
        raise CommandError("Say which account, or give splits.")
    a = {"id": parts[0]["account_id"]} if parts and not account else resolve_account(conn, b["id"], account)
    s = {"kind": "post", "account_id": a["id"], "confidence": max(0.0, min(1.0, float(confidence))), "by": by,
         "contact_id": cmd._resolve_named(conn, b["id"], "contact", contact, "contact"),
         "class_id": cmd._resolve_named(conn, b["id"], "class", class_, "class"), "memo": memo, "reason": reason.strip()}
    if parts:
        s["splits"] = parts
    conn.execute("update bank_line set suggestion = %s where id = %s", (audit.jsonb(s), ln["id"]))
    audit.record(conn, firm_id, b["id"], actor_id, "suggest", "bank_line", ln["id"], before=ln["suggestion"], after=s, via=via)
    return s


# ---- deciding

def _line(conn, book_id, line_id, lock=True) -> dict:
    row = audit.one(conn, f"select * from bank_line where id = %s and book_id = %s{' for update' if lock else ''}",
                    (_uuid(line_id), book_id)) if _uuid(line_id) else None
    if row is None:
        raise CommandError(f"There is no bank line {line_id!r} in this book.")
    return row


def _kind(account_type, amount, check_number, offset_type):
    if account_type == "Bank":
        if offset_type == "Bank":
            return "transfer"
        if offset_type == "Credit Card":
            return "card_payment"
        return "deposit" if amount > 0 else ("check" if check_number else "expense")
    return "card_payment" if amount > 0 and offset_type == "Bank" else "expense"


def _entry_for(conn, b, ln, it, s) -> dict:
    """The entry a bank line posts as, for post_entry or replace_entry: lines (the bank or card side first, then the
    other side from the item's account or splits, or else from the suggestion s) and kind, doc_number, contact,
    source and memo."""
    bank = audit.one(conn, "select id, type from account where id = %s", (ln["account_id"],))
    sign = -1 if ln["amount_cents"] > 0 else 1
    memo = it.get("memo") or s.get("memo") or ln["description"]
    contact = it.get("contact") or (s.get("contact_id") if not it.get("account") else None)
    if it.get("splits"):
        parts = [{"account": sp["account"], "amount_cents": sign * cents(sp["amount"], "split amount"),
                  "class": sp.get("class"), "description": sp.get("memo") or memo, "contact": contact} for sp in it["splits"]]
    elif not it.get("account") and s.get("splits"):
        parts = [{"account": sp["account_id"], "amount_cents": sign * sp["amount_cents"], "class": sp.get("class_id"),
                  "description": sp.get("memo") or memo, "contact": contact} for sp in s["splits"]]
    if it.get("splits") or (not it.get("account") and s.get("splits")):
        if sum(p["amount_cents"] for p in parts) != -ln["amount_cents"]:
            raise CommandError(f"The splits add up to {cmd.money(abs(sum(p['amount_cents'] for p in parts)))}, "
                               f"not the line's {cmd.money(abs(ln['amount_cents']))}.")
    else:
        parts = [{"account": it.get("account") or s["account_id"], "amount_cents": -ln["amount_cents"],
                  "class": it.get("class") or (s.get("class_id") if not it.get("account") else None),
                  "description": memo, "contact": contact}]
    offset_type = resolve_account(conn, b["id"], parts[0]["account"])["type"] if len(parts) == 1 else None
    return {"lines": [{"account": bank["id"], "amount_cents": ln["amount_cents"], "description": ln["description"]}] + parts,
            "kind": _kind(bank["type"], ln["amount_cents"], ln["check_number"], offset_type),
            "doc_number": ln["check_number"], "contact": contact, "source": f"bank:{ln['id']}", "memo": memo}


def _one_at_a_time(conn, book_id) -> None:
    """Hold off other bank postings in this book until this one commits, so the two sides of a transfer posted at
    the same moment cannot each miss the other."""
    conn.execute("select pg_advisory_xact_lock(hashtextextended('bank-post:' || %s::text, 0))", (str(book_id),))


def _transfer_in_books(conn, book_id, ln, other_id) -> dict | None:
    """The ledger line this bank line already is, when it would post as a transfer or card payment with the account
    other_id and an entry between the same two accounts, for the same amount within MATCH_DAYS, has nothing matched to
    it on this side. Nearest in date first. None when other_id is not a bank or card account."""
    return audit.one(conn,
        "select l.id, e.number, e.id as entry_id from line l join entry e on e.id = l.entry_id "
        "where e.book_id = %(book)s and e.voided_at is null and l.account_id = %(own)s and l.amount_cents = %(cents)s "
        "and e.txn_date between %(day)s::date - %(days)s and %(day)s::date + %(days)s "
        "and exists (select 1 from account a where a.id = %(other)s and a.type = any(%(money)s)) "
        "and exists (select 1 from line o where o.entry_id = e.id and o.account_id = %(other)s and o.amount_cents = -l.amount_cents) "
        "and not exists (select 1 from bank_line x where x.book_id = %(book)s and (x.line_id = l.id or l.id = any(x.also_line_ids))) "
        "order by abs(e.txn_date - %(day)s::date), e.number, l.line_no limit 1",
        {"book": book_id, "own": ln["account_id"], "cents": ln["amount_cents"], "day": ln["txn_date"], "days": MATCH_DAYS,
         "other": other_id, "money": list(MONEY_TYPES)})


def _suggest_other_sides(conn, firm_id, book_id, line_ids) -> None:
    """Work out again the suggestions of the open lines that may be the other side of these posted ones."""
    if not line_ids:
        return
    ids = [r[0] for r in conn.execute(
        "select distinct o.id from bank_line p join line x on x.entry_id = p.entry_id and x.account_id <> p.account_id "
        "join bank_line o on o.book_id = p.book_id and o.account_id = x.account_id and o.amount_cents = x.amount_cents "
        "where p.book_id = %s and p.id = any(%s) and p.status = 'posted' and o.status = 'new' "
        "and abs(o.txn_date - p.txn_date) <= %s", (book_id, list(line_ids), MATCH_DAYS))]
    if ids:
        suggest(conn, firm_id, book_id, ids)


@_tx
def post_lines(conn, firm_id, book_id, actor_id, items, *, via=None) -> list[dict]:
    """Post bank lines into the ledger, all or none. Each item: {line_id, account?, contact?, class?, memo?,
    splits?: [{account, amount (dollars, positive), class?, memo?}]}. With no account and no splits the line's
    suggestion is used: a match suggestion matches, a post suggestion posts. A line that would post a transfer or card
    payment already in the books (its other side was posted first) is matched to that entry instead."""
    b = _book(conn, firm_id, book_id)
    _one_at_a_time(conn, b["id"])
    out, done = [], set()
    for it in items or []:
        if _uuid(it.get("line_id")) in done:
            continue                             # matched already, with the rest of its group
        ln = _line(conn, b["id"], it.get("line_id"))
        if ln["status"] != "new":
            raise CommandError(f"The line of {ln['txn_date']} for {cmd.money(ln['amount_cents'])} is already {ln['status']}.")
        s = ln["suggestion"] or {}
        if not it.get("account") and not it.get("splits"):
            if s.get("kind") == "match":
                r = match_line(conn, firm_id, b["id"], actor_id, ln["id"], via=via)
                done.update(r["line_ids"])
                out.append(r)
                continue
            if s.get("kind") != "post":
                raise CommandError(f"The line of {ln['txn_date']} \"{ln['description']}\" has no suggestion: say which account.")
        entry = _entry_for(conn, b, ln, it, s)
        if len(entry["lines"]) == 2:
            t = _transfer_in_books(conn, b["id"], ln, resolve_account(conn, b["id"], entry["lines"][1]["account"])["id"])
            if t:
                r = match_line(conn, firm_id, b["id"], actor_id, ln["id"], t["id"], with_lines=[], via=via)
                out.append({**r, "transfer_in_books": True})
                continue
        r = cmd.post_entry(conn, firm_id, b["id"], actor_id, ln["txn_date"], via=via, **entry)
        line_id = conn.execute("select id from line where entry_id = %s and line_no = 1", (r["entry_id"],)).fetchone()[0]
        conn.execute("update bank_line set status = 'posted', entry_id = %s, line_id = %s, decided_by = %s, decided_at = now() where id = %s",
                     (r["entry_id"], line_id, actor_id, ln["id"]))
        audit.record(conn, firm_id, b["id"], actor_id, "post", "bank_line", ln["id"],
                     after={"entry_id": r["entry_id"], "number": r["number"], "used_suggestion": not it.get("account") and not it.get("splits")}, via=via)
        out.append({"line_id": ln["id"], "posted": True, "entry_number": r["number"], "entry_id": r["entry_id"]})
    _suggest_other_sides(conn, firm_id, b["id"], [r["line_id"] for r in out if r.get("posted")])
    return out


@_tx
def match_line(conn, firm_id, book_id, actor_id, line_id, entry_line_id=None, *, with_lines=None, also_lines=None,
               adjustment=None, via=None) -> dict:
    """Mark a bank line as already in the ledger: it is the given ledger line (or the suggested one). with_lines:
    other bank lines that make up the ledger line together with this one (a month's deposits booked as one
    deposit); a group suggestion brings its own. The lines must add up to the ledger line exactly: one on the same
    account for the same total, or one line of an entry that lumps several bank items, for the total reversed.

    The other way round, one bank line that is several entries: also_lines are further ledger lines on the bank
    line's own account (match_records lists what is free); with entry_line_id they must add up to the bank line.
    adjustment {account, memo?, class?, amount?} resolves a difference: what is left over is posted to that account
    as its own entry, dated as the bank line, and matched with the rest (a fee the bank took out of a deposit).
    amount, when given, is checked: it is the bank line's size less the entries' (negative when they are more)."""
    b = _book(conn, firm_id, book_id)
    ln = _line(conn, b["id"], line_id)
    if ln["status"] != "new":
        raise CommandError(f"That line is already {ln['status']}.")
    if also_lines or adjustment:
        if with_lines:
            raise CommandError("Match several bank lines to one ledger line, or one bank line to several ledger lines, not both at once.")
        return _match_many(conn, firm_id, b, actor_id, ln, [entry_line_id, *(also_lines or [])], adjustment, via)
    s = ln["suggestion"] or {}
    target = entry_line_id or s.get("line_id")
    if not target:
        raise CommandError("Say which ledger line it matches (get_entry shows line ids), or run suggest first.")
    if with_lines is None and s.get("group") and str(_uuid(target)) == str(s.get("line_id")):
        with_lines = s["group"]
    group = [ln]
    for x in dict.fromkeys(str(x) for x in with_lines or []):
        if _uuid(x) == ln["id"]:
            continue
        g = _line(conn, b["id"], x)
        if g["status"] != "new":
            raise CommandError(f"The line of {g['txn_date']} for {cmd.money(g['amount_cents'])} is already {g['status']}.")
        if g["account_id"] != ln["account_id"]:
            raise CommandError("Lines matched together must all be from the same bank or card account.")
        group.append(g)
    total = sum(g["amount_cents"] for g in group)
    t = audit.one(conn, "select l.id, l.account_id, l.amount_cents, e.id as entry_id, e.number, e.voided_at from line l "
                        "join entry e on e.id = l.entry_id where l.id = %s and e.book_id = %s", (_uuid(target), b["id"])) if _uuid(target) else None
    if t is None or t["voided_at"]:
        raise CommandError("That ledger line does not exist or its entry is void.")
    if t["account_id"] == ln["account_id"]:
        ok = t["amount_cents"] == total
    else:
        ok = t["amount_cents"] == -total and conn.execute(
            "select 1 from line where entry_id = %s and account_id = %s and sign(amount_cents) = sign(%s)",
            (t["entry_id"], ln["account_id"], total)).fetchone() is not None
    if not ok:
        raise CommandError(("These lines add up to" if len(group) > 1 else "This line is") + f" {cmd.money(total)}. A match must be "
                           "the same account for the same amount, or one line of an entry that lumps several bank items "
                           f"(a month's deposits as one deposit); the ledger line is {cmd.money(t['amount_cents'])}.")
    if _claimed(conn, t["id"]):
        raise CommandError(f"Entry {t['number']} is already matched to other bank lines.")
    ids = [g["id"] for g in group]
    conn.execute("update bank_line set status = 'matched', entry_id = %s, line_id = %s, decided_by = %s, decided_at = now() "
                 "where id = any(%s)", (t["entry_id"], t["id"], actor_id, ids))
    for g in group:
        audit.record(conn, firm_id, b["id"], actor_id, "match", "bank_line", g["id"],
                     after={"entry_number": t["number"], "lines_in_group": len(group)}, via=via)
    return {"line_id": ln["id"], "matched": True, "entry_number": t["number"], "entry_id": t["entry_id"], "lines": len(group),
            "line_ids": ids}


def _claimed(conn, ledger_line_id) -> bool:
    """A bank line is already matched to (or posted as) this ledger line."""
    return conn.execute("select 1 from bank_line where line_id = %s or %s = any(also_line_ids)",
                        (ledger_line_id, ledger_line_id)).fetchone() is not None


def _other_claim(conn, entry_id, line_id) -> bool:
    """Another bank line than line_id points at this entry: as its entry, or as one of several matched to it."""
    return conn.execute("select 1 from bank_line bl where bl.id <> %s and (bl.entry_id = %s or exists ("
                        "select 1 from line x where x.entry_id = %s and x.id = any(bl.also_line_ids)))",
                        (line_id, entry_id, entry_id)).fetchone() is not None


def _match_many(conn, firm_id, b, actor_id, ln, targets, adjustment, via) -> dict:
    """One bank line matched to several ledger lines on its own account, with the difference (if any) posted to the
    adjustment's account. See match_line."""
    ids = list(dict.fromkeys(_uuid(x) for x in targets if x))
    if not ids or None in ids:
        raise CommandError("Say which ledger lines it matches (match_records lists the ones that are free).")
    found = {r["id"]: r for r in audit.rows(conn,
        "select l.id, l.account_id, l.amount_cents, e.id as entry_id, e.number, e.voided_at from line l "
        "join entry e on e.id = l.entry_id where l.id = any(%s) and e.book_id = %s", (ids, b["id"]))}
    for i in ids:
        t = found.get(i)
        if t is None or t["voided_at"]:
            raise CommandError("One of those ledger lines does not exist or its entry is void.")
        if t["account_id"] != ln["account_id"]:
            raise CommandError(f"Entry {t['number']}'s line is on another account. Several entries matched to one bank line "
                               "must each have a line on the bank line's own account.")
        if _claimed(conn, i):
            raise CommandError(f"Entry {t['number']} is already matched to other bank lines.")
    total = sum(found[i]["amount_cents"] for i in ids)
    diff = ln["amount_cents"] - total
    adjusted = None
    if adjustment is not None and not isinstance(adjustment, dict):
        raise CommandError("adjustment is {account, memo?, class?, amount?}.")
    if adjustment:
        if not diff:
            raise CommandError("Those entries already add up to the bank line: there is no difference to resolve.")
        if not adjustment.get("account"):
            raise CommandError("Say which account the difference goes to.")
        shown = diff if ln["amount_cents"] > 0 else -diff      # the bank line's size less the entries'
        if adjustment.get("amount") not in (None, "") and cents(adjustment["amount"], "adjustment amount") != shown:
            raise CommandError(f"The difference is {cmd.money(shown)}: the bank line is {cmd.money(abs(ln['amount_cents']))} and the "
                               f"entries add up to {cmd.money(abs(ln['amount_cents']) - shown)}. The adjustment must be that amount.")
        to = resolve_account(conn, b["id"], adjustment["account"])
        if to["id"] == ln["account_id"]:
            raise CommandError("The difference goes to another account than the bank line's own.")
        memo = (adjustment.get("memo") or "").strip() or f"Difference on matching: {ln['description']}"
        bank_type = conn.execute("select type from account where id = %s", (ln["account_id"],)).fetchone()[0]
        r = cmd.post_entry(conn, firm_id, b["id"], actor_id, ln["txn_date"],
                           [{"account": ln["account_id"], "amount_cents": diff, "description": ln["description"]},
                            {"account": to["id"], "amount_cents": -diff, "class": adjustment.get("class") or None, "description": memo}],
                           kind=_kind(bank_type, diff, None, to["type"]), memo=memo, source=f"bank:{ln['id']}:adjust", via=via)
        ids.append(conn.execute("select id from line where entry_id = %s and line_no = 1", (r["entry_id"],)).fetchone()[0])
        adjusted = {"entry_id": r["entry_id"], "entry_number": r["number"], "account": to["name"], "amount_cents": shown}
    elif diff:
        raise CommandError(f"Those entries add up to {cmd.money(total)}, not the bank line's {cmd.money(ln['amount_cents'])} "
                           f"(off by {cmd.money(diff)}). Pick other entries, or give an adjustment account for the difference.")
    first = found[ids[0]]
    conn.execute("update bank_line set status = 'matched', entry_id = %s, line_id = %s, also_line_ids = %s::uuid[], decided_by = %s, "
                 "decided_at = now() where id = %s", (first["entry_id"], ids[0], ids[1:], actor_id, ln["id"]))
    numbers = [found[i]["number"] for i in ids if i in found]
    audit.record(conn, firm_id, b["id"], actor_id, "match", "bank_line", ln["id"],
                 after={"entry_number": first["number"], "entry_numbers": numbers, "ledger_lines": len(ids),
                        "adjustment_entry": adjusted["entry_number"] if adjusted else None}, via=via)
    return {"line_id": ln["id"], "matched": True, "entry_number": first["number"], "entry_id": first["entry_id"], "lines": 1,
            "line_ids": [ln["id"]], "entry_numbers": numbers, "ledger_lines": len(ids), "adjustment": adjusted}


@_tx
def exclude_line(conn, firm_id, book_id, actor_id, line_id, reason: str, *, via=None) -> dict:
    """Keep a line out of the books (a duplicate, a pending item, another entity's activity), with the reason."""
    b = _book(conn, firm_id, book_id)
    ln = _line(conn, b["id"], line_id)
    if ln["status"] != "new":
        raise CommandError(f"That line is already {ln['status']}.")
    if not reason or not reason.strip():
        raise CommandError("Excluding a line needs a reason.")
    conn.execute("update bank_line set status = 'excluded', exclude_reason = %s, decided_by = %s, decided_at = now() where id = %s",
                 (reason.strip(), actor_id, ln["id"]))
    audit.record(conn, firm_id, b["id"], actor_id, "exclude", "bank_line", ln["id"], after={"reason": reason.strip()}, via=via)
    return {"line_id": ln["id"], "excluded": True}


@_tx
def undo_line(conn, firm_id, book_id, actor_id, line_id, reason: str, *, via=None) -> dict:
    """Put a line back in the inbox. A posted line's entry is voided (only in an open period), unless it was voided
    or replaced already (refused while another bank line is matched to that entry); a match or an exclusion is simply undone. A line matched with others as a group goes back with the whole group."""
    b = _book(conn, firm_id, book_id)
    ln = _line(conn, b["id"], line_id)
    if ln["status"] == "new":
        raise CommandError("That line is still open.")
    if not reason or not reason.strip():
        raise CommandError("Undoing needs a reason.")
    if ln["status"] in ("posted", "matched") and _cleared(conn, ln):
        raise CommandError("That line's entry is cleared in a reconciliation: unclear it, or undo the reconciliation, first.")
    already_void = ln["status"] == "posted" and conn.execute(
        "select voided_at is not null from entry where id = %s", (ln["entry_id"],)).fetchone()[0]
    if ln["status"] == "posted" and not already_void:
        if _other_claim(conn, ln["entry_id"], ln["id"]):   # voiding the entry would leave that line matched to a void entry
            number = conn.execute("select number from entry where id = %s", (ln["entry_id"],)).fetchone()[0]
            raise CommandError(f"Another bank line is matched to entry {number} (the other side of a transfer or a card "
                               "payment). Undo that match first, then undo this line.")
    if ln["status"] == "posted" and not already_void:   # voided or replaced since: just release the line
        cmd.void_entry(conn, firm_id, b["id"], actor_id, ln["entry_id"], f"Bank line undone: {reason.strip()}", via=via)
    ids = [ln["id"]]
    if ln["status"] == "matched":
        ids = [r[0] for r in conn.execute("select id from bank_line where line_id = %s and book_id = %s order by txn_date for update",
                                          (ln["line_id"], b["id"]))]
        if ln["also_line_ids"]:     # the entry the match posted for a difference goes with the match
            for (entry_id,) in conn.execute(
                    "select distinct e.id from entry e join line l on l.entry_id = e.id where l.id = any(%s) and e.source = %s "
                    "and e.voided_at is null", (ln["also_line_ids"], f"bank:{ln['id']}:adjust")).fetchall():
                cmd.void_entry(conn, firm_id, b["id"], actor_id, entry_id, f"Bank line match undone: {reason.strip()}", via=via)
    conn.execute("update bank_line set status = 'new', entry_id = null, line_id = null, also_line_ids = '{}', exclude_reason = null, "
                 "decided_by = null, decided_at = null where id = any(%s)", (ids,))
    for i in ids:
        audit.record(conn, firm_id, b["id"], actor_id, "undo", "bank_line", i, before={"status": ln["status"]},
                     after={"reason": reason.strip(), "lines_in_group": len(ids)}, via=via)
    drop_void_matches(conn, firm_id, b["id"])      # a line put back may still carry one
    return {"line_id": ln["id"], "status": "new", "lines": len(ids)}


def _cleared(conn, ln) -> bool:
    """The bank or card side of the line's entry is ticked in a reconciliation (finished or under way)."""
    return conn.execute("select 1 from cleared_line c join line l on l.id = c.line_id where l.account_id = %s "
                        "and (l.entry_id = %s or l.id = any(%s))", (ln["account_id"], ln["entry_id"], ln["also_line_ids"])).fetchone() is not None


def _recategorize_refusal(conn, b, ln) -> str | None:
    """Why this line cannot be recategorized, or None when it can."""
    if ln["status"] == "matched":
        return ("That line is matched to an entry Banking did not make. Undo the match instead, then add the line under "
                "the right category, or correct the entry itself.")
    if ln["status"] != "posted":
        return ("That line is still open: post it under the category you want." if ln["status"] == "new"
                else "That line is excluded, not in the books. Undo the exclusion, then add it.")
    e = audit.one(conn, "select number, voided_at from entry where id = %s", (ln["entry_id"],))
    if e["voided_at"]:
        return f"Entry {e['number']} is void, so that line is not in the books. Undo the line, then add it again."
    if conn.execute("select 1 from cleared_line c join line l on l.id = c.line_id where l.entry_id = %s", (ln["entry_id"],)).fetchone():
        return "That line's entry is cleared in a reconciliation: unclear it, or undo the reconciliation, first."
    if _other_claim(conn, ln["entry_id"], ln["id"]):
        return (f"Another bank line is matched to entry {e['number']} (the other side of a transfer or a card payment). "
                "Undo that match first, change this line, then match the other line to the new entry.")
    if b["closed_through"] and ln["txn_date"] <= b["closed_through"]:
        return (f"The books are closed through {b['closed_through']}; entry {e['number']} is dated {ln['txn_date']}. "
                "Post a correcting entry in the open period instead.")
    return None


def _coding(conn, ln) -> dict:
    """How a posted line's entry has it: account_id (or splits), contact_id, class_id, memo, and the entry itself."""
    e = audit.one(conn, "select id, number, kind, memo, contact_id, voided_at from entry where id = %s", (ln["entry_id"],))
    parts = audit.rows(conn, "select account_id, amount_cents, description, class_id, contact_id from line "
                             "where entry_id = %s and id <> %s order by line_no", (e["id"], ln["line_id"]))
    sign = -1 if ln["amount_cents"] > 0 else 1      # a split's amount is the way round the line goes, as post_lines takes it
    out = {"entry": {"id": e["id"], "number": e["number"], "kind": e["kind"], "void": bool(e["voided_at"])},
           "contact_id": e["contact_id"] or next((p["contact_id"] for p in parts if p["contact_id"]), None),
           "memo": e["memo"] if e["memo"] and e["memo"] != ln["description"] else None,
           "account_id": None, "class_id": None, "splits": None}
    if len(parts) == 1:
        out.update(account_id=parts[0]["account_id"], class_id=parts[0]["class_id"])
    else:
        out["splits"] = [{"account_id": p["account_id"], "amount_cents": sign * p["amount_cents"], "class_id": p["class_id"],
                          "memo": p["description"] if p["description"] not in (e["memo"], ln["description"]) else None} for p in parts]
    return out


def line_coding(conn, firm_id, book_id, line_id) -> dict:
    """How a posted bank line is in the books now: the line, its entry, and account_id (or splits: [{account_id,
    amount_cents, class_id, memo}]), contact_id, class_id and memo. It is what recategorize_line carries over for
    whatever it is not given. can_recategorize says whether recategorize_line would take the line; why_not says why
    when it would not."""
    b = _book(conn, firm_id, book_id)
    ln = _line(conn, b["id"], line_id, lock=False)
    out = {"line": {k: ln[k] for k in ("id", "account_id", "txn_date", "amount_cents", "description", "check_number", "status")},
           "entry": None, "why_not": _recategorize_refusal(conn, b, ln)}
    out["can_recategorize"] = out["why_not"] is None
    if ln["status"] == "posted":
        out.update(_coding(conn, ln))
    return out


@_tx
def recategorize_line(conn, firm_id, book_id, actor_id, line_id, *, account=None, splits=None, contact=None, class_=None,
                      memo=None, reason: str, via=None) -> dict:
    """Change how a bank line Banking added is in the books, without sending it back to the inbox: its entry is
    voided and a corrected one posted in its place, linked to it, and the bank line points at the new entry.

    Give only what changes. account, or splits [{account, amount (dollars, positive), class?, memo?}]: giving one
    replaces the other; with neither, the category or splits stay as they are. contact, class_ and memo: None keeps
    what the entry has now (line_coding shows it), an empty string clears it. class_ goes with one category; a split
    carries its classes on its lines. Refused in a closed period, when the entry is cleared in a reconciliation, when
    another bank line is matched to the entry, for a matched line (undo the match instead), and when the change would
    book a transfer that is in the books already from its other side."""
    b = _book(conn, firm_id, book_id)
    _one_at_a_time(conn, b["id"])
    ln = _line(conn, b["id"], line_id)
    refusal = _recategorize_refusal(conn, b, ln)
    if refusal:
        raise CommandError(refusal)
    if not reason or not reason.strip():
        raise CommandError("Recategorizing needs a reason.")
    if account and splits:
        raise CommandError("Give one account, or splits, not both.")
    now = _coding(conn, ln)
    it = {"line_id": ln["id"], "account": account or None, "splits": splits or None}
    if not account and not splits:      # the category stays
        it["account"] = now["account_id"]
        it["splits"] = [{"account": sp["account_id"], "amount": f"{sp['amount_cents'] / 100:.2f}", "class": sp["class_id"],
                         "memo": sp["memo"]} for sp in now["splits"]] if now["splits"] else None
    if it["splits"] and class_:
        raise CommandError("A split carries its classes on its lines: give class on each split, not class_.")

    def keep(given, held):      # None: as it is now. An empty string: cleared.
        return held if given is None else (given.strip() if isinstance(given, str) else given) or None

    it["contact"] = keep(contact, now["contact_id"])
    it["class"] = None if it["splits"] else keep(class_, now["class_id"])
    it["memo"] = keep(memo, now["memo"])
    old = now["entry"]
    entry = _entry_for(conn, b, ln, it, {})
    if len(entry["lines"]) == 2:
        t = _transfer_in_books(conn, b["id"], ln, resolve_account(conn, b["id"], entry["lines"][1]["account"])["id"])
        if t:
            raise CommandError(f"Entry {t['number']} already books this transfer from its other side. Undo this line, then match it "
                               "to that entry.")
    r = cmd.replace_entry(conn, firm_id, b["id"], actor_id, old["id"], ln["txn_date"], reason=f"Bank line recategorized: {reason.strip()}",
                          via=via, **entry)
    shape = ("select (select jsonb_build_array(kind, memo, contact_id) from entry where id = %(e)s), "
             "(select jsonb_agg(jsonb_build_array(account_id, amount_cents, description, contact_id, class_id) order by line_no) "
             "from line where entry_id = %(e)s)")
    if conn.execute(shape, {"e": old["id"]}).fetchone() == conn.execute(shape, {"e": r["entry_id"]}).fetchone():
        raise CommandError(f"Nothing would change: entry {old['number']} already has this category, payee, class and memo.")
    new_line = conn.execute("select id from line where entry_id = %s and line_no = 1", (r["entry_id"],)).fetchone()[0]
    conn.execute("update bank_line set entry_id = %s, line_id = %s, decided_by = %s, decided_at = now() where id = %s",
                 (r["entry_id"], new_line, actor_id, ln["id"]))
    audit.record(conn, firm_id, b["id"], actor_id, "recategorize", "bank_line", ln["id"],
                 before={"entry_id": old["id"], "number": old["number"]},
                 after={"entry_id": r["entry_id"], "number": r["number"], "reason": reason.strip()}, via=via)
    _suggest_other_sides(conn, firm_id, b["id"], [ln["id"]])
    return {"line_id": ln["id"], "recategorized": True, "entry_number": r["number"], "entry_id": r["entry_id"],
            "replaced_entry_number": old["number"], "replaced_entry_id": old["id"], "kind": r["kind"], "lines": r["lines"]}


@_tx
def post_suggested(conn, firm_id, book_id, actor_id, *, min_confidence: float = 0.95, account=None, through=None, via=None) -> dict:
    """Post (or match) every open line whose suggestion is at least min_confidence. Lines below it stay for review."""
    b = _book(conn, firm_id, book_id)
    acct = _money_account(conn, b["id"], account)["id"] if account else None
    ids = [r[0] for r in conn.execute(
        "select id from bank_line where book_id = %s and status = 'new' and suggestion is not null "
        "and (suggestion->>'confidence')::numeric >= %s and (%s::uuid is null or account_id = %s) "
        "and (%s::date is null or txn_date <= %s) order by txn_date",
        (b["id"], min_confidence, acct, acct, _date(through) if through else None, _date(through) if through else None))]
    done = post_lines(conn, firm_id, b["id"], actor_id, [{"line_id": i} for i in ids], via=via)
    left = conn.execute("select count(*) from bank_line where book_id = %s and status = 'new'", (b["id"],)).fetchone()[0]
    return {"posted": sum(1 for d in done if d.get("posted")), "matched": sum(d.get("lines", 1) for d in done if d.get("matched")), "left_for_review": left}


# ---- rules

@_tx
def add_rule(conn, firm_id, book_id, actor_id, match_text: str, account, *, bank_account=None, direction="any", min_amount=None,
             max_amount=None, contact=None, class_=None, memo=None, auto_post=False, via=None) -> dict:
    """A rule: lines whose description holds every word of match_text go to account. Applies to open lines at once."""
    b = _book(conn, firm_id, book_id)
    if not match_text or not match_text.strip():
        raise CommandError("A rule needs words to look for.")
    if direction not in ("in", "out", "any"):
        raise CommandError("direction is in, out or any.")
    rid = conn.execute(
        "insert into bank_rule (book_id, account_id, match_text, direction, min_cents, max_cents, set_account_id, set_contact_id, "
        "set_class_id, set_memo, auto_post, created_by) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id",
        (b["id"], _money_account(conn, b["id"], bank_account)["id"] if bank_account else None, match_text.strip(), direction,
         cents(min_amount) if min_amount else None, cents(max_amount) if max_amount else None,
         resolve_account(conn, b["id"], account)["id"], cmd._resolve_named(conn, b["id"], "contact", contact, "contact"),
         cmd._resolve_named(conn, b["id"], "class", class_, "class"), memo, auto_post, actor_id)).fetchone()[0]
    audit.record(conn, firm_id, b["id"], actor_id, "create", "bank_rule", rid, after={"match_text": match_text.strip(), "account": str(account)}, via=via)
    applied = suggest(conn, firm_id, b["id"])
    return {"rule_id": rid, "resuggested": applied}


@_tx
def set_rule_active(conn, firm_id, book_id, actor_id, rule_id, active: bool, *, via=None) -> None:
    b = _book(conn, firm_id, book_id)
    if not conn.execute("update bank_rule set active = %s where id = %s and book_id = %s returning id", (active, _uuid(rule_id), b["id"])).fetchone():
        raise CommandError("That rule does not exist in this book.")
    audit.record(conn, firm_id, b["id"], actor_id, "update", "bank_rule", _uuid(rule_id), after={"active": active}, via=via)


def list_rules(conn, firm_id, book_id) -> list[dict]:
    b = _book(conn, firm_id, book_id)
    names = account_names(conn, b["id"])
    rows = audit.rows(conn, "select r.*, c.name as contact, k.name as class from bank_rule r left join contact c on c.id = r.set_contact_id "
                            "left join class k on k.id = r.set_class_id where r.book_id = %s order by r.created_at", (b["id"],))
    for r in rows:
        r["account"] = names[r.pop("set_account_id")]
        r["bank_account"] = names.get(r.pop("account_id"))
        r["hits_open"] = conn.execute("select count(*) from bank_line where suggestion->>'rule_id' = %s and status = 'new'", (str(r["id"]),)).fetchone()[0]
    return rows


def propose_rules(conn, firm_id, book_id, min_times: int = 3) -> list[dict]:
    """Payees coded the same way min_times or more with no rule covering them: candidates for a rule."""
    b = _book(conn, firm_id, book_id)
    names = account_names(conn, b["id"])
    rows = audit.rows(conn,
        "select bl.account_id as bank_account_id, bl.payee_key, o.account_id, count(*) as times, min(bl.description) as example "
        "from bank_line bl join line o on o.entry_id = bl.entry_id and o.account_id <> bl.account_id "
        "where bl.book_id = %s and bl.status = 'posted' group by bl.account_id, bl.payee_key, o.account_id", (b["id"],))
    rules = audit.rows(conn, "select * from bank_rule where book_id = %s and active", (b["id"],))
    used = Counter((r["bank_account_id"], r["payee_key"]) for r in rows)
    out = []
    for r in rows:
        if r["times"] < min_times or used[(r["bank_account_id"], r["payee_key"])] > 1:
            continue
        probe = {"account_id": r["bank_account_id"], "amount_cents": -1, "description": r["example"]}
        if any(_rule_matches(x, probe) or _rule_matches(x, {**probe, "amount_cents": 1}) for x in rules):
            continue
        out.append({"match_text": r["payee_key"], "account": names[r["account_id"]], "bank_account": names[r["bank_account_id"]],
                    "times": r["times"], "example": r["example"]})
    return sorted(out, key=lambda x: -x["times"])


# ---- reading the inbox

def list_lines(conn, firm_id, book_id, *, status="new", account=None, start=None, end=None, max_confidence=None,
               text="", limit=100) -> list[dict]:
    """Bank lines, oldest first, with the suggestion spelled out. max_confidence 0.95 lists what needs review."""
    b = _book(conn, firm_id, book_id)
    names = account_names(conn, b["id"])
    acct = _money_account(conn, b["id"], account)["id"] if account else None
    rows = audit.rows(conn,
        "select bl.id, bl.account_id, bl.txn_date, bl.amount_cents, bl.description, bl.payee_key, bl.check_number, bl.status, "
        "bl.suggestion, bl.exclude_reason, e.number as entry_number, bl.also_line_ids from bank_line bl left join entry e on e.id = bl.entry_id "
        "where bl.book_id = %s and (%s::text = 'all' or bl.status = %s) and (%s::uuid is null or bl.account_id = %s) "
        "and (%s::date is null or bl.txn_date >= %s) and (%s::date is null or bl.txn_date <= %s) "
        "and (%s::text = '' or bl.description ilike %s) "
        "and (%s::numeric is null or coalesce((bl.suggestion->>'confidence')::numeric, 0) < %s) "
        "order by bl.txn_date, bl.amount_cents limit %s",
        (b["id"], status, status, acct, acct, _date(start) if start else None, _date(start) if start else None,
         _date(end) if end else None, _date(end) if end else None, text, f"%{text}%", max_confidence, max_confidence, min(int(limit), 1000)))
    contacts = dict(conn.execute("select id, name from contact where book_id = %s", (b["id"],)).fetchall())
    classes = dict(conn.execute("select id, name from class where book_id = %s", (b["id"],)).fetchall())
    extra = [i for r in rows for i in r["also_line_ids"]]
    also = {r["id"]: r for r in audit.rows(conn,
        "select l.id, e.id as entry_id, e.number, e.kind, l.amount_cents, e.source like 'bank:%%:adjust' as adjustment, "
        "e.voided_at is not null as void from line l join entry e on e.id = l.entry_id where l.id = any(%s)", (extra,))} if extra else {}
    for r in rows:
        r["account"] = names[r.pop("account_id")]
        # a line matched to several entries: the ones after the first (entry_number), in the order they were given
        r["also_entries"] = [{"id": also[i]["entry_id"], "number": also[i]["number"], "kind": also[i]["kind"],
                              "amount_cents": also[i]["amount_cents"], "adjustment": bool(also[i]["adjustment"]),
                              "void": also[i]["void"]} for i in r.pop("also_line_ids") if i in also]
        s = r["suggestion"]
        if s:
            s = dict(s)
            if s.get("account_id"):
                s["account"] = names.get(_uuid(s["account_id"]))
            if s.get("contact_id"):
                s["contact"] = contacts.get(_uuid(s["contact_id"]))
            if s.get("class_id"):
                s["class"] = classes.get(_uuid(s["class_id"]))
            r["suggestion"] = s
    return rows


RECORDS_BEFORE, RECORDS_AFTER = 92, 31      # days either side of a bank line that match_records looks, unless told


def match_records(conn, firm_id, book_id, line_id, *, start=None, end=None, all_dates=False, text="", kind="",
                  both_ways=False, limit=500) -> dict:
    """What one bank line could be matched to: the ledger lines on its account that no bank line is matched to yet,
    oldest first. Dates default to about three months before the bank line and one month after; all_dates lifts
    that. text looks in the date, type, number, payee, memo and amount; kind keeps one entry kind. Only lines going
    the same way as the bank line are listed unless both_ways. amount_cents is signed as the bank line is (negative:
    money out); shown_cents is its size next to the bank line (negative when it goes the other way). kinds are the
    entry kinds found, for a filter. Feed ledger_line_id values to match_line (entry_line_id and also_lines)."""
    b = _book(conn, firm_id, book_id)
    ln = _line(conn, b["id"], line_id, lock=False)
    day = ln["txn_date"]
    lo = None if all_dates else _date(start) if start else day - timedelta(days=RECORDS_BEFORE)
    hi = None if all_dates else _date(end) if end else day + timedelta(days=RECORDS_AFTER)
    if lo and hi and lo > hi:
        raise CommandError("The date range ends before it starts.")
    way = 1 if ln["amount_cents"] > 0 else -1
    rows = audit.rows(conn,
        "select l.id as ledger_line_id, l.amount_cents, e.id as entry_id, e.number as entry_number, e.txn_date, e.kind, "
        "e.doc_number, e.memo, coalesce(c.name, ec.name) as contact from line l join entry e on e.id = l.entry_id "
        "left join contact c on c.id = l.contact_id left join contact ec on ec.id = e.contact_id "
        "where e.book_id = %s and l.account_id = %s and e.voided_at is null "
        "and (%s::date is null or e.txn_date >= %s) and (%s::date is null or e.txn_date <= %s) "
        "and (%s or sign(l.amount_cents) = %s) "
        "and not exists (select 1 from bank_line bl where bl.line_id = l.id or l.id = any(bl.also_line_ids)) "
        "order by e.txn_date, e.number, l.line_no limit %s",
        (b["id"], ln["account_id"], lo, lo, hi, hi, bool(both_ways), way, min(int(limit), 1000)))
    kinds = sorted({r["kind"] for r in rows})
    words = (text or "").lower().split()
    out = []
    for r in rows:
        r["shown_cents"] = way * r["amount_cents"]
        r["suggested"] = bool(ln["suggestion"]) and str(ln["suggestion"].get("line_id")) == str(r["ledger_line_id"])
        hay = " ".join(str(x) for x in (r["txn_date"], f"{r['txn_date']:%m/%d/%Y}", r["kind"].replace("_", " "), r["doc_number"] or "",
                                        r["entry_number"], r["contact"] or "", r["memo"] or "",
                                        f"{abs(r['amount_cents']) / 100:.2f}", cmd.money(abs(r["amount_cents"])))).lower()
        if (kind and r["kind"] != kind) or not all(w in hay for w in words):
            continue
        out.append(r)
    line = {k: ln[k] for k in ("id", "account_id", "txn_date", "amount_cents", "description", "payee_key", "check_number", "status")}
    line["account"] = account_names(conn, b["id"])[ln["account_id"]]
    return {"line": line, "records": out, "kinds": kinds, "start": lo, "end": hi}


def bank_balances(conn, book_id) -> dict:
    """{account id: {bank_balance_cents, bank_balance_date, bank_balance_from}} for every bank and card account: the
    bank's own latest figure for the account, the one place Home and Bank transactions both read it. It is the closing
    balance of the newest bank file that gave one (from: file) or the ending balance of the last finished
    reconciliation (from: reconciliation), whichever is dated later; all None when the bank never gave a figure.
    The account's own way round, as the statement prints it: cash in the bank positive, what is owed on a card positive."""
    rows = audit.rows(conn,
        "select a.id, f.closing_cents, f.period_end, r.ending_cents, r.statement_date from account a "
        "left join lateral (select i.closing_cents, i.period_end from import_batch i where i.account_id = a.id "
        "  and i.closing_cents is not null order by i.period_end desc, i.created_at desc limit 1) f on true "
        "left join lateral (select x.ending_cents, x.statement_date from reconciliation x where x.account_id = a.id "
        "  and x.status = 'finished' order by x.statement_date desc limit 1) r on true "
        "where a.book_id = %s and a.type = any(%s)", (book_id, list(MONEY_TYPES)))
    out = {}
    for r in rows:
        file_newer = r["period_end"] is not None and (r["statement_date"] is None or r["period_end"] >= r["statement_date"])
        if file_newer:
            out[r["id"]] = {"bank_balance_cents": r["closing_cents"], "bank_balance_date": r["period_end"], "bank_balance_from": "file"}
        elif r["statement_date"] is not None:
            out[r["id"]] = {"bank_balance_cents": r["ending_cents"], "bank_balance_date": r["statement_date"],
                            "bank_balance_from": "reconciliation"}
        else:
            out[r["id"]] = {"bank_balance_cents": None, "bank_balance_date": None, "bank_balance_from": None}
    return out


def inbox_summary(conn, firm_id, book_id) -> list[dict]:
    """Per bank or card account: open lines, how many are sure enough to post, and the date range."""
    b = _book(conn, firm_id, book_id)
    names = account_names(conn, b["id"])
    rows = audit.rows(conn,
        "select account_id, count(*) filter (where status = 'new') as open, "
        "count(*) filter (where status = 'new' and (suggestion->>'confidence')::numeric >= 0.95) as ready, "
        "count(*) filter (where status = 'new' and suggestion is null) as no_suggestion, "
        "count(*) filter (where status = 'posted') as posted, count(*) filter (where status = 'matched') as matched, "
        "count(*) filter (where status = 'excluded') as excluded, min(txn_date) filter (where status = 'new') as oldest_open, "
        "max(txn_date) as latest from bank_line where book_id = %s group by account_id", (b["id"],))
    for r in rows:
        r["account"] = names[r.pop("account_id")]
    return rows
