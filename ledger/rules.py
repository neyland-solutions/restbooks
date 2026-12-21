"""Bank rules as the Rules screen keeps them: a name, a place in the order, conditions, and what a matching line gets.

A rule only suggests. A bank line that matches gets the rule's category, payee, class and memo as its suggestion
(bank.suggest); posting stays with post_bank_lines and post_suggested_bank_lines. Nothing here posts.

Order: rules are tried from the top and the first that matches wins. A rule with a priority comes before one
without (a rule made through the older bank.add_rule has none), then oldest first. move_rule numbers them all.

Conditions: a list of {field, op, value}; with match_any one is enough, otherwise all must hold.
    description   contains | not_contains | is     text, compared without regard to case
    amount        is | at_least | at_most          dollars in ("25.00"), whole cents kept; compared to the line's size
A rule with no conditions list (made before they existed) tests every word of match_text and min/max amount, as
bank._rule_matches always did; it is listed as the conditions it amounts to, and saving it with conditions turns
it into one.

Every write re-works the suggestions of the open lines (bank.suggest), as bank.add_rule does.
"""
from . import audit, bank, commands as cmd
from .commands import _tx, _uuid, account_names, book as _book, cents, resolve_account
from .errors import CommandError

FIELDS = {"description": ("contains", "not_contains", "is"), "amount": ("is", "at_least", "at_most")}
DIRECTIONS = ("in", "out", "any")
ORDER = "priority nulls last, created_at, id"
_WORDS = {"contains": "contains", "not_contains": "does not contain", "is": "is exactly", "at_least": "is at least", "at_most": "is at most"}


def conditions_match(conditions, match_any, line) -> bool:
    """Whether a bank line ({description, amount_cents}) meets a rule's conditions."""
    desc = (line["description"] or "").upper().strip()
    size = abs(line["amount_cents"])

    def holds(c):
        v, op = c["value"], c["op"]
        if c["field"] == "amount":
            return size == v if op == "is" else size >= v if op == "at_least" else size <= v
        text = str(v).upper().strip()
        return text in desc if op == "contains" else text not in desc if op == "not_contains" else text == desc
    hits = [holds(c) for c in conditions]
    return any(hits) if match_any else all(hits)


def _clean(conditions) -> list[dict]:
    """Check a conditions list from a screen or an agent, and give it back as it is kept."""
    if not isinstance(conditions, list) or not conditions:
        raise CommandError("A rule needs at least one condition.")
    out = []
    for n, c in enumerate(conditions, 1):
        if not isinstance(c, dict):
            raise CommandError(f"Condition {n} must have a field, an op and a value.")
        field, op, value = str(c.get("field") or "").lower(), str(c.get("op") or "").lower(), c.get("value")
        if field not in FIELDS:
            raise CommandError(f"Condition {n}: the field is description or amount.")
        if op not in FIELDS[field]:
            raise CommandError(f"Condition {n}: for {field} the op is one of {', '.join(FIELDS[field])}.")
        if field == "amount":
            value = cents(value, f"condition {n} amount")      # dollars, as every amount an agent or a screen sends
            if value < 0:
                raise CommandError(f"Condition {n}: give the amount without a sign. Money in or out is the rule's direction.")
        else:
            value = str(value or "").strip()
            if not value:
                raise CommandError(f"Condition {n} needs the text to look for.")
        out.append({"field": field, "op": op, "value": value})
    return out


def _of(rule) -> list[dict]:
    """A rule's conditions; for one kept the older way, the conditions it amounts to."""
    if rule["conditions"] is not None:
        return rule["conditions"]
    out = [{"field": "description", "op": "contains", "value": rule["match_text"]}]
    lo, hi = rule["min_cents"], rule["max_cents"]
    if lo is not None and lo == hi:
        out.append({"field": "amount", "op": "is", "value": lo})
    else:
        out += [{"field": "amount", "op": op, "value": v} for op, v in (("at_least", lo), ("at_most", hi)) if v is not None]
    return out


