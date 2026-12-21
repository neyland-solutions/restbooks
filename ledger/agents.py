"""Agent tokens for the tool server over HTTP (/mcp on the hosted web app). Ported from practice
management (pm/agents.py), without roles: the ledger has none yet, so a token lets its agent do what the
tool server offers, in its own firm and nowhere else.

An agent is one name, one actor of kind 'agent' and one token. Every write it makes is recorded under its
own actor. The token is shown once, when it is made; the database holds its sha256. Revoking stops it at
the agent's next request. Over stdio (Claude Code on this machine, the Workbench) no token is involved.

python -m ledger agent create|list|revoke runs these as the 'cli' system actor.
"""
import hashlib
import secrets

from . import audit
from . import commands as cmd
from .errors import CommandError

TOKEN_PREFIX = "qba_"       # every agent token starts so; anything else is refused without a query
COLS = "t.id, t.firm_id, t.name, t.actor_id, t.revoked_at, t.last_seen_at, t.created_at"


def _hash(token: str) -> str:
    return hashlib.sha256((token or "").encode()).hexdigest()


def create(conn, firm_id, name: str) -> tuple[dict, str]:
    """Make an agent and its token. Returns (agent, token); the token cannot be read back."""
    name = (name or "").strip()
    if not name:
        raise CommandError("Give the agent a name.")
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    with conn.transaction():
        if audit.one(conn, "select 1 from agent_token where firm_id = %s and name = %s", (firm_id, name)):
            raise CommandError(f"There is already an agent called {name}. Revoked names are not reused: pick another.")
        actor = cmd.add_actor(conn, firm_id, "agent", name)
        agent = audit.one(conn, "insert into agent_token as t (firm_id, name, actor_id, token_hash) values (%s, %s, %s, %s) "
                                f"returning {COLS}", (firm_id, name, actor, _hash(token)))
        audit.record(conn, firm_id, None, cmd.add_actor(conn, firm_id, "system", "cli"), "agent.created", "agent_token", agent["id"],
                     after={"name": name, "actor_id": actor}, via="cli")
    return agent, token


def revoke(conn, firm_id, name: str) -> dict:
    """Turn an agent's token off. Its history stays."""
    with conn.transaction():
        agent = audit.one(conn, "update agent_token as t set revoked_at = now() where firm_id = %s and name = %s and revoked_at is null "
                                f"returning {COLS}", (firm_id, (name or "").strip()))
        if agent is None:
            raise CommandError("That agent does not exist or is already revoked.")
        audit.record(conn, firm_id, None, cmd.add_actor(conn, firm_id, "system", "cli"), "agent.revoked", "agent_token", agent["id"],
                     before={"revoked_at": None}, after={"revoked_at": agent["revoked_at"]}, via="cli")
    return agent


def authenticate(conn, token: str) -> dict | None:
    """The agent this token belongs to, with its firm's name, or None if it is unknown or revoked."""
    return audit.one(conn,
        "update agent_token as t set last_seen_at = now() from firm f "
        f"where t.token_hash = %s and t.revoked_at is null and f.id = t.firm_id returning {COLS}, f.name as firm_name",
        (_hash(token),))


def agents(conn, firm_id) -> list[dict]:
    """A firm's agents, live ones first, with when each last called and last wrote."""
    return audit.rows(conn,
        f"select {COLS}, (select max(at) from audit_event e where e.actor_id = t.actor_id) as last_write "
        "from agent_token t where t.firm_id = %s order by t.revoked_at nulls first, t.name", (firm_id,))
