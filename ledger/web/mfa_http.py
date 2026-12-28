"""The pages of two-step sign-in: set up an authenticator app, enter its code at sign-in, turn it off. The rules and
the database side are in ledger/mfa.py. auth.Hosted sends a session that owes a code here until it is in; anyone else
comes by the account menu, or because they want to connect a bank.

Plain forms, no script, like the emailed-code pages (auth.open_routes). These paths are open to the guard because a
session that owes a code reaches nothing else; each one looks up the session itself. The posts must come from a page of
this site (auth.Hosted checks the Origin of every write).

    GET  /mfa           the code form, or the QR code when nothing is set up yet
    POST /mfa/check     code, next, remember (1: do not ask on this computer for mfa.REMEMBER_DAYS)
    POST /mfa/enroll    code, next, remember
    GET  /mfa/off       ask for one more code to turn it off for oneself
    POST /mfa/off       code
    POST /mfa/leave     give up: the session ends and the sign-in page opens
"""
import html
import logging
import pathlib

import segno
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse
from starlette.routing import Route

from .. import db, mfa, signin
from ..errors import CommandError
from . import auth

HERE = pathlib.Path(__file__).resolve().parent
WRONG = "That code is not right. Codes change every 30 seconds and each works once: wait for the next one and try again."
LOCKED = "Too many wrong codes. Wait an hour, then sign in again, or ask the firm's administrator."
ENDED = "Too many wrong codes, so this sign-in has ended. Sign in again."
UNREADABLE = "Your authenticator cannot be checked just now. Ask the firm's administrator."


