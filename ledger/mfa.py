"""Two-step sign-in: a six-digit code from an authenticator app (TOTP, RFC 6238) after the hosted sign-in. Database
only; the pages are in ledger/web/mfa_http.py and the guard that enforces it is auth.Hosted.

Google, an emailed code or an OpenID provider says who somebody is (ledger/signin.py). None of them proves a second
factor was used, so RestBooks asks for its own. Each person turns it on or off for themselves; from then on every
sign-in of theirs ends with a code. Where a code is needed beyond that is one setting of the firm (POLICIES, firm.mfa_policy):

    optional     nowhere: it is each person's choice
    bank_links   before connecting or reconnecting a bank, or opening a bank link (the default). Whoever does that sets
                 up an authenticator first; nobody else has to
    everyone     at every sign-in, and nobody can turn it off

An admin changes it on Firm settings, in a session that entered a code, or from the command line
(staff --two-step). No agent or connector tool does.

- A session that owes a code can reach the code page and sign out, nothing else, for signin.PENDING_MINUTES (auth.Hosted).
- To turn it on, the person scans a QR code and enters a code to show it worked. The secret belongs to that browser's
  session until it is confirmed.
- A right code gives the session a new token, so a cookie seen before the code is worth nothing after it.
- With a code, the person may have that browser remembered for REMEMBER_DAYS (remember). Until then their sign-ins there
  ask for none. Such a session has entered no code (mfa_at is empty), so what asks for one of the session itself still
  does: connecting a bank, allowing a connector, the firm's setting. Turning it off, a reset, a changed sign-in email
  or turning the person off forgets their computers.
- A code works once. SESSION_TRIES wrong ones end the session; PERSON_TRIES in an hour refuse that person until the
  hour is over, right code or not.
- An admin (Manage users) or the command line (staff --reset-mfa) can reset a person who lost their phone.
  That ends their sessions and connectors, and they can enroll again. No agent or connector tool does this.

Secrets are encrypted with LEDGER_MFA_KEY (32 random bytes, base64: `python -m ledger mfa-key`).
Without the key nobody can turn two-step sign-in on, and where a code is needed the answer
is no. Losing it means everyone who had it on must be reset and enroll again.

Like sessions, these are access records, so they are written here and not in ledger/commands.py. Enrolling, turning off, a reset,
a lockout, refused codes and a changed setting leave audit rows, never with a code or secret in them.
"""
import base64
import binascii
import hashlib
import hmac
import os
import secrets
import struct
import time
from urllib.parse import quote, urlencode

from . import audit, signin
from .errors import CommandError, NeedsCode

STEP_SECONDS = 30
DIGITS = 6
DRIFT_STEPS = 1               # a code from one step earlier or later is taken: clocks differ
SESSION_TRIES = 5
PERSON_TRIES = 10             # in an hour (signin.AUDIT_SECONDS)
REMEMBER_DAYS = 90            # as long as a connector stands on one code (oauth.MFA_DAYS)
POLICIES = ("optional", "bank_links", "everyone")
NO_KEY = "Two-step sign-in is not set up on this site: whoever runs it sets LEDGER_MFA_KEY first."


# ---- the key

def offered(env=None) -> bool:
    """Whether this site has a key, so people can turn two-step sign-in on. A key that is no good stops the start (auth)."""
    return bool(((os.environ if env is None else env).get("LEDGER_MFA_KEY") or "").strip())


def key(env=None) -> bytes:
    env = os.environ if env is None else env
    raw = (env.get("LEDGER_MFA_KEY") or "").strip()
    if not raw:
        raise CommandError("LEDGER_MFA_KEY is not set. It encrypts people's authenticator secrets. "
                           "Make one with python -m ledger mfa-key and keep it with the other secrets.")
    try:
        value = base64.b64decode(raw.rstrip("=").replace("-", "+").replace("_", "/") + "=" * (-len(raw.rstrip("=")) % 4), validate=True)
    except (binascii.Error, ValueError):
        value = b""
    if len(value) != 32:
        raise CommandError("LEDGER_MFA_KEY must be 32 random bytes in base64. Make one with python -m ledger mfa-key.")
    return value


def new_key() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")


def _about(actor_id) -> bytes:
    return f"restbooks-mfa:{actor_id}".encode()     # a secret moved to another person's row does not open


def _seal(secret: bytes, actor_id) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(key()).encrypt(nonce, secret, _about(actor_id))