def describe(conditions, match_any=False) -> str:
    """Conditions in words: Description contains "VALLEY POWER" and Amount is at least $25.00."""
    parts = [f"{c['field'].capitalize()} {_WORDS[c['op']]} " + (cmd.money(c["value"]) if c["field"] == "amount" else f'"{c["value"]}"')
             for c in conditions]
    return (" or " if match_any else " and ").join(parts)


def _match_text(conditions, name) -> str:
    """What goes in match_text (never empty) for a rule kept as conditions: the first text it looks for."""
    return next((c["value"] for c in conditions if c["field"] == "description" and c["op"] != "not_contains"), None) or name


def _rule(conn, book_id, rule_id, lock=True) -> dict:
    r = audit.one(conn, f"select * from bank_rule where id = %s and book_id = %s{' for update' if lock else ''}", (_uuid(rule_id), book_id)) \
        if _uuid(rule_id) else None
    if r is None:
        raise CommandError("That rule does not exist in this book.")
    return r


def _ordered(conn, book_id) -> list:
    return [r[0] for r in conn.execute(f"select id from bank_rule where book_id = %s order by {ORDER}", (book_id,))]


def _renumber(conn, ids) -> None:
    for n, rid in enumerate(ids, 1):
        conn.execute("update bank_rule set priority = %s where id = %s and priority is distinct from %s", (n, rid, n))


def _name(conn, book_id, name, mine=None) -> str:
    name = (name or "").strip()
    if not name:
        raise CommandError("Give the rule a name.")
    if conn.execute("select 1 from bank_rule where book_id = %s and lower(name) = lower(%s) and id is distinct from %s",
                    (book_id, name, mine)).fetchone():
        raise CommandError(f"There is already a rule called {name!r}.")
    return name


def _direction(direction) -> str:
    if direction not in DIRECTIONS:
        raise CommandError("direction is in, out or any.")
    return direction


def list_rules(conn, firm_id, book_id) -> list[dict]:
    """The book's rules in the order they are tried, each with its position (1 is tried first), name, conditions
    (and the same in words), what it sets, and how many open lines it is suggesting right now."""
    b = _book(conn, firm_id, book_id)
    names = account_names(conn, b["id"])
    rows = audit.rows(conn,
        "select r.*, c.name as contact, k.name as class, "
        "(select count(*) from bank_line x where x.book_id = r.book_id and x.status = 'new' and x.suggestion->>'rule_id' = r.id::text) as hits_open "
        f"from bank_rule r left join contact c on c.id = r.set_contact_id left join class k on k.id = r.set_class_id "
        f"where r.book_id = %s order by {', '.join('r.' + x for x in ORDER.split(', '))}", (b["id"],))
    out = []
    for n, r in enumerate(rows, 1):
        conds = _of(r)
        way = {"in": "money in", "out": "money out", "any": "money in or out"}[r["direction"]]
        out.append({"id": r["id"], "position": n, "name": r["name"] or f"{r['contact'] or r['match_text']} {way}",
                    "active": r["active"], "direction": r["direction"], "bank_account_id": r["account_id"],
                    "bank_account": names.get(r["account_id"]), "match_any": r["match_any"], "conditions": conds,
                    "conditions_text": describe(conds, r["match_any"]), "match_text": r["match_text"],
                    "min_cents": r["min_cents"], "max_cents": r["max_cents"],
                    "account_id": r["set_account_id"], "account": names[r["set_account_id"]], "contact": r["contact"],
                    "class": r["class"], "set_memo": r["set_memo"], "auto_post": False, "hits_open": r["hits_open"],
                    "created_at": r["created_at"]})
    return out


