"""Reconciliation: the screens call ledger/recon.py the way the reconciliation tools in ledger/server.py do.

    GET  /api/books/{book}/recon                    recon.list_reconciliations (account= for one account)
    GET  /api/books/{book}/recon/status             recon.status (account=, reconciliation_id= for one that is not open)
    GET  /api/books/{book}/recon/report/{id}        recon.report
    POST /api/books/{book}/recon/baseline           recon.set_baseline (account, as_of, balance, outstanding_line_ids)
    POST /api/books/{book}/recon/start              recon.start (account, statement_date, ending_balance, opening_balance;
                                                    optionally service_charge, service_charge_account, service_charge_date,
                                                    interest_earned, interest_account, interest_date: each posts an entry)
    POST /api/books/{book}/recon/edit               recon.edit_statement (account, statement_date, ending_balance, opening_balance)
    POST /api/books/{book}/recon/clear              recon.set_cleared (account, line_ids, cleared)
    POST /api/books/{book}/recon/finish             recon.finish (account)
    POST /api/books/{book}/recon/undo               recon.undo (account, reason)

Every POST is a write through c.write: a dry run unless the body says dry_run false.
"""
from ..core import get, post
from ... import recon
from ...errors import CommandError

routes = []

SCREEN_LIMIT = 5000   # the screen lists every line of a statement; the agent tool keeps recon.LIST_LIMIT


def _ids(c, name) -> list:
    v = c.body.get(name)
    if v is None:
        return []
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise CommandError(f"{name} must be a list of ledger line ids.")
    return v


def _extra(c, name, short=None):
    """A service charge or interest earned sent with start: <name>, <name>_account, <name>_date."""
    amount = c.text(name)
    short = short or name
    return {"amount": amount, "account": c.text(f"{short}_account"), "date": c.text(f"{short}_date")} if amount else None


@get(routes, "/api/books/{book}/recon")
def list_reconciliations(c):
    """Reconciliations of the book's bank and card accounts, or of one account: oldest first within an account."""
    return recon.list_reconciliations(c.conn, c.firm_id, c.book_id, c.text("account"))


@get(routes, "/api/books/{book}/recon/status")
def status(c):
    """The reconciliation in progress on an account (or a given one): balances, the difference, the lines cleared in
    it and those still uncleared, and hints."""
    return recon.status(c.conn, c.firm_id, c.book_id, c.need("account"), c.text("reconciliation_id"), limit=SCREEN_LIMIT)


@get(routes, "/api/books/{book}/recon/report/{reconciliation}")
def report(c):
    """A finished (or undone) reconciliation's kept report."""
    return recon.report(c.conn, c.firm_id, c.book_id, c.path["reconciliation"])


@post(routes, "/api/books/{book}/recon/baseline")
def set_baseline(c):
    return c.write(recon.set_baseline, c.need("account"), c.need("as_of"), c.need("balance"),
                   outstanding=_ids(c, "outstanding_line_ids") or None)


@post(routes, "/api/books/{book}/recon/start")
def start(c):
    """service_charge and interest_earned (dollars) post an entry each when given, with their account and date."""
    return c.write(recon.start, c.need("account"), c.need("statement_date"), c.need("ending_balance"),
                   opening=c.text("opening_balance"),
                   service_charge=_extra(c, "service_charge"), interest=_extra(c, "interest_earned", "interest"))


@post(routes, "/api/books/{book}/recon/edit")
def edit_statement(c):
    """Change the open reconciliation's statement date or ending balance (only what is sent changes)."""
    return c.write(recon.edit_statement, c.need("account"), statement_date=c.text("statement_date"),
                   ending=c.text("ending_balance"), opening=c.text("opening_balance"))


@post(routes, "/api/books/{book}/recon/clear")
def set_cleared(c):
    return c.write(recon.set_cleared, c.need("account"), _ids(c, "line_ids"), c.flag("cleared", True))


@post(routes, "/api/books/{book}/recon/finish")
def finish(c):
    return c.write(recon.finish, c.need("account"))


@post(routes, "/api/books/{book}/recon/undo")
def undo(c):
    return c.write(recon.undo, c.need("account"), c.need("reason"))
