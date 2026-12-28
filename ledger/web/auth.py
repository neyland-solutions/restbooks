"""Hosting: the settings, the check every hosted request passes, and the routes /login, /auth/neon,
/logout and /internal/upkeep. Ported from practice management (pm/web/auth.py), Neon Auth mode only.

Two modes, decided once at start-up from the environment (Settings.from_env):

- Local (no LEDGER_DATABASE_URL, no sign-in settings): the app as it has always been. 127.0.0.1 only, the
  per-process write token, one staff actor from LEDGER_STAFF. Nothing in this module runs (app.LocalOnly
  is the guard).
- Hosted (LEDGER_NEON_AUTH_URL and LEDGER_BASE_URL set, or email codes or OpenID Connect): the sign-in page has "Sign in with Google" and a
  code sent by email. Neon's client in the browser does the trip to Google, or has the code sent and
  checked, then hands this server one short-lived token at /auth/neon. Whoever
  signs in, by any of these ways, enters a code from their authenticator app if they turned
  two-step sign-in on or the firm asks it of everyone (mfa_http.py), and only then does the session count. Every page and /api route needs such a session, and the firm and
  staff actor of a request are the session's.

Anything in between refuses to start: a hosted database (LEDGER_DATABASE_URL) without sign-in, sign-in only
partly set, a LEDGER_MFA_KEY that is no key, an address that is not https, running as a function without a database address.

A signed-in request uses one database connection: Hosted takes it from the pool to check the session, the
endpoint uses the same one (core.Call), and Hosted gives it back when the response is done.

The provider side is in neonauth.py; sessions, staff matching and the rate limit's counters are in
ledger/signin.py.
"""
import dataclasses
import hmac
import html
import ipaddress
import json
import logging
import os
import pathlib
import secrets
from urllib.parse import urlencode, urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.routing import Route

from .. import db, feeds, mfa, signin, upkeep
from ..errors import CommandError
from . import mail, neonauth
from . import oidc as oidc_mod

HERE = pathlib.Path(__file__).resolve().parent
UPKEEP_PATH = "/internal/upkeep"    # the host's scheduler calls this; closed to anyone without CRON_SECRET
MCP_PATH = "/mcp"                   # the agent tool server over HTTP (mcp_http.py): its own bearer token check, never a session
# Connectors (oauth_http.py): what a client reads and posts before it has a token. Programs, not pages: no session, no Origin.
CONNECTOR_PATHS = ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource" + MCP_PATH,
                   "/.well-known/oauth-authorization-server", "/oauth/register", "/oauth/token", "/oauth/revoke")
MACHINE_PATHS = (MCP_PATH, "/oauth/register", "/oauth/token", "/oauth/revoke", feeds.WEBHOOK_PATH)    # posts that come from programs, not from pages
MFA_PATHS = ("/mfa", "/mfa/check", "/mfa/enroll", "/mfa/off", "/mfa/leave")      # the code page (mfa_http.py): all a session that owes a code reaches
OPEN_PATHS = ("/login", *MFA_PATHS, "/auth/neon", "/logout", UPKEEP_PATH, MCP_PATH,      # reachable without a session
              "/auth/email/start", "/auth/email/check", "/auth/oidc/start", "/auth/oidc/callback",
              feeds.WEBHOOK_PATH, *CONNECTOR_PATHS)
OPEN_PREFIXES = ("/static/",        # the sign-in page's script, stylesheet and icon; no book data is under /static
                 "/download/")      # one-time links a tool hands an agent (ledger/downloads.py): the link is the key
NEON_NAMES = ("LEDGER_NEON_AUTH_URL", "LEDGER_BASE_URL")
EMAIL_NAMES = ("LEDGER_SMTP_HOST", "LEDGER_SMTP_FROM", "LEDGER_SMTP_USER", "LEDGER_SMTP_PORT", "LEDGER_SMTP_SECURITY", "LEDGER_EMAIL_CODES_TO_LOG")
OIDC_NAMES = ("LEDGER_OIDC_ISSUER", "LEDGER_OIDC_CLIENT_ID", "LEDGER_OIDC_CLIENT_" + "SECRET", "LEDGER_OIDC_LABEL")
OPEN_HOW = "set up email codes (LEDGER_SMTP_HOST and LEDGER_SMTP_FROM) or OpenID Connect (LEDGER_OIDC_ISSUER, _CLIENT_ID, _CLIENT_SECRET)"
HOW_TO_CONFIGURE = "Set LEDGER_BASE_URL, and " + OPEN_HOW + " or Neon Auth (LEDGER_NEON_AUTH_URL)"

MAX_EXCHANGE_BYTES = 16384          # the most /auth/neon reads: one token and a path
MAX_NOTICE_BYTES = 65536            # the most Plaid's webhook reads
CRON_SECRET_LEAST = 16
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


class ConfigError(RuntimeError):
    """The settings do not allow the server to start."""


def is_loopback(host: str) -> bool:
    if (host or "").lower() == "localhost":
        return True
    try:
        ip = ipaddress.ip_address((host or "").strip("[]"))
    except ValueError:
        return False
    return (getattr(ip, "ipv4_mapped", None) or ip).is_loopback


def _number(env, name: str, default: float, zero: bool = False) -> float:
    try:
        value = float(env.get(name) or default)
    except ValueError:
        value = -1
    if value < 0 or (value == 0 and not zero):
        raise ConfigError(f"{name} must be a number{', zero or more' if zero else ' greater than zero'}.")
    return value


def security_headers(connect_src: str | None = None, referrer: bytes = b"no-referrer") -> list[tuple[bytes, bytes]]:
    """The headers every response carries. connect_src adds one more place a page may call (the sign-in
    page talks to Neon Auth); without it pages reach this site only."""
    connect = f"connect-src 'self' {connect_src}; ".encode() if connect_src else b""
    return [
        (b"content-security-policy", b"default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; " + connect +
                                     b"object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"),
        (b"x-content-type-options", b"nosniff"),
        (b"x-frame-options", b"DENY"),
        (b"referrer-policy", referrer),
    ]