@_tx
def add_rule(conn, firm_id, book_id, actor_id, account, *, name=None, conditions=None, match_any=False, match_text=None,
             bank_account=None, direction="any", min_amount=None, max_amount=None, contact=None, class_=None, memo=None,
             via=None) -> dict:
    """Add a rule at the end of the order. Give conditions (see the module text), or, the older way, match_text
    (every word must be in the description) with optional min_amount and max_amount. A line that matches is
    suggested to account, with the contact, class and memo when given. name defaults to the text it looks for."""
    b = _book(conn, firm_id, book_id)
    if conditions is not None:
        if match_text or min_amount or max_amount:
            raise CommandError("Give conditions, or match_text with min_amount and max_amount, not both.")
        conds = _clean(conditions)
    else:
        conds = None
        if not match_text or not str(match_text).strip():
            raise CommandError("A rule needs conditions, or words to look for.")
    lo, hi = (cents(min_amount) if min_amount else None), (cents(max_amount) if max_amount else None)
    direction = _direction(direction)
    way = {"in": "money in", "out": "money out", "any": "money in or out"}[direction]
    name = _name(conn, b["id"], name) if name and str(name).strip() else None
    text = str(match_text).strip() if conds is None else _match_text(conds, name or "rule")
    ids = _ordered(conn, b["id"])
    rid = conn.execute(
        "insert into bank_rule (book_id, account_id, name, match_text, match_any, conditions, direction, min_cents, max_cents, "
        "set_account_id, set_contact_id, set_class_id, set_memo, auto_post, created_by) "
        "values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, false, %s) returning id",
        (b["id"], bank._money_account(conn, b["id"], bank_account)["id"] if bank_account else None, name, text,
         bool(match_any), audit.jsonb(conds), direction, lo, hi, resolve_account(conn, b["id"], account)["id"],
         cmd._resolve_named(conn, b["id"], "contact", contact, "contact"), cmd._resolve_named(conn, b["id"], "class", class_, "class"),
         (memo or "").strip() or None, actor_id)).fetchone()[0]
    _renumber(conn, ids + [rid])
    audit.record(conn, firm_id, b["id"], actor_id, "create", "bank_rule", rid,
                 after={"name": name or f"{text} {way}", "conditions": conds, "match_any": bool(match_any), "match_text": text,
                        "direction": direction, "account": str(account)}, via=via)
    return {"rule_id": rid, "position": len(ids) + 1, "resuggested": bank.suggest(conn, firm_id, b["id"])}


CHANGES = ("name", "conditions", "match_any", "bank_account", "direction", "account", "contact", "class_", "memo", "active")


@_tx
def update_rule(conn, firm_id, book_id, actor_id, rule_id, *, via=None, **changes) -> dict:
    """Change a rule: any of name, conditions, match_any, bank_account, direction, account, contact, class_, memo,
    active. Only what is given changes. None (or an empty string) for bank_account, contact, class_ or memo clears
    it: a rule with no bank_account applies to every bank and card account. Giving conditions replaces the whole
    list, and turns a rule kept the older way (match_text, min, max) into one with conditions."""
    b = _book(conn, firm_id, book_id)
    r = _rule(conn, b["id"], rule_id)
    bad = set(changes) - set(CHANGES)
    if bad:
        raise CommandError(f"These cannot be changed on a rule: {', '.join(sorted(bad))}.")
    if not changes:
        raise CommandError("Nothing to change.")
    sets = {}
    if "name" in changes:
        sets["name"] = _name(conn, b["id"], changes["name"], r["id"])
    if "conditions" in changes:
        conds = _clean(changes["conditions"])
        sets.update(conditions=audit.jsonb(conds), min_cents=None, max_cents=None,
                    match_text=_match_text(conds, sets.get("name") or r["name"] or r["match_text"]))
    if "match_any" in changes:
        sets["match_any"] = bool(changes["match_any"])
    if "direction" in changes:
        sets["direction"] = _direction(changes["direction"])
    if "bank_account" in changes:
        sets["account_id"] = bank._money_account(conn, b["id"], changes["bank_account"])["id"] if changes["bank_account"] else None
    if "account" in changes:
        if not changes["account"]:
            raise CommandError("A rule needs a category.")
        sets["set_account_id"] = resolve_account(conn, b["id"], changes["account"])["id"]
    if "contact" in changes:
        sets["set_contact_id"] = cmd._resolve_named(conn, b["id"], "contact", changes["contact"] or None, "contact")
    if "class_" in changes:
        sets["set_class_id"] = cmd._resolve_named(conn, b["id"], "class", changes["class_"] or None, "class")
    if "memo" in changes:
        sets["set_memo"] = (changes["memo"] or "").strip() or None
    if "active" in changes:
        sets["active"] = bool(changes["active"])
    conn.execute(f"update bank_rule set {', '.join(f'{k} = %s' for k in sets)} where id = %s", (*sets.values(), r["id"]))
    plain = {k: (v.obj if hasattr(v, "obj") else v) for k, v in sets.items()}
    audit.record(conn, firm_id, b["id"], actor_id, "update", "bank_rule", r["id"],
                 before={k: r[k] for k in sets}, after=plain, via=via)
    return {"rule_id": r["id"], "changed": sorted(plain), "resuggested": bank.suggest(conn, firm_id, b["id"])}


