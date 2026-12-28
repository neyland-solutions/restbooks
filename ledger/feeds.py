"""Bank feeds: connect a book's bank and card accounts through Plaid so their activity reaches the bank inbox
without files. Lines from a feed go through bank.import_lines like any other import, so rules, suggestions,
matching and review are the same as for a statement or a download.

Flow:
  start_link    asks for a bank to be connected. That makes a request (bank_link_request), open for REQUEST_DAYS, and
                nothing at Plaid: whoever asked, a person or an agent, never gets a Plaid address from it.
  open_link     a staff member opens the request, signed in and, unless the firm turned that off, with an authenticator code entered (the hosted app
                lets nobody else reach it), and only then is a Plaid hosted link made, for OPEN_MINUTES. The bank login
                happens on Plaid's page, never in RestBooks. Anyone holding a Plaid address can use it while it lasts,
                so it is handed to that browser only, is not stored, and is in no list, tool answer or audit row.
  check_links   once the link is finished, trades Plaid's one-time token for the connection (bank_feed) and lists
                the bank's accounts (bank_feed_account). Plaid keeps a finished link's token for six hours only, so
                nobody has to remember: Plaid tells the hosted app the moment a link is finished (WEBHOOK_PATH,
                collect_notice), and the daily pass looks too (collect_all).
  link_account  says which ledger account a bank account feeds, and from what date. Nothing is imported for a bank
                account until it is linked.
  sync          pulls what is new (Plaid's /transactions/sync, from the saved cursor) into the inbox. Settled
                transactions only: a pending one arrives once it posts. The host runs it daily (sync_all); staff
                and agents can run it any time.
  start_reconnect  makes the same kind of request for a connection the bank wants a new login for (many banks ask about once a
                year). The connection, its accounts and what they feed stay as they are; check_links, Plaid's notice or
                the daily pass sees that it is done.
                A bank that gave its permission for a limited time is shown as one to reconnect WARN_DAYS before it
                runs out (access_ends_at, read at each sync), so it need not stop first.
  remove_feed   ends the connection at Plaid (which also stops Plaid's billing for it).

Each firm that runs RestBooks brings its own Plaid account. Settings, from the environment:
  PLAID_CLIENT_ID, PLAID_SECRET   the firm's Plaid keys
  PLAID_ENV                       sandbox (default) or production
  PLAID_CLIENT_NAME               the name Plaid's page shows the person linking (default RestBooks)
  LEDGER_FEED_KEY                 32 random bytes, base64: encrypts the access tokens stored in the database.
                                  Losing it means every bank must be linked again. Make one with
                                  `python -m ledger feeds new-key` and keep it with the other secrets.

Plaid signs amounts from the bank's side: positive is money leaving the account, for checking and cards alike.
A bank line is signed from the account's side the same way for both (money out negative), so the sign flips.
"""
import base64
import binascii
import logging
import os
import secrets
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from . import audit, bank
from .commands import _date, _tx, _uuid, book as _book, resolve_account
from .errors import CommandError

log = logging.getLogger("ledger.feeds")

PLAID_URLS = {"sandbox": "https://sandbox.plaid.com", "production": "https://production.plaid.com"}
REQUEST_DAYS = 7              # how long a request to connect or reconnect a bank can be opened
OPEN_MINUTES = 30             # how long the Plaid page made for a person who opens one lasts
WARN_DAYS = 7                 # how long before a bank's permission runs out it is shown as one to reconnect
WEBHOOK_PATH = "/plaid/webhook"     # where Plaid tells the hosted app that a link was finished (web/auth.py)
PAGE = 500                    # transactions per /transactions/sync call (Plaid's most)
RESTARTS = 3                  # times a sync starts its pages over when the bank changed data mid-way
HISTORY_DAYS = 730            # history asked for when a bank is first linked (Plaid's most)
ATTENTION = {"ITEM_LOGIN_REQUIRED", "PENDING_EXPIRATION", "ITEM_LOCKED", "USER_PERMISSION_REVOKED", "ACCESS_NOT_GRANTED",
             "NO_ACCOUNTS", "INVALID_ACCESS_TOKEN", "ITEM_NOT_FOUND"}
NOT_SET_UP = ("Bank feeds are not set up on this server: {missing} is not set. The firm's own Plaid keys go in "
              "PLAID_CLIENT_ID and PLAID_SECRET, and LEDGER_FEED_KEY holds the key that encrypts bank connections.")
SYSTEM_ACTOR = "Bank feed"    # who the daily sync's imports are recorded as


class FeedError(CommandError):
    """Plaid refused or failed. code is Plaid's error_code when it gave one."""

    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        self.code = code


# ---- settings and the token key

def configured(env=None) -> list[str]:
    """The settings that are missing; empty when feeds can run."""
    env = os.environ if env is None else env
    return [n for n in ("PLAID_CLIENT_ID", "PLAID_" + "SECRET", "LEDGER_FEED_KEY") if not env.get(n)]


def _key(env=None) -> bytes:
    env = os.environ if env is None else env
    raw = env.get("LEDGER_FEED_KEY")
    if not raw:
        raise CommandError(NOT_SET_UP.format(missing="LEDGER_FEED_KEY"))
    try:
        key = base64.urlsafe_b64decode(raw.strip() + "=" * (-len(raw.strip()) % 4))
    except (binascii.Error, ValueError):
        key = b""
    if len(key) != 32:
        raise CommandError("LEDGER_FEED_KEY must be 32 random bytes in base64. Make one with python -m ledger feeds new-key.")
    return key