@dataclasses.dataclass(frozen=True)
class Settings:
    neon_auth_url: str | None = None      # LEDGER_NEON_AUTH_URL: the Neon Auth base URL. Public, not a secret.
    base_url: str | None = None           # LEDGER_BASE_URL: the site's own address, no path
    session_hours: float = 12
    idle_minutes: float = 60
    proxy_hops: int = 0                   # LEDGER_PROXY_HOPS: how many proxies of the host stand in front of the app
    cron_secret: str | None = dataclasses.field(default=None, repr=False)   # CRON_SECRET: lets the host's scheduler run the upkeep pass
    serverless: bool = False              # run as a function (Vercel)
    mcp_http: bool = False                # LEDGER_MCP_HTTP=1: the agent tool server answers on /mcp
    # LEDGER_CONNECTOR_HOSTS: where a connector (ledger/oauth.py) may send a person back to after they allow it,
    # comma separated host names; this machine is always allowed (a client running here). Only with mcp_http.
    connector_hosts: tuple = ("claude.ai", "claude.com")
    smtp: "mail.Smtp | None" = None       # LEDGER_SMTP_*: codes go by email through this server
    codes_to_log: bool = False            # LEDGER_EMAIL_CODES_TO_LOG=1: codes go to the server's log (a first try on this machine)
    oidc_issuer: str | None = None        # LEDGER_OIDC_ISSUER: an OpenID Connect provider, like https://accounts.google.com
    oidc_client_id: str | None = None
    oidc_client_key: str | None = dataclasses.field(default=None, repr=False)
    oidc_label: str = "Sign in with single sign-on"     # LEDGER_OIDC_LABEL: the button's words, like "Sign in with Google"

    @classmethod
    def from_env(cls, env=None) -> "Settings":
        """Read the settings, or raise ConfigError saying why the server must not start."""
        env = os.environ if env is None else env
        get = lambda name: (env.get(name) or "").strip() or None
        serverless = db.serverless(env)
        hours, idle = _number(env, "LEDGER_SESSION_HOURS", 12), _number(env, "LEDGER_SESSION_IDLE_MINUTES", 60)
        # On Vercel one proxy (Vercel's) is in front, and it writes the visitor's address in X-Forwarded-For.
        hops = _number(env, "LEDGER_PROXY_HOPS", 1 if serverless else 0, zero=True)
        if hops != int(hops) or hops > 5:
            raise ConfigError("LEDGER_PROXY_HOPS must be a whole number from 0 to 5: how many proxies stand in front of the app.")
        try:
            db.pool_sizes(env)
            db.pool_idle(env)
        except ValueError as e:
            raise ConfigError(str(e)) from None
        cron = get("CRON_SECRET")
        if cron and len(cron) < CRON_SECRET_LEAST:
            raise ConfigError(f"CRON_SECRET must be at least {CRON_SECRET_LEAST} characters. Use a long random value.")
        if serverless and not get("LEDGER_DATABASE_URL"):
            raise ConfigError("LEDGER_DATABASE_URL is not set. Run as a function, the app has no local database to fall back on.")
        if get("LEDGER_DATABASE_URL"):
            try:
                db.check_url(get("LEDGER_DATABASE_URL"))
            except ValueError as e:
                raise ConfigError(str(e)) from None
        switch = (get("LEDGER_MCP_HTTP") or "0").lower()
        if switch not in ("0", "1", "true", "false", "on", "off"):
            raise ConfigError("LEDGER_MCP_HTTP must be 1 (agents may use /mcp) or 0.")
        mcp_http = switch in ("1", "true", "on")
        given = {name: get(name) for name in NEON_NAMES}
        open_given = [name for name in EMAIL_NAMES + OIDC_NAMES[:3] if get(name)]
        if not any(given.values()) and not open_given:
            if get("LEDGER_DATABASE_URL"):
                raise ConfigError("LEDGER_DATABASE_URL is set (a hosted database) and sign-in is not configured. " + HOW_TO_CONFIGURE +
                                  ". Without sign-in the web app only runs against the local database.")
            if mcp_http:
                raise ConfigError("LEDGER_MCP_HTTP=1 needs sign-in configured: agents over HTTP are part of the hosted app. " +
                                  HOW_TO_CONFIGURE + ", or unset it and use the tool server over stdio on this machine.")
            return cls()        # local: everything at its default, and none of it is used

        def address(name: str) -> str:
            value = get(name)
            try:
                url = urlsplit(value)
                url.port            # a port that is not a number is found here, not at the first request
            except ValueError:
                raise ConfigError(f"{name} must be a full address starting with https://.") from None
            if url.scheme not in ("http", "https") or not url.hostname or url.query or url.fragment:
                raise ConfigError(f"{name} must be a full address starting with https://.")
            if url.scheme != "https" and (serverless or not is_loopback(url.hostname)):
                raise ConfigError(f"{name} must use https (http is accepted only for a trial on this machine).")
            return value

        hosts = tuple(h.strip().lower() for h in (get("LEDGER_CONNECTOR_HOSTS") or "claude.ai,claude.com").split(",") if h.strip())
        if not hosts or any("/" in h or ":" in h or " " in h for h in hosts):
            raise ConfigError("LEDGER_CONNECTOR_HOSTS must be host names separated by commas, like claude.ai,claude.com.")

        def check_mfa_key():
            """Without a key the site runs and two-step sign-in is not offered; a broken one is a mistake, so say so now."""
            try:
                if mfa.offered(env):
                    mfa.key(env)
            except CommandError as e:
                raise ConfigError(str(e)) from None

        common = dict(session_hours=hours, idle_minutes=idle, proxy_hops=int(hops), cron_secret=cron, serverless=serverless, mcp_http=mcp_http,
                      connector_hosts=hosts)
        if given["LEDGER_NEON_AUTH_URL"] and open_given:
            raise ConfigError("Choose one way to sign in: Neon Auth (LEDGER_NEON_AUTH_URL), or email codes and OpenID Connect "
                              "(LEDGER_SMTP_*, LEDGER_OIDC_*). Not both. Unset " + ", ".join(["LEDGER_NEON_AUTH_URL"] + open_given[:1]) + " or the other.")
        if not given["LEDGER_BASE_URL"]:
            raise ConfigError("Sign-in is only partly configured. Also set LEDGER_BASE_URL (the site's own address).")
        base = address("LEDGER_BASE_URL")
        if urlsplit(base).path.strip("/"):
            raise ConfigError("LEDGER_BASE_URL must be the site's address with no path, like https://books.example.com.")
        base = neonauth.origin(base)
        if not open_given:
            if not given["LEDGER_NEON_AUTH_URL"]:
                raise ConfigError("Sign-in is only partly configured. Also set LEDGER_NEON_AUTH_URL, or " + OPEN_HOW + ".")
            address("LEDGER_NEON_AUTH_URL")
            check_mfa_key()
            return cls(neon_auth_url=address("LEDGER_NEON_AUTH_URL").rstrip("/"), base_url=base, **common)

        # Email codes and OpenID Connect (either or both): nothing Neon about them.
        smtp, to_log = None, (get("LEDGER_EMAIL_CODES_TO_LOG") or "0").lower() in ("1", "true", "on")
        if get("LEDGER_SMTP_HOST"):
            if to_log:
                raise ConfigError("LEDGER_EMAIL_CODES_TO_LOG and LEDGER_SMTP_HOST are both set. Codes either go by email or to the log: unset one.")
            if not get("LEDGER_SMTP_FROM") or "@" not in get("LEDGER_SMTP_FROM"):
                raise ConfigError("LEDGER_SMTP_FROM must be the address codes are sent from, like books@example.com.")
            security = (get("LEDGER_SMTP_SECURITY") or "starttls").lower()
            if security not in ("starttls", "tls", "none"):
                raise ConfigError("LEDGER_SMTP_SECURITY must be starttls (port 587), tls (port 465) or none (a relay on a private network).")
            port = _number(env, "LEDGER_SMTP_PORT", 465 if security == "tls" else 25 if security == "none" else 587)
            if port != int(port) or port > 65535:
                raise ConfigError("LEDGER_SMTP_PORT must be a port number, like 587.")
            if security == "none" and get("LEDGER_SMTP_USER"):
                raise ConfigError("LEDGER_SMTP_SECURITY=none sends the mail login in the clear. Use starttls or tls with LEDGER_SMTP_USER.")
            smtp = mail.Smtp(host=get("LEDGER_SMTP_HOST"), port=int(port), sender=get("LEDGER_SMTP_FROM"), security=security,
                             user=get("LEDGER_SMTP_USER"), login_key=get("LEDGER_SMTP_" + "PASSWORD"))
        elif any(get(n) for n in ("LEDGER_SMTP_FROM", "LEDGER_SMTP_USER", "LEDGER_SMTP_PORT", "LEDGER_SMTP_SECURITY")):
            raise ConfigError("Email codes are only partly configured. Also set LEDGER_SMTP_HOST.")
        if to_log and (serverless or not is_loopback(urlsplit(base).hostname)):
            raise ConfigError("LEDGER_EMAIL_CODES_TO_LOG is for a first try on this machine only: LEDGER_BASE_URL must be localhost. "
                              "Set LEDGER_SMTP_HOST to send codes by email.")
        oidc = {n: get(n) for n in OIDC_NAMES}
        if any(oidc[n] for n in OIDC_NAMES[:3]):      # the label alone sets nothing up
            missing = [n for n in OIDC_NAMES[:3] if not oidc[n]]
            if missing:
                raise ConfigError("OpenID Connect is only partly configured. Also set " + ", ".join(missing) + ".")
            issuer = address("LEDGER_OIDC_ISSUER").rstrip("/")
        else:
            issuer = None
        if not (smtp or to_log or issuer):
            raise ConfigError("Sign-in is only partly configured. " + OPEN_HOW + ".")
        check_mfa_key()
        return cls(base_url=base, smtp=smtp, codes_to_log=to_log, oidc_issuer=issuer, oidc_client_id=oidc["LEDGER_OIDC_CLIENT_ID"],
                   oidc_client_key=oidc[OIDC_NAMES[2]], oidc_label=oidc["LEDGER_OIDC_LABEL"] or "Sign in with single sign-on", **common)

    @property
    def email_codes(self) -> bool:
        return self.smtp is not None or self.codes_to_log

    @property
    def open_signin(self) -> bool:
        """Sign-in by email codes or OpenID Connect, run by this server (no Neon Auth)."""
        return self.email_codes or self.oidc_issuer is not None

    @property
    def dev_mode(self) -> bool:
        """True for the local app: no sign-in, this machine only."""
        return self.neon_auth_url is None and not self.open_signin

    def mailer(self):
        return mail.LogMailer() if self.codes_to_log else mail.SmtpMailer(self.smtp) if self.smtp else None

    def oidc(self, http=None) -> "oidc_mod.Provider | None":
        if self.oidc_issuer is None:
            return None
        return oidc_mod.Provider(self.oidc_issuer, self.oidc_client_id, self.oidc_client_key, self.base_url, http=http)

    @property
    def secure(self) -> bool:
        return bool(self.base_url) and self.base_url.startswith("https://")

    @property
    def host(self) -> str:
        """The one Host header the hosted app answers to."""
        return urlsplit(self.base_url or "").netloc.lower()

    # Over https the name carries the __Host- prefix: the browser then only accepts it from this exact
    # site, over https, for path /.
    @property
    def cookie(self) -> str:
        return "__Host-ledger_session" if self.secure else "ledger_session"

    @property
    def device_cookie(self) -> str:
        """The cookie of a remembered computer (mfa.remember). Signing out leaves it."""
        return "__Host-ledger_device" if self.secure else "ledger_device"

    def cookie_flags(self) -> dict:
        return {"httponly": True, "samesite": "lax", "secure": self.secure, "path": "/"}

    def neon(self, http=None) -> "neonauth.Verifier | None":
        return None if self.neon_auth_url is None else neonauth.Verifier(self.neon_auth_url, http=http)


