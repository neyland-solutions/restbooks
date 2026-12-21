-- Bank and card activity: an inbox of lines from statements and downloads, rules, and how each line
-- ended up in the ledger (posted as a new entry, matched to an existing one, or excluded).
--
-- A bank line's amount is signed from the account's side: positive is money into the account (a deposit,
-- a card payment or refund), negative is money out (a check, a withdrawal, a card charge). Posting puts
-- exactly that amount on the bank or card account's line, so debits and credits come out right for both.

create table import_batch (
  id uuid primary key default gen_random_uuid(),
  book_id uuid not null references book,
  account_id uuid not null references account,
  source text not null,                   -- file name or what produced the rows
  format text not null,                   -- csv, ofx, rows
  period_start date,
  period_end date,
  opening_cents bigint,
  closing_cents bigint,
  lines_added int not null default 0,
  lines_skipped int not null default 0,   -- already imported
  created_by uuid not null references actor,
  created_at timestamptz not null default now()
);

create table bank_rule (
  id uuid primary key default gen_random_uuid(),
  book_id uuid not null references book,
  account_id uuid references account,     -- the bank or card account it applies to; null = any
  match_text text not null check (btrim(match_text) <> ''),   -- every word must appear in the description
  direction text not null default 'any' check (direction in ('in', 'out', 'any')),
  min_cents bigint,
  max_cents bigint,
  set_account_id uuid not null references account,
  set_contact_id uuid references contact,
  set_class_id uuid references class,
  set_memo text,
  auto_post boolean not null default false,
  active boolean not null default true,
  created_by uuid not null references actor,
  created_at timestamptz not null default now()
);

create table bank_line (
  id uuid primary key default gen_random_uuid(),
  book_id uuid not null references book,
  account_id uuid not null references account,
  batch_id uuid not null references import_batch,
  dedupe_key text not null,
  txn_date date not null,
  amount_cents bigint not null check (amount_cents <> 0),
  description text not null,
  payee_key text not null,                -- the description reduced to the payee, for rules and history
  check_number text,
  status text not null default 'new' check (status in ('new', 'posted', 'matched', 'excluded')),
  suggestion jsonb,                       -- {kind: post|match, account_id, contact_id, class_id, memo, line_id,
                                          --  confidence 0..1, reason, by: rule|history|match|agent|person, rule_id}
  entry_id uuid references entry,         -- the entry posted for it, or the one it matched
  line_id uuid references line,           -- the ledger line on the bank account that this bank line is
  exclude_reason text,
  decided_by uuid references actor,
  decided_at timestamptz,
  created_at timestamptz not null default now(),
  unique (book_id, account_id, dedupe_key),
  check ((status in ('posted', 'matched')) = (line_id is not null)),
  check ((status = 'excluded') = (exclude_reason is not null))
);
create unique index bank_line_one_per_ledger_line on bank_line (line_id) where line_id is not null;
create index bank_line_review on bank_line (book_id, status, txn_date);
