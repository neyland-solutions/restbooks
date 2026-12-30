"""Agent tool server over MCP (stdio), for the Workbench and Claude Code.

    LEDGER_FIRM="<firm name>" LEDGER_AGENT="<agent name>" python -m ledger.server

The firm is LEDGER_FIRM, or the only firm in the database. The agent is LEDGER_AGENT (default "Claude"),
recorded as the actor on every write. Over stdio there is no token, so this process must not be exposed
beyond the machine.

The same tools are served over HTTP by the hosted web app at /mcp (ledger/web/mcp_http.py, LEDGER_MCP_HTTP=1).
There every request carries one agent's token (python -m ledger agent create), and the firm, the actor and the
database connection are that request's own (_caller, below) instead of this process's. import_bank_file, which reads
a file on the server's machine, is refused there; statement_package answers there with a one-time download link
(ledger/downloads.py) instead of writing to a folder.

- Every tool names its book by id or by name (a unique part of the name will do).
- Money is integer cents in results (names end _cents); signed debit-positive unless a report says otherwise.
  Writes take dollar strings: a line is {"account": ..., "debit": "125.00"} or {"account": ..., "credit": "125.00"}.
- Every write takes dry_run: it runs the write in full and rolls it back, returning what it would have done.
- A refused write comes back as an error with a message to act on. Nothing is half-written.
"""
import contextvars
import datetime
import decimal
import functools
import logging
import os
import pathlib
import tempfile
import uuid

import psycopg
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import bank, commands as cmd, db, downloads, feeds, forms, package, queries, recon, reports, rules
from .errors import CommandError

mcp = MCPServer("restbooks", instructions=(
    "General ledger for the clients whose books the firm keeps (a QuickBooks replacement). Start with list_books, then "
    "book_summary. firm_clients shows what waits on every client, client_home one client at a glance, month_close how far a month is closed; add_book adds a client; set_firm_logo and remove_firm_logo change the firm's logo. find_accounts gives account ids, numbers and balances. Reports: trial_balance, profit_loss, "
    "balance_sheet, general_ledger, report_1099, statement_package (the client's monthly PDF; over HTTP it answers with a one-time download_url: give the "
    "person the link, or, if you can run commands on their computer, save it straight to the folder they name). Writes: post_entry, "
    "post_transaction, void_entry, replace_entry, add_account, update_account, add_class, "
    "add_contact, update_contact, close_books. Providers (classes): provider_summary reports them; an account's default class "
    "(update_account, default_class_suggestions, accept_default_classes) tags new lines; reclassify_lines retags posted lines in "
    "place. Always run a write with dry_run first and show the person what it will post. "
    "post_transaction takes an expense, check, deposit, transfer, credit card credit or credit card payment as its form does (paid from, payee, category lines) and "
    "works out the debits and credits; post_entry is for everything else. "
    "Lines take dollar strings in debit or credit; results give integer cents. Entries are never edited in place: "
    "replace_entry voids and reposts. Nothing on or before a book's closed_through date can change. "
    "Bank and card activity: import_bank_file or import_bank_rows put lines in an inbox with suggestions; bank_inbox and "
    "list_bank_lines (needs_review) show what a person must look at; post_bank_lines, match_bank_line, exclude_bank_line "
    "decide them; post_suggested_bank_lines posts everything above a confidence; recategorize_bank_line changes the "
    "category, payee, class or memo of a line already posted, in place, keeping whatever it is not given (undo_bank_line "
    "sends it back to the inbox instead). Give every suggestion you make a reason. "
    "Bank feeds (Plaid): start_bank_link makes a link a staff member opens, signed in to RestBooks, to log in to the bank (never one to send to a client); check_bank_links saves the "
    "connection; link_bank_feed_account sends each bank account to a ledger account from a start date; sync_bank_feeds "
    "pulls new activity into the inbox (also daily); list_bank_feeds shows status; reconnect_bank_feed makes the same kind of link to log "
    "a bank that needs_attention, or is due to (reconnect_soon), in again; remove_bank_feed ends one. "
    "Bank rules (list_bank_rules, add_bank_rule, update_bank_rule, move_bank_rule, set_bank_rule_active, delete_bank_rule) only "
    "suggest a category for lines that match; they never post. "
    "Reconciliation: start_reconciliation (statement date and ending balance) clears what the bank feed proves; "
    "reconciliation_status shows the difference, what is uncleared and hints; clear_reconciliation_lines fixes the rest; "
    "edit_reconciliation corrects the statement date or ending balance without losing what is cleared; "
    "finish_reconciliation needs a zero difference. A converted account needs set_reconciliation_baseline first."))
log = logging.getLogger("ledger.server")
_state = {}
# Over HTTP (/mcp on the hosted web app, ledger/web/mcp_http.py): who this one request is from, looked up from its
# token: {"firm_id", "actor_id", "firm_name", "name"}, plus "conn", the pooled connection its tool call takes. Set for
# the length of that request only. None means stdio: the process's own firm, agent and connection, as before.
_caller: contextvars.ContextVar[dict | None] = contextvars.ContextVar("ledger_mcp_caller", default=None)
SERVER_FAILED = "The server could not do that. Nothing was saved."


def _conn():
    caller = _caller.get()
    if caller is not None:
        if caller.get("conn") is None:
            caller["conn"] = db.checkout()
        return caller["conn"]
    _stdio_only()
    if "conn" not in _state:
        _state["conn"] = db.connect()
    return _state["conn"]


def _stdio_only():
    """The process's own firm, agent and connection are for stdio on the owner's machine. On a host that runs
    the app as a function there is no stdio: a tool call that arrives there without a caller is a fault in
    the door (ledger/web/mcp_http.py), and it is refused, never served as the only firm in the database."""
    if db.serverless():
        raise ToolError("This server takes agents over HTTP only, each with its own token.")


def _release():
    """Over HTTP: give the tool call's pooled connection back (anything left open is rolled back)."""
    caller = _caller.get()
    if caller is not None and caller.get("conn") is not None:
        db.checkin(caller.pop("conn"))


def _via() -> str:
    """How a write arrived, for the audit row: "mcp" for an agent; "connector: <app>" for a staff member's connector."""
    caller = _caller.get()
    return (caller or {}).get("via") or "mcp"


def _names():
    """(firm name, agent name) of the caller."""
    caller = _caller.get()
    if caller is not None:
        return caller["firm_name"], caller["name"]
    _who()
    return _state["who"][2], os.environ.get("LEDGER_AGENT") or "Claude"


def _need_admin():
    """The firm's users are for admins only. Through a connector: the staff member's role, read afresh on every
    call. An agent with its own token is no person and has no role, so it is refused. Over stdio the server runs on
    the owner's own machine: allowed."""
    caller = _caller.get()
    if caller is not None and caller.get("role") != "admin":
        raise ToolError("Only an admin can see or change the firm's users. "
                        + ("Ask an admin." if caller.get("staff") else "An agent token cannot; connect as an admin instead."))


def _this_machine(what: str):
    """Refuse a tool that reads or writes files where the server runs when the caller is somewhere else."""
    if _caller.get() is not None:
        raise ToolError(f"{what} works with files on the server's own machine, so it is not offered over HTTP.")