def safe_next(value, default: str = "/") -> str:
    """Where to send someone afterwards, only if it is a path on this site. Anything that could leave the
    site (a full address, //host, a backslash, control characters) becomes the default."""
    value = value or ""
    if not value.startswith("/") or value.startswith("//") or "\\" in value or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return default
    parts = urlsplit(value)
    if parts.scheme or parts.netloc or parts.path in OPEN_PATHS or parts.path.startswith("/api/"):
        return default
    return value


def login_url(target: str = "/") -> str:
    target = safe_next(target)
    return "/login" if target == "/" else "/login?" + urlencode({"next": target})


def mfa_url(target: str = "/") -> str:
    """The code page, and where to go after it."""
    target = safe_next(target)
    return "/mfa" + ("" if target == "/" else "?" + urlencode({"next": target}))


def client_address(request: Request, settings: Settings) -> str:
    """The address a request came from, for the rate limit. It is the address that connected, unless
    LEDGER_PROXY_HOPS says the host's proxy stands in front: then it is read from the X-Forwarded-For
    header, counting that many entries from the right. Entries further left are whatever the client chose
    to send, so they are never used. A header that is missing or too short falls back to the address that
    connected. An IPv6 address counts as its /64 network."""
    peer = request.client.host if request.client else ""
    if settings.proxy_hops:
        hops = [h.strip() for h in ",".join(request.headers.getlist("x-forwarded-for")).split(",") if h.strip()]
        if len(hops) >= settings.proxy_hops:
            peer = hops[-settings.proxy_hops]
    host = peer.rsplit(":", 1)[0] if peer.count(":") == 1 else peer        # some proxies add the port to an IPv4 address
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return peer[:60] or "unknown"
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return str(ip) if ip.version == 4 else f"{ipaddress.ip_network(f'{ip}/64', strict=False).network_address}/64"