def new_key() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")


def seal(token: str, env=None) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(_key(env)).encrypt(nonce, token.encode(), b"restbooks-feed")


def unseal(blob: bytes, env=None) -> str:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    blob = bytes(blob)
    if len(blob) < 13:
        raise CommandError("This bank connection has no token. Link the bank again.")
    try:
        return AESGCM(_key(env)).decrypt(blob[:12], blob[12:], b"restbooks-feed").decode()
    except InvalidTag:
        raise CommandError("This bank connection cannot be read with the LEDGER_FEED_KEY set now (the key changed?). "
                           "Set the key it was made with, or link the bank again.") from None


# ---- Plaid

class Plaid:
    """The few Plaid calls RestBooks makes. call(path, body) -> the JSON answer, or FeedError."""

    def __init__(self, client_id: str, secret: str, env: str = "sandbox", client_name: str = "RestBooks", http=None):
        if env not in PLAID_URLS:
            raise CommandError("PLAID_ENV must be sandbox or production.")
        self.base, self.env, self.client_name = PLAID_URLS[env], env, client_name
        self._auth = {"PLAID-CLIENT-ID": client_id, "PLAID-SECRET": secret}
        self._http = http

    def __repr__(self):
        return f"Plaid({self.env})"     # never the keys

    @classmethod
    def from_env(cls, env=None, http=None) -> "Plaid":
        env = os.environ if env is None else env
        missing = [n for n in configured(env) if n != "LEDGER_FEED_KEY"]
        if missing:
            raise CommandError(NOT_SET_UP.format(missing=" and ".join(missing)))
        return cls(env["PLAID_CLIENT_ID"], env["PLAID_" + "SECRET"], (env.get("PLAID_ENV") or "sandbox").lower(),
                   env.get("PLAID_CLIENT_NAME") or "RestBooks", http)

    def call(self, path: str, body: dict) -> dict:
        import httpx
        http = self._http or httpx.Client(timeout=60)
        try:
            r = http.post(self.base + path, json=body, headers=self._auth)
        except httpx.HTTPError:
            raise FeedError("Plaid could not be reached. Nothing was changed; try again in a few minutes.") from None
        finally:
            if self._http is None:
                http.close()
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code >= 400 or "error_code" in data:
            code = data.get("error_code")
            said = data.get("display_message") or data.get("error_message") or f"HTTP {r.status_code}"
            raise FeedError(f"Plaid refused {path}: {said}" + (f" ({code})" if code else ""), code)
        return data


_provider = Plaid.from_env      # tests put a fake here


def provider():
    return _provider()


# ---- reading

# a bank_feed row whose permission is about to run out (it still works), and one a person must reconnect for any reason
ENDS_SOON = f"(status = 'active' and access_ends_at is not null and access_ends_at <= now() + interval '{WARN_DAYS} days')"
TO_RECONNECT = f"(status = 'needs_attention' or {ENDS_SOON})"


def to_reconnect(conn, book_id) -> list[dict]:
    """The book's banks a person must reconnect: stopped already (needs_attention) or about to (access_ends_at)."""
    return audit.rows(conn, f"select id, institution, status, access_ends_at from bank_feed where book_id = %s and {TO_RECONNECT} "
                            "order by created_at", (book_id,))


def list_feeds(conn, firm_id, book_id) -> dict:
    """The book's bank connections, their accounts and what each feeds, and links not yet finished."""
    b = _book(conn, firm_id, book_id)
    feeds = audit.rows(conn,
        f"select id, provider, institution, status, last_sync_at, last_error, created_at, access_ends_at, {ENDS_SOON} as reconnect_soon from bank_feed "
        "where book_id = %s and status <> 'removed' order by created_at", (b["id"],))
    for f in feeds:
        f["accounts"] = audit.rows(conn,
            "select fa.id, fa.name, fa.mask, fa.type, fa.subtype, fa.start_date, fa.balance_cents, fa.balance_at, "
            "fa.not_shared_since, a.id as account_id, a.name as account from bank_feed_account fa left join account a on a.id = fa.account_id "
            "where fa.feed_id = %s order by fa.name, fa.mask", (f["id"],))
    links = audit.rows(conn,       # feed_id on an open link: it reconnects that bank; none: it connects a new one
        "select l.id, l.created_at, l.expires_at, l.feed_id, f.institution as reconnects from bank_link_request l "
        "left join bank_feed f on f.id = l.feed_id where l.book_id = %s and l.finished_at is null "
        "and l.expires_at > now() order by l.created_at desc", (b["id"],))
    return {"set_up": not configured(), "feeds": feeds, "open_links": links}


# ---- linking

def webhook_url(env=None) -> str | None:
    """Where Plaid can reach this server; None when it has no public https address (a local or test install)."""
    env = os.environ if env is None else env
    base = (env.get("LEDGER_BASE_URL") or "").strip().rstrip("/")
    return base + WEBHOOK_PATH if base.lower().startswith("https://") else None


