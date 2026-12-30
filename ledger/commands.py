"""Every write to the ledger. Screens, the agent tool server, imports and the command line all call
these; nothing else writes the tables.

Each function takes the firm, the book where there is one, and the actor; checks its own input;
writes inside one transaction block (a savepoint when the caller already has one open) with an audit
row holding before and after. A refused write raises CommandError with a message fit to show.

Accounts, classes and contacts can be named instead of given by id: an account by id, number or its
full name ("Payroll Expenses:Wages"), a class or contact by id or name.

One exception, for hosting: sign-in sessions and their counters (ledger/signin.py) and agent tokens
(ledger/agents.py) are access records, not ledger data, and are written there. Each event that matters
(a sign-in, a sign-out, a refusal, a token made or revoked) still leaves an audit row.
"""
import base64
import binascii
import functools
import uuid
from datetime import date
from decimal import Decimal, InvalidOperation

from . import audit
from .errors import CommandError

KINDS = ("journal", "expense", "check", "deposit", "transfer", "card_payment", "payroll", "opening", "import")
CONTACT_KINDS = ("vendor", "customer", "employee", "other")


def _tx(fn):
    """Run the whole command, its checks included, as one transaction (a savepoint inside a caller's)."""
    @functools.wraps(fn)
    def run(conn, *args, **kwargs):
        with conn.transaction():
            return fn(conn, *args, **kwargs)
    return run


# ---- small helpers

def _uuid(value):
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        return None


def _date(value, what="date") -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise CommandError(f"The {what} must be a date written YYYY-MM-DD, not {value!r}.") from None


def cents(value, what="amount") -> int:
    """Whole cents from 1500, "1,500.00", Decimal("1500.5") or "$1,500.50". At most two decimals."""
    if isinstance(value, bool):
        raise CommandError(f"The {what} must be a number.")
    if isinstance(value, int):
        raise CommandError(f"Give the {what} as dollars in a string like \"1500.00\", not the integer {value}.")
    try:
        d = Decimal(str(value).replace(",", "").replace("$", "").strip())
    except InvalidOperation:
        raise CommandError(f"The {what} {value!r} is not a number.") from None
    if not d.is_finite() or d != d.quantize(Decimal("0.01")):
        raise CommandError(f"The {what} {value!r} has more than two decimals.")
    return int(d * 100)


def money(c: int) -> str:
    return f"-${-c / 100:,.2f}" if c < 0 else f"${c / 100:,.2f}"


def book(conn, firm_id, book_id, lock=False, *, protect_period=False) -> dict:
    # Writers share the book row through commit. A close or reopen takes it exclusively,
    # so a writer that waited for a close checks the new cutoff before changing anything.
    suffix = " for update" if lock else " for share" if protect_period else ""
    row = audit.one(conn, f"select * from book where id = %s and firm_id = %s{suffix}",
                    (_uuid(book_id), firm_id)) if _uuid(book_id) else None
    if row is None:
        raise CommandError("That book does not exist.")
    return row


def account_names(conn, book_id) -> dict:
    """id -> full name ("Parent:Child") for every account in the book."""
    accts = {r["id"]: r for r in audit.rows(conn, "select id, parent_id, name from account where book_id = %s", (book_id,))}

    def full(a, depth=0):
        p = accts.get(a["parent_id"])
        return a["name"] if p is None or depth > 10 else f"{full(p, depth + 1)}:{a['name']}"
    return {i: full(a) for i, a in accts.items()}


def resolve_account(conn, book_id, ref) -> dict:
    u = _uuid(ref)
    if u:
        row = audit.one(conn, "select * from account where id = %s and book_id = %s", (u, book_id))
    else:
        row = audit.one(conn, "select * from account where book_id = %s and number = %s", (book_id, str(ref)))
        if row is None:
            names = account_names(conn, book_id)
            hit = [i for i, n in names.items() if n.lower() == str(ref).strip().lower()]
            if not hit:   # a leaf name alone, when it is unique
                hit = [i for i, n in names.items() if n.split(":")[-1].lower() == str(ref).strip().lower()]
            if len(hit) > 1:
                raise CommandError(f"More than one account is called {ref!r}. Use its full name or id.")
            row = audit.one(conn, "select * from account where id = %s", (hit[0],)) if hit else None
    if row is None:
        raise CommandError(f"There is no account {ref!r} in this book.")
    return row


def _resolve_named(conn, book_id, table, ref, what, extra=""):
    if ref is None:
        return None
    u = _uuid(ref)
    if u:
        row = audit.one(conn, f"select id, active from {table} where id = %s and book_id = %s", (u, book_id))
    else:
        found = audit.rows(conn, f"select id, active from {table} where book_id = %s and lower(name) = lower(%s){extra}",
                           (book_id, str(ref).strip()))
        if len(found) > 1:
            raise CommandError(f"More than one {what} is called {ref!r}. Use its id.")
        row = found[0] if found else None
    if row is None:
        raise CommandError(f"There is no {what} {ref!r} in this book.")
    return row["id"]


