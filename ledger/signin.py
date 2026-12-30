"""Staff sign-in for the hosted web app: who a signed-in identity is, the server-side sessions, and the
rate limit's counters. Database only; the routes are in ledger/web/auth.py, the check of Neon Auth's
token in ledger/web/neonauth.py and of an OpenID Connect provider's in ledger/web/oidc.py. Ported from practice management (pm/signin.py).

A staff member is an actor of kind 'staff' with an email (python -m ledger staff). Nobody is created by
signing in. A person is found by the provider's stable id for them once that is on file, and by email only
on the very first sign-in. Tokens are never stored or logged: a session row holds the sha256 of its cookie,
and audit rows hold reasons, never tokens.

These tables (staff_session, signin_rate, signin_token_used) are access records, not ledger data, so they
are written here and not in ledger/commands.py. What matters still leaves an audit row: a first sign-in
linking an account, a session starting or ending, and a refused sign-in. Someone with two-step
sign-in on is only half signed in by a session opened here: it reaches nothing but the code page until they enter a
code from their authenticator (ledger/mfa.py). Connections are autocommit, as everywhere in the ledger: each function that writes more than one row opens its own transaction.
"""
import hashlib
import hmac
import secrets

import psycopg

from . import audit
from . import commands as cmd

PENDING_MINUTES = 30          # how long a session may wait for its authenticator code (long enough to install an app)
TOUCH_SECONDS = 60            # last_seen_at is not rewritten more often than this
STAFF = "a.id as actor_id, a.firm_id, a.name, a.email, a.role, f.name as firm_name"


def must_code(row: str) -> str:
    """SQL: the person of this row (it has actor_id and firm_id) must enter an authenticator code at sign-in. Either they
    turned two-step sign-in on for themselves, or their firm asks it of everyone (ledger/mfa.py)."""
    return (f"(exists (select 1 from actor_mfa m where m.actor_id = {row}.actor_id) "
            f"or exists (select 1 from firm p where p.id = {row}.firm_id and p.mfa_policy = 'everyone'))")


# Session s still has to enter a code before it counts: it entered none, and did not start on a remembered computer.
OWES = f"(s.mfa_at is null and s.mfa_device_id is null and {must_code('s')})"


def owes_code(conn, actor_id) -> bool:
    """Whether a sign-in of this staff member must end with a code (on a computer that is not remembered)."""
    return conn.execute(f"select {must_code('x')} from (select id as actor_id, firm_id from actor where id = %s) x", (actor_id,)).fetchone()[0]

# Why a sign-in was refused. The person sees one of two plain sentences; the audit row has the reason.
NOT_SET_UP = ("unknown_email", "inactive_staff", "duplicate_email", "no_email", "linked_to_another_account",
              "unverified_email", "other_account_linked", "banned_account")

# The rate limit. Counted per client address in windows of RATE_SECONDS, in the signin_rate table, so every
# copy of the app sees the same numbers. An office usually shares one address, so the limits leave room.
RATE_SECONDS = 300
CALLBACK_LIMIT = 30           # tokens one address may hand in in a window
FAILED_LIMIT = 10             # refused ones from one address in a window; after that its tokens are turned away unread
FAILED_LIMIT_ALL = 200        # refused ones from every address together; past it, made-up tokens leave no audit row
AUDIT_SECONDS = 3600          # refusals are counted per reason and person over this long, to decide which are recorded
KEEP_RATE_DAYS = 1            # how long old counters are kept before the upkeep pass deletes them


def _hash(token: str) -> str:
    return hashlib.sha256((token or "").encode()).hexdigest()


def clean_email(email) -> str | None:
    email = (email or "").strip().lower()
    return email or None


def csrf(token: str) -> str:
    """The write token of a session: what the page sends back in X-Ledger-Token on every write. Worked out
    from the session cookie, which a script cannot read, so only a page this site served to this session
    (it gets the value from /api/session) can send it."""
    return hashlib.sha256(("csrf:" + (token or "")).encode()).hexdigest()


# ---- the rate limit

