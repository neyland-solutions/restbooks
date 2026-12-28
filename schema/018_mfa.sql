-- A second factor for every hosted sign-in: a code from an authenticator app (TOTP). See ledger/mfa.py.
-- Only additions, so the code that is live while this runs keeps working.

-- A session is no use until its person has entered a code: mfa_at is when. Sessions from before this change have
-- none, so everyone signs in again once. While a person enrolls, the secret their app was shown stays with the
-- browser it was shown to (mfa_pending_enc), so nobody else's sign-in ever learns it.
alter table staff_session add column mfa_at timestamptz;
alter table staff_session add column mfa_tries int not null default 0;
alter table staff_session add column mfa_pending_enc bytea;

-- A person's authenticator. The secret is encrypted (AES-GCM) with a key that lives only in the host's environment
-- (LEDGER_MFA_KEY). last_step is the time step of the last code taken, so no code works twice.
create table actor_mfa (
  actor_id uuid primary key references actor,
  firm_id uuid not null references firm,
  secret_enc bytea not null,
  last_step bigint not null,
  enrolled_at timestamptz not null default now()
);

-- Recovery codes, one use each. Only a keyed hash is kept.
create table mfa_recovery_code (
  actor_id uuid not null references actor_mfa on delete cascade,
  code_hash text not null,
  used_at timestamptz,
  primary key (actor_id, code_hash)
);

-- When the person who allowed a connector last proved it with a code. Without one, or once it is too old
-- (oauth.MFA_DAYS), the connector must be allowed again.
alter table oauth_code add column mfa_at timestamptz;
alter table oauth_grant add column mfa_at timestamptz;

-- Somebody asked for a bank to be connected or reconnected. No Plaid address exists yet: each time a signed-in person
-- opens the request a short-lived bank_feed_link is made for them.
create table bank_link_request (
  id uuid primary key default gen_random_uuid(),
  firm_id uuid not null references firm,
  book_id uuid not null references book,
  feed_id uuid references bank_feed,      -- the bank to log in again; null: a new bank
  created_by uuid not null references actor,
  created_at timestamptz not null default now(),
  expires_at timestamptz not null,
  finished_at timestamptz
);
create index on bank_link_request (book_id);
alter table bank_feed_link add column request_id uuid references bank_link_request;

-- Wrong authenticator codes are counted per person.
alter table signin_rate drop constraint signin_rate_kind_check;
alter table signin_rate add constraint signin_rate_kind_check
  check (kind in ('callback', 'failed', 'refused', 'mcp_failed', 'code_asked', 'code_email', 'oidc_start',
                  'oauth_register', 'oauth_failed', 'mfa_failed'));
