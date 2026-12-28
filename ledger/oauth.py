"""Connectors: a staff member lets an MCP client use the tool server at /mcp as themselves (OAuth 2.1).

This is how Claude's custom connector reaches the books. The person adds the site's /mcp address in Claude,
Claude registers itself here (dynamic client registration), the person signs in to RestBooks as they always
do and says yes on a consent page, and Claude gets tokens that act as that staff member. The routes are in
ledger/web/oauth_http.py; this module is the database side.

- A token acts as one staff member in their own firm. Every write is recorded under that person's actor,
  via "connector: <client name>", so the audit trail reads "Pat via Claude".
- For someone with two-step sign-in (ledger/mfa.py: they turned it on, or the firm asks it of everyone) allowing one
  needs a session that entered a code, and holds for MFA_DAYS; then they allow it again. One they allowed without a code,
  before two-step sign-in was on, must be allowed again too. Anyone else's stands until it is revoked.
- It works only while the grant stands and the person is active. Turning someone off, or changing the email
  they sign in with (commands.set_staff_signin), revokes their grants, so their connectors stop at once.
- Registering a client grants nothing. Clients are public (no secret); PKCE (S256) is required instead, and a
  client may only send people back to an address on the allowed list (claude.ai and claude.com by default,
  and this machine for a client running on it).
- Codes and tokens are never stored or logged, only their sha256. A code is good once, for CODE_MINUTES. An
  access token lasts ACCESS_MINUTES; a refresh token REFRESH_DAYS and once: using it hands out a new pair,
  and a spent one coming back means it was copied, so the whole grant is revoked.

Agent tokens (ledger/agents.py) stay for unattended agents that act as themselves, not as a person.

These tables are access records, not ledger data, so they are written here and not in ledger/commands.py, as
with sessions (ledger/signin.py). A person allowing or revoking a connector still leaves an audit row.
"""
import base64
import hashlib
import hmac
import secrets
from urllib.parse import urlsplit

from . import audit, signin
from .errors import CommandError

SCOPE = "ledger"                    # the one scope: the tool server, as far as the person may go
ACCESS_PREFIX = "rba_"              # an access token for /mcp
REFRESH_PREFIX = "rbr_"
CODE_PREFIX = "rbc_"
CLIENT_PREFIX = "rbk_"
CODE_MINUTES = 5
ACCESS_MINUTES = 60
REFRESH_DAYS = 30
MFA_DAYS = 90                       # with two-step sign-in: how long a connector works before it must be allowed again, with a code
MAX_REDIRECTS = 10
MAX_URI_CHARS = 500
MAX_NAME_CHARS = 100
DEFAULT_REDIRECT_HOSTS = ("claude.ai", "claude.com")
# Grant g is still covered by a code, or its person needs none.
FRESH = f"(coalesce(g.mfa_at > now() - interval '{MFA_DAYS} days', false) or not {signin.must_code('g')})"
LOOPBACK = ("127.0.0.1", "localhost", "[::1]", "::1")
REGISTER_LIMIT = 20                 # registrations one address may make in a window (signin.RATE_SECONDS)
FAILED_LIMIT = 30                   # refused token requests one address may make in a window


def _hash(value: str) -> str:
    return hashlib.sha256((value or "").encode()).hexdigest()


def _host(uri: str) -> tuple[str, str]:
    """(scheme, host) of an address, lower case; ('', '') when it is not one."""
    try:
        u = urlsplit(uri)
        u.port
    except ValueError:
        return "", ""
    return (u.scheme or "").lower(), (u.hostname or "").lower()


def loopback(uri: str) -> bool:
    scheme, host = _host(uri)
    return scheme in ("http", "https") and host in LOOPBACK


