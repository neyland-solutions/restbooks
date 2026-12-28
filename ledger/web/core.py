"""What every web API module shares: the site (connection, firm, staff actor), the per-request call object,
the route decorators, and the JSON and error handling.

An endpoint is a plain function taking one Call and returning something JSON can hold (or a Response):

    from ..core import get, post
    routes = []

    @get(routes, "/api/books/{book}/classes")
    def classes(c):
        return queries.list_classes(c.conn, c.firm_id, c.book_id)

    @post(routes, "/api/books/{book}/classes")
    def add_class(c):
        return c.write(cmd.add_class, c.need("name"), parent=c.text("parent"))

Rules (the same ones ledger/server.py follows):
- Call the ledger functions the agent tools call (queries, reports, commands, bank, recon, package). No SQL here.
- Every write goes through c.write, which records the staff actor, passes via="web", and honours dry_run
  (true unless the body says false): a dry run does the whole write and rolls it back.
- A refused write (CommandError, or a database rule) comes back as 400 {"error": "..."}.
- The firm's users (api/staff.py) are for admins only: c.need_admin() first.
"""
import contextlib
import datetime
import decimal
import functools
import json
import os
import secrets
import sys
import threading
import traceback
import uuid

import psycopg
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .. import commands as cmd, db, mfa, queries
from ..errors import CommandError, NeedsCode


class Forbidden(CommandError):
    """Refused because of who is asking, not what they sent: 403."""


class Site:
    """One per running app. Local: the database connection, who we act as, and the write token. Hosted
    (sign-in on): none of those. Each request brings its own from its session (see Call and auth.Hosted),
    and nothing is asked of the database when the app starts."""

    def __init__(self, conn=None, firm=None, staff=None, hosted: bool = False):
        self.hosted = hosted
        if hosted:
            self.conn = self.firm_id = self.firm_name = self.staff = self.actor_id = self.token = None
            self.lock = contextlib.nullcontext()    # a connection per request, so requests do not wait for each other
            self.data_home = "hosted database"
            return
        self.conn = conn or db.connect()
        self.lock = threading.RLock()   # one connection, so one request at a time talks to it
        name = firm or os.environ.get("LEDGER_FIRM")
        # the same lookup ledger/server.py does: the named firm, or the only one
        rows = self.conn.execute("select id, name from firm where (%s::text is null or name = %s)", (name, name)).fetchall()
        if len(rows) != 1:
            names = ", ".join(r[0] for r in self.conn.execute("select name from firm order by name"))
            raise CommandError(f"There is no firm called {name!r}." if name and not rows
                               else f"Set LEDGER_FIRM to one of: {names}." if names
                               else "This database has no firm yet. For a demo: python -m ledger demo.")
        self.firm_id, self.firm_name = rows[0]
        self.staff = staff or os.environ.get("LEDGER_STAFF") or "Staff"
        self.actor_id = cmd.add_actor(self.conn, self.firm_id, "staff", self.staff)
        # Local is the owner's own machine: whoever the screens act as is an admin, so a firm with no admin yet gets
        # this one (the firm must always have one; see commands.set_staff_signin).
        with self.conn.transaction():
            self.conn.execute("update actor set role = 'admin' where id = %s and not exists (select 1 from actor "
                              "where firm_id = %s and kind = 'staff' and role = 'admin' and active)", (self.actor_id, self.firm_id))
        self.token = secrets.token_urlsafe(32)   # per process; a write must send it back (see app.LocalOnly)
        self.data_home = "hosted database" if os.environ.get("LEDGER_DATABASE_URL") else db.dev_home().name