# ---- firm, actors, books

@_tx
def create_firm(conn, name: str) -> uuid.UUID:
    with conn.transaction():
        return conn.execute("insert into firm (name) values (%s) returning id", (name,)).fetchone()[0]


@_tx
def add_actor(conn, firm_id, kind: str, name: str, email: str | None = None) -> uuid.UUID:
    if kind not in ("staff", "agent", "system"):
        raise CommandError("An actor is staff, agent or system.")
    with conn.transaction():
        return conn.execute("insert into actor (firm_id, kind, name, email) values (%s, %s, %s, %s) "
                            "on conflict (firm_id, kind, name) do update set email = coalesce(excluded.email, actor.email) "
                            "returning id", (firm_id, kind, name, email)).fetchone()[0]


ROLES = ("admin", "staff")


@_tx
def set_staff_signin(conn, firm_id, actor_id, name: str, *, email=None, active=None, reset_link=False, role=None, via=None) -> dict:
    """Add a staff member, or change the email they sign in to the hosted app with, or turn them off or
    on. A new or changed email forgets the account linked at their first sign-in, and that or turning them
    off ends their sessions. reset_link forgets the linked account with the email left as it is: for when
    the person's account at the provider was made again, or the app was pointed at another Neon Auth (a
    new branch or project), so the account on file can never come back. Their next sign-in links afresh.
    role is "admin" or "staff": only admins see and change the firm's users. Someone new is staff unless
    role says otherwise, or admin when the firm has no active admin yet. The firm always keeps at least one
    active admin: turning off or demoting the last one is refused.
    Returns {"id", "name", "email", "active", "role", "sessions_ended"}."""
    name = (name or "").strip()
    if not name:
        raise CommandError("Give the staff member's name.")
    if role is not None:
        role = str(role).strip().lower()
        if role not in ROLES:
            raise CommandError("A role is admin or staff.")
    if email is not None:
        email = email.strip().lower()
        if email.count("@") != 1 or " " in email or email.startswith("@") or "." not in email.split("@")[1]:
            raise CommandError(f"{email!r} is not an email address.")
        other = audit.one(conn, "select a.name, f.name as firm from actor a join firm f on f.id = a.firm_id "
                                "where a.kind = 'staff' and lower(a.email) = %s and not (a.firm_id = %s and a.name = %s)", (email, firm_id, name))
        if other:
            raise CommandError(f"{email} is already the sign-in email of {other['name']} ({other['firm']}). An address signs in one person.")
    # Lock the firm's admins first, so two changes at once cannot both remove "the other" admin.
    admins = {r["id"] for r in audit.rows(conn, "select id from actor where firm_id = %s and kind = 'staff' and role = 'admin' and active "
                                                "order by id for update", (firm_id,))}
    before = audit.one(conn, "select id, name, email, active, role, signin_subject from actor where firm_id = %s and kind = 'staff' and name = %s for update",
                       (firm_id, name))
    if before is None:
        if email is None:
            raise CommandError(f"There is no staff member called {name!r}. Give an email to add one.")
        before, row_id = None, add_actor(conn, firm_id, "staff", name, email)
        if role is None and not admins:
            role = "admin"      # a firm with no admin yet: the first person in runs it
    else:
        row_id = before["id"]
    changed = before is not None and ((email is not None and (before["email"] or "").lower() != email)
                                      or (reset_link and before["signin_subject"] is not None))
    conn.execute("update actor set email = coalesce(%s, email), active = coalesce(%s, active), role = coalesce(%s, role) where id = %s",
                 (email, active, role, row_id))
    if changed:
        conn.execute("update actor set signin_issuer = null, signin_subject = null, signin_linked_at = null where id = %s", (row_id,))
    after = audit.one(conn, "select id, name, email, active, role from actor where id = %s", (row_id,))
    if row_id in admins and not (after["active"] and after["role"] == "admin") and len(admins) == 1:
        raise CommandError(f"{name} is the firm's only active admin. Make someone else an admin first.")
    ended = 0
    if changed or not after["active"]:
        ended = conn.execute("delete from staff_session where actor_id = %s and firm_id = %s", (row_id, firm_id)).rowcount
        conn.execute("delete from mfa_device where actor_id = %s and firm_id = %s", (row_id, firm_id))      # remembered computers
        # Connectors they allowed (Claude acting as them) stop too.
        from . import oauth
        oauth.revoke_for_staff(conn, firm_id, row_id, actor_id, "sign-in turned off" if not after["active"] else "sign-in email changed")
    audit.record(conn, firm_id, None, actor_id, "staff.signin_set", "actor", row_id,
                 before=before and {"email": before["email"], "active": before["active"], "role": before["role"],
                                    "linked": before["signin_subject"] is not None},
                 after={"email": after["email"], "active": after["active"], "role": after["role"], "sessions_ended": ended}, via=via)
    return {**after, "sessions_ended": ended}


