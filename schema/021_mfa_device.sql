-- "Remember this computer": a browser that entered an authenticator code need not enter one at each sign-in until
-- expires_at (ledger/mfa.py, remember). Only the sha256 of its cookie is kept. A row goes with the person's
-- authenticator, so turning two-step sign-in off or a reset forgets every computer of theirs.
-- Only additions, so the code that is live while this runs keeps working.
create table mfa_device (
  id uuid primary key default gen_random_uuid(),
  firm_id uuid not null references firm,
  actor_id uuid not null references actor_mfa on delete cascade,
  token_hash text not null unique,
  created_at timestamptz not null default now(),
  expires_at timestamptz not null
);
create index on mfa_device (actor_id);

-- The remembered computer a session was opened from, in place of a code (mfa_at stays empty: what needs a code of the
-- session itself, like connecting a bank, still asks for one). When the computer is forgotten the session owes a code again.
alter table staff_session add column mfa_device_id uuid references mfa_device on delete set null;
create index on staff_session (mfa_device_id);