def hit(conn, kind: str, key: str, seconds: int = RATE_SECONDS) -> int:
    """Count one more (kind, key) in the current window and return the count so far, this one included.
    One upsert: safe with several copies of the app."""
    return conn.execute(
        "insert into signin_rate (kind, key, window_start, hits) "
        "values (%s, %s, to_timestamp(floor(extract(epoch from clock_timestamp()) / %s) * %s), 1) "
        "on conflict (kind, key, window_start) do update set hits = signin_rate.hits + 1 returning hits",
        (kind, key[:200], seconds, seconds)).fetchone()[0]


def hits(conn, kind: str, key: str, seconds: int = RATE_SECONDS) -> int:
    """The count so far for (kind, key) in the current window, without adding to it."""
    row = conn.execute(
        "select hits from signin_rate where kind = %s and key = %s "
        "and window_start = to_timestamp(floor(extract(epoch from clock_timestamp()) / %s) * %s)",
        (kind, key[:200], seconds, seconds)).fetchone()
    return row[0] if row else 0


# ---- Neon Auth: one token, used once, and only for an address that was proven (by Google, or by an emailed code)

def use_token(conn, token: str, expires_at: float, keep_seconds: int = 0) -> bool:
    """Note that a verified token has been handed in. False when it was handed in before: a token starts
    one session and no more. Only its sha256 is kept, until the token would have expired (expires_at is
    its 'exp'; keep_seconds the leeway it is accepted for after that)."""
    conn.execute("delete from signin_token_used where expires_at < now()")
    return conn.execute("insert into signin_token_used (token_hash, expires_at) values (%s, to_timestamp(%s) + make_interval(secs => %s)) "
                        "on conflict (token_hash) do nothing", (_hash(token), float(expires_at), keep_seconds)).rowcount == 1


def neon_verified_identity(conn, user_id: str, email) -> str | None:
    """Why a Neon Auth user may not be matched to staff, or None when they may.

    Neon Auth's token says nothing about how the person signed in, and Neon Auth can be set to let anyone
    make an account with any email address and a password. So the token is not taken at its word. The
    user's row in the neon_auth schema (the same database; Neon Auth keeps its users there) must say the
    address is verified and carry the token's address, and the accounts linked to that user must be Google
    or none at all:

    - Google only: Google vouched for the address.
    - none: how a user made by signing in with an emailed code looks. Better Auth creates that user already
      verified and links no account to it, so the proof is the code that reached the mailbox.
    - anything else linked (a password is providerId 'credential') is refused, even next to Google. Someone
      who made a password account for a staff member's address before that person first signed in would
      otherwise hold a second way into the same user.

    Anything unexpected (no neon_auth schema in this database, a column that is not there) is a refusal,
    never a pass. Read only."""
    try:
        with conn.transaction():        # a failed query must not spoil a caller's transaction
            row = conn.execute(
                'select lower(u.email), u."emailVerified", '
                '  array(select distinct a."providerId"::text from neon_auth.account a where a."userId" = u.id) '
                'from neon_auth."user" u where u.id::text = %s', (user_id,)).fetchone()
    except psycopg.Error:
        return "identity_check_failed"
    if row is None:
        return "identity_check_failed"
    on_file, verified, providers = row
    if verified is not True or clean_email(email) is None or on_file != clean_email(email):
        return "unverified_email"
    if not set(providers) <= {"google"}:
        return "other_account_linked"
    return None


# ---- a code sent by email: the proof is that the code reached the mailbox

CODE_DIGITS = 6
CODE_MINUTES = 10             # a code is good this long
CODE_TRIES = 5                # wrong codes before it stops working
CODE_ASKED_LIMIT = 10         # codes one client address may ask for in a window (RATE_SECONDS)
CODE_EMAIL_LIMIT = 5          # codes one email address may be sent in an hour (AUDIT_SECONDS)
OIDC_MINUTES = 10             # a trip to the OpenID provider and back must finish in this long


def _code_hash(email: str, code: str) -> str:
    return _hash(f"code:{email}:{code}")


def staff_email(conn, email) -> str | None:
    """The address, lower case, when exactly one active staff member anywhere has it; else None. Codes go
    only to such an address, so nobody can use this site to mail strangers."""
    email = clean_email(email)
    if email is None or "@" not in email or len(email) > 254:
        return None
    n = conn.execute("select count(*) from actor where kind = 'staff' and active and lower(email) = %s", (email,)).fetchone()[0]
    return email if n == 1 else None