VIEWS = ("familiar", "better")


@_tx
def set_staff_view(conn, firm_id, actor_id, name: str, *, view=None, offered=None, via=None) -> dict:
    """The view a staff member's screens open in (view: familiar or better), and whether Better is offered to them at
    all (offered). Only the screens differ: the books, the rules and what the person may do are the same in both.
    Better needs to be offered first; taking the offer back puts them in Familiar. The caller has checked who asks:
    a person sets their own view, an admin says who is offered Better.
    Returns {"name", "view", "better_offered"}."""
    name = (name or "").strip()
    if view is None and offered is None:
        raise CommandError("Say which view, or whether Better is offered.")
    if view is not None:
        view = str(view).strip().lower()
        if view not in VIEWS:
            raise CommandError("A view is familiar or better.")
    before = audit.one(conn, "select id, screen_view as view, better_offered from actor "
                             "where firm_id = %s and kind = 'staff' and name = %s for update", (firm_id, name))
    if before is None:
        raise CommandError(f"There is no staff member called {name!r}.")
    row_id = before.pop("id")
    can = before["better_offered"] if offered is None else bool(offered)
    if view == "better" and not can:
        raise CommandError(f"The Better view is not offered to {name}. An admin can offer it on Manage users.")
    after = {"view": (view or before["view"]) if can else "familiar", "better_offered": can}
    if after != before:
        conn.execute("update actor set screen_view = %s, better_offered = %s where id = %s", (after["view"], can, row_id))
        audit.record(conn, firm_id, None, actor_id, "staff.view_set", "actor", row_id, before=before, after=after, via=via)
    return {"name": name, **after}


# ---- the firm's logo (shown in the top left corner of every page)

LOGO_MAX_BYTES = 2 * 1024 * 1024
LOGO_TYPES = {"image/png": "PNG", "image/jpeg": "JPEG", "image/gif": "GIF", "image/webp": "WebP"}