def redirect_allowed(uri: str, hosts) -> bool:
    """An address a client may send people back to: https on an allowed host, or this machine (a client
    running here, like Claude Code, listens on a port of its own). No fragment; nothing that is not a URL."""
    if not isinstance(uri, str) or not uri or len(uri) > MAX_URI_CHARS or "#" in uri or not uri.isascii() \
            or any(ord(c) < 33 for c in uri):
        return False
    scheme, host = _host(uri)
    if loopback(uri):
        return True
    return scheme == "https" and host in {h.lower() for h in hosts}


def redirect_matches(registered, given: str) -> bool:
    """given is one of the client's addresses: exactly, or for an address on this machine, with any port
    (RFC 8252: a client running here gets a new port each time)."""
    if given in registered:
        return True
    if not loopback(given):
        return False
    g = urlsplit(given)
    for r in registered:
        if loopback(r):
            u = urlsplit(r)
            if (u.scheme, u.hostname, u.path, u.query) == (g.scheme, g.hostname, g.path, g.query):
                return True
    return False


def scope_ok(scope) -> str | None:
    """The scope to grant, or None when something asked for is not offered. Nothing asked means SCOPE."""
    asked = set((scope or "").split())
    return SCOPE if asked <= {SCOPE} else None


def challenge_ok(verifier: str, challenge: str) -> bool:
    """PKCE S256: the client proves it is the one that asked for the code."""
    if not isinstance(verifier, str) or not 43 <= len(verifier) <= 128 or not verifier.isascii():
        return False
    made = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return hmac.compare_digest(made, challenge or "")


# ---- clients

def register(conn, name, redirect_uris, hosts) -> dict:
    """Register a client (RFC 7591). Raises CommandError, worded for the client, when the request is not
    acceptable. Returns the client as stored."""
    if not isinstance(redirect_uris, list) or not redirect_uris or len(redirect_uris) > MAX_REDIRECTS:
        raise CommandError("redirect_uris must list one to ten addresses.")
    bad = [u for u in redirect_uris if not redirect_allowed(u, hosts)]
    if bad:
        raise CommandError("A redirect_uri is not allowed here: " + str(bad[0])[:MAX_URI_CHARS])
    name = (name if isinstance(name, str) else "").strip()[:MAX_NAME_CHARS] or "An MCP client"
    client_id = CLIENT_PREFIX + secrets.token_urlsafe(18)
    return audit.one(conn, "insert into oauth_client (id, name, redirect_uris) values (%s, %s, %s) "
                           "returning id, name, redirect_uris, created_at", (client_id, name, list(dict.fromkeys(redirect_uris))))


def client(conn, client_id) -> dict | None:
    if not isinstance(client_id, str) or not client_id.startswith(CLIENT_PREFIX) or len(client_id) > 100:
        return None
    return audit.one(conn, "select id, name, redirect_uris from oauth_client where id = %s", (client_id,))


# ---- the yes, and the code it makes

def allow(conn, staff: dict, cl: dict, redirect_uri: str, code_challenge: str, scope: str, resource) -> str:
    """The signed-in staff member (actor_id, firm_id, mfa_at) said yes: make the code the client exchanges. One audit
    row, under that person. Returns the code, to go back to the client and nowhere else."""
    # auth.Hosted lets nobody who owes a code get here without one; this holds if that ever slips.
    if staff.get("mfa_at") is None and signin.owes_code(conn, staff["actor_id"]):
        raise CommandError("Enter the code from your authenticator app first.")
    code = CODE_PREFIX + secrets.token_urlsafe(32)
    with conn.transaction():
        conn.execute("delete from oauth_code where expires_at < now()")
        conn.execute("insert into oauth_code (code_hash, client_id, firm_id, actor_id, redirect_uri, code_challenge, scope, resource, mfa_at, expires_at) "
                     "values (%s, %s, %s, %s, %s, %s, %s, %s, %s, now() + make_interval(mins => %s))",
                     (_hash(code), cl["id"], staff["firm_id"], staff["actor_id"], redirect_uri, code_challenge, scope, resource,
                      staff["mfa_at"], CODE_MINUTES))
        audit.record(conn, staff["firm_id"], None, staff["actor_id"], "connector.allowed", "oauth_client", None,
                     after={"client": cl["name"], "client_id": cl["id"], "returns_to": _host(redirect_uri)[1]}, via="web")
    return code


