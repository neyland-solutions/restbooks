"""Session, the firm's logo, books, adding a client, the firm client list, a client's home page, the dashboard (client overview),
classes, contacts, the audit log, closing the books."""
from datetime import date, timedelta

from starlette.responses import Response

from ..core import get, post
from ... import bank, commands as cmd, feeds, mfa, package, queries, recon, reports
from ...errors import CommandError

routes = []


@get(routes, "/api/session")
def session(c):
    """Who the screens act as, and the token every write must send back in X-Ledger-Token."""
    # Hosted: the signed-in person, their firm and their session's write token. Local: the site's.
    # logo: a version for /api/firm/logo (when it last changed), or None when the firm has none
    logo = queries.firm_logo(c.conn, c.firm_id)
    # view: the one this person works in, familiar or better. better_offered: they may switch (the Switch view button).
    return {**queries.staff_view(c.conn, c.firm_id, c.actor_id), "product": "RestBooks", "firm": c.firm_name, "staff": c.staff, "role": c.role, "token": c.token, "today": date.today(),
            "data_home": c.site.data_home, "hosted": c.site.hosted,
            # Two-step sign-in (hosted): can it be turned on here, did this session enter a code, and where the firm needs one.
            "two_step": {"offered": mfa.offered(), "on": c.mfa_on, "policy": c.mfa_policy} if c.site.hosted else None,
            "logo": int(logo["updated_at"].timestamp()) if logo else None}


@post(routes, "/api/view")
def set_view(c):
    """The Switch view button: the view this person works in ({"view"}: familiar or better), their own only (the
    set_staff_view tool). Dry run unless dry_run is false."""
    return c.firm_write(cmd.set_staff_view, c.staff, view=c.need("view"))


# ---- the firm's logo: shown in the top left corner of every page; set and removed on Firm settings

@get(routes, "/api/firm/logo")
def firm_logo(c):
    """The firm's logo image. ?info=1 gives what it is instead ({content_type, size, updated_at, updated_by}, or null).
    The page asks for the image with ?v=<when it last changed>, so the browser may keep it: a new logo gets a new
    address."""
    if c.flag("info"):
        return queries.firm_logo(c.conn, c.firm_id)
    logo = queries.firm_logo(c.conn, c.firm_id, with_data=True)
    if logo is None:
        return Response(status_code=404)
    return Response(bytes(logo["data"]), media_type=logo["content_type"],
                    headers={"Cache-Control": "private, max-age=31536000, immutable"})


@post(routes, "/api/firm/logo")
def set_firm_logo(c):
    """Set the firm's logo (the set_firm_logo tool): data, the image file in base64 or as a data: URL. PNG, JPEG,
    GIF or WebP, 2 MB at most. Dry run unless dry_run is false."""
    return c.firm_write(cmd.set_firm_logo, c.need("data"))


@post(routes, "/api/firm/logo/remove")
def remove_firm_logo(c):
    """Take the firm's logo away (the remove_firm_logo tool). Dry run unless dry_run is false."""
    return c.firm_write(cmd.remove_firm_logo)


@get(routes, "/api/books")
def list_books(c):
    return queries.list_books(c.conn, c.firm_id, c.text("text", ""))


@post(routes, "/api/books")
def add_book(c):
    """Add a client: a new, empty book (the add_book tool). name, and optionally legal_name and
    fiscal_year_start_month (1 to 12). Dry run unless dry_run is false. The result is the new book's id."""
    return c.firm_write(cmd.create_book, c.need("name"), legal_name=c.text("legal_name"),
                        fiscal_year_start_month=c.number("fiscal_year_start_month", 1))


@get(routes, "/api/firm/clients")
def firm_clients(c):
    """The firm home and the client list: every client with what waits on it (the firm_clients tool)."""
    return queries.firm_clients(c.conn, c.firm_id, c.text("text", ""))


@get(routes, "/api/books/{book}")
def book_summary(c):
    return queries.book_summary(c.conn, c.firm_id, c.book_id)


def _month(text) -> tuple[date, date]:
    try:
        start = date.fromisoformat(f"{text}-01")
    except ValueError:
        raise CommandError(f"The month must be written YYYY-MM, not {text!r}.") from None
    return start, date(start.year + (start.month == 12), start.month % 12 + 1, 1) - timedelta(days=1)