def _unseal(blob, actor_id) -> bytes:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    blob = bytes(blob)
    try:
        return AESGCM(key()).decrypt(blob[:12], blob[12:], _about(actor_id))
    except InvalidTag:
        raise CommandError("This authenticator cannot be read with the LEDGER_MFA_KEY set now (the key changed?). "
                           "Set the key it was made with, or reset the person and let them enroll again.") from None


# ---- codes

def code_at(secret: bytes, step: int) -> str:
    """The code an authenticator app shows during one 30 second step (RFC 4226 with SHA-1, as every app does it)."""
    mac = hmac.new(secret, struct.pack(">Q", step), hashlib.sha1).digest()
    at = mac[-1] & 15
    return f"{(struct.unpack('>I', mac[at:at + 4])[0] & 0x7FFFFFFF) % 10 ** DIGITS:0{DIGITS}d}"


def _step_of(secret: bytes, code: str, after: int = -1) -> int | None:
    """The step a code belongs to, if it is current and later than the last one taken; else None."""
    now = int(time.time()) // STEP_SECONDS
    for step in range(now - DRIFT_STEPS, now + DRIFT_STEPS + 1):
        if step > after and hmac.compare_digest(code_at(secret, step).encode(), code.encode()):
            return step
    return None


def secret_text(secret: bytes) -> str:
    """The secret as an app takes it typed by hand."""
    return base64.b32encode(secret).decode().rstrip("=")


def uri(secret: bytes, email: str, host: str) -> str:
    """What the QR code holds. The site's name is in it, so a test site and the real one are told apart in the app. Kept
    short, because every character makes the code denser and slower to scan: the name is there once, and SHA1, six digits
    and 30 seconds are left out because they are what authenticator apps take when nothing is said."""
    return f"otpauth://totp/{quote(email, safe='@')}?" + urlencode(
        {"secret": secret_text(secret), "issuer": f"RestBooks {host.split(':')[0]}"}, quote_via=quote)


def _digits(code) -> str:
    code = (code or "").replace(" ", "")
    return code if len(code) == DIGITS and code.isascii() and code.isdigit() else ""


# ---- a session on its way through the code page

def _waiting(conn, token) -> dict | None:
    """The session of a token that has not entered a code, locked for this transaction; None when there is none. One that
    owes a code waits only so long; one that does not may set up an authenticator at any time."""
    if not token:
        return None
    return audit.one(conn,
        "select s.id, s.firm_id, s.actor_id, s.mfa_tries, s.mfa_pending_enc, a.email from staff_session s join actor a on a.id = s.actor_id "
        "where s.token_hash = %s and s.mfa_at is null and a.active and a.kind = 'staff' and s.expires_at > now() "
        f"and (not {signin.OWES} or s.created_at > now() - make_interval(mins => %s)) for update of s", (signin._hash(token), signin.PENDING_MINUTES))


def _passed(conn, session: dict) -> str:
    """The code was right: the session counts from here on, under a new token, which is returned."""
    token = secrets.token_urlsafe(32)
    conn.execute("update staff_session set token_hash = %s, mfa_at = now(), mfa_tries = 0, mfa_pending_enc = null, last_seen_at = now() "
                 "where id = %s", (signin._hash(token), session["id"]))
    audit.record(conn, session["firm_id"], None, session["actor_id"], "session.mfa_passed", "staff_session", session["id"],
                 after={"with": "authenticator"}, via="signin")
    return token


def enrolled(conn, actor_id) -> bool:
    return conn.execute("select 1 from actor_mfa where actor_id = %s", (actor_id,)).fetchone() is not None


def enrolling(conn, token) -> bytes | None:
    """The secret to show the person of a waiting session: made once per session, so reloading the page keeps the one
    already scanned. None when there is no such session, or the person has an authenticator already."""
    with conn.transaction():
        s = _waiting(conn, token)
        if s is None or enrolled(conn, s["actor_id"]):
            return None
        if s["mfa_pending_enc"] is not None:
            return _unseal(s["mfa_pending_enc"], s["actor_id"])
        secret = secrets.token_bytes(20)
        conn.execute("update staff_session set mfa_pending_enc = %s where id = %s", (_seal(secret, s["actor_id"]), s["id"]))
        return secret


