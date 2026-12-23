"""The agent tool server over HTTP: POST /mcp on the hosted web app (MCP "streamable HTTP"). Ported from
practice management (pm/web/mcp_http.py).

The tools are the ones in ledger/server.py; this module is only the door. It exists when LEDGER_MCP_HTTP=1.

Every request stands alone:

- It must carry `Authorization: Bearer <token>`: an agent's token (python -m ledger agent create), or a
  connector's access token, which acts as the staff member who allowed it (ledger/oauth.py). The token is
  looked up in the database on every request, so revoking an agent or a connector, or turning the person
  off, stops it at once. A 401 says where a connector finds out how to sign in (WWW-Authenticate). There is no tokenless mode
  here, and a staff session cookie is never read: a browser signed in to the screens cannot drive this.
- Who is calling goes into a context variable for that request only (server._caller): the token's firm
  and its agent actor. Two agents of two firms can be served by the same process at the same moment and
  never meet.
- No session is kept between requests ("stateless") and every answer is one JSON body, not a stream. The
  transport is built for the request and gone when it ends, so it does not matter which copy of the app a
  request lands on, or that the host froze the copy in between.

Refused before any tool is reached: a request from a web page of another site (an Origin header that is
not this site's), a body over MAX_BODY_BYTES, and an address that has sent too many bad tokens
(FAILED_LIMIT in signin.RATE_SECONDS, counted in the signin_rate table like sign-ins).
"""
import json
import logging

from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import Response

from .. import agents, db, oauth, server, signin
from . import auth, oauth_http

# The transport says "started" and "shutting down" once per request here; that is not news.
for _name in ("mcp.server.streamable_http_manager", "mcp.server.streamable_http"):
    logging.getLogger(_name).setLevel(logging.WARNING)
MAX_TOKEN_CHARS = 200
MAX_BODY_BYTES = 1024 * 1024     # a tool call is a name and a few arguments; import_bank_rows carries a statement's lines
RATE_KIND = "mcp_failed"         # signin_rate.kind for bad tokens, keyed by client address
FAILED_LIMIT = 20                # bad tokens one address may send in a window; after that its requests are turned away unread
# The transport's own Host and Origin lists are for a server on a developer's machine. Here auth.Hosted has
# already checked the Host, and the Origin rule is ours (see _origin_ok).
_NO_HOST_LIST = TransportSecuritySettings(enable_dns_rebinding_protection=False)


def _plain(status: int, text: str, headers=None) -> Response:
    return Response(json.dumps({"error": text}), status, {"Cache-Control": "no-store", **(headers or {})}, "application/json")


def _unauthorized(settings: auth.Settings) -> Response:
    """The same answer for no token, a malformed one, an unknown one and a revoked one. It names the protected
    resource metadata, which is how a connector learns to sign in (MCP authorization, RFC 9728)."""
    return Response(status_code=401, headers={"WWW-Authenticate": oauth_http.challenge(settings), "Cache-Control": "no-store"})


def _origin_ok(request: Request, settings: auth.Settings) -> bool:
    """Agents are programs and send no Origin. A browser always sends one on a cross-site POST, so a
    request with an Origin that is not this site's is a web page trying to use a pasted token."""
    origin = request.headers.get("origin")
    return origin is None or origin.rstrip("/") == settings.base_url


def _token(request: Request) -> str:
    scheme, _, token = (request.headers.get("authorization") or "").partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token.startswith((agents.TOKEN_PREFIX, oauth.ACCESS_PREFIX)) or len(token) > MAX_TOKEN_CHARS \
            or not token.isascii():
        return ""
    return token


def _admit(token: str, address: str):
    """(caller, too_many). One pooled connection, given back before any tool runs. An address over the
    limit is turned away without its token being looked at, right or wrong. The caller is what the tools
    read for this request (server._who, server._conn, server._via): an agent acts as itself; a connector as
    the staff member who allowed it, recorded as arriving by that connector."""
    with db.pooled() as c:
        if signin.hits(c, RATE_KIND, address) >= FAILED_LIMIT:
            return None, True
        if token.startswith(oauth.ACCESS_PREFIX):
            who = oauth.authenticate(c, token)
            caller = who and {"firm_id": who["firm_id"], "actor_id": who["actor_id"], "firm_name": who["firm_name"],
                              "name": f"{who['name']} via {who['client_name']}", "via": f"connector: {who['client_name']}"[:60],
                              "staff": who["name"], "role": who["role"]}
        else:
            agent = agents.authenticate(c, token)
            caller = agent and {"firm_id": agent["firm_id"], "actor_id": agent["actor_id"], "firm_name": agent["firm_name"],
                                "name": agent["name"]}
        if caller is None:
            signin.hit(c, RATE_KIND, address)
        return caller, False


class Endpoint:
    """The ASGI app behind /mcp."""

    def __init__(self, settings: auth.Settings):
        self.settings = settings

    async def __call__(self, scope, receive, send):
        request = Request(scope, receive)
        answer = await self._refusal_or_caller(request)
        if isinstance(answer, Response):
            await answer(scope, receive, send)
            return
        answer["base_url"] = self.settings.base_url     # for links a tool hands back (statement_package's download_url)
        mark = server._caller.set(answer)
        try:
            # A manager per request: its task group is this request's own, opened here and closed here.
            # Stateless, so there is no session to find again; JSON, so no stream stays open.
            manager = StreamableHTTPSessionManager(app=server.mcp._lowlevel_server, stateless=True, json_response=True,
                                                   security_settings=_NO_HOST_LIST, max_request_body_size=MAX_BODY_BYTES)
            async with manager.run():
                await manager.handle_request(scope, receive, send)
        finally:
            server._caller.reset(mark)
            held = answer.pop("conn", None)     # a tool gives its connection back itself (server.refusing); this is the net under it
            if held is not None:
                held.close()                    # the tool may still be running on its thread: nothing it does may reach another request
                db.checkin(held)

    async def _refusal_or_caller(self, request: Request):
        if not _origin_ok(request, self.settings):
            return _plain(403, "Refused: this endpoint is for agents, not for web pages.")
        token = _token(request)
        if not token:
            return _unauthorized(self.settings)     # no query: a scanner without a token does not wake the database
        if request.method != "POST":
            # No stream to listen on and no session to delete: the protocol says to answer 405.
            return Response(status_code=405, headers={"Allow": "POST", "Cache-Control": "no-store"})
        length = request.headers.get("content-length") or ""
        if length.isdigit() and int(length) > MAX_BODY_BYTES:
            return _plain(413, "Request body too large.")
        caller, too_many = await run_in_threadpool(_admit, token, auth.client_address(request, self.settings))
        if too_many:
            return _plain(429, "Too many requests with a bad token from this address. Wait a few minutes.",
                          {"Retry-After": str(signin.RATE_SECONDS)})
        if caller is None:
            return _unauthorized(self.settings)
        return caller           # what the tools read for this request; never stored anywhere else