def logo_type(data: bytes) -> str | None:
    """The image type of a file, read from its first bytes (not from its name), or None when it is none of
    LOGO_TYPES. SVG is left out on purpose: it can carry script."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _logo_bytes(data_base64) -> bytes:
    text = (data_base64 or "").strip()
    if text.startswith("data:"):            # a data: URL, as a browser reads a file
        text = text.partition(",")[2]
    try:
        data = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        raise CommandError("The logo must be sent as base64.") from None
    if not data:
        raise CommandError("Pick an image file for the logo.")
    if len(data) > LOGO_MAX_BYTES:
        raise CommandError(f"The logo is {len(data) / 1048576:.2f} MB; it can be {LOGO_MAX_BYTES // 1048576} MB at most.")
    return data


@_tx
def set_firm_logo(conn, firm_id, actor_id, data_base64: str, *, via=None) -> dict:
    """Set the firm's logo, shown in the top left corner of every page. data_base64: the image file's bytes in
    base64 (a data: URL is taken too). PNG, JPEG, GIF or WebP, 2 MB at most; a square logo looks best.
    Replaces the logo there was. Returns {"content_type", "size", "replaced"}."""
    data = _logo_bytes(data_base64)
    kind = logo_type(data)
    if kind is None:
        raise CommandError("The logo must be a PNG, JPEG, GIF or WebP image.")
    old = audit.one(conn, "select content_type, octet_length(data) as size from firm_logo where firm_id = %s for update", (firm_id,))
    conn.execute("insert into firm_logo (firm_id, content_type, data, updated_by) values (%s, %s, %s, %s) "
                 "on conflict (firm_id) do update set content_type = excluded.content_type, data = excluded.data, "
                 "updated_by = excluded.updated_by, updated_at = now()", (firm_id, kind, data, actor_id))
    after = {"content_type": kind, "size": len(data)}
    audit.record(conn, firm_id, None, actor_id, "firm_logo.set", "firm", firm_id, before=old, after=after, via=via)
    return {**after, "replaced": old is not None}


@_tx
def remove_firm_logo(conn, firm_id, actor_id, *, via=None) -> dict:
    """Take the firm's logo away: the top left corner shows the firm's first letter again. Returns {"removed"}:
    false when there was no logo."""
    old = audit.one(conn, "delete from firm_logo where firm_id = %s returning content_type, octet_length(data) as size", (firm_id,))
    if old is not None:
        audit.record(conn, firm_id, None, actor_id, "firm_logo.remove", "firm", firm_id, before=old, via=via)
    return {"removed": old is not None}


@_tx
def create_book(conn, firm_id, actor_id, name: str, *, legal_name=None, fiscal_year_start_month: int = 1,
                pm_client_id=None, source=None, via=None) -> uuid.UUID:
    """A new, empty book with its Retained Earnings account."""
    if not name or not name.strip():
        raise CommandError("A book needs a name.")
    if not isinstance(fiscal_year_start_month, int) or not 1 <= fiscal_year_start_month <= 12:
        raise CommandError("The fiscal year starts in a month from 1 to 12.")
    with conn.transaction():
        if conn.execute("select 1 from book where firm_id = %s and name = %s", (firm_id, name.strip())).fetchone():
            raise CommandError(f"There is already a book called {name.strip()!r}.")
        book_id = conn.execute(
            "insert into book (firm_id, name, legal_name, fiscal_year_start_month, pm_client_id, source) "
            "values (%s, %s, %s, %s, %s, %s) returning id",
            (firm_id, name.strip(), legal_name, fiscal_year_start_month, _uuid(pm_client_id), source)).fetchone()[0]
        conn.execute("insert into entry_sequence (book_id) values (%s)", (book_id,))
        conn.execute("insert into account (book_id, name, type, detail_type, retained_earnings) "
                     "values (%s, 'Retained Earnings', 'Equity', 'RetainedEarnings', true)", (book_id,))
        audit.record(conn, firm_id, book_id, actor_id, "create", "book", book_id,
                     after={"name": name.strip(), "legal_name": legal_name, "fiscal_year_start_month": fiscal_year_start_month,
                            "source": source}, via=via)
    return book_id


@_tx
def close_books(conn, firm_id, book_id, actor_id, through, *, reason: str | None = None, via=None) -> None:
    """Close the books through a date: nothing on or before it can be posted or voided after this.
    Moving the date earlier reopens a period and needs a reason. None reopens everything."""
    b = book(conn, firm_id, book_id, lock=True)
    new = None if through is None else _date(through, "close date")
    old = b["closed_through"]
    if (old is not None and (new is None or new < old)) and not (reason and reason.strip()):
        raise CommandError(f"The books are closed through {old}. Reopening needs a reason.")
    with conn.transaction():
        conn.execute("update book set closed_through = %s where id = %s", (new, b["id"]))
        audit.record(conn, firm_id, b["id"], actor_id, "close" if new and (old is None or new >= old) else "reopen",
                     "book", b["id"], before={"closed_through": old}, after={"closed_through": new, "reason": reason}, via=via)


# ---- chart of accounts, classes, contacts

ACCOUNT_FIELDS = ("name", "number", "type", "detail_type", "tax_line", "description", "active", "parent_id")


@_tx
def add_account(conn, firm_id, book_id, actor_id, name: str, type: str, *, number=None, parent=None, detail_type=None,
                tax_line=None, description=None, source_ref=None, via=None) -> uuid.UUID:
    b = book(conn, firm_id, book_id)
    name = (name or "").strip()
    if not name or ":" in name:
        raise CommandError("An account needs a name without a colon (a colon separates parent and sub-account).")
    if not conn.execute("select 1 from account_type where name = %s", (type,)).fetchone():
        types = [r[0] for r in conn.execute("select name from account_type order by sort")]
        raise CommandError(f"{type!r} is not an account type. Use one of: {', '.join(types)}.")
    parent_id = None
    if parent is not None:
        p = resolve_account(conn, b["id"], parent)
        if p["type"] != type:
            raise CommandError(f"A sub-account has its parent's type; {p['name']!r} is {p['type']}.")
        parent_id = p["id"]
    with conn.transaction():
        if conn.execute("select 1 from account where book_id = %s and parent_id is not distinct from %s and lower(name) = lower(%s)",
                        (b["id"], parent_id, name)).fetchone():
            raise CommandError(f"There is already an account {name!r} there.")
        if number and conn.execute("select 1 from account where book_id = %s and number = %s", (b["id"], str(number))).fetchone():
            raise CommandError(f"Account number {number} is taken.")
        acct_id = conn.execute(
            "insert into account (book_id, parent_id, number, name, type, detail_type, tax_line, description, source_ref) "
            "values (%s, %s, %s, %s, %s, %s, %s, %s, %s) returning id",
            (b["id"], parent_id, None if number is None else str(number), name, type, detail_type, tax_line, description,
             source_ref)).fetchone()[0]
        audit.record(conn, firm_id, b["id"], actor_id, "create", "account", acct_id,
                     after={"name": name, "type": type, "number": number, "parent_id": parent_id, "tax_line": tax_line}, via=via)
    return acct_id


@_tx
def update_account(conn, firm_id, book_id, actor_id, account, *, via=None, **changes) -> None:
    """Rename, renumber, retag (tax_line, detail_type, description), deactivate or reactivate.
    The type changes only while nothing has posted to the account. default_class (a class name or id, or None
    to clear it) is the class a new line on the account takes when it is given none."""
    b = book(conn, firm_id, book_id)
    a = resolve_account(conn, b["id"], account)
    if "default_class" in changes:
        changes["default_class_id"] = _resolve_named(conn, b["id"], "class", changes.pop("default_class") or None, "class")
    bad = set(changes) - {"name", "number", "type", "detail_type", "tax_line", "description", "active", "default_class_id"}
    if bad:
        raise CommandError(f"These cannot be changed on an account: {', '.join(sorted(bad))}.")
    if "name" in changes and (not changes["name"] or ":" in changes["name"]):
        raise CommandError("An account needs a name without a colon.")
    if "type" in changes and changes["type"] != a["type"]:
        if a["retained_earnings"]:
            raise CommandError("Retained Earnings stays an Equity account.")
        if conn.execute("select 1 from line where account_id = %s limit 1", (a["id"],)).fetchone():
            raise CommandError("Entries have posted to this account, so its type cannot change. Make a new account and move them with a journal entry.")
    if changes.get("active") is False:
        if a["retained_earnings"]:
            raise CommandError("Retained Earnings cannot be made inactive.")
        bal = conn.execute("select coalesce(sum(amount_cents), 0) from v_posting where account_id = %s", (a["id"],)).fetchone()[0]
        if bal:
            raise CommandError(f"This account has a balance of {money(bal)}. Move it before making the account inactive.")
    with conn.transaction():
        before = {k: a[k] for k in changes}
        sets = ", ".join(f"{k} = %s" for k in changes)
        try:
            conn.execute(f"update account set {sets} where id = %s", (*changes.values(), a["id"]))
        except Exception as e:  # unique name or number
            raise CommandError(f"That change clashes with another account: {e.diag.message_primary if hasattr(e, 'diag') else e}") from None
        audit.record(conn, firm_id, b["id"], actor_id, "update", "account", a["id"], before=before, after=changes, via=via)


@_tx
def add_class(conn, firm_id, book_id, actor_id, name: str, *, parent=None, source_ref=None, via=None) -> uuid.UUID:
    b = book(conn, firm_id, book_id)
    name = (name or "").strip()
    if not name or ":" in name:
        raise CommandError("A class needs a name without a colon.")
    parent_id = _resolve_named(conn, b["id"], "class", parent, "class")
    with conn.transaction():
        if conn.execute("select 1 from class where book_id = %s and parent_id is not distinct from %s and lower(name) = lower(%s)",
                        (b["id"], parent_id, name)).fetchone():
            raise CommandError(f"There is already a class {name!r}.")
        cid = conn.execute("insert into class (book_id, parent_id, name, source_ref) values (%s, %s, %s, %s) returning id",
                           (b["id"], parent_id, name, source_ref)).fetchone()[0]
        audit.record(conn, firm_id, b["id"], actor_id, "create", "class", cid, after={"name": name, "parent_id": parent_id}, via=via)
    return cid


@_tx
def add_contact(conn, firm_id, book_id, actor_id, name: str, kind: str = "vendor", *, vendor_1099: bool = False,
                email=None, source_ref=None, via=None) -> uuid.UUID:
    b = book(conn, firm_id, book_id)
    name = (name or "").strip()
    if not name:
        raise CommandError("A contact needs a name.")
    if kind not in CONTACT_KINDS:
        raise CommandError(f"A contact is one of: {', '.join(CONTACT_KINDS)}.")
    if vendor_1099 and kind != "vendor":
        raise CommandError("Only a vendor gets a 1099.")
    with conn.transaction():
        if conn.execute("select 1 from contact where book_id = %s and kind = %s and lower(name) = lower(%s)",
                        (b["id"], kind, name)).fetchone():
            raise CommandError(f"There is already a {kind} called {name!r}.")
        cid = conn.execute("insert into contact (book_id, kind, name, vendor_1099, email, source_ref) "
                           "values (%s, %s, %s, %s, %s, %s) returning id",
                           (b["id"], kind, name, vendor_1099, email, source_ref)).fetchone()[0]
        audit.record(conn, firm_id, b["id"], actor_id, "create", "contact", cid,
                     after={"name": name, "kind": kind, "vendor_1099": vendor_1099}, via=via)
    return cid


@_tx
def update_contact(conn, firm_id, book_id, actor_id, contact, *, via=None, **changes) -> None:
    b = book(conn, firm_id, book_id)
    cid = _resolve_named(conn, b["id"], "contact", contact, "contact")
    bad = set(changes) - {"name", "vendor_1099", "email", "active"}
    if bad:
        raise CommandError(f"These cannot be changed on a contact: {', '.join(sorted(bad))}.")
    c = audit.one(conn, "select * from contact where id = %s", (cid,))
    if changes.get("vendor_1099") and c["kind"] != "vendor":
        raise CommandError("Only a vendor gets a 1099.")
    with conn.transaction():
        conn.execute(f"update contact set {', '.join(f'{k} = %s' for k in changes)} where id = %s", (*changes.values(), cid))
        audit.record(conn, firm_id, b["id"], actor_id, "update", "contact", cid, before={k: c[k] for k in changes}, after=changes, via=via)


# ---- entries

def _lines(conn, book_id, lines) -> list[dict]:
    """Check and resolve the lines of an entry. Each line has an account and either debit, credit
    (dollar strings) or amount_cents (signed int, debit positive). A line given no class takes its account's
    default class (imports too: a default only fills a blank)."""
    if not lines or len(lines) < 2:
        raise CommandError("An entry needs two lines or more.")
    out = []
    for n, ln in enumerate(lines, 1):
        if not isinstance(ln, dict) or "account" not in ln:
            raise CommandError(f"Line {n} needs an account.")
        given = [k for k in ("debit", "credit", "amount_cents") if ln.get(k) not in (None, "", 0, "0", "0.00")]
        if len(given) != 1:
            raise CommandError(f"Line {n} needs exactly one of debit, credit or amount_cents.")
        k = given[0]
        if k == "amount_cents":
            if not isinstance(ln[k], int) or isinstance(ln[k], bool):
                raise CommandError(f"Line {n}: amount_cents is a whole number of cents.")
            amt = ln[k]
        else:
            amt = cents(ln[k], f"line {n} {k}")
            if amt < 0:
                raise CommandError(f"Line {n}: a {k} is positive. Use the other column for the opposite side.")
            amt = amt if k == "debit" else -amt
        a = resolve_account(conn, book_id, ln["account"])
        if not a["active"]:
            raise CommandError(f"Line {n}: the account {a['name']!r} is inactive.")
        class_id = _resolve_named(conn, book_id, "class", ln.get("class") or None, "class")
        if class_id is None:
            class_id = a.get("default_class_id")
        out.append({"line_no": n, "account_id": a["id"], "account": a["name"], "amount_cents": amt,
                    "description": ln.get("description"), "class_id": class_id,
                    "contact_id": _resolve_named(conn, book_id, "contact", ln.get("contact"), "contact")})
    total = sum(x["amount_cents"] for x in out)
    if total:
        raise CommandError(f"The entry does not balance: debits are {money(sum(x['amount_cents'] for x in out if x['amount_cents'] > 0))}, "
                           f"credits {money(-sum(x['amount_cents'] for x in out if x['amount_cents'] < 0))}, off by {money(total)}.")
    return out


@_tx
def post_entry(conn, firm_id, book_id, actor_id, txn_date, lines, *, kind="journal", memo=None, doc_number=None,
               contact=None, source=None, dry_run=False, via=None, _replaces=None) -> dict:
    """Post one balanced entry. dry_run checks everything and returns what would post, writing nothing.
    A line with no class takes its account's default class."""
    b = book(conn, firm_id, book_id, protect_period=not dry_run)
    d = _date(txn_date)
    if kind not in KINDS:
        raise CommandError(f"The kind is one of: {', '.join(KINDS)}.")
    if b["closed_through"] and d <= b["closed_through"]:
        raise CommandError(f"The books are closed through {b['closed_through']}; this entry is dated {d}.")
    resolved = _lines(conn, b["id"], lines)
    contact_id = _resolve_named(conn, b["id"], "contact", contact, "contact")
    if source and conn.execute("select 1 from entry where book_id = %s and source = %s and voided_at is null",
                               (b["id"], source)).fetchone():
        raise CommandError(f"An entry from {source!r} is already posted.")
    preview = {"book": b["name"], "txn_date": d, "kind": kind, "memo": memo, "doc_number": doc_number, "source": source,
               "lines": [{k: v for k, v in x.items() if k not in ("account_id",)} for x in resolved],
               "total_debits": money(sum(x["amount_cents"] for x in resolved if x["amount_cents"] > 0))}
    if dry_run:
        return {**preview, "dry_run": True}
    with conn.transaction():
        number = conn.execute("update entry_sequence set next_number = next_number + 1 where book_id = %s returning next_number - 1",
                              (b["id"],)).fetchone()[0]
        entry_id = conn.execute(
            "insert into entry (book_id, number, txn_date, kind, memo, doc_number, contact_id, source, replaces_id, created_by) "
            "values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id",
            (b["id"], number, d, kind, memo, doc_number, contact_id, source, _replaces, actor_id)).fetchone()[0]
        with conn.cursor() as cur:
            cur.executemany("insert into line (entry_id, line_no, account_id, amount_cents, description, contact_id, class_id) "
                            "values (%s, %s, %s, %s, %s, %s, %s)",
                            [(entry_id, x["line_no"], x["account_id"], x["amount_cents"], x["description"], x["contact_id"],
                              x["class_id"]) for x in resolved])
        audit.record(conn, firm_id, b["id"], actor_id, "post", "entry", entry_id,
                     after={**preview, "number": number, "replaces_id": _replaces}, via=via)
    return {**preview, "entry_id": entry_id, "number": number}


