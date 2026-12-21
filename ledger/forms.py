"""Expense, check, deposit, transfer, credit card credit and credit card payment: the everyday transactions, given
the way a person fills in the form rather than as debits and credits.

post_transaction turns what the form holds into signed lines, the bank or card side first (as on the entries
Banking adds), and posts them with commands.post_entry, or with commands.replace_entry when it corrects an entry.
shape reads an entry back the way its form holds it. The web screens and the post_transaction tool both call
these, so a person and an agent post the same entry from the same input.

    expense, check   account (paid from: a bank or card account; a check only a bank account), contact (payee),
                     lines [{account, amount, description?, class?}]. The account is credited the total and each
                     line debited. A negative amount turns that line round (a refund on the same slip).
    deposit          account (a bank account), lines as above plus contact (received from) on each. The account is
                     debited the total and each line credited; a negative line is a debit (a fee taken out).
    transfer         from_account, to_account (two different balance sheet accounts), amount above zero. Credits
                     from, debits to.
    card_credit      account (a credit card account), contact (who gave the credit), lines as on an expense. A refund
                     or return on the card: the card is debited the total (it owes less) and each line credited. It
                     posts as kind expense, the same entry Banking and the QuickBooks import make for a card credit.
    card_payment     from_account (the bank account that paid), to_account (the credit card that was paid), amount
                     above zero, and optionally contact (the payee). Credits the bank, debits the card.

Amounts are dollar strings ("120.00"), as everywhere a write takes money.
"""
from . import audit, commands as cmd, queries
from .commands import _tx
from .errors import CommandError

KINDS = ("expense", "check", "deposit", "transfer", "card_credit", "card_payment")
ENTRY_KIND = {"card_credit": "expense"}      # the kind the entry is posted with, where it is not the form's own name
PAID_FROM = {"expense": ("Bank", "Credit Card"), "check": ("Bank",), "deposit": ("Bank",),
             "card_credit": ("Credit Card",)}                                              # the money account's type
RULE = {"expense": "An expense is paid from a bank or credit card account.", "check": "A check is paid from a bank account.",
        "deposit": "A deposit goes into a bank account.", "card_credit": "A credit card credit goes on a credit card account."}
MONEY_IN = ("deposit", "card_credit")        # the money account is debited and each line credited


def _text(value):
    """A trimmed string, or None when nothing was given."""
    value = value.strip() if isinstance(value, str) else value
    return None if value in (None, "") else value


def _need(value, name):
    value = _text(value)
    if value is None:
        raise CommandError(f"{name} is needed.")
    return value


def _article(type_name) -> str:
    return f"a{'n' if type_name[0] in 'AEIO' else ''} {type_name}"


def _balance_sheet(conn) -> set:
    return {r[0] for r in conn.execute("select name from account_type where statement = 'BS'")}


def _rows(lines) -> list[dict]:
    """The lines that were filled in, each with cents. A line with nothing in it is skipped (an empty grid row)."""
    if not isinstance(lines, list) or not all(isinstance(x, dict) for x in lines):
        raise CommandError("lines must be a list of lines, each with an account and an amount.")
    rows = []
    for n, ln in enumerate(lines, 1):
        row = {k: _text(v) for k, v in ln.items()}
        row = {k: v for k, v in row.items() if v is not None}
        if not row:
            continue
        if "account" not in row:
            raise CommandError(f"Line {n} needs an account.")
        row["cents"] = cmd.cents(row.get("amount", "0"), f"line {n} amount")
        if not row["cents"]:
            raise CommandError(f"Line {n} needs an amount.")
        rows.append(row)
    if not rows:
        raise CommandError("Add at least one line with an account and an amount.")
    return rows


def _line(account, cents_, **more) -> dict:
    """One line for post_entry: a positive amount is a debit, a negative one a credit."""
    return {"account": account, "amount_cents": cents_, **{k: v for k, v in more.items() if v is not None}}


def entry_lines(conn, book_id, kind, *, account=None, lines=None, contact=None, from_account=None, to_account=None,
                amount=None) -> tuple[list[dict], str | None]:
    """(lines, contact) for post_entry from what a form holds (see the top of this file). The bank or card side is
    the first line. A deposit's contact is the one name on its lines, when there is only one; a card payment's is
    the payee, when one is given."""
    if kind not in KINDS:
        raise CommandError(f"The kind is one of: {', '.join(KINDS)}.")
    if kind == "transfer":
        src = cmd.resolve_account(conn, book_id, _need(from_account, "from_account"))
        dst = cmd.resolve_account(conn, book_id, _need(to_account, "to_account"))
        if src["id"] == dst["id"]:
            raise CommandError("A transfer moves money between two different accounts.")
        on_bs = _balance_sheet(conn)
        for a in (src, dst):
            if a["type"] not in on_bs:
                raise CommandError(f"{a['name']} is {_article(a['type'])} account. A transfer moves money between balance sheet "
                                   "accounts (bank, card, loan, equity and the like). Use an expense, a deposit or a journal entry.")
        moved = cmd.cents(_need(amount, "amount"), "amount")
        if moved <= 0:
            raise CommandError("A transfer needs an amount above zero. To move money the other way, swap the two accounts.")
        return [_line(src["id"], -moved), _line(dst["id"], moved)], None
    if kind == "card_payment":
        src = cmd.resolve_account(conn, book_id, _need(from_account, "from_account"))
        dst = cmd.resolve_account(conn, book_id, _need(to_account, "to_account"))
        if src["type"] != "Bank":
            raise CommandError(f"A credit card payment is paid from a bank account. {src['name']} is {_article(src['type'])} account.")
        if dst["type"] != "Credit Card":
            raise CommandError(f"A credit card payment pays down a credit card account. {dst['name']} is {_article(dst['type'])} account.")
        paid = cmd.cents(_need(amount, "amount"), "amount")
        if paid <= 0:
            raise CommandError("A credit card payment needs an amount above zero.")
        return [_line(src["id"], -paid), _line(dst["id"], paid)], _text(contact)

    money_acct = cmd.resolve_account(conn, book_id, _need(account, "account"))
    if money_acct["type"] not in PAID_FROM[kind]:
        raise CommandError(f"{RULE[kind]} {money_acct['name']} is {_article(money_acct['type'])} account.")
    rows = _rows(lines)
    side = -1 if kind in MONEY_IN else 1           # an expense line is a debit; a deposit or card credit line a credit
    total = sum(r["cents"] for r in rows)
    if not total:
        raise CommandError("The lines add up to zero, so nothing would move in or out of the account.")
    payee = _text(contact) if kind != "deposit" else None
    out = [_line(money_acct["id"], -side * total)]
    for r in rows:
        out.append(_line(r["account"], side * r["cents"], description=r.get("description"), **{"class": r.get("class")},
                         contact=r.get("contact") if kind == "deposit" else payee))
    if kind == "deposit":
        named = list(dict.fromkeys(r["contact"] for r in rows if r.get("contact")))
        payee = named[0] if len(named) == 1 else None    # one name on the whole deposit: it shows in the register
    return out, payee