@_tx
def start_link(conn, firm_id, book_id, actor_id, *, dry_run: bool = False, via=None) -> dict:
    """Ask for a bank to be connected to this book. A signed-in staff member then opens it (open_link). Nothing is asked
    of Plaid yet; the settings are checked."""
    b = _book(conn, firm_id, book_id)
    provider()
    _key()                                   # refuse now rather than after the person has linked their bank
    if dry_run:
        return {"dry_run": True, "would": f"make a link to connect a bank to {b['name']}, open for {REQUEST_DAYS} days"}
    return _new_request(conn, firm_id, b, actor_id, "start_link", via)


@_tx
def start_reconnect(conn, firm_id, book_id, actor_id, feed, *, dry_run: bool = False, via=None) -> dict:
    """Ask for an existing connection to be logged in again (Plaid's update mode), opened like start_link's. Nothing is
    set up anew: the accounts keep feeding the same ledger accounts, and lines already in are not brought in twice."""
    b = _book(conn, firm_id, book_id)
    f = _feed(conn, b, feed)
    provider()
    unseal(f["token_enc"])                   # refuse now if the connection cannot be read
    if dry_run:
        return {"dry_run": True, "would": f"make a link to reconnect {f['institution'] or 'the bank'}, open for {REQUEST_DAYS} days"}
    return _new_request(conn, firm_id, b, actor_id, "start_reconnect", via, f["id"])


def _new_request(conn, firm_id, b, actor_id, action, via, feed_id=None) -> dict:
    r = audit.one(conn, "insert into bank_link_request (firm_id, book_id, feed_id, created_by, expires_at) "
                        "values (%s, %s, %s, %s, now() + make_interval(days => %s)) returning id, expires_at",
                  (firm_id, b["id"], feed_id, actor_id, REQUEST_DAYS))
    audit.record(conn, firm_id, b["id"], actor_id, action, "bank_link_request", r["id"],
                 after={"expires_at": r["expires_at"], **({"feed_id": feed_id} if feed_id else {})}, via=via)
    return {"link_id": r["id"], "expires_at": r["expires_at"],
            "next": f"A staff member opens it in RestBooks and logs in to the bank on Plaid's page, within {OPEN_MINUTES} minutes of opening it. " +
                    ("A finished link is normally saved by itself; if it is not, check the links the same day." if webhook_url() else
                     "When the bank is linked, check the links within six hours: Plaid keeps a finished link no longer.")}


def link_request(conn, firm_id, request_id, *, lock: bool = False) -> dict:
    """A request that can still be opened: what it is for. Refused when it is another firm's, finished or too old."""
    r = audit.one(conn, "select r.id, r.book_id, r.feed_id, b.name as book, f.institution as reconnects, r.finished_at is not null as finished, "
                        "r.expires_at > now() as live from bank_link_request r join book b on b.id = r.book_id "
                        "left join bank_feed f on f.id = r.feed_id where r.id = %s and r.firm_id = %s" + (" for update of r" if lock else ""),
                  (_uuid(request_id), firm_id)) if _uuid(request_id) else None
    if r is None:
        raise CommandError("There is no such bank link.")
    if r["finished"]:
        raise CommandError("This bank link is already done with. Look at Bank connections.")
    if not r["live"]:
        raise CommandError("This bank link has run out. Make a new one on Bank connections.")
    return r


@_tx
def open_link(conn, firm_id, book_id, actor_id, request_id, *, dry_run: bool = False, via=None) -> dict:
    """Make the Plaid page for a request, for the staff member opening it now: {"url", "expires_at"}. Never offered to
    agents over the network: the hosted app reaches it only from a session that mfa.check_bank_link lets through. If an
    earlier opening turns out to be finished, that is saved instead ({"finished": True, "linked": [...]})."""
    b = _book(conn, firm_id, book_id)
    r = link_request(conn, firm_id, request_id, lock=True)
    if r["book_id"] != b["id"]:
        raise CommandError("There is no such bank link.")
    p = provider()
    _key()
    if dry_run:
        return {"dry_run": True, "would": f"make a Plaid page for {b['name']}, open for {OPEN_MINUTES} minutes"}
    done = []
    for (earlier,) in conn.execute("select id from bank_feed_link where request_id = %s and finished_at is null "
                                   "and expires_at > now() - interval '1 day' order by created_at", (r["id"],)).fetchall():
        done += _finish(conn, firm_id, b, actor_id, p, earlier, via) or []
    if done:
        return {"link_id": r["id"], "finished": True, "linked": done}
    if not r["feed_id"]:
        return _new_link(conn, firm_id, b, actor_id, p, r, via, {"products": ["transactions"], "transactions": {"days_requested": HISTORY_DAYS}})
    f = _feed(conn, b, r["feed_id"])
    try:
        return _new_link(conn, firm_id, b, actor_id, p, r, via, {"access_token": unseal(f["token_enc"])})
    except FeedError as e:
        if e.code in ("ITEM_NOT_FOUND", "INVALID_ACCESS_TOKEN"):
            raise CommandError(f"Plaid no longer has the connection to {f['institution'] or 'the bank'}, so it cannot be reconnected. "
                               "Remove it and connect the bank again.") from None
        raise


