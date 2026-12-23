"""The upkeep pass of the hosted app: delete sessions that have ended, the notes of sign-in tokens that
have expired, old rate-limit counters, and connector codes and tokens past their end. Ported from practice management (pm/upkeep.py).

Nothing it clears matters for correctness: a session that ran out is refused whether or not its row is
still there. It is tidying. The host's scheduler calls GET /internal/upkeep once a day (vercel.json);
`python -m ledger upkeep` runs one pass by hand.

Safe to run from any number of copies of the app: a pass takes a Postgres advisory lock for its
transaction, and a pass that cannot get the lock does nothing, because another one is running.
"""
from . import oauth, signin

LOCK = 7360002      # the advisory lock key of the pass; any number no other program on this database uses


def run(conn, idle_minutes: float = 60) -> dict | None:
    """One pass, in one transaction. Returns what it deleted, or None when another process holds the lock."""
    with conn.transaction():
        # A transaction-level lock: released at commit or rollback, so nothing is left held on a pooled connection.
        if not conn.execute("select pg_try_advisory_xact_lock(%s)", (LOCK,)).fetchone()[0]:
            return None
        return {**signin.sweep(conn, idle_minutes), **oauth.sweep(conn)}
