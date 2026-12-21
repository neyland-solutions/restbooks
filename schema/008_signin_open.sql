-- Sign-in that needs no Neon: a code sent by email (any SMTP server), and OpenID Connect (Google, Microsoft,
-- Authentik, Keycloak or any other provider that publishes its settings). See ledger/web/auth.py.
-- Codes and the secrets of a sign-in in progress are never stored: only their sha256.

-- A code emailed to a staff address. One live code per address: asking again replaces it. Good once,
-- for a few minutes, and for a few tries.
create table signin_code (
  email text primary key,               -- lower case
  code_hash text not null,
  tries int not null default 0,
  created_at timestamptz not null default now(),
  expires_at timestamptz not null
);
create index on signin_code (expires_at);

-- An OpenID Connect sign-in on its way to the provider and back: what the answer must carry (the state,
-- whose hash is the key; the nonce; the PKCE verifier) and where to go afterwards. Good once.
create table signin_oidc_pending (
  state_hash text primary key,
  nonce text not null,
  verifier text not null,
  next text not null,
  expires_at timestamptz not null
);
create index on signin_oidc_pending (expires_at);

-- The rate limit counts two more things: codes asked for (per address and per email) and OIDC starts.
alter table signin_rate drop constraint signin_rate_kind_check;
alter table signin_rate add constraint signin_rate_kind_check
  check (kind in ('callback', 'failed', 'refused', 'mcp_failed', 'code_asked', 'code_email', 'oidc_start'));
