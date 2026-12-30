"""Database connection, the hosted web app's connection pool, and migrations.

LEDGER_DATABASE_URL points at a hosted Postgres. Without it, a local Postgres is started from
~/restbooks-dev/pgdata (or ~/qb-clone-dev/pgdata on a machine set up before the rename; override the
folder with LEDGER_DEV_HOME), so client books used for development
stay on this machine and out of the repo.

connect() is a plain connection: the command line, the tool server over stdio and the local web client use
it. The hosted web app (sign-in on, see ledger/web/auth.py) takes one connection per request from pool():
with a hosted database every new connection costs a TLS handshake, so they are reused.

A hosted database may go to sleep when nothing has asked it anything for a few minutes, and the pool lets
it: by default it keeps no connection open against a hosted database, closes the ones nobody used for a
minute, and checks a connection that sat idle before handing it out, so one the database dropped is
replaced and not given to a request. The first checkout after a quiet spell waits for the database to wake
(up to POOL_TIMEOUT).
"""
import contextlib
import logging
import os
import pathlib
import threading
import time

import psycopg
import psycopg.conninfo

SCHEMA = "gl"
ROOT = pathlib.Path(__file__).resolve().parent.parent
# The hosted bundle omits schema/. Keep this list in filename order (checked in tests/test_deploy.py).
# Branches can ship out of order, so a later migration never implies that an earlier one ran.
SCHEMA_REQUIRED = (
    "001_core.sql",
    "002_bank.sql",
    "003_bank_group_match.sql",
    "004_reconciliation.sql",
    "005_signin.sql",
    "006_bank_rule_edit.sql",
    "007_bank_match_many.sql",
    "008_signin_open.sql",
    "009_providers.sql",
    "010_firm_logo.sql",
    "011_oauth.sql",
    "012_firm_logo_2mb.sql",
    "013_roles.sql",
    "014_download_link.sql",
    "015_bank_feed.sql",
    "016_bank_feed_not_shared.sql",
    "017_bank_feed_access_ends.sql",
    "018_mfa.sql",
    "019_period_locks.sql",
    "020_mfa_optional.sql",
    "021_mfa_device.sql",
    "022_better_view.sql",
)
SCHEMA_EXPECTED = SCHEMA_REQUIRED[-1]  # version label for the copy-book audit record
POOL_TIMEOUT = 30        # seconds a request waits for a free connection before it fails
CHECK_IDLE_SECONDS = 30  # a pooled connection unused for longer than this is pinged before it is handed out
CONNECT_TIMEOUT = 15     # seconds one attempt to connect may take; the pool tries again until POOL_TIMEOUT is up
_server = None
_pool = None
_pool_lock = threading.Lock()
_schema_ok = False       # the pooled database has all required migrations (see checkout)
_activity = 0            # how many times a request took a connection; see activity()


SCHEMA_BEHIND = ("The database is behind this version of the app. Nothing was done. "
                 "Ask the operator to run python -m ledger migrate on this database, then try again.")


class SchemaBehind(RuntimeError):
    """The hosted database lacks a schema change this code needs. The hosted app answers 503 with the message."""


def home_folder(name: str, old: str) -> pathlib.Path:
    """~/<name>, or ~/<old> (the folder's name from before the product was called RestBooks) when only
    that one exists, so a machine set up under the old name keeps finding its data."""
    new, before = pathlib.Path.home() / name, pathlib.Path.home() / old
    return before if before.exists() and not new.exists() else new


def dev_home() -> pathlib.Path:
    return pathlib.Path(os.environ.get("LEDGER_DEV_HOME") or home_folder("restbooks-dev", "qb-clone-dev"))


def hosted(env=None) -> bool:
    """True when LEDGER_DATABASE_URL names a hosted database; False for the local dev database."""
    return bool((os.environ if env is None else env).get("LEDGER_DATABASE_URL"))


def serverless(env=None) -> bool:
    """True on a host that runs the app as a function (Vercel sets VERCEL): copies come and go, several
    can run at once, and one may be frozen between requests."""
    return bool((os.environ if env is None else env).get("VERCEL"))