def enroll(conn, token, code) -> tuple[str, str | None]:
    """Finish enrolling with a code from the app: ('ok', the session's new token), or ('wrong' | 'gone' | 'enrolled', None);
    'enrolled' means another browser got there first."""
    with conn.transaction():
        s = _waiting(conn, token)
        if s is None:
            return "gone", None
        actor = s["actor_id"]
        if enrolled(conn, actor):
            return "enrolled", None
        if s["mfa_pending_enc"] is None:
            return "gone", None
        secret = _unseal(s["mfa_pending_enc"], actor)
        step = _step_of(secret, _digits(code))
        if step is None:
            return "wrong", None
        if conn.execute("insert into actor_mfa (actor_id, firm_id, secret_enc, last_step) values (%s, %s, %s, %s) "
                        "on conflict (actor_id) do nothing", (actor, s["firm_id"], _seal(secret, actor), step)).rowcount == 0:
            return "enrolled", None
        audit.record(conn, s["firm_id"], None, actor, "staff.mfa_enrolled", "actor", actor, after={"enrolled": True}, via="signin")
        return "ok", _passed(conn, s)


def check(conn, token, code) -> tuple[str, str | None]:
    """Take a code from the app for a waiting session: ('ok', the session's new token), or
    ('wrong' | 'ended' | 'locked' | 'gone' | 'not_enrolled', None). 'ended': that was one wrong code too many and the
    session is deleted."""
    with conn.transaction():
        s = _waiting(conn, token)
        if s is None:
            return "gone", None
        outcome = _take(conn, s, code)
        return outcome, _passed(conn, s) if outcome == "ok" else None


def _take(conn, s: dict, code) -> str:
    """Use up a code of the person of session s: 'ok', or why not (check). The person's row is locked, so
    guesses made at the same moment are counted one by one."""
    actor = s["actor_id"]
    m = audit.one(conn, "select secret_enc, last_step from actor_mfa where actor_id = %s for update", (actor,))
    if m is None:
        return "not_enrolled"
    if signin.hits(conn, "mfa_failed", str(actor), signin.AUDIT_SECONDS) >= PERSON_TRIES:
        return "locked"
    digits = _digits(code)
    if digits:
        step = _step_of(_unseal(m["secret_enc"], actor), digits, m["last_step"])
        if step is not None:
            conn.execute("update actor_mfa set last_step = %s where actor_id = %s", (step, actor))
            return "ok"
    # Wrong. Counted for the person as well, so a new session does not start the count again.
    wrong = signin.hit(conn, "mfa_failed", str(actor), signin.AUDIT_SECONDS)
    signin.refused(conn, "wrong_mfa_code", [{"firm_id": s["firm_id"], "id": actor}], email=s["email"])
    if wrong == PERSON_TRIES:
        audit.record(conn, s["firm_id"], None, actor, "staff.mfa_locked", "actor", actor, after={"wrong_codes_this_hour": wrong}, via="signin")
    if s["mfa_tries"] + 1 >= SESSION_TRIES:
        conn.execute("delete from staff_session where id = %s", (s["id"],))
        audit.record(conn, s["firm_id"], None, actor, "session.revoked", "actor", actor, before={"sessions": 1},
                     after={"why": f"{SESSION_TRIES} wrong authenticator codes"}, via="signin")
        return "ended"
    conn.execute("update staff_session set mfa_tries = mfa_tries + 1 where id = %s", (s["id"],))
    return "locked" if wrong >= PERSON_TRIES else "wrong"


def remember(conn, token, old=None) -> str | None:
    """Remember the browser of a session that entered its code just now, for REMEMBER_DAYS from that code: the value of its
    cookie, or None when the session did not. The time is fixed: signing in does not push it on. old is the cookie the
    browser had, which this one replaces."""
    device = secrets.token_urlsafe(32)
    with conn.transaction():
        made = audit.one(conn,
            "insert into mfa_device (firm_id, actor_id, token_hash, expires_at) "
            "select s.firm_id, s.actor_id, %s, s.mfa_at + make_interval(days => %s) from staff_session s join actor_mfa m on m.actor_id = s.actor_id "
            "where s.token_hash = %s and s.mfa_at > now() - interval '1 minute' returning id, firm_id, actor_id",
            (signin._hash(device), REMEMBER_DAYS, signin._hash(token or "")))
        if made is None:
            return None
        if old:
            conn.execute("delete from mfa_device where token_hash = %s and actor_id = %s", (signin._hash(old), made["actor_id"]))
        audit.record(conn, made["firm_id"], None, made["actor_id"], "staff.mfa_remembered", "actor", made["actor_id"],
                     after={"days": REMEMBER_DAYS}, via="signin")
    return device


# ---- turning it off, and what the firm asks for