def _new_link(conn, firm_id, b, actor_id, p, request, via, asks) -> dict:
    """Ask Plaid for a hosted link. Its token is kept, to ask what became of it; its address is only returned.
    asks: what the link is for, in Plaid's terms."""
    hook = webhook_url()
    out = p.call("/link/token/create", {
        "client_name": p.client_name, "language": "en", "country_codes": ["US"],
        "user": {"client_user_id": str(b["id"])}, "hosted_link": {"url_lifetime_seconds": OPEN_MINUTES * 60},
        **asks, **({"webhook": hook} if hook else {})})
    url = out.get("hosted_link_url")
    if not url:
        raise FeedError("Plaid made the link but sent no hosted link address. Hosted Link may need turning on for this "
                        "Plaid account (Plaid dashboard, Link).")
    expires = _when(out.get("expiration")) or datetime.now(timezone.utc) + timedelta(minutes=OPEN_MINUTES)
    link_id = conn.execute(
        "insert into bank_feed_link (firm_id, book_id, provider, link_token, url, created_by, expires_at, feed_id, request_id) "
        "values (%s, %s, 'plaid', %s, '', %s, %s, %s, %s) returning id",
        (firm_id, b["id"], out["link_token"], actor_id, expires, request["feed_id"], request["id"])).fetchone()[0]
    audit.record(conn, firm_id, b["id"], actor_id, "open_bank_link", "bank_feed_link", link_id,
                 after={"request": request["id"], "expires_at": expires}, via=via)
    return {"link_id": request["id"], "url": url, "expires_at": expires}


def check_links(conn, firm_id, book_id, actor_id, *, dry_run: bool = False, via=None) -> dict:
    """Finish every link of the book that the person has completed at Plaid: the bank connection and its accounts
    are saved. Plaid's one-time token can be traded only once, so a dry run only says what is waiting."""
    b = _book(conn, firm_id, book_id)
    unopened = {r[0] for r in conn.execute("select id from bank_link_request where book_id = %s and finished_at is null and expires_at > now()",
                                           (b["id"],)).fetchall()}
    links = audit.rows(conn,
        "select id, link_token, feed_id, request_id from bank_feed_link where book_id = %s and finished_at is null "
        "and expires_at > now() - interval '1 day' order by created_at", (b["id"],))
    if not links and unopened:
        return {"dry_run": dry_run, "linked": [], "waiting": len(unopened), "next": "Nobody has opened a link yet."}
    if not links:
        return {"waiting": 0, "linked": [], "note": "No open links. Start one first."}
    p = provider()
    done, waiting = [], set(unopened)         # one request opened twice still waits once
    for ln in links:
        if dry_run and ln["feed_id"]:
            f = _feed(conn, b, ln["feed_id"])
            found = [{"link_id": ln["id"], "institution": f["institution"], "reconnects": f["id"]}] if _works_again(p, ln["link_token"], f) is not None else []
        elif dry_run:
            found = [{"link_id": ln["id"], "institution": _institution(r), "accounts": len(r.get("accounts") or [])}
                     for r in _results(p, ln["link_token"])]
        else:
            found = _finish(conn, firm_id, b, actor_id, p, ln["id"], via)
        if found == []:
            waiting.add(ln["request_id"] or ln["id"])
        elif found is None:
            waiting.discard(ln["request_id"])     # being saved by another request
        done += found or []
    if not dry_run:
        waiting -= {r[0] for r in conn.execute("select id from bank_link_request where id = any(%s) and finished_at is not null", (list(waiting),)).fetchall()}
    return {"dry_run": dry_run, "linked": done, "waiting": len(waiting),
            "next": "Link each bank account to its ledger account (link_account), then sync." if any(not d.get("reconnected") for d in done) else
                    "Reconnected. Sync to bring in what was missed." if done else
                    "Nobody has finished a link yet." if waiting else ""}


def _sessions(p, link_token) -> list:
    """What Plaid knows of a hosted link: one entry each time somebody opened it. Empty when Plaid no longer knows the
    link (it ran out), so a dead link never holds up the others."""
    try:
        return p.call("/link/token/get", {"link_token": link_token}).get("link_sessions") or []
    except FeedError as e:
        if e.code != "INVALID_LINK_TOKEN":
            raise
        return []


def _results(p, link_token) -> list:
    """The banks linked through a hosted link, each with its one-time token; empty while nobody has finished it."""
    out = []
    for s in _sessions(p, link_token):
        out += ((s.get("results") or {}).get("item_add_results") or [])
    return out


def _finish(conn, firm_id, b, actor_id, p, link_id, via) -> list | None:
    """Save the banks of one link: what was connected, [] when nobody has finished it, None when it is already saved
    or being saved by another request (Plaid's notice and a person's click can arrive together, and the token can
    be traded only once)."""
    with conn.transaction():
        row = conn.execute("select link_token, feed_id from bank_feed_link where id = %s and finished_at is null for update skip locked",
                           (link_id,)).fetchone()
        if row is None:
            return None
        if row[1]:
            return _reconnected(conn, firm_id, b, actor_id, p, row[0], row[1], via)
        done, feed_id = [], None
        for r in _results(p, row[0]):
            feed_id = _save_feed(conn, firm_id, b, actor_id, p, r, via)
            done.append({"feed_id": feed_id, "institution": _institution(r)})
        if done:
            conn.execute("update bank_feed_link set finished_at = now(), feed_id = %s where id = %s", (feed_id, link_id))
            conn.execute("update bank_link_request set finished_at = now() where finished_at is null "
                         "and id = (select request_id from bank_feed_link where id = %s)", (link_id,))
        return done


def _access_ends(item):
    """When the bank's permission runs out, from Plaid's item; None when the bank set no end."""
    return _when(item.get("consent_expiration_time"))


