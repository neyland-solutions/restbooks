-- Bank feeds: a book's bank and card accounts connected through a feed provider (Plaid), so their activity
-- arrives in the bank inbox (bank_line) by itself instead of from files. See ledger/feeds.py.
--
-- The provider's access token is stored encrypted (AES-GCM) with a key that lives only in the host's
-- environment (LEDGER_FEED_KEY), never in the database or the repository.

-- One connection to one bank (Plaid calls it an Item): one login at one institution, any number of accounts.
create table bank_feed (
  id uuid primary key default gen_random_uuid(),
  firm_id uuid not null references firm,
  book_id uuid not null references book,
  provider text not null check (provider in ('plaid')),
  external_id text not null,              -- the provider's id for the connection (Plaid's item_id)
  institution text not null default '',
  token_enc bytea not null,               -- nonce + AES-GCM ciphertext of the access token
  cursor text,                            -- where the last sync stopped (Plaid's /transactions/sync cursor)
  status text not null default 'active' check (status in ('active', 'needs_attention', 'removed')),
  last_sync_at timestamptz,
  last_error text,
  created_by uuid not null references actor,
  created_at timestamptz not null default now(),
  removed_at timestamptz,
  unique (provider, external_id)
);
create index on bank_feed (book_id);

-- One account at the bank, and the ledger account its lines go to. Nothing is imported for an account
-- until it is linked to a ledger account; nothing dated before start_date is imported, so a feed does not
-- bring in again what statements or files already put in the inbox.
create table bank_feed_account (
  id uuid primary key default gen_random_uuid(),
  feed_id uuid not null references bank_feed,
  external_id text not null,              -- the provider's account id
  name text not null default '',
  mask text,                              -- last digits of the account number, as the bank shows them
  type text,                              -- depository, credit, ...
  subtype text,                           -- checking, savings, credit card, ...
  account_id uuid references account,
  start_date date,
  balance_cents bigint,                   -- the bank's latest balance, the account's own way round
  balance_at timestamptz,
  created_at timestamptz not null default now(),
  unique (feed_id, external_id)
);
create unique index bank_feed_account_one_feed_per_ledger_account on bank_feed_account (account_id) where account_id is not null;

-- A link a person opens (staff, or the client it is sent to) to connect a bank at the provider's own page.
-- When it is finished the provider holds a one-time token, which the next check exchanges for the connection.
create table bank_feed_link (
  id uuid primary key default gen_random_uuid(),
  firm_id uuid not null references firm,
  book_id uuid not null references book,
  provider text not null check (provider in ('plaid')),
  link_token text not null unique,        -- short-lived; on its own it reaches no bank data
  url text not null,
  created_by uuid not null references actor,
  created_at timestamptz not null default now(),
  expires_at timestamptz not null,
  finished_at timestamptz,
  feed_id uuid references bank_feed
);
create index on bank_feed_link (book_id);