def turn_off(conn, token, code) -> str:
    """The person of a session that entered a code, or started on a remembered computer, turns two-step sign-in off for
    themselves, with one more code: 'ok', 'required' (the firm asks it of everyone), 'gone' (no such session, or it owes
    its code), or as check says. Their sessions and connectors go on; none of them counts as having entered a code any
    more, and no computer is remembered."""
    with conn.transaction():
        s = audit.one(conn,
            "select s.id, s.firm_id, s.actor_id, s.mfa_tries, a.email, f.mfa_policy from staff_session s join actor a on a.id = s.actor_id "
            "join firm f on f.id = s.firm_id where s.token_hash = %s and (s.mfa_at is not null or s.mfa_device_id is not null) and a.active and a.kind = 'staff' "
            "and s.expires_at > now() for update of s", (signin._hash(token or ""),))
        if s is None:
            return "gone"
        if s["mfa_policy"] == "everyone":
            return "required"
        outcome = _take(conn, s, code)
        if outcome == "ok":
            actor = s["actor_id"]
            conn.execute("delete from actor_mfa where actor_id = %s", (actor,))
            conn.execute("update staff_session set mfa_at = null, mfa_tries = 0 where actor_id = %s", (actor,))
            audit.record(conn, s["firm_id"], None, actor, "staff.mfa_turned_off", "actor", actor, before={"enrolled": True},
                         after={"enrolled": False, "with": "authenticator"}, via="signin")
        return outcome


def set_policy(conn, firm_id, actor_id, policy, *, via=None) -> dict:
    """Where the firm needs a code (POLICIES). The caller has checked who asks: api/staff.py an admin whose session
    entered one, or the command line."""
    policy = (policy or "").strip().lower().replace("-", "_")
    if policy not in POLICIES:
        raise CommandError("Two-step sign-in is needed for one of: optional (nobody has to), bank_links (connecting a bank), everyone.")
    with conn.transaction():
        was = conn.execute("select mfa_policy from firm where id = %s for update", (firm_id,)).fetchone()[0]
        if was != policy:
            conn.execute("update firm set mfa_policy = %s where id = %s", (policy, firm_id))
            audit.record(conn, firm_id, None, actor_id, "firm.mfa_policy", "firm", firm_id, before={"mfa_policy": was},
                         after={"mfa_policy": policy}, via=via)
    without = conn.execute("select count(*) from actor a where a.firm_id = %s and a.kind = 'staff' and a.active and a.email is not null "
                           "and not exists (select 1 from actor_mfa m where m.actor_id = a.id)", (firm_id,)).fetchone()[0]
    return {"policy": policy, "was": was, "people_without": without}


def check_bank_link(mfa_at, policy: str) -> None:
    """Refuse a hosted session that may not connect a bank: the firm needs a code for it and this session entered none.
    NeedsCode when the person can put that right on the code page."""
    if policy == "optional" or mfa_at is not None:
        return
    if not offered():
        raise CommandError("Connecting a bank needs two-step sign-in. " + NO_KEY)
    raise NeedsCode("Connecting a bank needs a code from your authenticator app first.")


# ---- reset

def reset(conn, firm_id, actor_id, name, *, via=None) -> dict:
    """Forget a staff member's authenticator and end their sessions and connectors. Two-step sign-in
    is then off for them until they set it up again (at their next sign-in, if the firm asks it of everyone). actor_id
    is who did it."""
    from . import oauth
    name = (name or "").strip()
    with conn.transaction():
        staff = audit.one(conn, "select id, name from actor where firm_id = %s and kind = 'staff' and name = %s for update", (firm_id, name))
        if staff is None:
            raise CommandError(f"There is no staff member called {name!r} in this firm.")
        if not enrolled(conn, staff["id"]):
            raise CommandError(f"{name} has no authenticator set up, so there is nothing to reset.")
        ended = conn.execute("delete from staff_session where actor_id = %s and firm_id = %s", (staff["id"], firm_id)).rowcount
        connectors = oauth.revoke_for_staff(conn, firm_id, staff["id"], actor_id, "authenticator reset")
        conn.execute("delete from oauth_code where actor_id = %s and firm_id = %s", (staff["id"], firm_id))
        conn.execute("delete from actor_mfa where actor_id = %s", (staff["id"],))
        audit.record(conn, firm_id, None, actor_id, "staff.mfa_reset", "actor", staff["id"], before={"enrolled": True},
                     after={"enrolled": False, "sessions_ended": ended, "connectors_ended": connectors}, via=via)
    return {"name": staff["name"], "sessions_ended": ended, "connectors_ended": connectors}