def _item(p, token) -> dict | None:
    """What Plaid says of a connection, or None when it does not answer: the end date is worth having, never worth
    failing a sync or a new link for."""
    try:
        return p.call("/item/get", {"access_token": token}).get("item") or {}
    except FeedError as e:
        log.info("a bank's end date could not be read: %s", e)
        return None


def _renewed(f, ends) -> bool:
    """Whether the bank's permission now runs longer than the end date on file: somebody logged in again."""
    return bool(f["access_ends_at"]) and (ends is None or ends > f["access_ends_at"])


def _works_again(p, link_token, f) -> dict | None:
    """Plaid's item once a reconnect link did its work, else None. The bank is asked, not the link: a person who only had to type a password
    sees "Success" while Plaid can still show the link as open and empty. A connection that was working all along
    (reconnected early) says nothing by working, so there its permission must run longer than before, or the person
    must have finished the link without quitting."""
    item = p.call("/item/get", {"access_token": unseal(f["token_enc"])}).get("item") or {}
    if item.get("error"):
        return None
    done = f["status"] == "needs_attention" or _renewed(f, _access_ends(item)) or any(
        s.get("finished_at") and not (s.get("exit") or s.get("on_exit")) for s in _sessions(p, link_token))
    return item if done else None


def _reconnected(conn, firm_id, b, actor_id, p, link_token, feed_id, via) -> list:
    """Mark a connection as working again once its reconnect link did its work (_works_again); [] until then."""
    f = _feed(conn, b, feed_id)
    item = _works_again(p, link_token, f)
    return [] if item is None else [_back(conn, firm_id, b, actor_id, p, f, _access_ends(item), via)]


def _back(conn, firm_id, b, actor_id, p, f, ends, via) -> dict:
    """Record that a connection was reconnected. The token stays the same, so nothing is traded. The person ticks the
    accounts to share again: a linked one they left out is marked, since its lines stop without any error."""
    feed_id = f["id"]
    accounts = p.call("/accounts/get", {"access_token": unseal(f["token_enc"])}).get("accounts") or []
    for a in accounts:
        _upsert_account(conn, feed_id, a)
    left_out = [r[0] for r in conn.execute(
        "update bank_feed_account set not_shared_since = coalesce(not_shared_since, now()) where feed_id = %s "
        "and not external_id = any(%s) returning case when account_id is not null then trim(name || ' ' || coalesce(mask, '')) end",
        (feed_id, [a.get("account_id") for a in accounts])).fetchall() if r[0]]
    conn.execute("update bank_feed set status = 'active', last_error = null, access_ends_at = %s where id = %s", (ends, feed_id))
    _close_links(conn, feed_id)
    audit.record(conn, firm_id, b["id"], actor_id, "reconnect_bank", "bank_feed", feed_id, before={"status": f["status"], "access_ends_at": f["access_ends_at"]},
                 after={"status": "active", "access_ends_at": ends, "accounts": len(accounts), "no_longer_shared": left_out}, via=via)
    return {"feed_id": feed_id, "institution": f["institution"], "reconnected": True, "no_longer_shared": left_out}


def _close_links(conn, feed_id) -> None:
    """Every link to reconnect this bank is done with."""
    for t in ("bank_feed_link", "bank_link_request"):
        conn.execute(f"update {t} set finished_at = now() where feed_id = %s and finished_at is null", (feed_id,))


def _finish_unattended(conn, link) -> list | None:
    """_finish for a link (id, firm_id, book_id) nobody is asking about, as the firm's "Bank feed" system actor."""
    from . import commands as cmd
    actor = cmd.add_actor(conn, link["firm_id"], "system", SYSTEM_ACTOR)
    return _finish(conn, link["firm_id"], _book(conn, link["firm_id"], link["book_id"]), actor, provider(), link["id"], "feed")


def collect_notice(conn, notice) -> bool:
    """Plaid's notice that a hosted link was finished. It is only a reason to look: nothing in it is saved or
    believed. It must name an open link of ours, and what was linked is then asked of Plaid with the firm's own
    keys, so a made-up notice can at most cause a look. False when Plaid should send it again later."""
    if not isinstance(notice, dict) or notice.get("webhook_type") != "LINK" or notice.get("webhook_code") != "SESSION_FINISHED":
        return True             # some other notice: nothing to do
    named = notice.get("link_token")
    link = audit.one(conn, "select id, firm_id, book_id from bank_feed_link where link_token = %s and finished_at is null",
                     (named,)) if isinstance(named, str) and "\0" not in named else None
    if link is None:
        return True
    try:
        done = _finish_unattended(conn, link)
    except CommandError as e:
        log.warning("a finished bank link could not be saved: %s", e)
        return False
    return not (done == [] and str(notice.get("status")).lower() == "success")


def collect_all(conn) -> dict:
    """Finish every link, of any book, that a person has completed at Plaid. One link's failure does not stop the
    others. Does nothing when feeds are not set up."""
    if configured():
        return {"ran": False, "why": "bank feeds are not set up"}
    out = {"ran": True, "linked": 0, "errors": 0}
    for link in audit.rows(conn, "select id, firm_id, book_id from bank_feed_link where finished_at is null "
                                 "and expires_at > now() - interval '1 day' order by created_at"):
        try:
            out["linked"] += len(_finish_unattended(conn, link) or [])
        except CommandError as e:
            log.warning("a bank link could not be checked: %s", e)
            out["errors"] += 1
    return out


