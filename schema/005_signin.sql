-- Hosting: staff sign-in, sessions, the rate limit, and one token per agent for /mcp.
--
-- Local runs (python -m ledger web on 127.0.0.1, the tool server over stdio) use none of this.
-- Tokens are never stored: a session row and an agent row hold the sha256 of theirs.

-- The account a staff member signed in with the first time (Neon Auth's origin and its user id).
-- After that the person is found by it, not by email. Staff are matched by actor.email, lower case.
alter table actor add column signin_issuer text;
alter table actor add column signin_subject text;
alter table actor add column signin_linked_at timestamptz;
create unique index actor_signin on actor (signin_issuer, signin_subject) where signin_subject is not null;
create index actor_staff_email on actor (lower(email)) where kind = 'staff' and email is not null;

-- A signed-in browser. The cookie holds the token; this row holds its hash, the firm and the staff
-- actor every write from that browser is recorded under.
create table staff_session (
  id uuid primary key default gen_random_uuid(),
  firm_id uuid not null references firm,
  actor_id uuid not null references actor,
  token_hash text not null unique,
  created_at timestamptz not null default now(),
  last_seen_at timestamptz not null default now(),
  expires_at timestamptz not null
);
create index on staff_session (actor_id);

-- The rate limit: counts per kind and key (a client address, or a reason and person) in fixed
-- windows, so every copy of the app sees the same numbers. No firm: nobody is known yet.
create table signin_rate (
  kind text not null check (kind in ('callback', 'failed', 'refused', 'mcp_failed')),
  key text not null,
  window_start timestamptz not null,
  hits int not null default 0,
  primary key (kind, key, window_start)
);
create index on signin_rate (window_start);

-- A sign-in token that has been handed in: good once. Only its hash, until it would have expired.
create table signin_token_used (
  token_hash text primary key,
  expires_at timestamptz not null
);
create index on signin_token_used (expires_at);

-- One row per agent that may use /mcp: its firm, the agent actor its writes are recorded under,
-- and the hash of its token. Revoking sets revoked_at; the history stays.
create table agent_token (
  id uuid primary key default gen_random_uuid(),
  firm_id uuid not null references firm,
  name text not null,
  actor_id uuid not null references actor,
  token_hash text not null unique,
  revoked_at timestamptz,
  last_seen_at timestamptz,
  created_at timestamptz not null default now(),
  unique (firm_id, name)
);