@_tx
def void_entry(conn, firm_id, book_id, actor_id, entry_id, reason: str, *, via=None) -> None:
    """Void an entry in an open period. It stays in the register, marked void, and stops posting. Open bank lines
    that were suggested as a match to it get a new suggestion."""
    from . import bank      # bank builds on this module
    _void(conn, firm_id, book_id, actor_id, entry_id, reason, via=via)
    bank.drop_void_matches(conn, firm_id, book_id)


def _void(conn, firm_id, book_id, actor_id, entry_id, reason: str, *, via=None) -> None:
    b = book(conn, firm_id, book_id, protect_period=True)
    if not reason or not reason.strip():
        raise CommandError("Voiding needs a reason.")
    e = audit.one(conn, "select * from entry where id = %s and book_id = %s for update", (_uuid(entry_id), b["id"])) if _uuid(entry_id) else None
    if e is None:
        raise CommandError("That entry does not exist in this book.")
    if e["voided_at"]:
        raise CommandError(f"Entry {e['number']} is already void.")
    if b["closed_through"] and e["txn_date"] <= b["closed_through"]:
        raise CommandError(f"The books are closed through {b['closed_through']}; entry {e['number']} is dated {e['txn_date']}. "
                           "Post a correcting entry in the open period instead.")
    with conn.transaction():
        conn.execute("update entry set voided_at = now(), voided_by = %s, void_reason = %s where id = %s", (actor_id, reason.strip(), e["id"]))
        audit.record(conn, firm_id, b["id"], actor_id, "void", "entry", e["id"], before={"number": e["number"]},
                     after={"reason": reason.strip()}, via=via)