def _institution(r) -> str:
    inst = r.get("institution") or {}
    return (inst.get("name") if isinstance(inst, dict) else "") or ""


def _save_feed(conn, firm_id, b, actor_id, p, result, via):
    ex = p.call("/item/public_token/exchange", {"public_token": result["public_token"]})
    token, item = ex["access_token"], ex["item_id"]
    found = conn.execute("select id, book_id from bank_feed where provider = 'plaid' and external_id = %s", (item,)).fetchone()
    if found and found[1] != b["id"]:
        raise CommandError("That bank connection already belongs to another book.")
    if found:
        feed_id = found[0]
        conn.execute("update bank_feed set token_enc = %s, status = 'active', last_error = null, removed_at = null where id = %s",
                     (seal(token), feed_id))
    else:
        feed_id = conn.execute(
            "insert into bank_feed (firm_id, book_id, provider, external_id, institution, token_enc, created_by) "
            "values (%s, %s, 'plaid', %s, %s, %s, %s) returning id",
            (firm_id, b["id"], item, _institution(result), seal(token), actor_id)).fetchone()[0]
    conn.execute("update bank_feed set access_ends_at = %s where id = %s", (_access_ends(_item(p, token) or {}), feed_id))
    accounts = p.call("/accounts/get", {"access_token": token}).get("accounts") or result.get("accounts") or []
    for a in accounts:
        _upsert_account(conn, feed_id, a)
    audit.record(conn, firm_id, b["id"], actor_id, "link_bank", "bank_feed", feed_id,
                 after={"institution": _institution(result), "accounts": len(accounts)}, via=via)
    return feed_id


def _upsert_account(conn, feed_id, a):
    """One account from Plaid (account_id or id, name, mask, type, subtype, balances)."""
    ext = a.get("account_id") or a.get("id")
    bal = _balance(a)
    conn.execute(
        "insert into bank_feed_account (feed_id, external_id, name, mask, type, subtype, balance_cents, balance_at) "
        "values (%s, %s, %s, %s, %s, %s, %s, case when %s::bigint is null then null else now() end) "
        "on conflict (feed_id, external_id) do update set name = excluded.name, mask = excluded.mask, "
        "type = excluded.type, subtype = excluded.subtype, not_shared_since = null, "
        "balance_cents = coalesce(excluded.balance_cents, bank_feed_account.balance_cents), "
        "balance_at = coalesce(excluded.balance_at, bank_feed_account.balance_at)",
        (feed_id, ext, a.get("official_name") or a.get("name") or "", a.get("mask"), a.get("type"), a.get("subtype"), bal, bal))


def _balance(a):
    cur = (a.get("balances") or {}).get("current")
    return None if cur is None else int(round(Decimal(str(cur)) * 100))


def _feed(conn, b, ref) -> dict:
    row = audit.one(conn, "select * from bank_feed where id = %s and book_id = %s and status <> 'removed'",
                    (_uuid(ref), b["id"])) if _uuid(ref) else None
    if row is None:
        raise CommandError("That bank connection is not one of this book's.")
    return row


def _feed_account(conn, b, ref) -> dict:
    row = audit.one(conn,
        "select fa.*, f.status as feed_status from bank_feed_account fa join bank_feed f on f.id = fa.feed_id "
        "where fa.id = %s and f.book_id = %s", (_uuid(ref), b["id"])) if _uuid(ref) else None
    if row is None:
        raise CommandError("That bank feed account is not one of this book's. list_bank_feeds shows them.")
    return row


@_tx
def link_account(conn, firm_id, book_id, actor_id, feed_account, account, *, start_date=None, via=None) -> dict:
    """Send a bank account's activity to a ledger Bank or Credit Card account, from start_date on. Without
    start_date: the day after the newest line already in that account's inbox, else the day after the books are
    closed, else everything Plaid has (up to two years). The next sync brings in what is due."""
    b = _book(conn, firm_id, book_id)
    fa = _feed_account(conn, b, feed_account)
    a = resolve_account(conn, b["id"], account)
    if a["type"] not in bank.MONEY_TYPES:
        raise CommandError(f"{a['name']!r} is a {a['type']} account. A bank feed goes to a Bank or Credit Card account.")
    want = "Credit Card" if fa["type"] == "credit" else "Bank" if fa["type"] == "depository" else None
    if want and a["type"] != want:
        raise CommandError(f"The bank says this is a {fa['subtype'] or fa['type']} account; {a['name']!r} is a {a['type']} account. "
                           f"Choose a {want} account.")
    other = conn.execute("select id from bank_feed_account where account_id = %s and id <> %s", (a["id"], fa["id"])).fetchone()
    if other:
        raise CommandError(f"{a['name']!r} already has a bank feed. Unlink that one first.")
    if start_date:
        start = _date(start_date, "start date")
    else:
        last = conn.execute("select max(txn_date) from bank_line where book_id = %s and account_id = %s", (b["id"], a["id"])).fetchone()[0]
        start = (last + timedelta(days=1)) if last else (b["closed_through"] + timedelta(days=1)) if b.get("closed_through") else None
    conn.execute("update bank_feed_account set account_id = %s, start_date = %s where id = %s", (a["id"], start, fa["id"]))
    # The connection's cursor may already be past this account's history (it was not linked then): start over.
    # Lines already in the inbox are skipped by their Plaid id.
    conn.execute("update bank_feed set cursor = null where id = %s", (fa["feed_id"],))
    audit.record(conn, firm_id, b["id"], actor_id, "link_feed_account", "bank_feed_account", fa["id"],
                 before={"account_id": fa["account_id"], "start_date": fa["start_date"]},
                 after={"account": a["name"], "start_date": start}, via=via)
    return {"feed_account_id": fa["id"], "bank_account": f"{fa['name']} {fa['mask'] or ''}".strip(), "account": a["name"],
            "start_date": start, "next": "Sync to bring the lines in."}