def new_code(conn, email: str) -> str:
    """Make the one live code for an address (a staff_email) and return it, to be mailed and never kept.
    Asking again replaces the code before it."""
    code = f"{secrets.randbelow(10 ** CODE_DIGITS):0{CODE_DIGITS}d}"
    conn.execute("insert into signin_code (email, code_hash, expires_at) values (%s, %s, now() + make_interval(mins => %s)) "
                 "on conflict (email) do update set code_hash = excluded.code_hash, tries = 0, created_at = now(), "
                 "expires_at = excluded.expires_at", (email, _code_hash(email, code), CODE_MINUTES))
    return code


def use_code(conn, email, code) -> str | None:
    """Why a code is refused, or None when it is right: then it is used up. A wrong one counts as a try;
    after CODE_TRIES the code is gone and a new one must be asked for."""
    email, code = clean_email(email), (code or "").strip().replace(" ", "")
    if email is None or not code.isdigit() or len(code) != CODE_DIGITS:
        return "wrong_code"
    with conn.transaction():
        row = conn.execute("select code_hash, tries, expires_at > now() from signin_code where email = %s for update", (email,)).fetchone()
        if row is None:
            return "no_code"
        stored, tries, live = row
        if not live or tries >= CODE_TRIES:
            conn.execute("delete from signin_code where email = %s", (email,))
            return "code_expired"
        if not hmac.compare_digest(stored, _code_hash(email, code)):
            conn.execute("update signin_code set tries = tries + 1 where email = %s", (email,))
            return "wrong_code"
        conn.execute("delete from signin_code where email = %s", (email,))
    return None


def staff_by_email(conn, email) -> tuple[dict | None, str | None, list[dict]]:
    """The staff actor a proven address (a right emailed code) belongs to, as match_staff answers. The
    address is the identity here, so an account linked at another provider does not stand in the way."""
    cols = "id, firm_id, name, email, active"
    email = clean_email(email)
    if email is None:
        return None, "no_email", []
    found = audit.rows(conn, f"select {cols} from actor where kind = 'staff' and lower(email) = %s order by name", (email,))
    active = [s for s in found if s["active"]]
    if len(active) > 1:
        return None, "duplicate_email", active
    if not active:
        return None, "inactive_staff" if found else "unknown_email", found
    return active[0], None, []


# ---- OpenID Connect: the sign-in in progress, between leaving for the provider and coming back

def oidc_pending(conn, state: str, nonce: str, verifier: str, next_path: str) -> None:
    conn.execute("insert into signin_oidc_pending (state_hash, nonce, verifier, next, expires_at) "
                 "values (%s, %s, %s, %s, now() + make_interval(mins => %s))", (_hash(state), nonce, verifier, next_path, OIDC_MINUTES))


def oidc_take(conn, state: str) -> dict | None:
    """The sign-in a state belongs to (nonce, verifier, next), used up; None when unknown or too old."""
    if not state:
        return None
    return audit.one(conn, "delete from signin_oidc_pending where state_hash = %s returning nonce, verifier, next, expires_at > now() as live",
                     (_hash(state),))


# ---- who it is

def match_staff(conn, issuer: str, subject: str, email) -> tuple[dict | None, str | None, list[dict]]:
    """The staff actor a verified identity belongs to: (staff, None, []) or (None, reason, rows the reason
    is about). A first sign-in is linked here, with an audit row."""
    cols = "id, firm_id, name, email, active, signin_issuer, signin_subject"
    with conn.transaction():
        known = audit.one(conn, f"select {cols} from actor where kind = 'staff' and signin_issuer = %s and signin_subject = %s for update",
                          (issuer, subject))
        if known:
            return (known, None, []) if known["active"] else (None, "inactive_staff", [known])
        email = clean_email(email)
        if email is None:
            return None, "no_email", []
        found = audit.rows(conn, f"select {cols} from actor where kind = 'staff' and lower(email) = %s order by name for update", (email,))
        active = [s for s in found if s["active"]]
        if len(active) > 1:
            return None, "duplicate_email", active      # the same address in two firms: nothing says which was meant
        if not active:
            return None, "inactive_staff" if found else "unknown_email", found
        staff = active[0]
        if staff["signin_subject"] is not None:
            # The address belongs to a staff member already tied to a different account at the provider.
            return None, "linked_to_another_account", [staff]
        conn.execute("update actor set signin_issuer = %s, signin_subject = %s, signin_linked_at = now() where id = %s",
                     (issuer, subject, staff["id"]))
        audit.record(conn, staff["firm_id"], None, staff["id"], "staff.signin_linked", "actor", staff["id"],
                     before={"signin_subject": None}, after={"signin_issuer": issuer, "signin_subject": subject, "email": email}, via="signin")
        return staff, None, []


