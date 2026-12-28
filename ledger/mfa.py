"""The second factor of a hosted sign-in: a six-digit code from an authenticator app (TOTP, RFC 6238). Database
only; the pages are in ledger/web/mfa_http.py and the guard that enforces it is auth.Hosted.

Google, an emailed code or an OpenID provider says who somebody is (ledger/signin.py). None of them proves a second
factor was used, so RestBooks asks for its own at every sign-in, and there is no setting that turns it off:

- A new session can reach the code page and sign out, nothing else, for signin.PENDING_MINUTES (auth.Hosted).
- The first time, the person scans a QR code, enters a code to show it worked, and is shown RECOVERY_CODES
  recovery codes once. The secret belongs to that browser's session until it is confirmed.
- A right code gives the session a new token, so a cookie seen before the code is worth nothing after it.
- A code works once. SESSION_TRIES wrong ones end the session; PERSON_TRIES in an hour refuse that person until the
  hour is over, right code or not.
- An admin (Manage users) or the command line (staff --reset-mfa) can reset a person who lost their phone and codes.
  That ends their sessions and connectors, and they enroll again. No agent or connector tool does this.

Secrets are encrypted with LEDGER_MFA_KEY (32 random bytes, base64: `python -m ledger mfa-key`), and recovery codes are
kept as hashes keyed with it. Losing the key means everyone must be reset and enroll again.

Like sessions, these are access records, so they are written here and not in ledger/commands.py. Enrolling, a reset, a
lockout, a used recovery code and refused codes leave audit rows, never with a code or secret in them.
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
from .errors import CommandError

STEP_SECONDS = 30
DIGITS = 6
DRIFT_STEPS = 1               # a code from one step earlier or later is taken: clocks differ
SESSION_TRIES = 5
PERSON_TRIES = 10             # in an hour (signin.AUDIT_SECONDS)
RECOVERY_CODES = 10
RECOVERY_CHARS = 10
ALPHABET = "ABCDEFGHJKMNPQRSTVWXYZ23456789"     # no 0, 1, I, L, O or U: read off paper


# ---- the key

def key(env=None) -> bytes:
    env = os.environ if env is None else env
    raw = (env.get("LEDGER_MFA_KEY") or "").strip()
    if not raw:
        raise CommandError("LEDGER_MFA_KEY is not set. It encrypts the authenticator secrets of everyone who signs in. "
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
    """What the QR code holds. The site's name is in it, so a test site and the real one are told apart in the app."""
    issuer = f"RestBooks ({host.split(':')[0]})"
    return f"otpauth://totp/{quote(issuer)}:{quote(email)}?" + urlencode(
        {"secret": secret_text(secret), "issuer": issuer, "algorithm": "SHA1", "digits": DIGITS, "period": STEP_SECONDS}, quote_via=quote)


def _digits(code) -> str:
    code = (code or "").replace(" ", "")
    return code if len(code) == DIGITS and code.isascii() and code.isdigit() else ""


def _clean_recovery(code) -> str:
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def _recovery_hash(actor_id, code) -> str:
    return hmac.new(key(), f"recovery:{actor_id}:{_clean_recovery(code)}".encode(), hashlib.sha256).hexdigest()


# ---- a session on its way through the code page

def _waiting(conn, token) -> dict | None:
    """The session of a token that still needs its code, locked for this transaction; None when there is none."""
    if not token:
        return None
    return audit.one(conn,
        "select s.id, s.firm_id, s.actor_id, s.mfa_tries, s.mfa_pending_enc, a.email from staff_session s join actor a on a.id = s.actor_id "
        "where s.token_hash = %s and s.mfa_at is null and a.active and a.kind = 'staff' and s.expires_at > now() "
        "and s.created_at > now() - make_interval(mins => %s) for update of s", (signin._hash(token), signin.PENDING_MINUTES))


def _passed(conn, session: dict, how: str) -> str:
    """The code was right: the session counts from here on, under a new token, which is returned."""
    token = secrets.token_urlsafe(32)
    conn.execute("update staff_session set token_hash = %s, mfa_at = now(), mfa_tries = 0, mfa_pending_enc = null, last_seen_at = now() "
                 "where id = %s", (signin._hash(token), session["id"]))
    audit.record(conn, session["firm_id"], None, session["actor_id"], "session.mfa_passed", "staff_session", session["id"],
                 after={"with": how}, via="signin")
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