def _pair(conn, grant_id) -> dict:
    access, refresh = ACCESS_PREFIX + secrets.token_urlsafe(32), REFRESH_PREFIX + secrets.token_urlsafe(32)
    conn.execute("insert into oauth_token (token_hash, grant_id, kind, expires_at) values "
                 "(%s, %s, 'access', now() + make_interval(mins => %s)), (%s, %s, 'refresh', now() + make_interval(days => %s))",
                 (_hash(access), grant_id, ACCESS_MINUTES, _hash(refresh), grant_id, REFRESH_DAYS))
    return {"access_token": access, "token_type": "Bearer", "expires_in": ACCESS_MINUTES * 60, "refresh_token": refresh, "scope": SCOPE}


def exchange_code(conn, client_id, code, redirect_uri, verifier, resource) -> dict | None:
    """Tokens for a code, or None (invalid_grant): unknown, used, too old, for another client or address, a
    wrong PKCE verifier, another resource, a person no longer active, or a yes given without the authenticator code
    that person owes. The code is used up either way."""
    if not isinstance(code, str) or not code.startswith(CODE_PREFIX) or len(code) > 200:
        return None
    with conn.transaction():
        row = audit.one(conn, "delete from oauth_code where code_hash = %s returning client_id, firm_id, actor_id, redirect_uri, "
                              "code_challenge, scope, resource, mfa_at, expires_at > now() as live", (_hash(code),))
        if row is None or not row["live"] or row["client_id"] != client_id or (row["mfa_at"] is None and signin.owes_code(conn, row["actor_id"])):
            return None
        if (redirect_uri or row["redirect_uri"]) != row["redirect_uri"] or not challenge_ok(verifier, row["code_challenge"]):
            return None
        if resource and row["resource"] and resource != row["resource"]:
            return None
        cl = audit.one(conn, "update oauth_client set last_used_at = now() where id = %s returning name", (client_id,))
        if not audit.one(conn, "select 1 as ok from actor where id = %s and firm_id = %s and kind = 'staff' and active",
                         (row["actor_id"], row["firm_id"])):
            return None
        grant = conn.execute("insert into oauth_grant (firm_id, actor_id, client_id, client_name, scope, resource, mfa_at) "
                             "values (%s, %s, %s, %s, %s, %s, %s) returning id",
                             (row["firm_id"], row["actor_id"], client_id, cl["name"], row["scope"], row["resource"], row["mfa_at"])).fetchone()[0]
        return _pair(conn, grant)


def refresh(conn, client_id, token) -> dict | None:
    """A new pair for a refresh token, or None (invalid_grant). A refresh token works once; one that comes
    back after it was spent was copied, and the grant it belongs to is revoked."""
    if not isinstance(token, str) or not token.startswith(REFRESH_PREFIX) or len(token) > 200:
        return None
    with conn.transaction():
        row = audit.one(conn,
            "select t.token_hash, t.used_at is not null as spent, t.expires_at > now() as live, g.id as grant_id, g.client_id, "
            f"  g.revoked_at is null as standing, {FRESH} as fresh, g.firm_id, g.actor_id, a.active and a.kind = 'staff' as active "
            "from oauth_token t join oauth_grant g on g.id = t.grant_id join actor a on a.id = g.actor_id "
            "where t.token_hash = %s and t.kind = 'refresh' for update of t, g", (_hash(token),))
        if row is None or row["client_id"] != client_id:
            return None
        if row["spent"]:
            if row["standing"]:
                _revoke(conn, row["grant_id"], row["firm_id"], row["actor_id"], None, "a spent refresh token was used again")
            return None
        if not (row["live"] and row["standing"] and row["fresh"] and row["active"]):
            return None
        conn.execute("update oauth_token set used_at = now() where token_hash = %s", (row["token_hash"],))
        conn.execute("delete from oauth_token where grant_id = %s and kind = 'access' and expires_at < now()", (row["grant_id"],))
        return _pair(conn, row["grant_id"])