def url() -> str:
    global _server
    if os.environ.get("LEDGER_DATABASE_URL"):
        return os.environ["LEDGER_DATABASE_URL"]
    if _server is None:
        import pgserver   # local only; a host never imports it
        data = dev_home() / "pgdata"
        data.mkdir(parents=True, exist_ok=True)
        _server = pgserver.get_server(data)
    return _server.get_uri()


def check_url(value: str) -> None:
    """Raise ValueError when value is not a Postgres connection address. The message never holds the value:
    an error that quotes it would put a password into a host's logs."""
    if not value.startswith(("postgresql://", "postgres://")):
        raise ValueError("LEDGER_DATABASE_URL is not a connection address: it must be the whole string, starting postgresql://")
    try:
        psycopg.conninfo.conninfo_to_dict(value)
    except psycopg.Error:
        raise ValueError("LEDGER_DATABASE_URL is not a valid connection address (its text is not shown).") from None


class _Redact(logging.Filter):
    """Keeps the database address and its password out of the pool's log lines (psycopg quotes them in
    some connection errors)."""

    def __init__(self, where: str):
        super().__init__()
        secret = psycopg.conninfo.conninfo_to_dict(where).get("password") if where.startswith(("postgresql://", "postgres://")) else None
        self.hide = [x for x in (where, secret) if x]

    def filter(self, record):
        text = record.getMessage()
        if any(h in text for h in self.hide):
            for h in self.hide:
                text = text.replace(h, "[hidden]")
            record.msg, record.args = text, ()
        return True


def connect() -> psycopg.Connection:
    """Autocommit: each command opens its own transaction (commands.py), so a write either commits
    whole when the command ends or not at all."""
    conn = psycopg.connect(url(), autocommit=True)
    conn.execute(f"create schema if not exists {SCHEMA}")
    conn.execute(f"set search_path = {SCHEMA}, public")
    return conn


# ---- the pool (the hosted web app only)

def _size(env, name: str, default: int, least: int) -> int:
    try:
        value = int(env.get(name) or default)
    except ValueError:
        value = least - 1
    if value < least:
        raise ValueError(f"{name} must be a whole number, {least} or more.")
    return value


def pool_sizes(env=None) -> tuple[int, int]:
    """(connections kept open, most connections), from LEDGER_DB_POOL_MIN and LEDGER_DB_POOL_MAX. Kept open
    defaults to 0 with a hosted database, so it can go to sleep, and to 1 with the local one. Raises
    ValueError, with a message for the operator, when either is not a sensible number."""
    env = os.environ if env is None else env
    most = _size(env, "LEDGER_DB_POOL_MAX", 5, 1)
    return min(_size(env, "LEDGER_DB_POOL_MIN", 0 if hosted(env) else 1, 0), most), most


def pool_idle(env=None) -> int:
    """Seconds a pooled connection above the kept-open number may sit unused before it is closed, from
    LEDGER_DB_POOL_IDLE_SECONDS. Defaults to 60 with a hosted database and 600 with the local one."""
    env = os.environ if env is None else env
    return _size(env, "LEDGER_DB_POOL_IDLE_SECONDS", 60 if hosted(env) else 600, 1)


def _clean(conn) -> None:
    """Put a connection in the one state every checkout starts from: no open transaction, every session
    setting back at its default, the schema on the search path, and autocommit on (each command opens its
    own transaction, as with connect()). Runs when a connection is made and every time one goes back to the
    pool, so nothing a request set can reach the next one. The pool throws the connection away if this fails."""
    conn.autocommit = True
    conn.execute(f"reset all; set search_path = {SCHEMA}, public")
    conn.ledger_used_at = time.monotonic()


def _check(conn) -> None:
    """Health check at checkout. A connection used in the last few seconds is taken as alive; one that sat
    idle is pinged first, and the pool replaces it if the ping fails (a hosted database drops idle
    connections). As a function the process can be frozen between requests, and its clock with it, so
    there every checkout pings."""
    import psycopg_pool
    if serverless() or time.monotonic() - getattr(conn, "ledger_used_at", 0) > CHECK_IDLE_SECONDS:
        psycopg_pool.ConnectionPool.check_connection(conn)


def _connect_args(conninfo: str) -> dict:
    """A limit on one connection attempt, unless the address sets its own. A sleeping database takes a few
    seconds to answer; an attempt that hangs is given up and the pool tries again."""
    try:
        given = psycopg.conninfo.conninfo_to_dict(conninfo)
    except psycopg.Error:
        given = {}
    return {} if given.get("connect_timeout") else {"connect_timeout": CONNECT_TIMEOUT}


