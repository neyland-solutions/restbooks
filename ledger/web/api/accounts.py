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
    cls = c.conn.execute("select name from class where id = %s", (a["default_class_id"],)).fetchone() if a["default_class_id"] else None
    return {**{k: a[k] for k in ("id", "number", "name", "type", "detail_type", "tax_line", "description", "active",
                                 "retained_earnings", "parent_id", "default_class_id")},
            "default_class": cls[0] if cls else None, "full_name": names[a["id"]], "parent": names.get(a["parent_id"])}


@post(routes, "/api/books/{book}/accounts")
def add_account(c):
    return c.write(cmd.add_account, c.need("name"), c.need("type"), number=c.text("number"), parent=c.text("parent"),
                   tax_line=c.text("tax_line"), detail_type=c.text("detail_type"), description=c.text("description"))


@post(routes, "/api/books/{book}/accounts/{account}")
def update_account(c):
    """Change what the body names: name, number, type, detail_type, tax_line, description, active, default_class
    (a class name or id). An empty number, detail type, tax line, description or default class clears it."""
    changes = {k: c.text(k) for k in TEXT_FIELDS + ("default_class",) if k in c.body}
    if "active" in c.body:
        changes["active"] = c.flag("active")
    if not changes:
        raise CommandError("Nothing to change.")
    for k in ("name", "type"):
        if k in changes and changes[k] is None:
            raise CommandError(f"An account needs a {k}.")
    return c.write(cmd.update_account, c.path["account"], **changes)


@get(routes, "/api/books/{book}/accounts-default-classes")
def default_class_suggestions(c):
    """Accounts named for a class (provider) that have no default class yet: offered, never set by themselves."""
    return cmd.default_class_suggestions(c.conn, c.book_id)


@post(routes, "/api/books/{book}/accounts-default-classes")
def accept_default_classes(c):
    """Set the suggested default classes: all of them, or the accounts listed in "accounts" (ids)."""
    return c.write(cmd.accept_default_classes, c.body.get("accounts"))


@post(routes, "/api/books/{book}/reclassify-lines")
def reclassify_lines(c):
    """Set the class on posted lines in place: class (empty clears it), account and start/end or line_ids,
    current ("none", "any" or a class name), subaccounts. dry_run as on every write."""
    return c.write(cmd.reclassify_lines, c.text("class"), account=c.text("account"), start=c.text("start"),
                   end=c.text("end"), current=c.text("current") or "none", line_ids=c.body.get("line_ids"),
                   subaccounts=c.flag("subaccounts") if "subaccounts" in c.body else True)