class Call:
    """One request: where it came from and what it asked for."""

    def __init__(self, site: Site, request, body: dict):
        self.site, self.request, self.body = site, request, body
        self.q = dict(request.query_params)
        self.path = request.path_params
        # Hosted: the signed-in session's connection, firm and staff actor, put there by auth.Hosted for this
        # request only. Local: the site's.
        who = request.scope.get("ledger") if site.hosted else None
        if site.hosted and who is None:
            raise RuntimeError("A hosted request reached the API without a session.")   # the guard lets none through
        self.conn, self.firm_id, self.actor_id = (who["conn"], who["firm_id"], who["actor_id"]) if who else (site.conn, site.firm_id, site.actor_id)
        self.firm_name, self.staff, self.token = (who["firm_name"], who["staff"], who["token"]) if who else (site.firm_name, site.staff, site.token)
        # admin or staff. Local runs are the owner's own machine: admin.
        self.role = who["role"] if who else "admin"
        # Hosted: when this session entered an authenticator code (None: it has not), and where the firm needs one.
        self.mfa_at, self.mfa_policy = (who["mfa_at"], who["mfa_policy"]) if who else (None, None)
        self.mfa_on = bool(who and (who["mfa_at"] or who["remembered"]))      # two-step sign-in is on for the person

    @property
    def admin(self) -> bool:
        return self.role == "admin"

    def need_admin(self):
        """Refuse unless the person is an admin (the firm's users are theirs alone to see and change)."""
        if not self.admin:
            raise Forbidden("Only an admin can see or change the firm's users. Ask an admin.")

    def need_code(self, why: str):
        """Refuse a hosted session that entered no authenticator code. Local runs have no sign-in, so none is asked."""
        if self.site.hosted and self.mfa_at is None:
            if not mfa.offered():
                raise CommandError(f"{why} needs two-step sign-in. {mfa.NO_KEY}")
            raise NeedsCode(f"{why} needs a code from your authenticator app first.")

    @functools.cached_property
    def book(self) -> dict:
        """The book named in the path ({book}: its id, or a unique part of its name)."""
        return queries.find_book(self.conn, self.firm_id, self.path["book"])

    @property
    def book_id(self):
        return self.book["id"]

    # ---- reading what was sent (query string on a GET, JSON body on a POST)

    def _sent(self, name):
        return self.body.get(name) if name in self.body else self.q.get(name)

    def text(self, name, default=None):
        """A trimmed string, or default when it is missing or empty."""
        v = self._sent(name)
        v = v.strip() if isinstance(v, str) else v
        return default if v is None or v == "" else v

    def need(self, name):
        v = self.text(name)
        if v is None:
            raise CommandError(f"{name} is needed.")
        return v

    def flag(self, name, default=False) -> bool:
        v = self._sent(name)
        if v is None or v == "":
            return default
        return v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on")

    def number(self, name, default=None, kind=int):
        v = self.text(name)
        if v is None:
            return default
        try:
            return kind(v)
        except (TypeError, ValueError):
            raise CommandError(f"{name} must be a number, not {v!r}.") from None

    # ---- writing

    def write(self, fn, *args, **kwargs) -> dict:
        """Run a book-level command, fn(conn, firm_id, book_id, actor_id, *args, via="web", **kwargs), as the staff
        actor. With dry_run (the default) it runs in full and rolls back: {"dry_run": true, "saved": false,
        "would_return": ...}. Otherwise {"saved": true, "result": ...}. Same shape as the agent tools."""
        dry_run = self.flag("dry_run", True)
        if not dry_run:
            return {"saved": True, "result": fn(self.conn, self.firm_id, self.book_id, self.actor_id, *args, via="web", **kwargs)}
        with self.conn.transaction() as tx:
            out = fn(self.conn, self.firm_id, self.book_id, self.actor_id, *args, via="web", **kwargs)
            raise psycopg.Rollback(tx)
        return {"dry_run": True, "saved": False, "would_return": out}

    def firm_write(self, fn, *args, **kwargs) -> dict:
        """The same for a firm-level command (one with no book yet, such as adding a client's book):
        fn(conn, firm_id, actor_id, *args, via="web", **kwargs). Dry run unless the body says dry_run false."""
        dry_run = self.flag("dry_run", True)
        if not dry_run:
            return {"saved": True, "result": fn(self.conn, self.firm_id, self.actor_id, *args, via="web", **kwargs)}
        with self.conn.transaction() as tx:
            out = fn(self.conn, self.firm_id, self.actor_id, *args, via="web", **kwargs)
            raise psycopg.Rollback(tx)
        return {"dry_run": True, "saved": False, "would_return": out}


def plain(v):
    """Results as JSON: ids and dates as strings, cents stay ints (as ledger/server.py does)."""
    if isinstance(v, dict):
        return {str(k): plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [plain(x) for x in v]
    if isinstance(v, (uuid.UUID, datetime.date, datetime.datetime)):
        return str(v)
    if isinstance(v, decimal.Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    return v


def error(message: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def _run(site: Site, fn, call: Call):
    with site.lock:
        try:
            out = fn(call)
            return out if isinstance(out, Response) else JSONResponse(plain(out))
        except Forbidden as e:
            return error(str(e), 403)
        except NeedsCode as e:                       # the page sends the person to /mfa and back (static/api.js)
            return JSONResponse({"error": str(e), "mfa_needed": True}, status_code=403)
        except CommandError as e:
            return error(str(e))
        except psycopg.errors.RaiseException as e:   # a database rule (balance, closed period, frozen lines)
            return error(e.diag.message_primary or str(e))
        except Exception as e:                       # a bug or a lost database: say so, keep the detail in the console
            traceback.print_exc(file=sys.stderr)
            return error(f"Something went wrong ({type(e).__name__}). The console has the details.", 500)


def _endpoint(fn):
    async def endpoint(request):
        body = {}
        if request.method == "POST":
            raw = await request.body()
            if raw:
                try:
                    body = json.loads(raw)
                except ValueError:
                    return error("The request body is not JSON.")
                if not isinstance(body, dict):
                    return error("The request body must be a JSON object.")
        site = request.app.state.site
        return await run_in_threadpool(_run, site, fn, Call(site, request, body))
    return endpoint


def _add(routes: list, method: str, path: str):
    def deco(fn):
        routes.append(Route(path, _endpoint(fn), methods=[method], name=f"{fn.__module__.rsplit('.', 1)[-1]}.{fn.__name__}"))
        return fn
    return deco


def get(routes: list, path: str):
    """Register a read: @get(routes, "/api/books/{book}/thing")."""
    return _add(routes, "GET", path)


def post(routes: list, path: str):
    """Register a write (or a read that needs a JSON body): @post(routes, "/api/books/{book}/thing")."""
    return _add(routes, "POST", path)
