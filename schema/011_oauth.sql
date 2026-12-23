-- Connectors: a staff member lets an MCP client (Claude's custom connector, Claude Code) use the tool server
-- at /mcp as themselves, by signing in and allowing it (OAuth 2.1 with PKCE). See ledger/oauth.py.
-- Codes and tokens are never stored: only their sha256.

-- A client that registered itself (dynamic client registration). Public: it has no secret, PKCE stands in.
-- Registering grants nothing; a staff member must still sign in and allow it.
create table oauth_client (
  id text primary key,                  -- the client_id handed back at registration
  name text not null,
  redirect_uris text[] not null,
  created_at timestamptz not null default now(),
  last_used_at timestamptz
);

-- One staff member's yes to one client. Its tokens act as that staff member, in that firm, while the grant
-- is not revoked and the person is still active. Revoking ends every token of the grant at once.
create table oauth_grant (
  id uuid primary key default gen_random_uuid(),
  firm_id uuid not null references firm,
  actor_id uuid not null references actor,
  client_id text not null references oauth_client,
  client_name text not null,
  scope text not null,
  resource text,
  created_at timestamptz not null default now(),
  last_used_at timestamptz,
  revoked_at timestamptz
);
create index on oauth_grant (actor_id);

-- An authorization code between the yes and the client's exchange of it: good once, for a few minutes.
create table oauth_code (
  code_hash text primary key,
  client_id text not null references oauth_client,
  firm_id uuid not null references firm,
  actor_id uuid not null references actor,
  redirect_uri text not null,
  code_challenge text not null,
  scope text not null,
  resource text,
  expires_at timestamptz not null
);
create index on oauth_code (expires_at);

-- Access tokens (short) and refresh tokens (longer, used once: each use hands out a new pair).
create table oauth_token (
  token_hash text primary key,
  grant_id uuid not null references oauth_grant on delete cascade,
  kind text not null check (kind in ('access', 'refresh')),
  created_at timestamptz not null default now(),
  expires_at timestamptz not null,
  used_at timestamptz                   -- a refresh token once spent; a second use revokes the grant
);
create index on oauth_token (grant_id);
create index on oauth_token (expires_at);

-- The rate limit counts registrations and refused token requests per address.
alter table signin_rate drop constraint signin_rate_kind_check;
alter table signin_rate add constraint signin_rate_kind_check
  check (kind in ('callback', 'failed', 'refused', 'mcp_failed', 'code_asked', 'code_email', 'oidc_start',
                  'oauth_register', 'oauth_failed'));