def _json(body: dict, status: int = 200, headers=None) -> JSONResponse:
    return JSONResponse(body, status, {"Cache-Control": "no-store", **(headers or {})})


def _session(token, idle_minutes, read_only: bool = False):
    """(connection, who) for a session token: the connection comes from the pool and is the caller's to
    give back. (None, None) when there is no session; without a token the database is not touched at all.
    read_only (a GET): from here on the database itself refuses any write on this connection, until it goes
    back to the pool, which resets it (db._clean)."""
    if not token:
        return None, None
    conn = db.checkout()
    try:
        who = signin.lookup(conn, token, idle_minutes)
        if who is not None and read_only:
            conn.execute("set default_transaction_read_only = on")
    except BaseException:
        db.checkin(conn)
        raise
    if who is None:
        db.checkin(conn)
        return None, None
    return conn, who


def schema_behind(request, exc):
    """The answer to any request that reached a database missing a schema change (db.SchemaBehind)."""
    return _json({"error": str(exc)}, 503)


def signed_in_as(token, idle_minutes) -> dict | None:
    """Who a session token belongs to, or None. who["owes_code"]: they have to enter a code before it counts."""
    conn, who = _session(token, idle_minutes)
    if conn is not None:
        db.checkin(conn)
    return who


def _onward(who: dict, target: str) -> RedirectResponse:
    """From the sign-in page, for someone with a session: on to the code page, or to where they were going."""
    return RedirectResponse(mfa_url(target) if who["owes_code"] else target, 303)


async def read_form(request: Request) -> dict:
    """A posted form's text fields; empty when it is too big or no form."""
    length = request.headers.get("content-length") or "0"
    if not length.isdigit() or int(length) > MAX_EXCHANGE_BYTES:
        return {}
    try:
        data = await request.form(max_files=0, max_fields=8)
    except Exception:       # a body that is not a form
        return {}
    return {k: v for k, v in data.items() if isinstance(v, str)}


