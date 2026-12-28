"""Connectors over the web: the OAuth 2.1 routes an MCP client (Claude's custom connector) uses to get a token
that acts as a signed-in staff member. The database side, and the rules, are in ledger/oauth.py. Only when
the tool server is on (LEDGER_MCP_HTTP=1).

How it goes, as the MCP authorization spec has it:

1. The client posts to /mcp with no token and gets 401 with `WWW-Authenticate: Bearer resource_metadata=...`.
2. It reads /.well-known/oauth-protected-resource/mcp (this site is its own authorization server), then
   /.well-known/oauth-authorization-server.
3. It registers at /oauth/register and gets a client_id. That grants nothing.
4. It sends the person's browser to /oauth/authorize. That page needs a session like any other, so someone not
   signed in goes through /login (and their authenticator code, with two-step sign-in on) first and comes back. The page says which client is asking, who they are
   signed in as, and where they will be sent; Allow posts to /oauth/allow from the page (a write, so it must
   carry the session's write token, as every write from the screens does) and the browser goes back to the
   client with a code.
5. The client exchanges the code, with its PKCE verifier, at /oauth/token, and later refreshes there.

register, token and revoke are posted by programs, so they are open paths that take no Origin and read no
cookie (auth.MACHINE_PATHS). authorize and allow are ordinary signed-in routes.
"""
import html
import json
import pathlib
from urllib.parse import urlencode, urlsplit, urlunsplit

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from .. import db, oauth, signin
from ..errors import CommandError
from . import auth

HERE = pathlib.Path(__file__).resolve().parent
MAX_BODY_BYTES = 16384
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def resource(settings: auth.Settings) -> str:
    return settings.base_url + auth.MCP_PATH


def resource_metadata_url(settings: auth.Settings) -> str:
    return settings.base_url + "/.well-known/oauth-protected-resource" + auth.MCP_PATH


def challenge(settings: auth.Settings) -> str:
    """The WWW-Authenticate header /mcp sends with a 401: where a client finds out how to sign in."""
    return f'Bearer resource_metadata="{resource_metadata_url(settings)}"'


def _json(body: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status, NO_STORE)


def _error(code: str, description: str, status: int = 400) -> JSONResponse:
    return _json({"error": code, "error_description": description}, status)


def _with_query(uri: str, params: dict) -> str:
    u = urlsplit(uri)
    q = (u.query + "&" if u.query else "") + urlencode({k: v for k, v in params.items() if v is not None})
    return urlunsplit((u.scheme, u.netloc, u.path, q, u.fragment))


async def _body(request: Request) -> dict | None:
    """A form (or JSON) body as a dict of strings; None when it is too big or not either."""
    length = request.headers.get("content-length") or "0"
    if not length.isdigit() or int(length) > MAX_BODY_BYTES:
        return None
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        return None
    kind = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if kind == "application/json":
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            return None
        return data if isinstance(data, dict) else None
    if kind == "application/x-www-form-urlencoded":
        from urllib.parse import parse_qsl
        try:
            return dict(parse_qsl(raw.decode("utf-8"), keep_blank_values=True))
        except (UnicodeDecodeError, ValueError):
            return None
    return None