@_tx
def post_transaction(conn, firm_id, book_id, actor_id, kind, txn_date, *, account=None, lines=None, contact=None,
                     from_account=None, to_account=None, amount=None, memo=None, doc_number=None, replaces=None,
                     reason=None, via=None) -> dict:
    """Post an expense, check, deposit, transfer, card_credit or card_payment from what its form holds (see the top of this file), with a date
    and optionally a doc_number (the check or reference number) and a memo. With replaces (an entry id or its
    number) and reason it corrects that entry instead: the old one is voided and this one posted linked to it,
    taking this kind. Returns what post_entry returns."""
    b = cmd.book(conn, firm_id, book_id)
    built, name = entry_lines(conn, b["id"], kind, account=account, lines=lines, contact=contact, from_account=from_account,
                              to_account=to_account, amount=amount)
    fields = {"kind": ENTRY_KIND.get(kind, kind), "memo": _text(memo), "doc_number": _text(doc_number), "contact": name}
    if _text(replaces):
        old = queries.get_entry(conn, firm_id, b["id"], _text(replaces))["id"]
        return cmd.replace_entry(conn, firm_id, b["id"], actor_id, old, _need(txn_date, "date"), built,
                                 reason=_need(reason, "reason"), via=via, **fields)
    return cmd.post_entry(conn, firm_id, b["id"], actor_id, _need(txn_date, "date"), built, via=via, **fields)


def shape(conn, entry) -> dict | None:
    """An entry (as queries.get_entry gives it) the way its form holds it, so it can be corrected there or with
    post_transaction(replaces=). None when the entry is another kind, or would not come back the same from its form
    (then it is corrected as a journal entry, with replace_entry).
      expense, check: {kind, account_id, contact, lines: [{account_id, amount_cents, description, class}]}
      deposit:        {kind, account_id, lines: [{account_id, amount_cents, description, class, contact}]}
      transfer:       {kind, from_account_id, to_account_id, amount_cents}
      card_payment:   {kind, from_account_id (the bank), to_account_id (the card), amount_cents, contact}
    Line amounts are as the form shows them: positive is the usual way round. A card credit is posted as an expense
    and comes back as one, on a card, with amounts below zero (card_credit takes the same lines with the signs turned)."""
    kind, lines = entry["kind"], entry["lines"]
    if kind not in KINDS or kind in ENTRY_KIND or len(lines) < 2:
        return None
    types = {r["id"]: r for r in audit.rows(conn, "select a.id, a.type, t.statement from account a join account_type t on t.name = a.type "
                                                  "where a.id = any(%s)", ([ln["account_id"] for ln in lines],))}
    if kind == "transfer":
        if len(lines) != 2 or any(types[ln["account_id"]]["statement"] != "BS" for ln in lines) \
                or lines[0]["account_id"] == lines[1]["account_id"]:
            return None
        src, dst = sorted(lines, key=lambda ln: ln["amount_cents"])
        return {"kind": kind, "from_account_id": src["account_id"], "to_account_id": dst["account_id"], "amount_cents": dst["amount_cents"]}
    if kind == "card_payment":
        if len(lines) != 2:
            return None
        src, dst = sorted(lines, key=lambda ln: ln["amount_cents"])
        if types[src["account_id"]]["type"] != "Bank" or types[dst["account_id"]]["type"] != "Credit Card" \
                or any(ln["contact"] and ln["contact"] != entry["contact"] for ln in lines):
            return None
        return {"kind": kind, "from_account_id": src["account_id"], "to_account_id": dst["account_id"],
                "amount_cents": dst["amount_cents"], "contact": entry["contact"]}
    money_lines = [ln for ln in lines if types[ln["account_id"]]["type"] in PAID_FROM[kind]]
    if not money_lines:
        return None
    head = lines[0] if lines[0] in money_lines else money_lines[0]   # the form puts the bank or card side first
    rest = [ln for ln in lines if ln is not head]
    # the form puts the payee on every line: a line under another name would lose it there
    if kind != "deposit" and any(ln["contact"] and ln["contact"] != entry["contact"] for ln in rest):
        return None
    side = 1 if kind != "deposit" else -1
    return {"kind": kind, "account_id": head["account_id"], "contact": entry["contact"], "lines": [
        {"account_id": ln["account_id"], "amount_cents": side * ln["amount_cents"], "description": ln["description"],
         "class": ln["class"], **({"contact": ln["contact"]} if kind == "deposit" else {})} for ln in rest]}