@_tx
def replace_entry(conn, firm_id, book_id, actor_id, entry_id, txn_date, lines, *, reason: str, dry_run=False, via=None, **fields) -> dict:
    """Edit an entry: void it and post the corrected one in its place, linked to it."""
    b = book(conn, firm_id, book_id)
    old = audit.one(conn, "select * from entry where id = %s and book_id = %s", (_uuid(entry_id), b["id"])) if _uuid(entry_id) else None
    if old is None:
        raise CommandError("That entry does not exist in this book.")
    fields.setdefault("kind", old["kind"])
    if dry_run:
        return post_entry(conn, firm_id, book_id, actor_id, txn_date, lines, dry_run=True, via=via, **fields)
    from . import bank      # bank builds on this module
    with conn.transaction():
        _void(conn, firm_id, book_id, actor_id, old["id"], reason, via=via)
        new = post_entry(conn, firm_id, book_id, actor_id, txn_date, lines, via=via, _replaces=old["id"], **fields)
        bank.drop_void_matches(conn, firm_id, book_id)      # now that the new entry can be suggested instead
        return new


# ---- providers (classes) on posted lines

def default_class_suggestions(conn, book_id) -> list[dict]:
    """Income and expense accounts with no default class whose own name ends in one class's name: "AUTO - ADAMS",
    "Provider Fees:BAKER", "Dues (CARR)". Only offered, never set: accept_default_classes sets them."""
    import re
    classes = audit.rows(conn, "select id, name from class where book_id = %s and active", (book_id,))
    names = account_names(conn, book_id)
    rows = audit.rows(conn, "select a.id, a.name from account a join account_type t on t.name = a.type "
                            "where a.book_id = %s and a.active and t.statement = 'PL' and a.default_class_id is null", (book_id,))
    out = []
    for a in rows:
        hits = [c for c in classes if re.search(rf"(^|[\s\-–(/,])\(?{re.escape(c['name'])}\)?\s*$", a["name"], re.I)]
        if len(hits) == 1:
            out.append({"account_id": a["id"], "account": names[a["id"]], "class_id": hits[0]["id"], "class": hits[0]["name"]})
    out.sort(key=lambda r: r["account"].lower())
    return out