def routes(settings: auth.Settings) -> list[Route]:
    page = (HERE / "connector.html").read_text(encoding="utf-8")
    hosts = settings.connector_hosts
    issuer = settings.base_url

    def protected_resource(request: Request):
        return _json({"resource": resource(settings), "authorization_servers": [issuer], "scopes_supported": [oauth.SCOPE],
                      "bearer_methods_supported": ["header"], "resource_name": "RestBooks"})

    def authorization_server(request: Request):
        return _json({
            "issuer": issuer,
            "authorization_endpoint": issuer + "/oauth/authorize",
            "token_endpoint": issuer + "/oauth/token",
            "registration_endpoint": issuer + "/oauth/register",
            "revocation_endpoint": issuer + "/oauth/revoke",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
            "revocation_endpoint_auth_methods_supported": ["none"],
            "scopes_supported": [oauth.SCOPE],
        })

    # ---- registration

    def _register(address: str, body: dict):
        with db.pooled() as c:
            if signin.hit(c, "oauth_register", address) > oauth.REGISTER_LIMIT:
                return _error("too_many_requests", "Too many registrations from this address. Wait a few minutes.", 429)
            try:
                cl = oauth.register(c, body.get("client_name"), body.get("redirect_uris"), hosts)
            except CommandError as e:
                return _error("invalid_redirect_uri", str(e))
        return _json({"client_id": cl["id"], "client_id_issued_at": int(cl["created_at"].timestamp()), "client_name": cl["name"],
                      "redirect_uris": cl["redirect_uris"], "grant_types": ["authorization_code", "refresh_token"],
                      "response_types": ["code"], "token_endpoint_auth_method": "none", "scope": oauth.SCOPE}, 201)

    async def register(request: Request):
        body = await _body(request)
        if body is None:
            return _error("invalid_client_metadata", "Send the client's metadata as JSON.")
        return await run_in_threadpool(_register, auth.client_address(request, settings), body)

    # ---- the consent page and the yes

    def _check(c, q: dict):
        """(client, redirect_uri, scope, None) for a sound request, or (client, redirect_uri, None, (error, words)).
        client or redirect_uri None means the client cannot be trusted with an answer: show the error here."""
        cl = oauth.client(c, q.get("client_id"))
        if cl is None:
            return None, None, None, ("invalid_client", "This connector is not registered here. Add it again in the app you came from.")
        uri = q.get("redirect_uri") or (cl["redirect_uris"][0] if len(cl["redirect_uris"]) == 1 else "")
        if not oauth.redirect_matches(cl["redirect_uris"], uri):
            return cl, None, None, ("invalid_request", "The address to send you back to is not one this connector registered.")
        if q.get("response_type") != "code":
            return cl, uri, None, ("unsupported_response_type", "Only response_type=code is supported.")
        if q.get("code_challenge_method") != "S256" or not (43 <= len(q.get("code_challenge") or "") <= 128):
            return cl, uri, None, ("invalid_request", "PKCE with S256 is required.")
        if q.get("resource") and q["resource"].rstrip("/") not in (resource(settings), issuer):
            return cl, uri, None, ("invalid_target", "That resource is not this site's tool server.")
        scope = oauth.scope_ok(q.get("scope"))
        if scope is None:
            return cl, uri, None, ("invalid_scope", f"The only scope offered is {oauth.SCOPE}.")
        return cl, uri, scope, None

    def _page(title: str, message: str, request_q: dict | None = None, cl=None, who=None, uri=None) -> HTMLResponse:
        values = {"title": title, "message": message, "message_hidden": "" if message else " hidden",
                  "ask_hidden": " hidden" if request_q is None else "",
                  "client": cl["name"] if cl else "", "staff": who["staff"] if who else "", "firm": who["firm_name"] if who else "",
                  "returns_to": urlsplit(uri).hostname if uri else "", "request": json.dumps(request_q or {}),
                  "token": who["token"] if who and request_q is not None else ""}
        text = page
        for name, value in values.items():
            text = text.replace("{{" + name + "}}", html.escape(value, quote=True))
        return HTMLResponse(text, 200 if request_q is not None else 400, NO_STORE)

    def _owes_code(who: dict) -> bool:
        """A session on a remembered computer entered no code, and allowing a connector takes one (oauth.allow)."""
        return who["mfa_at"] is None and signin.owes_code(who["conn"], who["actor_id"])

    def _authorize(who: dict, q: dict):
        cl, uri, scope, problem = _check(who["conn"], q)
        if problem and (cl is None or uri is None):
            return _page("This connector cannot sign in", problem[1])
        if problem:
            return Response(status_code=303, headers={"Location": _with_query(uri, {"error": problem[0], "error_description": problem[1],
                                                                                    "state": q.get("state")}), **NO_STORE})
        if _owes_code(who):
            return Response(status_code=303, headers={"Location": auth.mfa_url("/oauth/authorize?" + urlencode(q)), **NO_STORE})
        keep = {k: q.get(k) for k in ("client_id", "redirect_uri", "state", "code_challenge", "code_challenge_method", "scope", "resource",
                                      "response_type")}
        keep["redirect_uri"] = uri
        return _page("Allow access to RestBooks?", "", keep, cl, who, uri)

    async def authorize(request: Request):
        """The consent page. auth.Hosted has checked the session (someone signed out went to /login first)."""
        who = request.scope.get("ledger")
        if who is None:
            return _page("Sign in first", "Sign in to RestBooks, then try again.")
        return await run_in_threadpool(_authorize, who, dict(request.query_params))

    def _allow(who: dict, q: dict, yes: bool):
        cl, uri, scope, problem = _check(who["conn"], q)
        if problem and (cl is None or uri is None):
            return _json({"error": problem[1]}, 400)
        if problem:
            return _json({"redirect": _with_query(uri, {"error": problem[0], "state": q.get("state")})})
        if not yes:
            return _json({"redirect": _with_query(uri, {"error": "access_denied", "error_description": "The person said no.",
                                                        "state": q.get("state")})})
        if _owes_code(who):
            return _json({"error": "Enter the code from your authenticator app first. Reload the page."}, 403)
        resource_given = (q.get("resource") or "").rstrip("/") or None
        code = oauth.allow(who["conn"], {"actor_id": who["actor_id"], "firm_id": who["firm_id"], "mfa_at": who["mfa_at"]}, cl, uri, q["code_challenge"], scope,
                           resource_given)
        return _json({"redirect": _with_query(uri, {"code": code, "state": q.get("state"), "iss": issuer})})

    async def allow(request: Request):
        """Allow or Deny from the consent page: JSON {"request": {...the page's request...}, "allow": true}. A write
        from a page of this site with the session's write token (auth.Hosted checks both). Answers {"redirect": url}."""
        who = request.scope.get("ledger")
        body = await _body(request)
        if who is None or body is None or not isinstance(body.get("request"), dict):
            return _json({"error": "Reload the page and try again."}, 400)
        q = {k: v for k, v in body["request"].items() if isinstance(v, str)}
        return await run_in_threadpool(_allow, who, q, body.get("allow") is True)

    # ---- tokens

    def _client_id(request: Request, body: dict) -> str:
        """client_id from the body, or from HTTP Basic (a client that sends an empty secret that way)."""
        if body.get("client_id"):
            return body["client_id"]
        import base64
        scheme, _, value = (request.headers.get("authorization") or "").partition(" ")
        if scheme.lower() == "basic":
            try:
                from urllib.parse import unquote
                return unquote(base64.b64decode(value).decode("utf-8").split(":", 1)[0])
            except (ValueError, UnicodeDecodeError):
                return ""
        return ""

    def _token(address: str, client_id: str, body: dict):
        grant = body.get("grant_type")
        with db.pooled() as c:
            if signin.hits(c, "oauth_failed", address) >= oauth.FAILED_LIMIT:
                return _error("too_many_requests", "Too many refused requests from this address. Wait a few minutes.", 429)
            if oauth.client(c, client_id) is None:
                signin.hit(c, "oauth_failed", address)
                return _error("invalid_client", "Unknown client_id.", 401)
            if grant == "authorization_code":
                out = oauth.exchange_code(c, client_id, body.get("code"), body.get("redirect_uri"), body.get("code_verifier"),
                                          (body.get("resource") or "").rstrip("/") or None)
            elif grant == "refresh_token":
                out = oauth.refresh(c, client_id, body.get("refresh_token"))
            else:
                return _error("unsupported_grant_type", "Use authorization_code or refresh_token.")
            if out is None:
                signin.hit(c, "oauth_failed", address)
                return _error("invalid_grant", "That code or refresh token is not good (used, expired, revoked, or not this client's).")
        return _json(out)

    async def token(request: Request):
        body = await _body(request)
        if body is None:
            return _error("invalid_request", "Send the request as a form.")
        body = {k: v for k, v in body.items() if isinstance(v, str)}
        return await run_in_threadpool(_token, auth.client_address(request, settings), _client_id(request, body), body)

    def _revoke(client_id: str, value: str):
        with db.pooled() as c:
            oauth.revoke_token(c, client_id, value)
        return Response(status_code=200, headers=NO_STORE)

    async def revoke(request: Request):
        body = await _body(request)
        if body is None:
            return _error("invalid_request", "Send the request as a form.")
        body = {k: v for k, v in body.items() if isinstance(v, str)}
        return await run_in_threadpool(_revoke, _client_id(request, body), body.get("token") or "")

    return [
        Route("/.well-known/oauth-protected-resource", protected_resource, methods=["GET"]),
        Route("/.well-known/oauth-protected-resource" + auth.MCP_PATH, protected_resource, methods=["GET"]),
        Route("/.well-known/oauth-authorization-server", authorization_server, methods=["GET"]),
        Route("/oauth/register", register, methods=["POST"]),
        Route("/oauth/authorize", authorize, methods=["GET"]),
        Route("/oauth/allow", allow, methods=["POST"]),
        Route("/oauth/token", token, methods=["POST"]),
        Route("/oauth/revoke", revoke, methods=["POST"]),
    ]