def _pl_card(c, start: date, end: date, label: str) -> dict:
    t = reports.profit_loss(c.conn, c.firm_id, c.book_id, start, end)["totals"]
    return {"label": label, "start": start, "end": end,
            "income_cents": t["Income"][-1] + t["Other Income"][-1],
            "expense_cents": t["Cost of Goods Sold"][-1] + t["Expense"][-1] + t["Other Expense"][-1],
            "net_cents": t["Net Income"][-1]}


@get(routes, "/api/books/{book}/dashboard")
def dashboard(c):
    """The home page in one call: the book, bank and card balances with what waits in the inbox and how far each is
    reconciled, profit and loss for a month (month=YYYY-MM, default this month) and its fiscal year to date, and what
    is not reconciled through the last month end, and the banks a person must reconnect."""
    return reports.in_snapshot(c.conn, lambda: _dashboard(c))


def _dashboard(c):
    today = date.today()
    start, end = _month(c.text("month", f"{today:%Y-%m}"))
    b = c.book
    inbox = {r["account"]: r for r in bank.inbox_summary(c.conn, c.firm_id, c.book_id)}
    through, in_progress = {}, set()
    for r in recon.list_reconciliations(c.conn, c.firm_id, c.book_id):
        if r["status"] == "finished":       # by account id: two accounts may share a name under different parents
            through[r["account_id"]] = max(through.get(r["account_id"], r["statement_date"]), r["statement_date"])
        elif r["status"] == "open":
            in_progress.add(r["account_id"])
    money_accounts = []
    for a in queries.find_accounts(c.conn, c.firm_id, c.book_id, as_of=today):
        if a["type"] not in ("Bank", "Credit Card"):
            continue
        box = inbox.get(a["name"], {})
        money_accounts.append({
            "id": a["id"], "number": a["number"], "name": a["name"], "type": a["type"],
            # what a reader expects: cash in the bank positive, what is owed on a card positive
            "balance_cents": a["balance_cents"] if a["type"] == "Bank" else -a["balance_cents"],
            "inbox_open": box.get("open", 0), "inbox_ready": box.get("ready", 0), "inbox_latest": box.get("latest"),
            "reconciled_through": through.get(a["id"]), "reconciling": a["id"] in in_progress})
    last_month_end = today.replace(day=1) - timedelta(days=1)
    fy = reports.fy_start(b["fiscal_year_start_month"], end)
    return {
        "book": queries.book_summary(c.conn, c.firm_id, c.book_id),
        "today": today,
        "money_accounts": money_accounts,
        "pl": {"month": _pl_card(c, start, end, f"{start:%B %Y}"),
               "ytd": _pl_card(c, fy, end, "Year to date" if fy.month == 1 else "Fiscal year to date")},
        "readiness": {"through": last_month_end, **package.readiness(c.conn, c.book_id, last_month_end)},
        "banks_to_reconnect": feeds.to_reconnect(c.conn, c.book_id),
        "recent": queries.audit_log(c.conn, c.firm_id, c.book_id, 8),
    }


@get(routes, "/api/books/{book}/home")
def home(c):
    """The client's home page in one call: bank and card accounts (bank balance, in books, to review), last month's
    profit and loss, and the last 30 days of spending by category (the client_home tool)."""
    return queries.client_home(c.conn, c.firm_id, c.book_id)


@get(routes, "/api/books/{book}/month-close")
def month_close(c):
    """How far a month (month=YYYY-MM) is closed: lines to review, accounts reconciled, books locked (the month_close
    tool)."""
    return queries.month_close(c.conn, c.firm_id, c.book_id, c.need("month"))


@get(routes, "/api/books/{book}/classes")
def classes(c):
    return queries.list_classes(c.conn, c.firm_id, c.book_id)


@get(routes, "/api/books/{book}/contacts")
def contacts(c):
    return queries.find_contacts(c.conn, c.firm_id, c.book_id, c.text("text", ""), c.text("kind"), c.number("limit", 100))


@get(routes, "/api/books/{book}/audit")
def audit_log(c):
    return queries.audit_log(c.conn, c.firm_id, c.book_id, c.number("limit", 50))


@post(routes, "/api/books/{book}/close")
def close_books(c):
    """Close the books through a date. An earlier date reopens a period and needs a reason."""
    return c.write(cmd.close_books, c.need("through"), reason=c.text("reason"))
