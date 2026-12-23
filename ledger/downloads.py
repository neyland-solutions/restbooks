"""Files a tool makes for a caller who is not on the server's machine, handed over by a one-time link.

Over HTTP (/mcp) a tool cannot write to the caller's disk. statement_package builds its PDF on the server,
keeps it here, and answers with a link on the site: /download/<token>. Whoever holds the link can fetch the
file once, without signing in, within MINUTES; then it is gone. That is what lets the Claude app show a link
to click and lets Claude Code save the file straight to a folder with one download command.

- The token is never stored, only its sha256 (as with agent and connector tokens).
- A link is for one file of one book of one firm, made by one caller. The download is recorded in the audit
  trail as that caller, arriving by the link.
- Expired links are swept whenever a new one is made, so a file nobody fetched does not stay.
"""
import hashlib
import re
import secrets
from datetime import datetime, timedelta, timezone

from . import audit
from .errors import CommandError

TOKEN_PREFIX = "rbd_"
MINUTES = 15
MAX_BYTES = 4 * 1024 * 1024        # under the host's response limit
PATH = "/download/"


def _hash(token: str) -> str:
    return hashlib.sha256((token or "").encode()).hexdigest()


def safe_filename(name: str) -> str:
    """A filename fit for a Content-Disposition header and for any disk: printable ASCII, no quotes or slashes."""
    name = (name or "").encode("ascii", "replace").decode()
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', "_", name).strip(" .")
    return name[:150] or "download"


def create(conn, firm_id, book_id, actor_id, via: str | None, filename: str, data: bytes,
           media_type: str = "application/pdf") -> tuple[str, datetime]:
    """Keep a file for one download. Returns (token, expires_at); the token cannot be read back."""
    if not data:
        raise CommandError("There is nothing to download.")
    if len(data) > MAX_BYTES:
        raise CommandError(f"The file is too big to hand over by link ({len(data) // 1024} KB; the limit is {MAX_BYTES // 1024} KB).")
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(minutes=MINUTES)
    with conn.transaction():
        conn.execute("delete from download_link where expires_at < now()")
        conn.execute("insert into download_link (token_hash, firm_id, book_id, actor_id, via, filename, media_type, data, expires_at) "
                     "values (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                     (_hash(token), firm_id, book_id, actor_id, via, safe_filename(filename), media_type, data, expires))
    return token, expires


def take(conn, token: str) -> dict | None:
    """The file behind a link, which is spent by this: {"filename", "media_type", "data"}. None for a link that
    is unknown, already used or expired (all three look the same to the caller)."""
    if not isinstance(token, str) or not token.startswith(TOKEN_PREFIX) or len(token) > 100 or not token.isascii():
        return None
    with conn.transaction():
        row = audit.one(conn, "delete from download_link where token_hash = %s returning firm_id, book_id, actor_id, via, filename, "
                              "media_type, data, expires_at > now() as fresh, created_at", (_hash(token),))
        if row is None or not row["fresh"]:
            return None
        audit.record(conn, row["firm_id"], row["book_id"], row["actor_id"], "downloaded", "download_link", None,
                     after={"filename": row["filename"], "bytes": len(row["data"]), "made_at": row["created_at"]},
                     via=((row["via"] or "mcp") + " (link)")[:80])
    return {"filename": row["filename"], "media_type": row["media_type"], "data": bytes(row["data"])}


def peek(conn, token: str) -> bool:
    """Whether a link is still good, without spending it (a HEAD request)."""
    if not isinstance(token, str) or not token.startswith(TOKEN_PREFIX) or len(token) > 100 or not token.isascii():
        return False
    return audit.one(conn, "select 1 from download_link where token_hash = %s and expires_at > now()", (_hash(token),)) is not None