@_tx
def accept_default_classes(conn, firm_id, book_id, actor_id, accounts=None, *, via=None) -> list[dict]:
    """Set the default class of the accounts default_class_suggestions names: all of them, or only those in
    accounts (ids or full names). Returns what was set."""
    b = book(conn, firm_id, book_id)
    found = default_class_suggestions(conn, b["id"])
    if accounts is not None:
        wanted = {str(x).strip().lower() for x in accounts}
        found = [s for s in found if str(s["account_id"]) in wanted or s["account"].lower() in wanted]
    if not found:
        raise CommandError("No account is waiting for a suggested default class.")
    for s in found:
        update_account(conn, firm_id, b["id"], actor_id, s["account_id"], default_class=s["class_id"], via=via)
    return found


@_tx
def reclassify_lines(conn, firm_id, book_id, actor_id, class_, *, account=None, start=None, end=None, current="none",
                     line_ids=None, subaccounts=True, via=None) -> dict:
    """Set the class (provider) on posted lines, in place. A class is a reporting tag: the line's account, amount
    and everything else stay as they are, and each entry changed leaves an audit row with its lines' classes before.

    Pick the lines by account (with its sub-accounts unless subaccounts is False) and an optional date range, or
    by line_ids. current says which of them change: "none" (lines with no class, the default), "any", or a class
    name. class_ None clears the class. Void entries and lines dated in a closed period are left out and counted.
    Returns the lines changed per account, with their total."""
    b = book(conn, firm_id, book_id, protect_period=True)
    if account is None and not line_ids:
        raise CommandError("Say which lines: an account (and dates), or line ids.")
    new_class = _resolve_named(conn, b["id"], "class", class_ or None, "class")
    sql = ("select l.id, l.entry_id, l.line_no, l.account_id, l.amount_cents, l.class_id, e.txn_date, e.voided_at "
           "from line l join entry e on e.id = l.entry_id where e.book_id = %s")
    params = [b["id"]]
    if account is not None:
        a = resolve_account(conn, b["id"], account)
        ids = [a["id"]]
        if subaccounts:
            ids = [r["id"] for r in audit.rows(conn,
                   "with recursive t as (select id from account where id = %s union all "
                   "select a.id from account a join t on a.parent_id = t.id) select id from t", (a["id"],))]
        sql += " and l.account_id = any(%s)"
        params.append(ids)
    if line_ids:
        wanted = [_uuid(x) for x in line_ids]
        if None in wanted:
            raise CommandError("A line id is not an id.")
        sql += " and l.id = any(%s)"
        params.append(wanted)
    if start:
        sql += " and e.txn_date >= %s"
        params.append(_date(start, "start"))
    if end:
        sql += " and e.txn_date <= %s"
        params.append(_date(end, "end"))
    if current == "none":
        sql += " and l.class_id is null"
    elif current != "any":
        sql += " and l.class_id = %s"
        params.append(_resolve_named(conn, b["id"], "class", current, "class"))
    found = audit.rows(conn, sql + " order by e.txn_date, l.entry_id, l.line_no for update of l", params)
    closed = b["closed_through"]
    void, shut, same, todo = [], [], [], []
    for r in found:
        (void if r["voided_at"] else shut if closed and r["txn_date"] <= closed
         else same if r["class_id"] == new_class else todo).append(r)
    names = account_names(conn, b["id"])
    per = {}
    for r in todo:
        p = per.setdefault(r["account_id"], {"account": names[r["account_id"]], "lines": 0, "amount_cents": 0})
        p["lines"] += 1
        p["amount_cents"] += r["amount_cents"]
    by_entry = {}
    for r in todo:
        by_entry.setdefault(r["entry_id"], []).append(r)
    with conn.transaction():
        for entry_id, rows in by_entry.items():
            conn.execute("update line set class_id = %s where id = any(%s)", (new_class, [r["id"] for r in rows]))
            audit.record(conn, firm_id, b["id"], actor_id, "reclassify", "entry", entry_id,
                         before={"lines": {str(r["line_no"]): r["class_id"] for r in rows}},
                         after={"class_id": new_class, "lines": [r["line_no"] for r in rows]}, via=via)
    cls = audit.one(conn, "select name from class where id = %s", (new_class,)) if new_class else None
    return {"class": cls["name"] if cls else None, "lines_changed": len(todo), "entries_changed": len(by_entry),
            "by_account": sorted(per.values(), key=lambda p: p["account"].lower()),
            "skipped_closed_period": len(shut), "skipped_void": len(void), "already_that_class": len(same),
            "closed_through": closed}