class Hosted:
    """The guard of the hosted app, in place of app.LocalOnly. Every request passes here:

    - Only requests addressed to LEDGER_BASE_URL's host are answered (the scheduler's upkeep call is let
      past this one check: it carries a secret, no cookie, and the host decides the name it calls by).
    - A page of another site asking the API (the browser says so) is refused, reads included.
    - A write must come from a page of this site: its Origin (or Referer) must be LEDGER_BASE_URL. /mcp
      has its own, stricter rule (mcp_http.py) and reads no cookie.
    - Anything but the open paths needs a session whose staff member is still active. The check runs on
      every request, so signing out or a deactivated person takes effect at once. A write must also send
      the session's write token in X-Ledger-Token (the page gets it from /api/session).
    - A session whose person owes a code (two-step sign-in is on for them or for the whole firm) and has not entered it
      is treated the same way as none: the API answers 401 and a page sends them to /mfa. This is the one place that
      decides it, for /api, the consent page of a connector, a bank link and every page added later. Connecting a bank
      can need a code from everyone else as well: mfa.check_bank_link.
    - A read (GET, HEAD) runs on a connection the database has been told is read-only.
    - Until the database is seen to have every schema change this code needs (db.SCHEMA_REQUIRED), any
      request that would use it gets 503 (db.checkout; app.py answers the same for the open paths): a deploy
      whose schema changes did not run serves nothing rather than half working.
    """

    def __init__(self, app, settings: Settings):
        self.app, self.settings = app, settings
        self.headers = security_headers(referrer=b"same-origin")
        self.login_headers = security_headers(neonauth.origin(settings.neon_auth_url) if settings.neon_auth_url else None, referrer=b"same-origin")

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        s, request = self.settings, Request(scope)
        path, method, h = scope["path"], scope["method"], request.headers
        api_call = path.startswith("/api/")
        send = self._with_headers(send, path)
        refuse = None
        if path != UPKEEP_PATH and h.get("host", "").lower() != s.host:
            refuse = "This site answers only at its own address."
        elif api_call and h.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
            refuse = "Requests from another site are refused."
        elif method not in SAFE_METHODS and path not in MACHINE_PATHS:
            source = h.get("origin") or h.get("referer") or ""
            if neonauth.origin(source) != s.base_url:
                refuse = "Refused: this request did not come from a page of this site."
        if refuse:
            return await _json({"error": refuse}, 403)(scope, receive, send)
        if path in OPEN_PATHS or path.startswith(OPEN_PREFIXES):
            return await self.app(scope, receive, send)
        token = request.cookies.get(s.cookie)
        # A read needs no write token, so it gets a connection that cannot write: whatever a GET route does,
        # now or after a later change, the books stay as they are.
        try:
            conn, who = await run_in_threadpool(_session, token, s.idle_minutes, method in SAFE_METHODS)
        except db.SchemaBehind as e:
            return await schema_behind(request, e)(scope, receive, send)
        if who is None:
            if api_call or method not in ("GET", "HEAD"):
                answer = _json({"error": "You are not signed in, so nothing was saved. Sign in and try again." if method not in SAFE_METHODS
                                else "You are signed out. Sign in again.", "signed_out": True}, 401)
            else:
                here = path + (f"?{scope['query_string'].decode('latin-1')}" if scope.get("query_string") else "")
                answer = RedirectResponse(login_url(here), 303)
            return await answer(scope, receive, send)
        if who["owes_code"]:
            await run_in_threadpool(db.checkin, conn)
            if api_call or method not in ("GET", "HEAD"):
                answer = _json({"error": "Enter the code from your authenticator app first.", "signed_out": True, "mfa_needed": True}, 401)
            else:
                here = path + (f"?{scope['query_string'].decode('latin-1')}" if scope.get("query_string") else "")
                answer = RedirectResponse(mfa_url(here), 303)
            return await answer(scope, receive, send)
        if method not in SAFE_METHODS and not hmac.compare_digest(h.get("x-ledger-token", "").encode(), signin.csrf(token).encode()):
            await run_in_threadpool(db.checkin, conn)
            return await _json({"error": "This write did not carry the session token. Reload the page."}, 403)(scope, receive, send)
        # The endpoint uses this same connection (core.Call), so a request costs one checkout.
        scope["ledger"] = {"conn": conn, "firm_id": who["firm_id"], "actor_id": who["actor_id"], "firm_name": who["firm_name"],
                           "staff": who["name"], "email": who["email"], "role": who["role"], "mfa_at": who["mfa_at"], "remembered": who["remembered"],
                           "mfa_policy": who["mfa_policy"], "token": signin.csrf(token)}
        try:
            await self.app(scope, receive, send)
        except BaseException:
            # The request was cut short (the browser went away, or the endpoint failed) and the endpoint may
            # still be running on its thread. Close the connection so nothing it does can reach the next
            # request; the pool replaces a closed connection.
            scope.pop("ledger", None)
            conn.close()
            db.checkin(conn)
            raise
        scope.pop("ledger", None)
        await run_in_threadpool(db.checkin, conn)

    def _with_headers(self, send, path):
        static = path.startswith("/static/")
        extra = (self.login_headers if path == "/login" else self.headers) + [(b"cache-control", b"no-cache" if static else b"no-store")]
        names = {k for k, _ in extra}

        async def sending(message):
            if message["type"] == "http.response.start":    # book figures do not stay in the browser's cache
                message = {**message, "headers": [x for x in message.get("headers", []) if x[0].lower() not in names] + extra}
            await send(message)
        return sending


# ---- the routes of the hosted app