@_tx
def move_rule(conn, firm_id, book_id, actor_id, rule_id, position: int, *, via=None) -> dict:
    """Put a rule at a place in the order (1 is tried first). The others keep their order around it."""
    b = _book(conn, firm_id, book_id)
    r = _rule(conn, b["id"], rule_id)
    ids = _ordered(conn, b["id"])
    was = ids.index(r["id"]) + 1
    if isinstance(position, bool) or not isinstance(position, int) or not 1 <= position <= len(ids):
        raise CommandError(f"The position is a whole number from 1 to {len(ids)}.")
    ids.remove(r["id"])
    ids.insert(position - 1, r["id"])
    _renumber(conn, ids)
    audit.record(conn, firm_id, b["id"], actor_id, "update", "bank_rule", r["id"], before={"position": was}, after={"position": position}, via=via)
    return {"rule_id": r["id"], "was": was, "position": position,
            "resuggested": bank.suggest(conn, firm_id, b["id"]) if was != position else {}}


@_tx
def delete_rule(conn, firm_id, book_id, actor_id, rule_id, *, via=None) -> dict:
    """Delete a rule. Entries it helped post are untouched; open lines it was suggesting are worked out again.
    The audit trail keeps what the rule was."""
    b = _book(conn, firm_id, book_id)
    r = _rule(conn, b["id"], rule_id)
    conn.execute("delete from bank_rule where id = %s", (r["id"],))
    _renumber(conn, _ordered(conn, b["id"]))
    audit.record(conn, firm_id, b["id"], actor_id, "delete", "bank_rule", r["id"],
                 before={k: r[k] for k in ("name", "match_text", "conditions", "match_any", "direction", "min_cents", "max_cents",
                                           "account_id", "set_account_id", "set_contact_id", "set_class_id", "set_memo", "active")}, via=via)
    return {"rule_id": r["id"], "deleted": True, "resuggested": bank.suggest(conn, firm_id, b["id"])}


def from_line(conn, firm_id, book_id, line_id) -> dict:
    """What a new rule made from a bank line starts with: where the line is, its text and amount, and the
    category and payee it is suggested (or, once decided, was posted) to."""
    b = _book(conn, firm_id, book_id)
    ln = bank._line(conn, b["id"], line_id, lock=False)
    names = account_names(conn, b["id"])
    s = ln["suggestion"] or {}
    account_id, contact_id, class_id = (s.get("account_id"), s.get("contact_id"), s.get("class_id")) if s.get("kind") == "post" else (None, None, None)
    if ln["status"] == "posted" and ln["entry_id"]:
        other = audit.rows(conn, "select l.account_id, coalesce(l.contact_id, e.contact_id) as contact_id, l.class_id from line l "
                                 "join entry e on e.id = l.entry_id where l.entry_id = %s and l.account_id <> %s", (ln["entry_id"], ln["account_id"]))
        if len(other) == 1:
            account_id, contact_id, class_id = other[0]["account_id"], other[0]["contact_id"], other[0]["class_id"]
    named = lambda table, i: (conn.execute(f"select name from {table} where id = %s and book_id = %s", (_uuid(i), b["id"])).fetchone() or [None])[0] if i else None
    return {"line_id": ln["id"], "bank_account_id": ln["account_id"], "bank_account": names[ln["account_id"]], "date": ln["txn_date"],
            "amount_cents": ln["amount_cents"], "direction": "in" if ln["amount_cents"] > 0 else "out",
            "description": ln["description"], "payee_key": ln["payee_key"], "status": ln["status"],
            "account_id": _uuid(account_id) if account_id else None, "account": names.get(_uuid(account_id)) if account_id else None,
            "contact": named("contact", contact_id), "class": named("class", class_id)}
