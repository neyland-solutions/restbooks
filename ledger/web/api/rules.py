"""Bank rules, for the Rules screen: the calls ledger/rules.py takes, the same ones the rule tools in ledger/server.py make.

    GET  /api/books/{book}/rules                    rules.list_rules: in the order they are tried
    GET  /api/books/{book}/rules/proposed           bank.propose_rules (min_times=)
    GET  /api/books/{book}/rules/from-line/{line}   rules.from_line: what a new rule made from a bank line starts with
    POST /api/books/{book}/rules                    rules.add_rule (account, name, conditions, match_any, bank_account,
                                                    direction, contact, class, memo; or match_text, min_amount, max_amount)
    POST /api/books/{book}/rules/{rule}             rules.update_rule: only what the body names changes
    POST /api/books/{book}/rules/{rule}/move        rules.move_rule (position: 1 is tried first)
    POST /api/books/{book}/rules/{rule}/delete      rules.delete_rule

On and off stays POST /api/books/{book}/bank/rules/{rule}/active (api/banking.py), or active on the update call.
Every POST is a write through c.write: a dry run unless the body says dry_run false. Rules only suggest.
"""
from ..core import get, post
from ... import bank, rules as rule_cmds
from ...errors import CommandError

routes = []

TEXT = {"name": "name", "bank_account": "bank_account", "direction": "direction", "account": "account", "contact": "contact",
        "class": "class_", "memo": "memo"}


@get(routes, "/api/books/{book}/rules")
def list_rules(c):
    return rule_cmds.list_rules(c.conn, c.firm_id, c.book_id)


@get(routes, "/api/books/{book}/rules/proposed")
def proposed(c):
    """Payees coded the same way often enough, with no rule yet."""
    return bank.propose_rules(c.conn, c.firm_id, c.book_id, c.number("min_times", 3))


@get(routes, "/api/books/{book}/rules/from-line/{line}")
def from_line(c):
    return rule_cmds.from_line(c.conn, c.firm_id, c.book_id, c.path["line"])


@post(routes, "/api/books/{book}/rules")
def add_rule(c):
    return c.write(rule_cmds.add_rule, c.need("account"), name=c.text("name"), conditions=c.body.get("conditions"),
                   match_any=c.flag("match_any"), match_text=c.text("match_text"), bank_account=c.text("bank_account"),
                   direction=c.text("direction", "any"), min_amount=c.text("min_amount"), max_amount=c.text("max_amount"),
                   contact=c.text("contact"), class_=c.text("class"), memo=c.text("memo"))


@post(routes, "/api/books/{book}/rules/{rule}")
def update_rule(c):
    """Change what the body names. An empty bank_account, contact, class or memo clears it."""
    changes = {key: c.text(name) for name, key in TEXT.items() if name in c.body}
    if "conditions" in c.body:
        changes["conditions"] = c.body["conditions"]
    for name in ("match_any", "active"):
        if name in c.body:
            changes[name] = c.flag(name)
    if not changes:
        raise CommandError("Nothing to change.")
    return c.write(rule_cmds.update_rule, c.path["rule"], **changes)


@post(routes, "/api/books/{book}/rules/{rule}/move")
def move_rule(c):
    position = c.body.get("position")
    if isinstance(position, bool) or not isinstance(position, int):
        raise CommandError("position is needed: a whole number, 1 for the rule tried first.")
    return c.write(rule_cmds.move_rule, c.path["rule"], position)


@post(routes, "/api/books/{book}/rules/{rule}/delete")
def delete_rule(c):
    return c.write(rule_cmds.delete_rule, c.path["rule"])