def routes(settings: Settings, verifier: "neonauth.Verifier | None", provider: "oidc_mod.Provider | None" = None, mailer=None) -> list[Route]:
    """/login, /logout, and /internal/upkeep when CRON_SECRET is set; then /auth/neon (Neon Auth), or the
    email code and OpenID Connect routes (open_routes)."""
    page = (HERE / "login.html").read_text(encoding="utf-8")

    def render(title: str, message: str, target: str, signed_out: bool, returning: bool = False) -> HTMLResponse:
        """returning: the browser is back from Google. The page then shows the app's frame loading instead of
        the sign-in form, so the person goes from Google straight into the app; the form shows only if the
        sign-in is refused or fails."""
        values = {"title": title, "message": message, "auth_url": settings.neon_auth_url, "base_url": settings.base_url, "next": target,
                  "signed_out": "1" if signed_out else "", "message_hidden": "" if message else " hidden",
                  "body_class": " returning" if returning else ""}
        text = page
        for name, value in values.items():
            text = text.replace("{{" + name + "}}", html.escape(value, quote=True))
        return HTMLResponse(text, headers={"Cache-Control": "no-store"})

    async def login_page(request: Request):
        """The sign-in page. It is run by static/neon-signin.js; nothing is posted to this server until
        Neon Auth has a session."""
        target = safe_next(request.query_params.get("next"))
        who = await run_in_threadpool(signed_in_as, request.cookies.get(settings.cookie), settings.idle_minutes)
        if who is not None:
            return _onward(who, target)
        signed_out = bool(request.query_params.get("signed_out"))
        returning = "neon_auth_session_verifier" in request.query_params
        return render("Sign in", "You are signed out." if signed_out else "", target, signed_out, returning)

    def too_many() -> JSONResponse:
        return _json({"message": "Too many sign-in attempts from this address. Wait a few minutes, then try again."}, 429,
                     {"Retry-After": str(signin.RATE_SECONDS)})

    def refuse(request: Request, reason: str, rows=(), made_up: bool = False, **detail) -> JSONResponse:
        """Answer a refused sign-in. It counts against the address, and it is recorded in the audit trail
        in a way that cannot flood it: signin.refused thins repeats out, and once made-up tokens pour in
        from everywhere they are counted and nothing more. made_up says the token is one anybody could
        have sent without ever signing in anywhere."""
        with db.pooled() as c:
            signin.hit(c, "failed", client_address(request, settings))
            flood = signin.hit(c, "failed", "") > signin.FAILED_LIMIT_ALL and made_up
            if not flood:
                signin.refused(c, reason, rows, **detail)
        if flood:
            return too_many()
        if reason in signin.NOT_SET_UP:
            return _json({"message": "Your account is not set up for this firm. Ask the firm's administrator."}, 403)
        return _json({"message": "Sign-in did not complete. Start again."}, 400)

    def exchange(request: Request, token: str, target: str) -> JSONResponse:
        address = client_address(request, settings)
        with db.pooled() as c:
            # Too many tokens from this address, or too many of them refused: the next one is turned away unread.
            busy = signin.hit(c, "callback", address) > signin.CALLBACK_LIMIT or signin.hits(c, "failed", address) >= signin.FAILED_LIMIT
        if busy:
            return too_many()
        try:
            claims = verifier.verify(token)         # no database connection is held while Neon Auth's keys are fetched
        except neonauth.SignInError as e:
            return refuse(request, e.reason, made_up=True, cause=e.detail)      # anybody can post a made-up token
        subject, email, reason = neonauth.identity(claims)
        with db.pooled() as c:
            fresh = signin.use_token(c, token, claims["exp"], neonauth.LEEWAY_SECONDS)
            if fresh and reason is None:
                # The token is real. Whether its address was ever proven is in Neon Auth's own tables.
                reason = signin.neon_verified_identity(c, subject, email)
        if not fresh:
            return refuse(request, "invalid_token", cause="already used")
        if reason:
            return refuse(request, reason, email=email, subject=subject)
        with db.pooled() as c:
            # The last step: find the staff member (nobody is created) and start a session.
            staff, reason, rows = signin.match_staff(c, verifier.issuer, subject, email)
            if staff is not None:
                session, owes = signin.open_session(c, staff, settings.session_hours, settings.idle_minutes, request.cookies.get(settings.device_cookie))
        if staff is None:
            return refuse(request, reason, rows, email=email, subject=subject)
        answer = _json({"next": mfa_url(target) if owes else target})       # owing a code, the session counts once it is in
        answer.set_cookie(settings.cookie, session, max_age=int(settings.session_hours * 3600), **settings.cookie_flags())
        return answer

    async def neon_exchange(request: Request):
        """The sign-in page's script hands in the token it got from Neon Auth after Google or a right
        emailed code, as JSON {"token": ..., "next": ...}. The answer is JSON: {"next": path} with the
        session cookie, or {"message": sentence} for a refusal.

        This is a POST that sets a session cookie, so it must come from our own sign-in page: another site
        that could make a browser post a token here would sign its visitor in as somebody else. The Origin
        header must be exactly LEDGER_BASE_URL (browsers always send it on a POST made by a script), and
        the body must be JSON, which another site cannot send without asking first; this server never
        answers that question. That is on top of the same-origin check every write passes (Hosted)."""
        kind = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if request.headers.get("origin") != settings.base_url or request.headers.get("sec-fetch-site", "same-origin") != "same-origin" \
                or kind != "application/json":
            return _json({"error": "Refused: this request did not come from the sign-in page of this site."}, 403)
        token = target = None
        length = request.headers.get("content-length") or "0"
        raw = await request.body() if length.isdigit() and int(length) <= MAX_EXCHANGE_BYTES else b""
        try:
            body = json.loads(raw) if 0 < len(raw) <= MAX_EXCHANGE_BYTES else None
        except ValueError:
            body = None
        if isinstance(body, dict):
            token, target = body.get("token"), body.get("next")
        return await run_in_threadpool(exchange, request, token if isinstance(token, str) else "",
                                       safe_next(target if isinstance(target, str) else ""))

    def end_session(token) -> None:
        if token:
            with db.pooled() as c:
                signin.close_session(c, token)

    async def logout(request: Request):
        """Sign out: the session is deleted on the server and the cookie in the browser. The page it sends
        the browser to signs out of Neon Auth too."""
        await run_in_threadpool(end_session, request.cookies.get(settings.cookie))
        answer = _json({"next": "/login?signed_out=1"})
        answer.delete_cookie(settings.cookie, **settings.cookie_flags())
        return answer

    if settings.open_signin:
        found = [Route("/logout", logout, methods=["POST"]), *open_routes(settings, provider, mailer)]
    else:
        found = [Route("/login", login_page, methods=["GET"]), Route("/auth/neon", neon_exchange, methods=["POST"]),
                 Route("/logout", logout, methods=["POST"])]

    def take_notice(notice) -> bool:
        with db.pooled() as c:
            return feeds.collect_notice(c, notice)

    async def plaid_webhook(request: Request):
        """Plaid says a hosted link was finished. Anyone can post here, so nothing in it is trusted
        (feeds.collect_notice), and the answer never says whether it named a link of ours. 503 makes Plaid send
        it again, for up to a day."""
        if feeds.configured():
            return _json({"detail": "Not found."}, 404)
        raw = b""
        async for part in request.stream():
            raw += part
            if len(raw) > MAX_NOTICE_BYTES:
                return _json({"detail": "Too large."}, 413)
        try:
            notice = json.loads(raw)
        except (ValueError, RecursionError):
            return _json({"detail": "Not JSON."}, 400)
        if not isinstance(notice, dict) or notice.get("webhook_code") != "SESSION_FINISHED":
            return _json({"ok": True})          # Plaid's other notices: the daily sync covers them; the database is not asked
        if await run_in_threadpool(take_notice, notice):
            return _json({"ok": True})
        return _json({"detail": "Try again later."}, 503)

    found.append(Route(feeds.WEBHOOK_PATH, plaid_webhook, methods=["POST"]))

    if settings.cron_secret:
        expected =f"Bearer {settings.cron_secret}".encode()

        def one_pass():
            with db.pooled() as c:
                done = upkeep.run(c, settings.idle_minutes)
                if done is not None:
                    # Bank feeds ride on the same daily call: each book in its own transaction, after the tidying
                    # is committed, so a bank that fails changes nothing above. Does nothing without Plaid keys.
                    try:
                        done = {**done, "bank_feeds": feeds.sync_all(c)}
                    except Exception:
                        logging.getLogger("ledger.feeds").exception("bank feed sync failed")
                        done = {**done, "bank_feeds": {"ran": False, "why": "failed; see the server log"}}
                return done

        async def run_upkeep(request: Request):
            """For a host that cannot keep a background task running (a function on Vercel): its scheduler
            calls this and one pass runs. The caller must send `Authorization: Bearer <CRON_SECRET>`, which
            Vercel's cron does when that variable is set; anything else gets 401 and no hint. Without
            CRON_SECRET the route does not exist."""
            given = (request.headers.get("authorization") or "").encode("latin-1", "replace")
            if not secrets.compare_digest(given, expected):         # takes the same time wherever the first difference is
                return _json({"detail": "Not authorized."}, 401, {"WWW-Authenticate": "Bearer"})
            done = await run_in_threadpool(one_pass)
            return _json({"ran": True, "done": done} if done is not None else {"ran": False, "why": "another pass is running"})

        found.append(Route(UPKEEP_PATH, run_upkeep, methods=["GET"]))
    return found