def routes(settings: "auth.Settings") -> list[Route]:
    page = (HERE / "login_open.html").read_text(encoding="utf-8")
    esc = lambda value: html.escape(value or "", quote=True)

    def render(title: str, body: list[str], message: str = "", status: int = 200) -> HTMLResponse:
        text = page
        for name, value in {"title": esc(title), "message": esc(message), "message_hidden": "" if message else " hidden",
                            "body": "\n    ".join(body)}.items():
            text = text.replace("{{" + name + "}}", value)
        return HTMLResponse(text, status, headers={"Cache-Control": "no-store"})

    def go(url: str) -> RedirectResponse:
        return RedirectResponse(url, 303, headers={"Cache-Control": "no-store"})

    def leave_form() -> str:
        return ('<form class="again" method="post" action="/mfa/leave"><button class="signin-link" type="submit">'
                'Sign in as someone else</button></form>')

    def code_input(label: str) -> str:
        return (f'<label for="code">{label}</label><input id="code" name="code" type="text" inputmode="numeric" autocomplete="one-time-code" '
                f'pattern="[0-9 ]{{{mfa.DIGITS},{mfa.DIGITS + 2}}}" maxlength="{mfa.DIGITS + 2}" required autofocus>')

    def remember_box(ticked: bool) -> str:
        return (f'<label class="remember"><input type="checkbox" name="remember" value="1"{" checked" if ticked else ""}>'
                f'<span>Remember this computer for {mfa.REMEMBER_DAYS} days<span class="hint">Only if nobody else uses it.</span></span></label>')

    def code_page(who: dict, target: str, message: str = "", status: int = 200, ticked: bool = False) -> HTMLResponse:
        again = who["remembered"]           # this computer is remembered, and what they want to do takes a code even so
        return render("Enter your code", [
            '<p>This step needs a new code, even on a computer RestBooks remembers.</p>' if again else '',
            '<form class="code" method="post" action="/mfa/check">'
            f'<input type="hidden" name="next" value="{esc(target)}">' + code_input("6-digit code from your authenticator app")
            + ('' if again else remember_box(ticked)) + '<button class="btn btn-primary" type="submit">Continue</button></form>',
            '<p class="again">Lost your phone? Ask your firm\'s administrator to reset your authenticator.</p>',
            '<p class="again"><a href="/">Not now</a></p>' if again else leave_form()], message, status)

    def enroll_page(token: str, who: dict, target: str, message: str = "", status: int = 200, ticked: bool = False):
        everyone, banks = who["mfa_policy"] == "everyone", who["mfa_policy"] == "bank_links"
        if not who["owes_code"] and not mfa.offered():
            return render("Two-step sign-in", ['<a class="btn btn-primary" href="/">Back to RestBooks</a>'], mfa.NO_KEY, 503)
        with db.pooled() as c:
            secret = mfa.enrolling(c, token)
        if secret is None:
            return None
        text = mfa.secret_text(secret)
        qr = segno.make(mfa.uri(secret, who["email"] or "", settings.host), error="l", micro=False).svg_inline(scale=5, border=4, omitsize=True)
        return render("Set up two-step sign-in", [
            '<p>' + ("Your firm asks everyone for a code from an authenticator app when they sign in. " if everyone else
                     ("Connecting a bank needs this. " if banks else "")
                     + "Once it is on, signing in asks for a code from an authenticator app. ")
            + 'Google Authenticator, Microsoft Authenticator, 1Password and others all work.</p>',
            '<ol class="mfa-steps"><li>In the app, add an account and scan this code.</li>',
            f'<li class="mfa-qr" role="img" aria-label="QR code for your authenticator app">{qr}</li>',
            '<li>Type the 6-digit code the app shows.</li></ol>',
            f'<details class="mfa-key"><summary>Cannot scan it?</summary><p>Type this key into the app (time based, 6 digits):</p>'
            f'<code>{" ".join(text[i:i + 4] for i in range(0, len(text), 4))}</code></details>',
            '<form class="code" method="post" action="/mfa/enroll">'
            f'<input type="hidden" name="next" value="{esc(target)}">' + code_input("6-digit code from the app")
            + remember_box(ticked) + '<button class="btn btn-primary" type="submit">Turn on and continue</button></form>',
            '<p class="again">Apps you connected to RestBooks, such as Claude, will ask you to allow them again.</p>',
            leave_form() if who["owes_code"] else '<p class="again"><a href="/">Not now</a></p>'], message, status)

    def off_page(who: dict, message: str = "", status: int = 200) -> HTMLResponse:
        if who["mfa_policy"] == "everyone":
            return render("Two-step sign-in", ['<a class="btn btn-primary" href="/">Back to RestBooks</a>'],
                          "Your firm asks for two-step sign-in from everyone, so it cannot be turned off here.", 403)
        return render("Turn off two-step sign-in", [
            '<p>Your sign-ins will no longer ask for a code.'
            + (' To connect a bank you will have to set it up again.' if who["mfa_policy"] == "bank_links" else '') + '</p>',
            '<form class="code" method="post" action="/mfa/off">' + code_input("6-digit code from your authenticator app")
            + '<button class="btn btn-primary" type="submit">Turn off</button></form>',
            '<p class="again"><a href="/">Keep it on</a></p>'], message, status)

    def unreadable(e: CommandError) -> HTMLResponse:
        logging.getLogger("ledger.mfa").error("an authenticator could not be checked: %s", e)
        return render("Enter your code", [leave_form()], UNREADABLE, 503)

    def ended(message: str) -> HTMLResponse:
        answer = render("Sign in again", ['<a class="btn btn-primary" href="/login">Sign in</a>'], message, 429)
        answer.delete_cookie(settings.cookie, **settings.cookie_flags())
        return answer

    def with_session(request: Request, data: dict, answer, session: str):
        """The code was right: the session's new cookie, and the computer's if they asked to have it remembered."""
        answer.set_cookie(settings.cookie, session, max_age=int(settings.session_hours * 3600), **settings.cookie_flags())
        if data.get("remember") == "1":
            with db.pooled() as c:
                device = mfa.remember(c, session, request.cookies.get(settings.device_cookie))
            if device:
                answer.set_cookie(settings.device_cookie, device, max_age=mfa.REMEMBER_DAYS * 86400, **settings.cookie_flags())
        return answer

    def show(request: Request, message: str = "", status: int = 200):
        """Whatever this browser needs next: the sign-in page, the QR code, the code form, or where it was going."""
        token = request.cookies.get(settings.cookie)
        target = auth.safe_next(request.query_params.get("next"))
        who = auth.signed_in_as(token, settings.idle_minutes)
        if who is None:
            return go(auth.login_url(target))
        if who["mfa_at"] is not None:
            return go(target)
        try:
            enrolling = enroll_page(token, who, target, message, status)
        except CommandError as e:
            return unreadable(e)
        return enrolling or code_page(who, target, message, status)

    def check(request: Request, data: dict):
        target, token = auth.safe_next(data.get("next")), request.cookies.get(settings.cookie)
        try:
            with db.pooled() as c:
                outcome, session = mfa.check(c, token, data.get("code", "")[:40])
        except CommandError as e:
            return unreadable(e)
        if outcome == "ok":
            return with_session(request, data, go(target), session)
        if outcome in ("wrong", "locked"):
            who = auth.signed_in_as(token, settings.idle_minutes)
            if who is not None:
                return code_page(who, target, WRONG if outcome == "wrong" else LOCKED, 400 if outcome == "wrong" else 429, data.get("remember") == "1")
        if outcome == "ended":
            return ended(ENDED)
        return go(auth.mfa_url(target))         # no session, or nothing set up: the page sorts it out

    def enroll(request: Request, data: dict):
        target, token = auth.safe_next(data.get("next")), request.cookies.get(settings.cookie)
        try:
            with db.pooled() as c:
                outcome, session = mfa.enroll(c, token, data.get("code", "")[:40])
            if outcome == "wrong":
                who = auth.signed_in_as(token, settings.idle_minutes)
                return (who and enroll_page(token, who, target, WRONG, 400, data.get("remember") == "1")) or go(auth.mfa_url(target))
        except CommandError as e:
            return unreadable(e)
        if outcome != "ok":
            return go(auth.mfa_url(target))
        return with_session(request, data, go(target), session)

    def off(request: Request, data: dict | None = None):
        """The page (data None), or the code handed in."""
        token = request.cookies.get(settings.cookie)
        who = auth.signed_in_as(token, settings.idle_minutes)
        if who is None or who["owes_code"]:
            return go(auth.login_url())
        if who["mfa_at"] is None and not who["remembered"]:
            return go("/")                      # it is not on
        if data is None:
            return off_page(who)
        try:
            with db.pooled() as c:
                outcome = mfa.turn_off(c, token, data.get("code", "")[:40])
        except CommandError as e:
            return unreadable(e)
        if outcome == "ok":
            return render("Two-step sign-in is off", ['<p>You can turn it on again from the account menu.</p>',
                                                      '<a class="btn btn-primary" href="/">Back to RestBooks</a>'])
        if outcome == "ended":
            return ended(ENDED)
        if outcome in ("wrong", "locked"):
            return off_page(who, WRONG if outcome == "wrong" else LOCKED, 400 if outcome == "wrong" else 429)
        return off_page(who) if outcome == "required" else go("/")

    def leave(request: Request):
        with db.pooled() as c:
            signin.close_session(c, request.cookies.get(settings.cookie))
        answer = go("/login?signed_out=1")
        answer.delete_cookie(settings.cookie, **settings.cookie_flags())
        return answer

    async def show_route(request: Request):
        return await run_in_threadpool(show, request)

    async def check_route(request: Request):
        return await run_in_threadpool(check, request, await auth.read_form(request))

    async def enroll_route(request: Request):
        return await run_in_threadpool(enroll, request, await auth.read_form(request))

    async def off_route(request: Request):
        return await run_in_threadpool(off, request, await auth.read_form(request) if request.method == "POST" else None)

    async def leave_route(request: Request):
        return await run_in_threadpool(leave, request)

    return [Route("/mfa", show_route, methods=["GET"]), Route("/mfa/check", check_route, methods=["POST"]),
            Route("/mfa/enroll", enroll_route, methods=["POST"]), Route("/mfa/off", off_route, methods=["GET", "POST"]),
            Route("/mfa/leave", leave_route, methods=["POST"])]