def enroll(conn, token, code) -> tuple[str, str | None, list[str]]:
    """Finish enrolling with a code from the app: ('ok', the session's new token, the recovery codes, shown once). Or
    ('wrong' | 'gone' | 'enrolled', None, []); 'enrolled' means another browser got there first."""
    with conn.transaction():
        s = _waiting(conn, token)
        if s is None:
            return "gone", None, []
        actor = s["actor_id"]
        if enrolled(conn, actor):
            return "enrolled", None, []
        if s["mfa_pending_enc"] is None:
            return "gone", None, []
        secret = _unseal(s["mfa_pending_enc"], actor)
        step = _step_of(secret, _digits(code))
        if step is None:
            return "wrong", None, []
        if conn.execute("insert into actor_mfa (actor_id, firm_id, secret_enc, last_step) values (%s, %s, %s, %s) "
                        "on conflict (actor_id) do nothing", (actor, s["firm_id"], _seal(secret, actor), step)).rowcount == 0:
            return "enrolled", None, []
        codes = ["".join(secrets.choice(ALPHABET) for _ in range(RECOVERY_CHARS)) for _ in range(RECOVERY_CODES)]
        for c in codes:
            conn.execute("insert into mfa_recovery_code (actor_id, code_hash) values (%s, %s)", (actor, _recovery_hash(actor, c)))
        audit.record(conn, s["firm_id"], None, actor, "staff.mfa_enrolled", "actor", actor, after={"recovery_codes": len(codes)}, via="signin")
        return "ok", _passed(conn, s, "authenticator"), [f"{c[:5]}-{c[5:]}" for c in codes]


def check(conn, token, code) -> tuple[str, str | None]:
    """Take a code from the app, or a recovery code, for a waiting session: ('ok', the session's new token), or
    ('wrong' | 'ended' | 'locked' | 'gone' | 'not_enrolled', None). 'ended': that was one wrong code too many and the
    session is deleted. The person's row is locked, so guesses made at the same moment are counted one by one."""
    with conn.transaction():
        s = _waiting(conn, token)
        if s is None:
            return "gone", None
        actor = s["actor_id"]
        m = audit.one(conn, "select secret_enc, last_step from actor_mfa where actor_id = %s for update", (actor,))
        if m is None:
            return "not_enrolled", None
        if signin.hits(conn, "mfa_failed", str(actor), signin.AUDIT_SECONDS) >= PERSON_TRIES:
            return "locked", None
        digits = _digits(code)
        if digits:
            step = _step_of(_unseal(m["secret_enc"], actor), digits, m["last_step"])
            if step is not None:
                conn.execute("update actor_mfa set last_step = %s where actor_id = %s", (step, actor))
                return "ok", _passed(conn, s, "authenticator")
        elif len(_clean_recovery(code)) == RECOVERY_CHARS:
            if conn.execute("update mfa_recovery_code set used_at = now() where actor_id = %s and code_hash = %s and used_at is null",
                            (actor, _recovery_hash(actor, code))).rowcount == 1:
                left = conn.execute("select count(*) from mfa_recovery_code where actor_id = %s and used_at is null", (actor,)).fetchone()[0]
                audit.record(conn, s["firm_id"], None, actor, "staff.mfa_recovery_used", "actor", actor, after={"codes_left": left}, via="signin")
                return "ok", _passed(conn, s, "recovery code")
        # Wrong. Counted for the person as well, so a new session does not start the count again.
        wrong = signin.hit(conn, "mfa_failed", str(actor), signin.AUDIT_SECONDS)
        signin.refused(conn, "wrong_mfa_code", [{"firm_id": s["firm_id"], "id": actor}], email=s["email"])
        if wrong == PERSON_TRIES:
            audit.record(conn, s["firm_id"], None, actor, "staff.mfa_locked", "actor", actor, after={"wrong_codes_this_hour": wrong}, via="signin")
        if s["mfa_tries"] + 1 >= SESSION_TRIES:
            conn.execute("delete from staff_session where id = %s", (s["id"],))
            audit.record(conn, s["firm_id"], None, actor, "session.revoked", "actor", actor, before={"sessions": 1},
                         after={"why": f"{SESSION_TRIES} wrong authenticator codes"}, via="signin")
            return "ended", None
        conn.execute("update staff_session set mfa_tries = mfa_tries + 1 where id = %s", (s["id"],))
        return "locked" if wrong >= PERSON_TRIES else "wrong", None


# ---- reset

def reset(conn, firm_id, actor_id, name, *, via=None) -> dict:
    """Forget a staff member's authenticator and recovery codes, end their sessions and connectors, and let them enroll
    again at their next sign-in. actor_id is who did it."""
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
