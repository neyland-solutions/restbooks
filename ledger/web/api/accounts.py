"""Chart of accounts."""
from ..core import get, post
from ... import commands as cmd, queries
from ...errors import CommandError

routes = []

# The account types, as schema/001_core.sql lists them (name, classification, statement, normal sign: 1 debit).
ACCOUNT_TYPES = [
    ("Bank", "Asset", "BS", 1), ("Accounts Receivable", "Asset", "BS", 1), ("Other Current Asset", "Asset", "BS", 1),
    ("Fixed Asset", "Asset", "BS", 1), ("Other Asset", "Asset", "BS", 1), ("Accounts Payable", "Liability", "BS", -1),
    ("Credit Card", "Liability", "BS", -1), ("Other Current Liability", "Liability", "BS", -1),
    ("Long Term Liability", "Liability", "BS", -1), ("Equity", "Equity", "BS", -1), ("Income", "Revenue", "PL", -1),
    ("Cost of Goods Sold", "Expense", "PL", 1), ("Expense", "Expense", "PL", 1), ("Other Income", "Revenue", "PL", -1),
    ("Other Expense", "Expense", "PL", 1),
]
TEXT_FIELDS = ("name", "number", "type", "detail_type", "tax_line", "description")


@get(routes, "/api/account-types")
def account_types(c):
    return [{"name": n, "classification": k, "statement": s, "normal_sign": sign} for n, k, s, sign in ACCOUNT_TYPES]


@get(routes, "/api/books/{book}/accounts")
def find_accounts(c):
    """The chart with balances as of a date (default today), signed debit-positive."""
    return queries.find_accounts(c.conn, c.firm_id, c.book_id, c.text("text", ""), c.text("type"),
                                 c.flag("include_inactive"), c.text("as_of"))


@get(routes, "/api/books/{book}/accounts/{account}")
def get_account(c):
    """One account by id, number or full name, with what the edit form needs."""
    a = cmd.resolve_account(c.conn, c.book_id, c.path["account"])
    names = cmd.account_names(c.conn, c.book_id)
    return {**{k: a[k] for k in ("id", "number", "name", "type", "detail_type", "tax_line", "description", "active",
                                 "retained_earnings", "parent_id")},
            "full_name": names[a["id"]], "parent": names.get(a["parent_id"])}


@post(routes, "/api/books/{book}/accounts")
def add_account(c):
    return c.write(cmd.add_account, c.need("name"), c.need("type"), number=c.text("number"), parent=c.text("parent"),
                   tax_line=c.text("tax_line"), detail_type=c.text("detail_type"), description=c.text("description"))


@post(routes, "/api/books/{book}/accounts/{account}")
def update_account(c):
    """Change what the body names: name, number, type, detail_type, tax_line, description, active. An empty number,
    detail type, tax line or description clears it."""
    changes = {k: c.text(k) for k in TEXT_FIELDS if k in c.body}
    if "active" in c.body:
        changes["active"] = c.flag("active")
    if not changes:
        raise CommandError("Nothing to change.")
    for k in ("name", "type"):
        if k in changes and changes[k] is None:
            raise CommandError(f"An account needs a {k}.")
    return c.write(cmd.update_account, c.path["account"], **changes)