def refused(conn, reason: str, rows=(), **detail) -> bool:
    """Record a refused sign-in under the 'signin' system actor. With a staff row to pin it on it goes to
    that row's firm; otherwise to every firm, since nothing says which one was meant. detail is the email
    and provider id when known, and a short cause. Never a token or a code.

    Refusals cannot flood the audit trail: they are counted per reason and person (or cause) over an hour,
    and only the 1st, 10th, 100th and so on are recorded, each later one saying how many there have been
    (times_this_hour). Returns whether this one was recorded."""
    detail = {"reason": reason, **{k: v for k, v in detail.items() if v}}
    about = detail.get("subject") or detail.get("email") or detail.get("cause") or ""
    n = hit(conn, "refused", f"{reason}:{about}", AUDIT_SECONDS)
    if n != 10 ** (len(str(n)) - 1):
        return False
    if n > 1:
        detail["times_this_hour"] = n
    targets = [(s["firm_id"], s["id"]) for s in rows] or [(f, None) for (f,) in conn.execute("select id from firm").fetchall()]
    with conn.transaction():
        for firm_id, staff_id in targets:
            audit.record(conn, firm_id, None, cmd.add_actor(conn, firm_id, "system", "signin"), "signin.refused", "actor", staff_id,
                         after=detail, via="signin")
    return True


# ---- sessions

def open_session(conn, staff: dict, hours: float, idle_minutes: float, device: str | None = None) -> tuple[str, bool]:
    """Start a session for a staff actor (id, firm_id) and return (its token, whether it owes a code). The token goes in
    the cookie and nowhere else. Also clears out sessions that have run out. A session that owes a code is no use until
    the person enters it (mfa.check, mfa.enroll), which replaces this token. device is the browser's remembered-computer
    cookie (mfa.remember): good for that person, and not run out, it stands in for the code."""
    token = secrets.token_urlsafe(32)
    with conn.transaction():
        clean_up(conn, idle_minutes)
        known = audit.one(conn, "select id from mfa_device where token_hash = %s and actor_id = %s and expires_at > now()",
                          (_hash(device), staff["id"])) if device else None
        session_id = conn.execute(
            "insert into staff_session (firm_id, actor_id, token_hash, expires_at, mfa_device_id) "
            "values (%s, %s, %s, now() + make_interval(secs => %s), %s) returning id",
            (staff["firm_id"], staff["id"], _hash(token), hours * 3600, known and known["id"])).fetchone()[0]
        audit.record(conn, staff["firm_id"], None, staff["id"], "session.signed_in", "staff_session", session_id,
                     after={"with": "remembered computer"} if known else None, via="signin")
        owes = conn.execute(f"select {OWES} from staff_session s where s.id = %s", (session_id,)).fetchone()[0]
    return token, owes


