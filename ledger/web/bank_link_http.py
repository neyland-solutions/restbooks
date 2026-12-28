"""The page a bank link opens on, on the hosted site: /bank-link/<request id>.

An agent or a colleague can ask for a bank to be connected or reconnected (feeds.start_link, feeds.start_reconnect), and
what they get is this address, never Plaid's. The page is an ordinary signed-in page, so auth.Hosted has checked the
session before it shows, and it needs an authenticator code unless the firm's setting is "optional"
(mfa.check_bank_link): without one the person goes to the code page first and comes back. Its button posts to the API route that makes the Plaid link
(api/feeds.py, feeds.open_link) and sends the browser there. The address is worth nothing to anyone who cannot sign in.
"""
import html
import pathlib

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse
from starlette.routing import Route

from .. import feeds, mfa
from ..errors import CommandError, NeedsCode
from . import auth

HERE = pathlib.Path(__file__).resolve().parent


def routes() -> list[Route]:
    page = (HERE / "bank_link.html").read_text(encoding="utf-8")

    def show(who: dict, request_id: str):
        values = {"title": "Connect a bank", "message": "", "book": "", "action": "", "token": ""}
        status = 200
        try:
            mfa.check_bank_link(who["mfa_at"], who["mfa_policy"])
            r = feeds.link_request(who["conn"], who["firm_id"], request_id)
            values |= {"title": f"Reconnect {r['reconnects'] or 'the bank'}" if r["feed_id"] else "Connect a bank", "book": r["book"],
                       "action": f"/api/books/{r['book_id']}/bank/feeds/links/{r['id']}/open", "token": who["token"]}
        except NeedsCode:
            return RedirectResponse(auth.mfa_url(f"/bank-link/{request_id}"), 303, {"Cache-Control": "no-store"})
        except CommandError as e:
            values["message"], status = str(e), 404
        text = page.replace("{{message_hidden}}", "" if values["message"] else " hidden").replace("{{ask_hidden}}", " hidden" if values["message"] else "")
        for name, value in values.items():
            text = text.replace("{{" + name + "}}", html.escape(value, quote=True))
        return HTMLResponse(text, status, {"Cache-Control": "no-store"})

    async def bank_link(request: Request):
        return await run_in_threadpool(show, request.scope["ledger"], request.path_params["id"])

    return [Route("/bank-link/{id}", bank_link, methods=["GET"])]