@_tx
def unlink_account(conn, firm_id, book_id, actor_id, feed_account, *, via=None) -> dict:
    """Stop a bank account's activity going to its ledger account. Lines already in the inbox stay."""
    b = _book(conn, firm_id, book_id)
    fa = _feed_account(conn, b, feed_account)
    conn.execute("update bank_feed_account set account_id = null where id = %s", (fa["id"],))
    audit.record(conn, firm_id, b["id"], actor_id, "unlink_feed_account", "bank_feed_account", fa["id"],
                 before={"account_id": fa["account_id"]}, via=via)
    return {"feed_account_id": fa["id"], "unlinked": True}


@_tx
def remove_feed(conn, firm_id, book_id, actor_id, feed, *, dry_run: bool = False, via=None) -> dict:
    """End a bank connection: Plaid forgets it (and stops billing for it), the token is wiped, its accounts stop
    feeding. Lines already in the inbox stay. A dry run says what would end and tells Plaid nothing."""
    b = _book(conn, firm_id, book_id)
    f = _feed(conn, b, feed)
    if dry_run:
        n = conn.execute("select count(*) from bank_feed_account where feed_id = %s and account_id is not null", (f["id"],)).fetchone()[0]
        return {"dry_run": True, "would": f"end the connection to {f['institution'] or 'the bank'}; {n} linked account(s) stop feeding"}
    conn.execute("update bank_feed set status = 'removed', removed_at = now(), token_enc = ''::bytea, cursor = null where id = %s", (f["id"],))
    conn.execute("update bank_feed_account set account_id = null where feed_id = %s", (f["id"],))
    _close_links(conn, f["id"])
    audit.record(conn, firm_id, b["id"], actor_id, "remove_feed", "bank_feed", f["id"], before={"institution": f["institution"]}, via=via)
    try:
        provider().call("/item/remove", {"access_token": unseal(f["token_enc"])})
    except FeedError as e:
        if e.code not in ("ITEM_NOT_FOUND", "INVALID_ACCESS_TOKEN"):
            raise            # rolls the removal back: it must not look removed while Plaid still bills for it
    return {"feed_id": f["id"], "removed": True}


# ---- syncing

@_tx
def sync(conn, firm_id, book_id, actor_id, feed=None, *, via=None) -> dict:
    """Pull what is new from every active connection of the book (or one). New settled transactions go to the inbox of
    their linked ledger account with suggestions; a transaction the bank withdraws is excluded if still open; a
    change to one already decided is listed for a person to look at. A connection the bank needs the client to
    log in to again is marked needs_attention, and the others still sync."""
    b = _book(conn, firm_id, book_id)
    rows = audit.rows(conn,
        "select * from bank_feed where book_id = %s and status <> 'removed' and (%s::uuid is null or id = %s::uuid) "
        "order by created_at", (b["id"], _uuid(feed), _uuid(feed)))
    if feed and not rows:
        raise CommandError("That bank connection is not one of this book's.")
    p = provider() if rows else None
    return {"feeds": [_sync_one(conn, firm_id, b, actor_id, p, f, via) for f in rows]}


def _sync_one(conn, firm_id, b, actor_id, p, f, via) -> dict:
    out = {"feed_id": f["id"], "institution": f["institution"]}
    try:
        token = unseal(f["token_enc"])
        item = _item(p, token)
        added, modified, removed, accounts, cursor = _pull(p, token, f["cursor"])
    except FeedError as e:
        status = "needs_attention" if e.code in ATTENTION else f["status"]
        conn.execute("update bank_feed set status = %s, last_error = %s where id = %s", (status, str(e), f["id"]))
        return {**out, "status": status, "error": str(e)}
    except CommandError as e:            # the token cannot be read (the key changed): this connection only
        conn.execute("update bank_feed set last_error = %s where id = %s", (str(e), f["id"]))
        return {**out, "status": f["status"], "error": str(e)}
    for a in accounts:
        _upsert_account(conn, f["id"], a)
    linked = {r["external_id"]: r for r in audit.rows(conn,
        "select fa.external_id, fa.account_id, fa.start_date from bank_feed_account fa where fa.feed_id = %s and fa.account_id is not null",
        (f["id"],))}
    by_account, unlinked, pending, early = {}, 0, 0, 0
    for t in added:
        la = linked.get(t.get("account_id"))
        if la is None:
            unlinked += 1
        elif t.get("pending"):
            pending += 1
        elif la["start_date"] and _date(t["date"]) < la["start_date"]:
            early += 1
        elif _row(t)["amount_cents"]:
            by_account.setdefault(la["account_id"], []).append(_row(t))
    imported = []
    for account_id, rows in by_account.items():
        r = bank.import_lines(conn, firm_id, b["id"], actor_id, account_id, rows,
                              source=f"Plaid: {f['institution'] or 'bank feed'}", format="plaid", sign="as_is", via=via)
        imported.append({"account": r["account"], "added": r["added"], "already_imported": r["already_imported"]})
    look_at = []
    for t in modified:
        look_at += _modified(conn, firm_id, b, actor_id, t, via)
    for t in removed:
        look_at += _removed(conn, firm_id, b, actor_id, t, via)
    ends = f["access_ends_at"] if item is None else _access_ends(item)
    conn.execute("update bank_feed set cursor = %s, status = 'active', last_error = null, last_sync_at = now(), access_ends_at = %s "
                 "where id = %s", (cursor, ends, f["id"]))
    if item is not None and _renewed(f, ends) and conn.execute(
            "select 1 from bank_feed_link where feed_id = %s and finished_at is null and expires_at > now() - interval '1 day'", (f["id"],)).fetchone():
        _back(conn, firm_id, b, actor_id, p, f, ends, via)       # reconnected early, and this sync saw it before the link was checked
    return {**out, "status": "active", "imported": imported, "not_linked": unlinked, "pending_skipped": pending,
            "before_start_date": early, "look_at": look_at}