def pool():
    """The hosted web app's connections: small, bounded, opened on first use. The schema is not created
    here: a hosted database is migrated from the owner's machine before the app is deployed."""
    global _pool
    import psycopg_pool   # a hosted dependency; the local command line and the stdio server never get here
    with _pool_lock:
        if _pool is None or _pool.closed:
            least, most = pool_sizes()
            where = url()
            for f in list(logging.getLogger("psycopg.pool").filters):
                if isinstance(f, _Redact):
                    logging.getLogger("psycopg.pool").removeFilter(f)
            logging.getLogger("psycopg.pool").addFilter(_Redact(where))
            # Opened without waiting for a connection: with a sleeping database and none kept open,
            # starting the pool is not what wakes it.
            _pool = psycopg_pool.ConnectionPool(where, min_size=least, max_size=most, timeout=POOL_TIMEOUT, open=False,
                                                max_idle=pool_idle(), kwargs=_connect_args(where),
                                                configure=_clean, reset=_clean, check=_check, name="ledger")
            _pool.open()
        return _pool


def close_pool() -> None:
    """Close every pooled connection. The next use opens a new pool (and checks the schema again)."""
    global _pool, _schema_ok
    _schema_ok = False
    with _pool_lock:
        if _pool is not None:
            _pool.close()
            _pool = None


def activity() -> int:
    """How many times a request has taken a connection since the process started. Kept in memory: the
    tests read it to show that a refused request asked the database nothing."""
    return _activity


def checkout() -> psycopg.Connection:
    """A connection from the pool, clean (see _clean), for one request. Give it back with checkin(). One
    the database dropped is replaced first, and this call waits for it (up to POOL_TIMEOUT)."""
    global _activity
    _activity += 1      # only ever compared for "has it moved", so a lost update between threads does no harm
    global _schema_ok
    held = pool()
    conn = held.getconn()
    conn.ledger_pool = held
    if not _schema_ok:      # once per process: a deploy whose schema changes did not run serves nothing
        try:
            _schema_ok = schema_current(conn)
        except BaseException:
            checkin(conn)
            raise
        if not _schema_ok:
            checkin(conn)
            raise SchemaBehind(SCHEMA_BEHIND)
    return conn


def checkin(conn) -> None:
    """Give a connection back. Anything left open is rolled back, then the pool cleans it."""
    with contextlib.suppress(psycopg.Error):
        conn.rollback()
    conn.ledger_pool.putconn(conn)


@contextlib.contextmanager
def pooled():
    """A pooled connection for one block."""
    conn = checkout()
    try:
        yield conn
    finally:
        checkin(conn)


def missing_migrations(conn) -> list[str]:
    """Required files absent from this database. Extra migrations are fine during a rolling upgrade."""
    if conn.execute(f"select to_regclass('{SCHEMA}.schema_migration')").fetchone()[0] is None:
        return list(SCHEMA_REQUIRED)
    applied = {row[0] for row in conn.execute(f"select name from {SCHEMA}.schema_migration")}
    return [name for name in SCHEMA_REQUIRED if name not in applied]


def schema_current(conn) -> bool:
    """Every migration required by this release has been applied."""
    return not missing_migrations(conn)


def migrate(conn, reset: bool = False) -> list[str]:
    """Apply schema/*.sql in name order, once each, all in one transaction. reset drops everything first."""
    with conn.transaction():
        return _migrate(conn, reset)


def _migrate(conn, reset):
    if reset:
        conn.execute(f"drop schema if exists {SCHEMA} cascade")
        conn.execute(f"create schema {SCHEMA}")
        conn.execute(f"set search_path = {SCHEMA}, public")
    conn.execute("create table if not exists schema_migration (name text primary key, applied_at timestamptz not null default now())")
    done = {r[0] for r in conn.execute("select name from schema_migration")}
    applied = []
    for f in sorted((ROOT / "schema").glob("*.sql")):
        if f.name in done:
            continue
        conn.execute(f.read_text(encoding="utf-8"))
        conn.execute("insert into schema_migration (name) values (%s)", (f.name,))
        applied.append(f.name)
    return applied