# ---- sign-in without Neon: a code sent by email, and OpenID Connect. Plain forms and redirects, no script.

def open_routes(settings: Settings, provider: "oidc_mod.Provider | None", mailer) -> list[Route]:
    """/login and the routes of the ways to sign in that are set up: /auth/email/start and /auth/email/check
    (a code sent by email), /auth/oidc/start and /auth/oidc/callback (OpenID Connect).

    Every form here is a POST, and Hosted lets a POST through only when its Origin is this site, so another
    site cannot sign its visitor in as somebody else. Nobody is created by signing in: the email must
    belong to a staff member (python -m ledger staff). The page says the same thing whether or not an
    address is set up, so it cannot be used to find out who works here."""
    page = (HERE / "login_open.html").read_text(encoding="utf-8")
    oidc_cookie = "__Host-ledger_oidc" if settings.secure else "ledger_oidc"
    esc = lambda value: html.escape(value or "", quote=True)

    def render(message: str = "", target: str = "/", email: str = "", step: str = "start", status: int = 200) -> HTMLResponse:
        parts = []
        if step == "start" and provider is not None:
            parts.append(f'<a class="btn btn-primary" id="oidc-start" href="/auth/oidc/start?{esc(urlencode({"next": target}))}">'
                         f'{esc(settings.oidc_label)}</a>')
        if step == "start" and settings.email_codes:
            if provider is not None:
                parts.append('<p class="or">or get a code by email</p>')
            parts.append('<form class="code" method="post" action="/auth/email/start">'
                         '<label for="email">Email</label>'
                         f'<input id="email" name="email" type="email" value="{esc(email)}" autocomplete="email" autocapitalize="none" '
                         'spellcheck="false" required>'
                         f'<input type="hidden" name="next" value="{esc(target)}">'
                         f'<button class="btn{"" if provider else " btn-primary"}" type="submit">Email me a code</button></form>')
        if step == "code":
            parts.append('<form class="code" method="post" action="/auth/email/check">'
                         f'<input type="hidden" name="email" value="{esc(email)}"><input type="hidden" name="next" value="{esc(target)}">'
                         '<label for="code">Code from the email</label>'
                         f'<input id="code" name="code" type="text" inputmode="numeric" autocomplete="one-time-code" '
                         f'pattern="[0-9 ]{{{signin.CODE_DIGITS},{signin.CODE_DIGITS + 2}}}" maxlength="{signin.CODE_DIGITS + 2}" required autofocus>'
                         '<button class="btn btn-primary" type="submit">Sign in</button></form>'
                         f'<p class="again"><a href="{esc(login_url(target))}">Use a different email, or ask for a new code</a></p>')
        text = page
        for name, value in {"title": esc("Sign in"), "message": esc(message), "message_hidden": "" if message else " hidden",
                            "body": "\n    ".join(parts)}.items():
            text = text.replace("{{" + name + "}}", value)
        return HTMLResponse(text, status, headers={"Cache-Control": "no-store"})

    def too_many(target: str = "/", email: str = "", step: str = "start") -> HTMLResponse:
        answer = render("Too many sign-in attempts from this address. Wait a few minutes, then try again.", target, email, step, 429)
        answer.headers["Retry-After"] = str(signin.RATE_SECONDS)
        return answer

    def refuse(request: Request, reason: str, rows=(), target: str = "/", made_up: bool = False, email: str = "", step: str = "start",
               **detail) -> HTMLResponse:
        """As the Neon routes refuse: counted against the address, and recorded without flooding the audit."""
        with db.pooled() as c:
            signin.hit(c, "failed", client_address(request, settings))
            flood = signin.hit(c, "failed", "") > signin.FAILED_LIMIT_ALL and made_up
            if not flood:
                signin.refused(c, reason, rows, email=signin.clean_email(email), **detail)
        if flood:
            return too_many(target)
        if reason in signin.NOT_SET_UP:
            return render("Your account is not set up for this firm. Ask the firm's administrator.", target, status=403)
        if reason in ("wrong_code", "no_code", "code_expired"):
            return render("That code is not right, or it has run out. Try it again, or ask for a new one.", target, email, "code", 400)
        return render("Sign-in did not complete. Start again.", target, status=400)

    def busy(request: Request) -> bool:
        """Too many refused from this address in the window: the next attempt is turned away unread."""
        with db.pooled() as c:
            return signin.hits(c, "failed", client_address(request, settings)) >= signin.FAILED_LIMIT

    def signed_in(request: Request, staff: dict, target: str) -> RedirectResponse:
        with db.pooled() as c:
            session, owes = signin.open_session(c, staff, settings.session_hours, settings.idle_minutes, request.cookies.get(settings.device_cookie))
        answer = RedirectResponse(mfa_url(target) if owes else target, 303)     # owing a code, the session counts once it is in
        answer.headers["Cache-Control"] = "no-store"
        answer.set_cookie(settings.cookie, session, max_age=int(settings.session_hours * 3600), **settings.cookie_flags())
        return answer

    async def login_page(request: Request):
        target = safe_next(request.query_params.get("next"))
        who = await run_in_threadpool(signed_in_as, request.cookies.get(settings.cookie), settings.idle_minutes)
        if who is not None:
            return _onward(who, target)
        return render("You are signed out." if request.query_params.get("signed_out") else "", target)

    # ---- a code sent by email

    def ask_code(request: Request, email: str, target: str) -> HTMLResponse:
        address = client_address(request, settings)
        with db.pooled() as c:
            if signin.hit(c, "code_asked", address) > signin.CODE_ASKED_LIMIT:
                return too_many(target, email)
            to = signin.staff_email(c, email)
            code = None
            if to and signin.hit(c, "code_email", to, signin.AUDIT_SECONDS) <= signin.CODE_EMAIL_LIMIT:
                code = signin.new_code(c, to)
        said = (f"If {email.strip()} is set up here, a code is on its way. It works once, for {signin.CODE_MINUTES} minutes."
                if email.strip() else "Type your email address.")
        if code is not None:
            try:
                mailer.send_code(settings.host, to, code, signin.CODE_MINUTES)     # no database connection is held while mailing
            except mail.MailError:
                return render("The code could not be sent just now. Try again in a minute, or ask the firm's administrator.",
                              target, email, status=503)
        return render(said, target, email, "code" if email.strip() else "start")

    async def email_start(request: Request):
        data = await read_form(request)
        target = safe_next(data.get("next"))
        return await run_in_threadpool(ask_code, request, (data.get("email") or "")[:254], target)

    def check_code(request: Request, email: str, code: str, target: str) -> HTMLResponse:
        if busy(request):
            return too_many(target, email, "code")
        with db.pooled() as c:
            reason = signin.use_code(c, email, code)
            staff, rows = None, []
            if reason is None:
                staff, reason, rows = signin.staff_by_email(c, email)
        if staff is None:
            return refuse(request, reason, rows, target, email=email, step="code", cause="email code")
        return signed_in(request, staff, target)

    async def email_check(request: Request):
        data = await read_form(request)
        return await run_in_threadpool(check_code, request, (data.get("email") or "")[:254], (data.get("code") or "")[:20],
                                       safe_next(data.get("next")))

    # ---- OpenID Connect

    def oidc_start(request: Request) -> HTMLResponse | RedirectResponse:
        target = safe_next(request.query_params.get("next"))
        with db.pooled() as c:
            if signin.hit(c, "oidc_start", client_address(request, settings)) > signin.CALLBACK_LIMIT:
                return too_many(target)
        try:
            url, state, nonce, verifier = provider.start()     # the provider's settings are fetched with no connection held
        except neonauth.SignInError:
            return render("The sign-in provider could not be reached. Try again in a minute.", target, status=503)
        with db.pooled() as c:
            signin.oidc_pending(c, state, nonce, verifier, target)
        answer = RedirectResponse(url, 303)
        answer.headers["Cache-Control"] = "no-store"
        answer.set_cookie(oidc_cookie, state, max_age=signin.OIDC_MINUTES * 60, **settings.cookie_flags())
        return answer

    def oidc_callback(request: Request):
        q = request.query_params
        state, code, kept = q.get("state") or "", q.get("code") or "", request.cookies.get(oidc_cookie) or ""
        if busy(request):
            return too_many()
        # The answer must come back to the browser that set out, for a sign-in this site started and has not used.
        same_browser = bool(state) and bool(kept) and secrets.compare_digest(state.encode("latin-1", "replace"), kept.encode("latin-1", "replace"))
        with db.pooled() as c:
            pending = signin.oidc_take(c, state) if same_browser else None
        if pending is None or not pending["live"]:
            answer = refuse(request, "invalid_token", made_up=True, cause="unknown, used or old sign-in, or another browser")
        elif q.get("error"):
            answer = render("The provider did not sign you in. Start again.", pending["next"], status=400)
        else:
            try:
                subject, email = provider.finish(code, pending["nonce"], pending["verifier"])
            except neonauth.SignInError as e:
                if e.reason == "provider_unreachable":
                    answer = render("The sign-in provider could not be reached. Try again in a minute.", pending["next"], status=503)
                else:
                    answer = refuse(request, e.reason, target=pending["next"], cause=e.detail)
            else:
                with db.pooled() as c:
                    staff, reason, rows = signin.match_staff(c, provider.issuer, subject, email)
                answer = signed_in(request, staff, pending["next"]) if staff else \
                    refuse(request, reason, rows, pending["next"], email=email, subject=subject)
        answer.delete_cookie(oidc_cookie, **settings.cookie_flags())
        return answer

    async def oidc_start_route(request: Request):
        return await run_in_threadpool(oidc_start, request)

    async def oidc_callback_route(request: Request):
        return await run_in_threadpool(oidc_callback, request)

    found = [Route("/login", login_page, methods=["GET"])]
    if settings.email_codes:
        found += [Route("/auth/email/start", email_start, methods=["POST"]), Route("/auth/email/check", email_check, methods=["POST"])]
    if provider is not None:
        found += [Route("/auth/oidc/start", oidc_start_route, methods=["GET"]), Route("/auth/oidc/callback", oidc_callback_route, methods=["GET"])]
    return found
