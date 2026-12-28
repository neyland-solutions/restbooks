"""The web app: the JSON API under /api, and the static single-page client.

Two modes, decided at start-up from the environment (auth.Settings.from_env; ledger/web/auth.py has the rules):

- Local, the default. It binds 127.0.0.1 (see serve), answers only requests addressed to 127.0.0.1 or
  localhost (a page on another site cannot reach it by pointing a host name at this machine), and takes a
  write only with this process's token, which only a page served from here can read (LocalOnly).
- Hosted, when sign-in is configured (LEDGER_NEON_AUTH_URL and LEDGER_BASE_URL). Every page and /api route
  needs a session (with an authenticator code entered, if the person owes one); the firm and the staff actor are the signed-in person's; each request takes its own
  connection from the pool (auth.Hosted). With LEDGER_MCP_HTTP=1 the agent tool server answers on /mcp.

A host (Vercel) imports this module and serves `app`, at the bottom, which builds itself from the
environment. Without a hosted database address `app` is None: local runs go through serve().
"""
import contextlib
import os
import pathlib
import re
import secrets
import sys
import threading
import webbrowser

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import api, auth
from .core import Site, error
from .. import db
from ..errors import CommandError

STATIC = pathlib.Path(__file__).resolve().parent / "static"
LOCAL_HOST = re.compile(r"^(127\.0\.0\.1|localhost)(:\d{1,5})?$")
HEADERS = auth.security_headers()


class LocalOnly:
    """Refuse anything that is not this machine talking to itself, and any write without the token."""

    def __init__(self, app, token: str):
        self.app, self.token = app, token

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k: v.decode("latin-1") for k, v in scope["headers"]}
        host = headers.get(b"host", "").lower()
        api_call = scope["path"].startswith("/api/")
        refuse = None
        if not LOCAL_HOST.match(host):
            refuse = "This app answers only on 127.0.0.1 or localhost."
        elif api_call and headers.get(b"sec-fetch-site", "same-origin") not in ("same-origin", "none"):
            refuse = "Requests from another site are refused."
        elif scope["method"] not in ("GET", "HEAD"):
            origin = headers.get(b"origin")
            if origin is not None and origin.lower() != f"http://{host}":
                refuse = "Writes from another origin are refused."
            elif not secrets.compare_digest(headers.get(b"x-ledger-token", "").encode(), self.token.encode()):
                refuse = "This write did not carry the session token. Reload the page."
        if refuse:
            return await error(refuse, 403)(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                extra = HEADERS + [(b"cache-control", b"no-store" if api_call else b"no-cache")]
                names = {k for k, _ in extra}
                message["headers"] = [h for h in message.get("headers", []) if h[0].lower() not in names] + extra
            await send(message)
        await self.app(scope, receive, send_with_headers)


def create_app(conn=None, firm: str | None = None, staff: str | None = None, settings: auth.Settings | None = None, http=None,
               mailer=None) -> Starlette:
    """The app. settings default to the environment (given a connection, to local mode); raises
    auth.ConfigError when they do not allow a start.

    Local: the app for one firm. conn defaults to db.connect(); firm to LEDGER_FIRM or the only firm; staff
    to LEDGER_STAFF or "Staff" (the actor recorded on every write made from the screens).
    Hosted: conn, firm and staff are not used (each request has its session's); http is the client used to
    reach Neon Auth or the OpenID provider, and mailer what sends sign-in codes (tests pass fakes for both).
    Nothing is asked of the database here."""
    if settings is None:
        settings = auth.Settings() if conn is not None else auth.Settings.from_env()
    hosted = not settings.dev_mode
    site = Site(conn, firm, staff, hosted=hosted)

    async def index(request):
        return FileResponse(STATIC / "index.html")

    async def no_such_path(request):
        return error("There is no such API path.", 404)

    routes = [
        *api.routes(),
        Route("/api/{rest:path}", no_such_path, methods=["GET", "POST"]),
        Mount("/static", StaticFiles(directory=STATIC), name="static"),
        Route("/", index),
    ]
    if not hosted:
        app = Starlette(routes=routes)
        app.state.site, app.state.auth = site, settings
        app.add_middleware(LocalOnly, token=site.token)
        return app

    @contextlib.asynccontextmanager
    async def lifespan(app):
        yield
        await run_in_threadpool(db.close_pool)

    verifier, provider = settings.neon(http), settings.oidc(http)
    from . import bank_link_http, mfa_http
    routes += auth.routes(settings, verifier, provider, mailer or settings.mailer())
    routes += mfa_http.routes(settings)         # two-step sign-in: the authenticator code
    routes += bank_link_http.routes()           # where a bank link opens, for a signed-in person
    if settings.mcp_http:
        # Imported only when it is on: the tool server and the MCP package are not loaded otherwise.
        from . import downloads_http, mcp_http, oauth_http
        routes.append(Route(auth.MCP_PATH, endpoint=mcp_http.Endpoint(settings)))
        routes.append(Route(downloads_http.ROUTE, downloads_http.download, methods=["GET", "HEAD"]))   # one-time links from tools
        routes += oauth_http.routes(settings)      # connectors: a person lets an app such as Claude act as them (ledger/oauth.py)
    app = Starlette(routes=routes, lifespan=lifespan, exception_handlers={db.SchemaBehind: auth.schema_behind})
    app.state.site, app.state.auth, app.state.neon, app.state.oidc = site, settings, verifier, provider
    app.add_middleware(auth.Hosted, settings=settings)
    return app


def serve(port: int = 8765, open_browser: bool = False, real: bool = False) -> int:
    """python -m ledger web. Refuses a plain run that would open the default (real) books."""
    hosted_db = db.hosted()
    if not real and (hosted_db or not os.environ.get("LEDGER_DEV_HOME")):
        print("Not started: this would open the real books "
              + ("(LEDGER_DATABASE_URL is set)." if hosted_db else "(LEDGER_DEV_HOME is not set)."))
        print("For the demo book:   set LEDGER_DEV_HOME=%USERPROFILE%\\restbooks-demo   then run this again.")
        print("For the real books:  python -m ledger web --real")
        return 1
    import uvicorn
    try:
        site_app = app if app is not None else create_app()
    except (CommandError, auth.ConfigError) as e:
        print(e)
        return 1
    site, settings = site_app.state.site, site_app.state.auth
    if settings.dev_mode:
        url = f"http://127.0.0.1:{port}/"
        print(f"RestBooks web: {url}   firm: {site.firm_name}   data: {site.data_home}   writes recorded as: {site.staff}")
        print("Local only. Ctrl+C stops it.")
    else:
        # Sign-in is on: the same app a host would run, on this machine, for a trial. It answers only at
        # LEDGER_BASE_URL, so that must name this machine and this port (http://localhost:<port>).
        url = settings.base_url + "/"
        print(f"RestBooks web, sign-in on: {url}   data: {'hosted database' if hosted_db else db.dev_home().name}"
              f"   agents on /mcp: {'yes' if settings.mcp_http else 'no'}")
        print("Bound to 127.0.0.1 only. Ctrl+C stops it.")
    sys.stdout.flush()
    if open_browser:
        threading.Timer(1.0, webbrowser.open, (url,)).start()
    uvicorn.run(site_app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
    return 0


def _from_environment():
    """The app a host serves. Built only where there is a hosted database or the host itself says so
    (LEDGER_DATABASE_URL or VERCEL): importing this module on a development machine must never open a
    database, least of all the default local one, which may hold real books. Incomplete settings stop the
    import with the name of what is missing (auth.ConfigError)."""
    if not (db.hosted() or db.serverless()):
        return None
    return create_app()


app = _from_environment()