def _pull(p, token, cursor):
    """Every page since cursor. Starts over (up to RESTARTS) when the bank changes data mid-way, as Plaid asks."""
    for _ in range(RESTARTS):
        added, modified, removed, accounts, c = [], [], [], [], cursor
        try:
            while True:
                body = {"access_token": token, "count": PAGE, "options": {"include_original_description": True}}
                if c:
                    body["cursor"] = c
                page = p.call("/transactions/sync", body)
                added += page.get("added") or []
                modified += page.get("modified") or []
                removed += page.get("removed") or []
                accounts = page.get("accounts") or accounts
                c = page.get("next_cursor") or c
                if not page.get("has_more"):
                    return added, modified, removed, accounts, c
        except FeedError as e:
            if e.code != "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION":
                raise
    raise FeedError("The bank kept changing its data while it was being read. Try the sync again later.")


def _row(t) -> dict:
    """A Plaid transaction as an import row: money out negative, the bank's own wording first."""
    return {"date": _date(t["date"]), "amount_cents": -int(round(Decimal(str(t["amount"])) * 100)),
            "description": t.get("original_description") or t.get("name") or t.get("merchant_name") or "",
            "check_number": t.get("check_number"), "fitid": f"plaid:{t['transaction_id']}"}


def _line_for(conn, b, transaction_id):
    return audit.one(conn, "select * from bank_line where book_id = %s and dedupe_key = %s",
                     (b["id"], f"fitid:plaid:{transaction_id}"))


def _modified(conn, firm_id, b, actor_id, t, via) -> list:
    ln = _line_for(conn, b, t["transaction_id"])
    if ln is None:
        return []
    r = _row(t)
    new = {"txn_date": r["date"], "amount_cents": r["amount_cents"], "description": r["description"] or ln["description"]}
    old = {k: ln[k] for k in new}
    if new == old:
        return []
    if ln["status"] != "new":
        return [{"line_id": ln["id"], "status": ln["status"], "why": "The bank changed this line after it was decided.",
                 "was": old, "now": new}]
    if not r["amount_cents"]:
        return []
    conn.execute("update bank_line set txn_date = %s, amount_cents = %s, description = %s, payee_key = %s, suggestion = null "
                 "where id = %s", (new["txn_date"], new["amount_cents"], new["description"], bank.payee_key(new["description"]), ln["id"]))
    audit.record(conn, firm_id, b["id"], actor_id, "feed_update", "bank_line", ln["id"], before=old, after=new, via=via)
    bank.suggest(conn, firm_id, b["id"], [ln["id"]])
    return []


def _removed(conn, firm_id, b, actor_id, t, via) -> list:
    ln = _line_for(conn, b, t["transaction_id"])
    if ln is None:
        return []
    if ln["status"] == "new":
        bank.exclude_line(conn, firm_id, b["id"], actor_id, ln["id"], "The bank withdrew this transaction (bank feed).", via=via)
        return []
    if ln["status"] == "excluded":
        return []
    return [{"line_id": ln["id"], "status": ln["status"], "why": "The bank withdrew this transaction after it was decided."}]


def sync_all(conn) -> dict:
    """The daily pass: finished links nobody collected (collect_all), then every book with a connection, each in its own
    transaction, recorded as the firm's "Bank feed" system actor. One that needs attention is tried too, so it comes
    back by itself once the bank is logged in to again, even if nobody saw the reconnect link being finished. One
    book's failure does not stop the others. Does nothing when feeds are not set up."""
    if configured():
        return {"ran": False, "why": "bank feeds are not set up"}
    links = collect_all(conn)
    books = conn.execute("select distinct firm_id, book_id from bank_feed where status <> 'removed'").fetchall()
    out = {"ran": True, "linked": links["linked"], "books": 0, "added": 0, "errors": links["errors"]}
    for firm_id, book_id in books:
        from . import commands as cmd
        actor = cmd.add_actor(conn, firm_id, "system", SYSTEM_ACTOR)
        try:
            r = sync(conn, firm_id, book_id, actor, via="feed")
        except CommandError:
            out["errors"] += 1
            continue
        out["books"] += 1
        for f in r["feeds"]:
            out["errors"] += 1 if f.get("error") else 0
            out["added"] += sum(i["added"] for i in f.get("imported", []))
    return out


def _when(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