# ---- who is calling /mcp

def authenticate(conn, token: str) -> dict | None:
    """The caller of /mcp for an access token: the staff member, their firm, and the client's name; None
    when the token is unknown, expired, its grant revoked or due to be allowed again (MFA_DAYS), or the
    person is no longer active."""
    return audit.one(conn,
        "update oauth_grant g set last_used_at = now() from oauth_token t, actor a, firm f "
        "where t.token_hash = %s and t.kind = 'access' and t.expires_at > now() and t.grant_id = g.id and g.revoked_at is null "
        f"and {FRESH} and a.id = g.actor_id and a.firm_id = g.firm_id and a.kind = 'staff' and a.active and f.id = g.firm_id "
        "returning g.id as grant_id, g.firm_id, g.actor_id, a.name, a.role, f.name as firm_name, g.client_name, g.resource",
        (_hash(token),))


# ---- revoking

def _revoke(conn, grant_id, firm_id, staff_id, by_actor_id, why: str) -> None:
    conn.execute("update oauth_grant set revoked_at = now() where id = %s and revoked_at is null", (grant_id,))
    conn.execute("delete from oauth_token where grant_id = %s", (grant_id,))
    audit.record(conn, firm_id, None, by_actor_id or staff_id, "connector.revoked", "oauth_grant", grant_id, after={"why": why},
                 via="connector")


def revoke_token(conn, client_id, token) -> None:
    """RFC 7009: a client gives up a token (either kind). Its whole grant ends. Unknown tokens are ignored."""
    if not isinstance(token, str) or not token.startswith((ACCESS_PREFIX, REFRESH_PREFIX)) or len(token) > 200:
        return
    with conn.transaction():
        row = audit.one(conn, "select g.id, g.firm_id, g.actor_id, g.client_id from oauth_token t join oauth_grant g on g.id = t.grant_id "
                              "where t.token_hash = %s and g.revoked_at is null for update of g", (_hash(token),))
        if row and row["client_id"] == client_id:
            _revoke(conn, row["id"], row["firm_id"], row["actor_id"], None, "the client gave it up")


def revoke_for_staff(conn, firm_id, staff_id, by_actor_id, why: str) -> int:
    """End every connector a staff member allowed. Called inside the caller's transaction."""
    ids = [r[0] for r in conn.execute("select id from oauth_grant where firm_id = %s and actor_id = %s and revoked_at is null",
                                      (firm_id, staff_id)).fetchall()]
    for g in ids:
        _revoke(conn, g, firm_id, staff_id, by_actor_id, why)
    return len(ids)


def grants(conn, firm_id) -> list[dict]:
    """A firm's connectors that stand: who allowed which client, when, when it was last used, and whether it must
    be allowed again before it works (allow_again)."""
    return audit.rows(conn,
        f"select g.id, a.name as staff, g.client_name, g.created_at, g.last_used_at, not {FRESH} as allow_again from oauth_grant g join actor a on a.id = g.actor_id "
        "where g.firm_id = %s and g.revoked_at is null order by a.name, g.created_at", (firm_id,))


def sweep(conn) -> dict:
    """The upkeep pass: codes and tokens past their end, and clients registered a day ago that nobody allowed."""
    return {"oauth_codes": conn.execute("delete from oauth_code where expires_at < now()").rowcount,
            "oauth_tokens": conn.execute("delete from oauth_token where expires_at < now() "
                                         "or (used_at is not null and used_at < now() - interval '1 day')").rowcount,
            "oauth_clients": conn.execute("delete from oauth_client c where c.created_at < now() - interval '1 day' "
                                          "and not exists (select 1 from oauth_grant g where g.client_id = c.id) "
                                          "and not exists (select 1 from oauth_code k where k.client_id = c.id)").rowcount}