def lookup(conn, token: str, idle_minutes: float, touch: bool = True) -> dict | None:
    """The active staff actor a session token belongs to (actor_id, firm_id, name, email, firm_name, mfa_policy,
    mfa_at, remembered, owes_code), or None: unknown, signed out, past its end, idle too long, waiting for its code too long, or the
    person is no longer active. mfa_at is when this session entered a code, None if it has not. remembered: it
    started on a remembered computer instead. owes_code: it must enter one before
    it counts, and the caller must refuse it everything but the code page. That is looked up on every request, so turning
    two-step sign-in on, for a person or the firm, reaches sessions already open."""
    if not token:
        return None
    row = audit.one(conn,
        f"select {STAFF}, f.mfa_policy, s.mfa_at, s.mfa_device_id is not null as remembered, {OWES} as owes_code, s.id as session_id, s.last_seen_at < now() - make_interval(secs => %s) as stale "
        "from staff_session s join actor a on a.id = s.actor_id and a.firm_id = s.firm_id join firm f on f.id = s.firm_id "
        "where s.token_hash = %s and a.active and a.kind = 'staff' and s.expires_at > now() "
        "and s.last_seen_at > now() - make_interval(secs => %s) "
        f"and (not {OWES} or s.created_at > now() - make_interval(mins => %s))",
        (TOUCH_SECONDS, _hash(token), idle_minutes * 60, PENDING_MINUTES))
    if row is None:
        return None
    if row.pop("stale") and touch:
        conn.execute("update staff_session set last_seen_at = now() where id = %s", (row["session_id"],))
    row.pop("session_id")
    return row


def close_session(conn, token: str) -> bool:
    """Sign out: delete the session this token belongs to."""
    if not token:
        return False
    with conn.transaction():
        gone = audit.one(conn, "delete from staff_session where token_hash = %s returning id, firm_id, actor_id", (_hash(token),))
        if gone is None:
            return False
        audit.record(conn, gone["firm_id"], None, gone["actor_id"], "session.signed_out", "staff_session", gone["id"], via="web")
    return True


def end_sessions(conn, firm_id, by_actor_id, actor_id, why: str) -> int:
    """Delete every session a staff actor has, with one audit row saying how many and why."""
    with conn.transaction():
        ended = conn.execute("delete from staff_session where actor_id = %s and firm_id = %s", (actor_id, firm_id)).rowcount
        if ended:
            audit.record(conn, firm_id, None, by_actor_id, "session.revoked", "actor", actor_id, before={"sessions": ended}, after={"why": why},
                         via="cli")
    return ended


def clean_up(conn, idle_minutes: float) -> int:
    """Delete sessions nobody can use any more: past their end, idle too long, waiting for a code too
    long, or of someone inactive."""
    return conn.execute(
        "delete from staff_session s where s.expires_at <= now() or s.last_seen_at <= now() - make_interval(secs => %s) "
        f"or ({OWES} and s.created_at <= now() - make_interval(mins => %s)) "
        "or not (select a.active from actor a where a.id = s.actor_id)", (idle_minutes * 60, PENDING_MINUTES)).rowcount


def sweep(conn, idle_minutes: float) -> dict:
    """The upkeep pass: delete sessions nobody can use any more, the notes of used tokens that have since
    expired, remembered computers past their time, and rate-limit counters from past days. Returns how many of each.
    A computer whose session is still open waits for the next pass, so nobody is stopped in the middle of the day."""
    return {"sessions": clean_up(conn, idle_minutes),
            "remembered_computers": conn.execute("delete from mfa_device d where d.expires_at < now() "
                                                 "and not exists (select 1 from staff_session s where s.mfa_device_id = d.id)").rowcount,
            "signin_tokens": conn.execute("delete from signin_token_used where expires_at < now()").rowcount,
            "signin_codes": conn.execute("delete from signin_code where expires_at < now()").rowcount,
            "signin_pending": conn.execute("delete from signin_oidc_pending where expires_at < now()").rowcount,
            "signin_counters": conn.execute("delete from signin_rate where window_start < now() - make_interval(days => %s)",
                                            (KEEP_RATE_DAYS,)).rowcount}


def staff_list(conn, firm_id, idle_minutes: float = 60) -> list[dict]:
    """Each staff actor of a firm: sign-in email, role (admin or staff), whether an account is linked, whether they have an
    authenticator set up (mfa), whether the Better view is offered to them, and open sessions."""
    return audit.rows(conn,
        "select a.id, a.name, a.email, a.active, a.role, a.better_offered, a.signin_subject is not null as linked, "
        "  exists (select 1 from actor_mfa m where m.actor_id = a.id) as mfa, "
        f"  (select count(*) from staff_session s where s.actor_id = a.id and not {OWES} and s.expires_at > now() "
        "     and s.last_seen_at > now() - make_interval(secs => %s)) as sessions "
        "from actor a where a.firm_id = %s and a.kind = 'staff' order by a.name", (idle_minutes * 60, firm_id))