def _who():
    """(firm id, actor id): over HTTP the token's, for this request; over stdio this process's, looked up once."""
    caller = _caller.get()
    if caller is not None:
        return caller["firm_id"], caller["actor_id"]
    _stdio_only()
    if "who" not in _state:
        conn = _conn()
        name = os.environ.get("LEDGER_FIRM")
        rows = conn.execute("select id, name from firm where (%s::text is null or name = %s)", (name, name)).fetchall()
        if len(rows) != 1:
            raise ToolError(f"Set LEDGER_FIRM to one of: {', '.join(r[1] for r in conn.execute('select name from firm'))}."
                            if rows or not name else f"There is no firm called {name!r}.")
        actor = cmd.add_actor(conn, rows[0][0], "agent", os.environ.get("LEDGER_AGENT") or "Claude")
        _state["who"] = (rows[0][0], actor, rows[0][1])
    return _state["who"][:2]


def plain(v):
    """Results as JSON: ids and dates as strings, cents stay ints."""
    if isinstance(v, dict):
        return {k: plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [plain(x) for x in v]
    if isinstance(v, (uuid.UUID, datetime.date, datetime.datetime)):
        return str(v)
    if isinstance(v, decimal.Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    return v


def refusing(fn):
    @functools.wraps(fn)
    def run(*args, **kwargs):
        try:
            return plain(fn(*args, **kwargs))
        except CommandError as e:
            raise ToolError(str(e)) from None
        except psycopg.errors.RaiseException as e:      # a database rule (balance, closed period, frozen lines)
            raise ToolError(e.diag.message_primary or str(e)) from None
        except ToolError:
            raise
        except Exception:
            if _caller.get() is None:
                raise
            log.exception("tool %s failed", getattr(fn, "__name__", "?"))   # over HTTP the details stay on the server
            raise ToolError(SERVER_FAILED) from None
        finally:
            _release()
    return run


def _book(book: str):
    firm_id, _ = _who()
    return queries.find_book(_conn(), firm_id, book)["id"]


def _write(fn, dry_run: bool, book_id, *args, **kwargs):
    """Run a book-level command, fn(conn, firm_id, book_id, actor_id, ...). dry_run runs it in full and rolls back."""
    conn = _conn()
    firm_id, actor = _who()
    if not dry_run:
        return {"saved": True, "result": fn(conn, firm_id, book_id, actor, *args, via=_via(), **kwargs)}
    with conn.transaction() as tx:
        out = fn(conn, firm_id, book_id, actor, *args, via=_via(), **kwargs)
        raise psycopg.Rollback(tx)
    return {"dry_run": True, "saved": False, "would_return": out}


def _firm_write(fn, dry_run: bool, *args, **kwargs):
    """The same for a firm-level command, fn(conn, firm_id, actor_id, ...): one with no book yet."""
    conn = _conn()
    firm_id, actor = _who()
    if not dry_run:
        return {"saved": True, "result": fn(conn, firm_id, actor, *args, via=_via(), **kwargs)}
    with conn.transaction() as tx:
        out = fn(conn, firm_id, actor, *args, via=_via(), **kwargs)
        raise psycopg.Rollback(tx)
    return {"dry_run": True, "saved": False, "would_return": out}


# ---- reads

@mcp.tool()
@refusing
def whoami() -> dict:
    """The firm and agent this server acts as. Through a connector, the staff member it acts as (staff) and their
    role (admin or staff: only admins see and change the firm's users)."""
    firm_id, actor = _who()
    firm, agent = _names()
    out = {"firm": firm, "firm_id": firm_id, "agent_id": actor, "agent": agent}
    staff = (_caller.get() or {}).get("staff")
    if staff:
        out["staff"] = staff
        out["role"] = _caller.get().get("role")
    return out


@mcp.tool()
@refusing
def list_books(text: str = "") -> list[dict]:
    """The firm's books (one per client entity), with entry counts, last entry date and closed-through date."""
    return queries.list_books(_conn(), _who()[0], text)


@mcp.tool()
@refusing
def firm_clients(text: str = "") -> dict:
    """The firm's client list, as the firm home and client list screens show it. month_end is the last month end.
    Per client: closed_through, to_review (bank and card lines waiting in the inbox), money_accounts (active bank and
    card accounts with anything posted through month_end), unreconciled_accounts (not reconciled through month_end),
    never_reconciled_accounts, reconciled_through_oldest, banks_to_reconnect (bank feeds that stopped, or whose
    permission runs out within a week: list_bank_feeds, then reconnect_bank_feed) and last_entry_date."""
    return queries.firm_clients(_conn(), _who()[0], text)


@mcp.tool()
@refusing
def client_home(book: str) -> dict:
    """One client's home screen: each bank and card account (balance in the books, the bank's own balance from the last
    bank file that gave one, lines to review), last month's profit and loss, and the last 30 days of spending by
    top-level category. Balances are the account's own way round: cash positive, what is owed on a card positive."""
    return queries.client_home(_conn(), _who()[0], _book(book))


@mcp.tool()
@refusing
def month_close(book: str, month: str) -> dict:
    """How far a month (YYYY-MM) is closed: to_review (bank and card lines dated through the month end still in the
    inbox), each bank and card account with the date it is reconciled through and whether that covers the month, over
    (the month has ended), closed_through and locked (the books are closed through the month end)."""
    return queries.month_close(_conn(), _who()[0], _book(book), month)


@mcp.tool()
@refusing
def book_summary(book: str) -> dict:
    """One book: fiscal year start month, closed_through, source, and counts of accounts, classes, contacts and entries."""
    return queries.book_summary(_conn(), _who()[0], _book(book))


@mcp.tool()
@refusing
def find_accounts(book: str, text: str = "", type: str = "", include_inactive: bool = False, as_of: str = "") -> list[dict]:
    """Chart of accounts with ids, numbers, full names (Parent:Child), types, tax lines and balance_cents as of a date
    (default today; signed debit-positive; P&L accounts hold the current fiscal year only). text matches name or number.
    type is one of: Bank, Accounts Receivable, Other Current Asset, Fixed Asset, Other Asset, Accounts Payable, Credit Card,
    Other Current Liability, Long Term Liability, Equity, Income, Cost of Goods Sold, Expense, Other Income, Other Expense."""
    return queries.find_accounts(_conn(), _who()[0], _book(book), text, type or None, include_inactive, as_of or None)


@mcp.tool()
@refusing
def list_classes(book: str) -> list[dict]:
    """The book's classes (locations, providers, departments: whatever the book splits its P&L by)."""
    return queries.list_classes(_conn(), _who()[0], _book(book))


@mcp.tool()
@refusing
def find_contacts(book: str, text: str = "", kind: str = "", limit: int = 100) -> list[dict]:
    """Vendors, customers, employees and other names, with the 1099 flag. kind: vendor, customer, employee or other."""
    return queries.find_contacts(_conn(), _who()[0], _book(book), text, kind or None, limit)


@mcp.tool()
@refusing
def find_entries(book: str, start: str = "", end: str = "", text: str = "", account: str = "", contact: str = "",
                 kind: str = "", min_amount: str = "", max_amount: str = "", include_void: bool = False,
                 limit: int = 50) -> list[dict]:
    """Entries with their lines, newest first. Every filter given must match. text searches memo, doc number, line
    descriptions, contact names and source. account is an id, number or full name. min_amount/max_amount are dollars,
    compared with the entry total. kind: journal, expense, check, deposit, transfer, card_payment, payroll, opening, import."""
    return queries.find_entries(_conn(), _who()[0], _book(book), start=start or None, end=end or None, text=text,
                                account=account or None, contact=contact or None, kind=kind or None,
                                min_cents=cmd.cents(min_amount) if min_amount else None,
                                max_cents=cmd.cents(max_amount) if max_amount else None,
                                include_void=include_void, limit=limit)


@mcp.tool()
@refusing
def get_entry(book: str, entry: str) -> dict:
    """One entry by id or by its number in the book, with its lines and history (posted, voided, by whom, how), and
    form: an expense, check, deposit or transfer in the shape post_transaction takes (null for any other entry)."""
    e = queries.get_entry(_conn(), _who()[0], _book(book), entry)
    e["form"] = forms.shape(_conn(), e)
    return e


@mcp.tool()
@refusing
def trial_balance(book: str, as_of: str) -> dict:
    """Debit and credit columns per account as of a date. P&L accounts show the fiscal year to date; earlier years are
    in Retained Earnings. Totals always agree."""
    return reports.trial_balance(_conn(), _who()[0], _book(book), as_of)


@mcp.tool()
@refusing
def statement_package(book: str, month: str, by_class: bool = False, by_provider: bool = False, split_overhead: bool = False,
                      out_dir: str = "") -> dict:
    """Build the client's monthly statement package PDF (cover, balance sheet, P&L for the month and year to date;
    by_class adds the year to date by class; by_provider adds the provider summary for the month and the year to date,
    split_overhead sharing the practice's net there). month is YYYY-MM. Writes a file only, never the ledger: to out_dir, or
    LEDGER_OUTPUT_DIR, or ~/restbooks-out/<book>. Over HTTP nothing is written where the server runs: the answer has a
    download_url instead, good for one download within 15 minutes and with no sign-in. Give the person the link, or,
    if you can run commands on their computer, save it straight to the folder they want (for example
    curl -fsS -o "<folder>/<filename>" "<download_url>"). Refuses if the balance sheet does not balance or disagrees
    with the P&L. Also says what is not yet reconciled through the month end and what is still in the bank inbox: tell
    the person before they send it."""
    firm_id, actor_id = _who()
    b = queries.find_book(_conn(), firm_id, book)
    caller = _caller.get()
    if caller is not None:
        return _package_link(caller, firm_id, actor_id, b, month, by_class, by_provider, split_overhead)
    where = out_dir or os.environ.get("LEDGER_OUTPUT_DIR") or str(db.home_folder("restbooks-out", "qb-clone-out") / b["name"])
    return package.build(_conn(), firm_id, b["id"], month, where, by_class=by_class, by_provider=by_provider,
                         split_overhead=split_overhead)


def _package_link(caller, firm_id, actor_id, b, month, by_class, by_provider, split_overhead) -> dict:
    """statement_package over HTTP: build the PDF in a folder that is gone when this returns, keep its bytes for one
    download, and answer with what package.build reports plus the link."""
    conn = _conn()
    with tempfile.TemporaryDirectory() as folder:
        info = package.build(conn, firm_id, b["id"], month, folder, by_class=by_class, by_provider=by_provider,
                             split_overhead=split_overhead)
        path = pathlib.Path(info.pop("path"))
        data = path.read_bytes()
    token, expires = downloads.create(conn, firm_id, b["id"], actor_id, _via(), path.name, data)
    base = (caller.get("base_url") or "").rstrip("/")
    return {**info, "filename": downloads.safe_filename(path.name), "bytes": len(data),
            "download_url": f"{base}{downloads.PATH}{token}", "expires_at": expires,
            "download": f"One download, no sign-in, until expires_at ({downloads.MINUTES} minutes). Give the person the link, or "
                        "save it to their folder with a download command; a second download needs a new statement_package call."}


@mcp.tool()
@refusing
def report_1099(book: str, year: int, threshold: str = "") -> dict:
    """1099-NEC/MISC for a calendar year, cash basis, from bank payments only (cards and payroll excluded): vendors
    marked for a 1099 at or over the threshold with a box hint (file), unmarked vendors over it (review: mark them with
    update_contact or say why not), and bank payments with no vendor (unnamed). Threshold defaults to $600 through
    2025 and $2,000 from 2026; pass one to override. Tax ids and addresses live with the filing service, not here."""
    return reports.report_1099(_conn(), _who()[0], _book(book), year, threshold=threshold or None)


@mcp.tool()
@refusing
def profit_loss(book: str, start: str, end: str, by: str = "total", class_name: str = "") -> dict:
    """Profit and loss for a period. Amounts shown as a reader expects: income and expenses both positive.
    by: total, month or class (one column each plus Total). class_name limits it to one class."""
    conn = _conn()
    b = _book(book)
    class_id = None
    if class_name:
        class_id = cmd._resolve_named(conn, b, "class", class_name, "class")
    return reports.profit_loss(conn, _who()[0], b, start, end, by=by, class_id=class_id)


@mcp.tool()
@refusing
def balance_sheet(book: str, as_of: str) -> dict:
    """Assets, liabilities and equity as of a date, with this fiscal year's net income as its own equity line.
    balanced says whether assets equal liabilities plus equity (it always should)."""
    return reports.balance_sheet(_conn(), _who()[0], _book(book), as_of)


@mcp.tool()
@refusing
def general_ledger(book: str, start: str, end: str, account: str = "") -> list[dict]:
    """Every posted line in a period, by account, with opening balance, running balance and closing balance
    (signed debit-positive). Give an account to see one. Across fiscal years, balances accumulate posted lines.
    Start in the final fiscal year to include earlier results in opening Retained Earnings."""
    return reports.general_ledger(_conn(), _who()[0], _book(book), start, end, account=account or None)


@mcp.tool()
@refusing
def audit_log(book: str, limit: int = 50) -> list[dict]:
    """The latest writes to a book: who (person, agent or import), what, when and how it arrived."""
    return queries.audit_log(_conn(), _who()[0], _book(book), limit)


# ---- writes

@mcp.tool()
@refusing
def post_entry(book: str, date: str, lines: list[dict], kind: str = "journal", memo: str = "", doc_number: str = "",
               contact: str = "", dry_run: bool = True) -> dict:
    """Post one balanced entry. lines: [{"account": "<id, number or full name>", "debit": "125.00" | "credit": "125.00",
    "description": "...", "class": "<name>", "contact": "<name>"}]. Debits must equal credits. dry_run defaults to true:
    show the person the result, then call again with dry_run false."""
    return _write(cmd.post_entry, dry_run, _book(book), date, lines, kind=kind, memo=memo or None,
                  doc_number=doc_number or None, contact=contact or None)


@mcp.tool()
@refusing
def void_entry(book: str, entry_id: str, reason: str, dry_run: bool = True) -> dict:
    """Void an entry in an open period. It stays in the register marked void and stops posting. Needs a reason."""
    return _write(cmd.void_entry, dry_run, _book(book), entry_id, reason)


@mcp.tool()
@refusing
def replace_entry(book: str, entry_id: str, date: str, lines: list[dict], reason: str, kind: str = "", memo: str = "",
                  doc_number: str = "", contact: str = "", dry_run: bool = True) -> dict:
    """Correct an entry: voids it and posts the corrected version linked to it. Same line format as post_entry."""
    fields = {k: v for k, v in (("kind", kind), ("memo", memo), ("doc_number", doc_number), ("contact", contact)) if v}
    return _write(cmd.replace_entry, dry_run, _book(book), entry_id, date, lines, reason=reason, **fields)


@mcp.tool()
@refusing
def post_transaction(book: str, kind: str, date: str, account: str = "", lines: list[dict] | None = None, contact: str = "",
                     from_account: str = "", to_account: str = "", amount: str = "", memo: str = "", doc_number: str = "",
                     replaces: str = "", reason: str = "", dry_run: bool = True) -> dict:
    """Post an expense, check, deposit, transfer, card_credit or card_payment (kind) as its form takes it, without
    working out debits and credits.
    expense, check: account (paid from: a bank or card account; a check only a bank account), contact (payee) and
    lines [{"account": "<category>", "amount": "120.00", "description": "...", "class": "<name>"}]. The account is credited
    the total and each line debited; a negative amount turns that line round (a refund on the same slip).
    deposit: account (a bank account) and lines as above, each with "contact" (received from). The account is debited
    the total and each line credited; a negative amount is a debit (a fee taken out).
    transfer: from_account, to_account (two different balance sheet accounts) and amount, above zero.
    card_credit (a refund or return on a credit card): account (the credit card account), contact and lines as on an
    expense. The card is debited the total and each line credited. It is stored as kind expense.
    card_payment (pay down a credit card): from_account (the bank account that paid), to_account (the credit card),
    amount above zero, and optionally contact (the payee). Credits the bank, debits the card.
    doc_number is the check or reference number. With replaces (an entry id or number) and reason it corrects that
    entry instead: the old one is voided and this one posted linked to it (get_entry gives form: an entry in this shape,
    or null when it only fits replace_entry). Anything else is a journal entry: post_entry. Returns what post_entry returns."""
    return _write(forms.post_transaction, dry_run, _book(book), kind, date, account=account or None, lines=lines,
                  contact=contact or None, from_account=from_account or None, to_account=to_account or None,
                  amount=amount or None, memo=memo or None, doc_number=doc_number or None, replaces=replaces or None,
                  reason=reason or None)


@mcp.tool()
@refusing
def add_book(name: str, legal_name: str = "", fiscal_year_start_month: int = 1, dry_run: bool = True) -> dict:
    """Add a client: a new, empty book with its Retained Earnings account (the Add client drawer). name is the one
    shown in the client list and must be new in the firm; legal_name is printed on reports; fiscal_year_start_month
    is 1 to 12. The result is the new book's id. Firm-wide, recorded in the audit log. Check list_books first."""
    return _firm_write(cmd.create_book, dry_run, name, legal_name=legal_name.strip() or None,
                       fiscal_year_start_month=fiscal_year_start_month)


@mcp.tool()
@refusing
def firm_logo() -> dict | None:
    """The firm's logo, shown in the top left corner of every page (Firm settings): content_type, size in bytes,
    updated_at, updated_by. None when the firm has none and the corner shows the firm's first letter."""
    return queries.firm_logo(_conn(), _who()[0])


@mcp.tool()
@refusing
def set_firm_logo(data_base64: str, dry_run: bool = True) -> dict:
    """Set the firm's logo (Firm settings, Upload logo): data_base64 is the image file's bytes in base64 (a data: URL
    is taken too). PNG, JPEG, GIF or WebP, 2 MB at most; a square logo looks best. Replaces the logo there was.
    Firm-wide, recorded in the audit log."""
    return _firm_write(cmd.set_firm_logo, dry_run, data_base64)


@mcp.tool()
@refusing
def remove_firm_logo(dry_run: bool = True) -> dict:
    """Take the firm's logo away (Firm settings, Remove): the corner shows the firm's first letter again.
    Firm-wide, recorded in the audit log."""
    return _firm_write(cmd.remove_firm_logo, dry_run)


@mcp.tool()
@refusing
def add_account(book: str, name: str, type: str, number: str = "", parent: str = "", tax_line: str = "",
                detail_type: str = "", description: str = "", dry_run: bool = True) -> dict:
    """Add an account. A sub-account (parent given) has its parent's type. Look with find_accounts first."""
    return _write(cmd.add_account, dry_run, _book(book), name, type, number=number or None, parent=parent or None,
                  tax_line=tax_line or None, detail_type=detail_type or None, description=description or None)


@mcp.tool()
@refusing
def update_account(book: str, account: str, name: str = "", number: str = "", tax_line: str = "", detail_type: str = "",
                   description: str = "", active: bool | None = None, type: str = "", default_class: str = "",
                   clear_default_class: bool = False, dry_run: bool = True) -> dict:
    """Rename, renumber, set the tax line or detail type, deactivate (needs a zero balance) or reactivate an account.
    The type changes only while nothing has posted to it. default_class (a class, e.g. a provider) is what new lines
    on the account take when they are given no class; clear_default_class removes it. It does not touch posted
    lines: reclassify_lines does that."""
    changes = {k: v for k, v in (("name", name), ("number", number), ("tax_line", tax_line), ("detail_type", detail_type),
                                 ("description", description), ("type", type), ("default_class", default_class)) if v}
    if clear_default_class:
        if default_class:
            raise CommandError("Give default_class or clear_default_class, not both.")
        changes["default_class"] = None
    if active is not None:
        changes["active"] = active
    if not changes:
        raise CommandError("Nothing to change.")
    return _write(cmd.update_account, dry_run, _book(book), account, **changes)


@mcp.tool()
@refusing
def staff_members() -> list[dict]:
    """Who may sign in to the hosted app for this firm: name, sign-in email, role (admin or staff), active, linked
    (has signed in), mfa (has an authenticator set up), open sessions. Admins only."""
    from . import signin
    _need_admin()
    return signin.staff_list(_conn(), _who()[0])


@mcp.tool()
@refusing
def set_staff_signin(name: str, email: str = "", active: bool | None = None, reset_link: bool = False,
                     role: str = "", dry_run: bool = True) -> dict:
    """Give a person sign-in access to the hosted app, or change it. A new name with an email adds a staff member;
    an existing name with an email changes the address they sign in with (their sessions end). active=False turns
    them off (sessions end, no sign-in), True back on. reset_link forgets the account linked at their first sign-in.
    role "admin" or "staff" sets their role (only admins see and change users; the firm always keeps one active admin).
    A lost authenticator cannot be reset here: an admin does that on Manage users, or the command line.
    Firm-wide, not per book. Admins only. Recorded in the audit log under this agent. Check staff_members first."""
    _need_admin()
    conn = _conn()
    firm_id, actor = _who()
    caller = _caller.get() or {}
    if caller.get("staff") == name.strip() and (active is False or reset_link or (role and role.strip().lower() != caller.get("role"))):
        raise CommandError("You cannot turn off, reset or change the role of your own sign-in through a connector. Ask another admin.")
    run = lambda: cmd.set_staff_signin(conn, firm_id, actor, name, email=email or None, active=active,
                                       reset_link=reset_link, role=role or None, via=_via())
    if not dry_run:
        return {"saved": True, "result": run()}
    with conn.transaction() as tx:
        out = run()
        raise psycopg.Rollback(tx)
    return {"dry_run": True, "saved": False, "would_return": out}


@mcp.tool()
@refusing
def set_staff_view(name: str = "", view: str = "", offered: bool | None = None, dry_run: bool = True) -> dict:
    """The view a person's screens open in: view "familiar" or "better" (the Switch view button). Only the screens
    differ, never the books. offered says whether Better is offered to them at all (Manage users); it must be before
    their view can be better, and taking it back puts them in familiar. Through a connector, name may be left out to
    mean the person it acts as, who may set their own view; anything else is for admins."""
    caller = _caller.get() or {}
    name = name.strip() or caller.get("staff") or ""
    if not name:
        raise CommandError("Give the staff member's name.")
    if offered is not None or name != caller.get("staff"):
        _need_admin()
    return _firm_write(cmd.set_staff_view, dry_run, name, view=view or None, offered=offered)


@mcp.tool()
@refusing
def default_class_suggestions(book: str) -> list[dict]:
    """Income and expense accounts whose name ends in a class's name ("AUTO EXPENSE - ADAMS", "Provider Fees:BAKER")
    and that have no default class yet. Show them to the person; accept_default_classes sets the ones they agree to."""
    firm_id, _ = _who()
    return cmd.default_class_suggestions(_conn(), queries.find_book(_conn(), firm_id, book)["id"])


@mcp.tool()
@refusing
def accept_default_classes(book: str, accounts: list[str] | None = None, dry_run: bool = True) -> dict:
    """Set the default class default_class_suggestions offers: on every suggested account, or only on accounts (ids or
    full names). New lines on those accounts then take that class when given none. Posted lines do not change."""
    return _write(cmd.accept_default_classes, dry_run, _book(book), accounts)


@mcp.tool()
@refusing
def reclassify_lines(book: str, class_name: str, account: str = "", start: str = "", end: str = "", current: str = "none",
                     line_ids: list[str] | None = None, subaccounts: bool = True, dry_run: bool = True) -> dict:
    """Set the class (provider) on lines already posted, in place: a class is a reporting tag, so the account,
    amount and everything else on the line stay, and each entry changed gets an audit row. Pick lines by account
    (with its sub-accounts unless subaccounts is false) and optional start/end dates, or by line_ids (get_entry
    shows them). current: "none" changes only lines with no class (the default), "any" changes every picked line,
    or a class name changes only lines with that class. class_name "" clears the class. Void entries and lines in a
    closed period are left out and counted. Always dry_run first and show the person the lines and totals per account."""
    return _write(cmd.reclassify_lines, dry_run, _book(book), class_name or None, account=account or None, start=start or None,
                  end=end or None, current=current or "none", line_ids=line_ids or None, subaccounts=subaccounts)


@mcp.tool()
@refusing
def provider_summary(book: str, start: str, end: str, split_overhead: bool = False) -> dict:
    """Per provider (class): collections, expenses and contribution for a period, rows by top-level account, plus a
    Practice column for what no provider carries (shared overhead) and a Total. Amounts positive as a reader expects.
    split_overhead also shares the Practice column's net among providers by share of collections, as its own block."""
    return reports.provider_summary(_conn(), _who()[0], _book(book), start, end, split_overhead=split_overhead)


@mcp.tool()
@refusing
def add_class(book: str, name: str, parent: str = "", dry_run: bool = True) -> dict:
    """Add a class, optionally under a parent class."""
    return _write(cmd.add_class, dry_run, _book(book), name, parent=parent or None)


@mcp.tool()
@refusing
def add_contact(book: str, name: str, kind: str = "vendor", vendor_1099: bool = False, email: str = "",
                dry_run: bool = True) -> dict:
    """Add a vendor, customer, employee or other name. vendor_1099 marks a vendor who gets a 1099. Look with find_contacts first."""
    return _write(cmd.add_contact, dry_run, _book(book), name, kind, vendor_1099=vendor_1099, email=email or None)


@mcp.tool()
@refusing
def update_contact(book: str, contact: str, name: str = "", vendor_1099: bool | None = None, email: str = "",
                   active: bool | None = None, dry_run: bool = True) -> dict:
    """Rename a contact, set or clear the 1099 flag, change the email, deactivate or reactivate."""
    changes = {k: v for k, v in (("name", name), ("email", email)) if v}
    for k, v in (("vendor_1099", vendor_1099), ("active", active)):
        if v is not None:
            changes[k] = v
    if not changes:
        raise CommandError("Nothing to change.")
    return _write(cmd.update_contact, dry_run, _book(book), contact, **changes)


@mcp.tool()
@refusing
def close_books(book: str, through: str, reason: str = "", dry_run: bool = True) -> dict:
    """Close the books through a date (YYYY-MM-DD): nothing on or before it can be posted or voided afterwards.
    An earlier date reopens a period and needs a reason. A person should decide this; propose it, do not just do it."""
    return _write(cmd.close_books, dry_run, _book(book), through, reason=reason or None)


# ---- bank and card activity

@mcp.tool()
@refusing
def bank_inbox(book: str) -> list[dict]:
    """Per bank or card account: open lines, how many are ready (suggestion confidence 0.95 or more), how many have no
    suggestion, and how many were posted, matched or excluded."""
    return bank.inbox_summary(_conn(), _who()[0], _book(book))


@mcp.tool()
@refusing
def list_bank_lines(book: str, status: str = "new", account: str = "", start: str = "", end: str = "", needs_review: bool = False,
                    text: str = "", limit: int = 100) -> list[dict]:
    """Bank and card lines, oldest first, with their suggestion (kind post or match, account, contact, class, confidence,
    reason, by: match, rule, history, agent or person). status: new, posted, matched, excluded or all. needs_review
    lists only lines below 0.95 confidence. amount_cents is signed from the account's side: negative is money out."""
    return bank.list_lines(_conn(), _who()[0], _book(book), status=status, account=account or None, start=start or None,
                           end=end or None, max_confidence=0.95 if needs_review else None, text=text, limit=limit)


@mcp.tool()
@refusing
def import_bank_file(book: str, account: str, path: str, format: str = "", sign: str = "auto", opening: str = "",
                     closing: str = "", dry_run: bool = True) -> dict:
    """Import a bank or card CSV, OFX or QFX file from this machine into the inbox, and suggest how to code each line.
    account is the Bank or Credit Card account. Give the statement's opening and closing balance (dollars; for a card,
    what is owed) so the lines are checked against it: if they do not tie, nothing is imported. sign: auto, as_is or flip.
    Re-importing skips lines already in."""
    _this_machine("import_bank_file")       # over HTTP: import_bank_rows
    return _write(bank.import_file, dry_run, _book(book), account, path, format=format, sign=sign,
                  opening=opening or None, closing=closing or None)


@mcp.tool()
@refusing
def import_bank_rows(book: str, account: str, rows: list[dict], source: str, sign: str = "as_is", opening: str = "",
                     closing: str = "", dry_run: bool = True) -> dict:
    """Import lines read some other way (a statement PDF): rows [{"date": "2026-01-05", "amount": "-84.17",
    "description": "...", "check_number": "1001"}], amount signed from the account's side (money out negative).
    source names where they came from. Same tie-out and de-duplication as import_bank_file."""
    return _write(bank.import_lines, dry_run, _book(book), account, rows, source=source, format="rows", sign=sign,
                  opening=opening or None, closing=closing or None)


@mcp.tool()
@refusing
def list_bank_feeds(book: str) -> dict:
    """The book's bank feed connections (Plaid): each bank, its status (active, needs_attention when the client must
    log in again), when it last synced, and its accounts with the ledger account each feeds and from what date; also
    links made but not finished (reconnects names the bank a link logs in again). not_shared_since on an account: the
    person left it out when reconnecting, so nothing arrives for it. access_ends_at is when the bank's permission runs out
    (null: no end set); reconnect_soon is true in its last week: reconnect_bank_feed before then keeps it from stopping. set_up is false when the server has no Plaid keys."""
    out = feeds.list_feeds(_conn(), _who()[0], _book(book))
    for ln in out["open_links"]:
        ln["open_at"] = _bank_link_address(ln["id"])
    return out


def _bank_link_address(link_id) -> str | None:
    """Where a staff member opens a bank link on the hosted site; None when this process does not know that site."""
    base = ((_caller.get() or {}).get("base_url") or os.environ.get("LEDGER_BASE_URL") or "").rstrip("/")
    return f"{base}/bank-link/{link_id}" if base else None


def _bank_link(book_id, made: dict) -> dict:
    """What a tool hands back for a new bank link. Never Plaid's address when the books are hosted: that would let
    whoever holds it reach the bank page without signing in. On the owner's own machine, where there is no sign-in
    at all, the Plaid page is opened for them here."""
    out = made["result"]
    out["open_at"] = _bank_link_address(out["link_id"])
    if out["open_at"] is None and _caller.get() is None and not db.hosted():
        out |= _write(feeds.open_link, False, book_id, out["link_id"])["result"]
    elif out["open_at"] is None:
        out["next"] = "It is listed on Bank connections in RestBooks. " + out["next"]
    return made


@mcp.tool()
@refusing
def start_bank_link(book: str, dry_run: bool = True) -> dict:
    """Make a link to connect a bank to this book. Give the person open_at: a staff member opens it, signs in to
    RestBooks (with an authenticator code, unless the firm turned that off), and goes on to Plaid's page (made then, open for 30 minutes) to log in to
    the bank; nobody types a bank login into RestBooks. It is for staff only and does nothing for a client. Without
    open_at (books on this computer) url is Plaid's page. Then check_bank_links. The link stays open for seven days. A
    hosted server normally saves a finished link by itself; elsewhere check within six hours of the person finishing,
    or the bank must be linked again."""
    firm_id, actor = _who()
    if dry_run:
        return feeds.start_link(_conn(), firm_id, _book(book), actor, dry_run=True, via=_via())
    book_id = _book(book)
    return _bank_link(book_id, _write(feeds.start_link, False, book_id))


@mcp.tool()
@refusing
def reconnect_bank_feed(book: str, feed_id: str, dry_run: bool = True) -> dict:
    """Make a link that logs an existing bank connection in again, for one that needs_attention or reconnect_soon (feed_id from
    list_bank_feeds). A staff member opens it at open_at, as for start_bank_link; it stays open for seven days. The
    accounts keep feeding the same ledger accounts. A hosted server sees by itself that it is done; elsewhere
    check_bank_links. Then sync_bank_feeds brings in what was missed."""
    firm_id, actor = _who()
    if dry_run:
        return feeds.start_reconnect(_conn(), firm_id, _book(book), actor, feed_id, dry_run=True, via=_via())
    book_id = _book(book)
    return _bank_link(book_id, _write(feeds.start_reconnect, False, book_id, feed_id))


@mcp.tool()
@refusing
def check_bank_links(book: str, dry_run: bool = True) -> dict:
    """Finish the book's links that a person has completed at Plaid: saves each bank connection and lists its accounts;
    a reconnected bank is active again, and no_longer_shared names linked accounts the person did not share this time.
    A dry run only says what is waiting (Plaid's one-time token is spent by the real run)."""
    firm_id, actor = _who()
    return feeds.check_links(_conn(), firm_id, _book(book), actor, dry_run=dry_run, via=_via())


@mcp.tool()
@refusing
def link_bank_feed_account(book: str, feed_account_id: str, account: str, start_date: str = "", dry_run: bool = True) -> dict:
    """Send one bank account's activity (feed_account_id from list_bank_feeds) to a ledger Bank or Credit Card account,
    from start_date on (YYYY-MM-DD). Without start_date: the day after the newest line already in that account's inbox,
    else the day after the closed period. Choose it so lines from statements already imported are not brought in twice."""
    return _write(feeds.link_account, dry_run, _book(book), feed_account_id, account, start_date=start_date or None)


@mcp.tool()
@refusing
def unlink_bank_feed_account(book: str, feed_account_id: str, dry_run: bool = True) -> dict:
    """Stop a bank account's activity going to its ledger account. Lines already in the inbox stay."""
    return _write(feeds.unlink_account, dry_run, _book(book), feed_account_id)


@mcp.tool()
@refusing
def sync_bank_feeds(book: str, feed_id: str = "", dry_run: bool = True) -> dict:
    """Pull new activity from the book's bank feeds (or one) into the bank inbox, with suggestions. Settled transactions
    only. look_at lists lines the bank changed or withdrew after they were decided. The host also runs this daily.
    A dry run reads from Plaid and shows what would come in, saving nothing."""
    return _write(feeds.sync, dry_run, _book(book), feed_id or None)


@mcp.tool()
@refusing
def remove_bank_feed(book: str, feed_id: str, dry_run: bool = True) -> dict:
    """End a bank connection at Plaid (stops Plaid billing for it) and wipe its token. Lines already in the inbox stay.
    To connect the bank again, start a new link."""
    firm_id, actor = _who()
    if dry_run:
        return feeds.remove_feed(_conn(), firm_id, _book(book), actor, feed_id, dry_run=True, via=_via())
    return _write(feeds.remove_feed, False, _book(book), feed_id)


@mcp.tool()
@refusing
def suggest_bank_lines(book: str) -> dict:
    """Work the suggestions out again for every open line (after adding rules or posting entries). Suggestions made by
    an agent or a person are kept. Changes nothing in the ledger."""
    return bank.suggest(_conn(), _who()[0], _book(book))


@mcp.tool()
@refusing
def set_bank_suggestion(book: str, line_id: str, reason: str, account: str = "", confidence: float = 0.8, contact: str = "",
                        class_name: str = "", memo: str = "", splits: list[dict] | None = None, dry_run: bool = True) -> dict:
    """Record how you think a line should be coded and why (cite the document, the history or the rule of thumb), for a
    person to accept. It does not post. confidence 0 to 1: be honest, the reviewer sees it. splits: [{"account": "...",
    "amount": "50.00", "class": "..."}], positive, adding up to the line (a loan payment's principal and interest)."""
    return _write(bank.set_suggestion, dry_run, _book(book), line_id, account or None, contact=contact or None,
                  class_=class_name or None, memo=memo or None, reason=reason, confidence=confidence, splits=splits)


@mcp.tool()
@refusing
def post_bank_lines(book: str, items: list[dict], dry_run: bool = True) -> dict:
    """Post lines into the ledger, all or none. items: [{"line_id": "...", "account": "...", "contact": "...", "class": "...",
    "memo": "...", "splits": [{"account": "...", "amount": "50.00", "class": "..."}]}]. With no account and no splits the
    line's suggestion is used (a match suggestion matches instead of posting). A transfer or card payment whose other side
    is in the books already is matched to it, not posted again (transfer_in_books). Split amounts are positive and
    must add up to the line."""
    return _write(bank.post_lines, dry_run, _book(book), items)


@mcp.tool()
@refusing
def post_suggested_bank_lines(book: str, min_confidence: float = 0.95, account: str = "", through: str = "",
                              dry_run: bool = True) -> dict:
    """Post or match every open line whose suggestion is at least min_confidence (default 0.95); the rest stay for review.
    Run the dry run and tell the person how many lines it would post before running it for real."""
    return _write(bank.post_suggested, dry_run, _book(book), min_confidence=min_confidence, account=account or None,
                  through=through or None)


@mcp.tool()
@refusing
def match_bank_line(book: str, line_id: str, ledger_line_id: str = "", with_line_ids: list[str] | None = None,
                    also_ledger_line_ids: list[str] | None = None, adjustment: dict | None = None, dry_run: bool = True) -> dict:
    """Mark a bank line as already in the ledger: it is this ledger line (get_entry lists line ids), or the suggested one.
    Same account and amount required, or one line of an entry that lumps several bank items. with_line_ids: other bank
    lines that make up the ledger line together with this one (a month's deposits booked as one); they must add up to
    it exactly. A group suggestion brings its own lines. Nothing is posted.
    One bank line that is several entries: give ledger_line_id and also_ledger_line_ids (bank_match_records lists the
    free ledger lines on the account); they must add up to the bank line. adjustment {account, memo?, class?, amount?}
    resolves a difference instead: what is left over is posted to that account as its own entry, dated as the bank
    line, and matched with the rest (a fee the bank took out of a deposit). amount is optional and only checked: the
    bank line's size less the entries'. Undoing the match voids that entry."""
    return _write(bank.match_line, dry_run, _book(book), line_id, ledger_line_id or None, with_lines=with_line_ids,
                  also_lines=also_ledger_line_ids or None, adjustment=adjustment or None)


@mcp.tool()
@refusing
def bank_match_records(book: str, line_id: str, start: str = "", end: str = "", all_dates: bool = False, text: str = "",
                       kind: str = "", both_ways: bool = False, limit: int = 500) -> dict:
    """What a bank line could be matched to: every ledger line on its account that no bank line is matched to yet,
    oldest first, each with ledger_line_id, entry_number, txn_date, kind, doc_number, contact, memo and amount_cents
    (signed as the bank line is). By default from about three months before the bank line to one month after, going
    the same way as the bank line; all_dates and both_ways lift those. text looks in the date, type, numbers, payee,
    memo and amount. Pick the ones that add up to the bank line and pass them to match_bank_line."""
    return bank.match_records(_conn(), _who()[0], _book(book), line_id, start=start or None, end=end or None, all_dates=all_dates,
                              text=text, kind=kind, both_ways=both_ways, limit=limit)


@mcp.tool()
@refusing
def exclude_bank_line(book: str, line_id: str, reason: str, dry_run: bool = True) -> dict:
    """Keep a line out of the books (a duplicate, a pending item, another entity's activity). Needs a reason."""
    return _write(bank.exclude_line, dry_run, _book(book), line_id, reason)


@mcp.tool()
@refusing
def undo_bank_line(book: str, line_id: str, reason: str, dry_run: bool = True) -> dict:
    """Put a posted, matched or excluded line back in the inbox. A posted line's entry is voided (open periods only). A
    line matched as part of a group goes back with the whole group."""
    return _write(bank.undo_line, dry_run, _book(book), line_id, reason)


@mcp.tool()
@refusing
def recategorize_bank_line(book: str, line_id: str, reason: str, account: str = "", splits: list[dict] | None = None,
                           contact: str = "", class_name: str = "", memo: str = "", clear: list[str] | None = None,
                           dry_run: bool = True) -> dict:
    """Change the category, payee, class, memo or splits of a bank line already posted, in place: its entry is voided
    and a corrected one posted, linked to it, and the line points at the new entry. Give only what changes: anything
    left out stays as the entry has it now. account, or splits [{"account", "amount": "40.00", "class", "memo"}]: giving
    one replaces the other. To remove the payee, class or memo, name it in clear: ["contact"], ["class"], ["memo"].
    Refused in a closed period, when the entry is cleared in a reconciliation, when another bank line is matched to the
    entry, and for a matched line (undo_bank_line, then post it). list_bank_lines status posted gives line ids."""
    given = {"contact": contact, "class": class_name, "memo": memo}
    wrong = [x for x in clear or [] if x not in given]
    if wrong:
        raise CommandError(f"clear takes contact, class or memo, not {', '.join(map(repr, wrong))}.")
    both = [x for x in clear or [] if given[x]]
    if both:
        raise CommandError(f"{both[0]} is both given and in clear: give the new value, or clear it.")
    keep = {k: "" if k in (clear or []) else v or None for k, v in given.items()}      # None: as it is now. "": cleared.
    return _write(bank.recategorize_line, dry_run, _book(book), line_id, account=account or None, splits=splits or None,
                  contact=keep["contact"], class_=keep["class"], memo=keep["memo"], reason=reason)


@mcp.tool()
@refusing
def list_bank_rules(book: str) -> list[dict]:
    """The book's bank rules in the order they are tried (position 1 first; the first that matches a line wins), with
    each one's name, conditions, what it sets, and how many open lines it is suggesting right now."""
    return rules.list_rules(_conn(), _who()[0], _book(book))


@mcp.tool()
@refusing
def propose_bank_rules(book: str, min_times: int = 3) -> list[dict]:
    """Payees coded to the same account min_times or more with no rule yet: rules worth offering the person."""
    return bank.propose_rules(_conn(), _who()[0], _book(book), min_times)


@mcp.tool()
@refusing
def add_bank_rule(book: str, match_text: str = "", account: str = "", bank_account: str = "", direction: str = "any", min_amount: str = "",
                  max_amount: str = "", contact: str = "", class_name: str = "", memo: str = "", name: str = "",
                  conditions: list[dict] | None = None, match_any: bool = False, dry_run: bool = True) -> dict:
    """Lines whose description holds every word of match_text are suggested to account (confidence 0.95). bank_account
    limits it to one bank or card account; direction in, out or any; min_amount/max_amount in dollars. Open lines are
    re-suggested at once. Rules suggest; posting still goes through post_bank_lines or post_suggested_bank_lines.
    Instead of match_text, conditions gives the Rules screen's tests: [{field, op, value}] with field description
    (op contains, not_contains, is) or amount (op is, at_least, at_most; value in dollars); match_any true means one
    condition is enough. name is what the rule is called. The new rule is tried last: move_bank_rule changes that."""
    if not account:
        raise CommandError("account is needed: the category a matching line is suggested to.")
    return _write(rules.add_rule, dry_run, _book(book), account, name=name or None, conditions=conditions, match_any=match_any,
                  match_text=match_text or None, bank_account=bank_account or None,
                  direction=direction, min_amount=min_amount or None, max_amount=max_amount or None,
                  contact=contact or None, class_=class_name or None, memo=memo or None)


@mcp.tool()
@refusing
def update_bank_rule(book: str, rule_id: str, name: str = "", conditions: list[dict] | None = None, match_any: bool | None = None,
                     account: str = "", bank_account: str = "", direction: str = "", contact: str = "", class_name: str = "",
                     memo: str = "", clear: list[str] | None = None, active: bool | None = None, dry_run: bool = True) -> dict:
    """Change a bank rule; only what is given changes. conditions replaces the whole list (as add_bank_rule takes it).
    clear names what to empty: any of bank_account (the rule then applies to every account), contact, class_name, memo.
    Open lines are re-suggested at once."""
    changes = {k: v for k, v in (("name", name), ("account", account), ("bank_account", bank_account), ("direction", direction),
                                 ("contact", contact), ("class_", class_name), ("memo", memo)) if v}
    if conditions is not None:
        changes["conditions"] = conditions
    for k, v in (("match_any", match_any), ("active", active)):
        if v is not None:
            changes[k] = v
    for k in clear or []:
        if k not in ("bank_account", "contact", "class_name", "memo"):
            raise CommandError("clear takes bank_account, contact, class_name or memo.")
        changes["class_" if k == "class_name" else k] = None
    if not changes:
        raise CommandError("Nothing to change.")
    return _write(rules.update_rule, dry_run, _book(book), rule_id, **changes)


@mcp.tool()
@refusing
def move_bank_rule(book: str, rule_id: str, position: int, dry_run: bool = True) -> dict:
    """Put a bank rule at a place in the order rules are tried (1 is first; the first rule that matches a line wins)."""
    return _write(rules.move_rule, dry_run, _book(book), rule_id, position)


@mcp.tool()
@refusing
def delete_bank_rule(book: str, rule_id: str, dry_run: bool = True) -> dict:
    """Delete a bank rule (set_bank_rule_active turns one off and keeps it). Entries already posted stay as they are."""
    return _write(rules.delete_rule, dry_run, _book(book), rule_id)


@mcp.tool()
@refusing
def set_bank_rule_active(book: str, rule_id: str, active: bool, dry_run: bool = True) -> dict:
    """Turn a bank rule off or back on."""
    return _write(bank.set_rule_active, dry_run, _book(book), rule_id, active)


# ---- reconciliation

@mcp.tool()
@refusing
def list_reconciliations(book: str, account: str = "") -> list[dict]:
    """Reconciliations of the book's bank and card accounts (or one account): date, balances, status, lines cleared."""
    return recon.list_reconciliations(_conn(), _who()[0], _book(book), account or None)


@mcp.tool()
@refusing
def reconciliation_status(book: str, account: str, reconciliation_id: str = "") -> dict:
    """The reconciliation in progress on an account (or a given one): opening, cleared in and out, cleared balance,
    statement ending, difference, the lines still uncleared by the statement date (uncleared, with line ids), the lines
    cleared in it so far (cleared, with line ids; empty once it is finished: reconciliation_report lists them then),
    bank lines still in the inbox, and hints such as a line whose clearing alone would balance it. Each list stops at
    300 lines; uncleared_count is the full count. Amounts: + money in, - money out."""
    return recon.status(_conn(), _who()[0], _book(book), account, reconciliation_id or None)


@mcp.tool()
@refusing
def reconciliation_report(book: str, reconciliation_id: str) -> dict:
    """A finished reconciliation's kept report: balances, every cleared line, the outstanding items, and the book
    balance on the statement date with whether it ties."""
    return recon.report(_conn(), _who()[0], _book(book), reconciliation_id)


@mcp.tool()
@refusing
def set_reconciliation_baseline(book: str, account: str, as_of: str, balance: str, outstanding_line_ids: list[str] | None = None,
                                dry_run: bool = True) -> dict:
    """Start a converted account (its history came from QuickBooks): everything on it dated on or before as_of counts
    as cleared, except items still outstanding then. Those the bank feed shows clearing after as_of are found on their
    own; name any others. balance is the statement's balance on as_of (for a card, what was owed); the cleared lines
    must come to it exactly. Only before the account's first reconciliation."""
    return _write(recon.set_baseline, dry_run, _book(book), account, as_of, balance, outstanding=outstanding_line_ids)


@mcp.tool()
@refusing
def start_reconciliation(book: str, account: str, statement_date: str, ending_balance: str, opening_balance: str = "",
                         service_charge: str = "", service_charge_account: str = "", service_charge_date: str = "",
                         interest_earned: str = "", interest_account: str = "", interest_date: str = "",
                         dry_run: bool = True) -> dict:
    """Begin reconciling an account to a statement (ending balance in dollars; for a card, what is owed). The opening
    is the last reconciliation's ending; give opening_balance only for an account's first, with no baseline. Lines
    the bank feed proves by the statement date are cleared at once; the result is reconciliation_status.
    A service charge or interest earned that the statement shows and the books lack can be posted in the same step:
    service_charge (dollars) with service_charge_account (an expense account), interest_earned with interest_account
    (an income account); each date defaults to the statement date. Each posts one entry, cleared in this
    reconciliation and listed under posted. The dry run shows them. Leave them out when the bank feed already brought
    the charge in (or post it yourself with post_entry)."""
    extra = lambda amount, acct, when: {"amount": amount, "account": acct or None, "date": when or None} if amount else None
    return _write(recon.start, dry_run, _book(book), account, statement_date, ending_balance, opening=opening_balance or None,
                  service_charge=extra(service_charge, service_charge_account, service_charge_date),
                  interest=extra(interest_earned, interest_account, interest_date))


@mcp.tool()
@refusing
def clear_reconciliation_lines(book: str, account: str, line_ids: list[str], cleared: bool = True, dry_run: bool = True) -> dict:
    """Clear (or, with cleared false, unclear) ledger lines in the reconciliation in progress. Line ids come from
    reconciliation_status. Returns the new difference."""
    return _write(recon.set_cleared, dry_run, _book(book), account, line_ids, cleared)


@mcp.tool()
@refusing
def edit_reconciliation(book: str, account: str, statement_date: str = "", ending_balance: str = "", opening_balance: str = "",
                        dry_run: bool = True) -> dict:
    """Correct the statement date or ending balance (dollars) of the reconciliation in progress; give only what
    changes. Cleared lines stay cleared, except: a date moved earlier unclears lines that no longer fall on the
    statement (lines_uncleared), and a date moved later clears what the bank feed proves in the added days
    (auto_cleared). The date must stay after the last finished reconciliation's. opening_balance only on an account's
    first reconciliation with no baseline. The result is reconciliation_status, with was (the values before)."""
    return _write(recon.edit_statement, dry_run, _book(book), account, statement_date=statement_date or None,
                  ending=ending_balance or None, opening=opening_balance or None)


@mcp.tool()
@refusing
def finish_reconciliation(book: str, account: str, dry_run: bool = True) -> dict:
    """Finish the reconciliation in progress. Refused unless the difference is zero. The reconciliation is then
    frozen and its report kept; entries with cleared lines cannot be voided until it is undone."""
    return _write(recon.finish, dry_run, _book(book), account)


@mcp.tool()
@refusing
def undo_reconciliation(book: str, account: str, reason: str, dry_run: bool = True) -> dict:
    """Undo the account's latest reconciliation, in progress or finished: its lines go back to uncleared. The record
    stays, marked undone, with the reason."""
    return _write(recon.undo, dry_run, _book(book), account, reason)


if __name__ == "__main__":
    mcp.run()
