-- The ledger's core: firms, the people and agents who write, books, chart of accounts, classes,
-- contacts, entries and their lines, and the audit trail.
--
-- Money is integer cents. A line's amount is signed: positive is a debit, negative a credit.
-- Every entry's lines sum to zero, checked by the database at commit.
-- Lines are never changed or deleted. An entry is corrected by voiding it (in an open period) and
-- posting a new one; nothing dated on or before a book's closed-through date can be written or voided.


create table firm (
  id uuid primary key default gen_random_uuid(),
  name text not null unique,
  created_at timestamptz not null default now()
);

-- Whoever writes: a staff member or an agent (Claude through the tool server).
create table actor (
  id uuid primary key default gen_random_uuid(),
  firm_id uuid not null references firm,
  kind text not null check (kind in ('staff', 'agent', 'system')),
  name text not null,
  email text,
  active boolean not null default true,
  created_at timestamptz not null default now(),
  unique (firm_id, kind, name)
);

-- One set of books for one legal entity. pm_client_id links it to the client in practice management,
-- which is a different database: no foreign key.
create table book (
  id uuid primary key default gen_random_uuid(),
  firm_id uuid not null references firm,
  name text not null,
  legal_name text,
  pm_client_id uuid,
  fiscal_year_start_month int not null default 1 check (fiscal_year_start_month between 1 and 12),
  closed_through date,
  source text,                 -- where the book came from, e.g. 'qbo:<realm id>'
  active boolean not null default true,
  created_at timestamptz not null default now(),
  unique (firm_id, name)
);

create table account_type (
  name text primary key,
  classification text not null check (classification in ('Asset', 'Liability', 'Equity', 'Revenue', 'Expense')),
  statement text not null check (statement in ('BS', 'PL')),
  normal_sign int not null check (normal_sign in (1, -1)),   -- 1 debit-normal, -1 credit-normal
  sort int not null
);

insert into account_type values
  ('Bank',                    'Asset',     'BS',  1, 10),
  ('Accounts Receivable',     'Asset',     'BS',  1, 20),
  ('Other Current Asset',     'Asset',     'BS',  1, 30),
  ('Fixed Asset',             'Asset',     'BS',  1, 40),
  ('Other Asset',             'Asset',     'BS',  1, 50),
  ('Accounts Payable',        'Liability', 'BS', -1, 60),
  ('Credit Card',             'Liability', 'BS', -1, 70),
  ('Other Current Liability', 'Liability', 'BS', -1, 80),
  ('Long Term Liability',     'Liability', 'BS', -1, 90),
  ('Equity',                  'Equity',    'BS', -1, 100),
  ('Income',                  'Revenue',   'PL', -1, 110),
  ('Cost of Goods Sold',      'Expense',   'PL',  1, 120),
  ('Expense',                 'Expense',   'PL',  1, 130),
  ('Other Income',            'Revenue',   'PL', -1, 140),
  ('Other Expense',           'Expense',   'PL',  1, 150);

-- Chart of accounts. A sub-account keeps its parent's type. Exactly one Retained Earnings account per
-- book: prior years' income lands there in every report, so a year needs no closing entry.
create table account (
  id uuid primary key default gen_random_uuid(),
  book_id uuid not null references book,
  parent_id uuid references account,
  number text,
  name text not null check (btrim(name) <> '' and name not like '%:%'),
  type text not null references account_type,
  detail_type text,
  tax_line text,               -- the return line it maps to, e.g. '1120S:L7' or 'SchC:18'
  description text,
  retained_earnings boolean not null default false,
  active boolean not null default true,
  source_ref text,             -- id in the system it was imported from
  created_at timestamptz not null default now(),
  unique nulls not distinct (book_id, parent_id, name),
  unique (book_id, number),
  unique (book_id, source_ref),
  check (not retained_earnings or type = 'Equity')
);
create unique index account_one_re on account (book_id) where retained_earnings;

create table class (
  id uuid primary key default gen_random_uuid(),
  book_id uuid not null references book,
  parent_id uuid references class,
  name text not null check (btrim(name) <> '' and name not like '%:%'),
  active boolean not null default true,
  source_ref text,
  unique nulls not distinct (book_id, parent_id, name),
  unique (book_id, source_ref)
);

-- Vendors, customers, employees. vendor_1099 marks who gets a 1099. Tax ids are not kept here.
create table contact (
  id uuid primary key default gen_random_uuid(),
  book_id uuid not null references book,
  kind text not null check (kind in ('vendor', 'customer', 'employee', 'other')),
  name text not null check (btrim(name) <> ''),
  vendor_1099 boolean not null default false,
  email text,
  active boolean not null default true,
  source_ref text,
  unique (book_id, kind, name),
  unique (book_id, source_ref),
  check (not vendor_1099 or kind = 'vendor')
);

create table entry_sequence (
  book_id uuid primary key references book,
  next_number bigint not null default 1
);

-- One transaction. kind is what the source called it (QBO's Purchase, Deposit, JournalEntry...) and
-- changes nothing about how it posts: every kind posts its lines and nothing else.
create table entry (
  id uuid primary key default gen_random_uuid(),
  book_id uuid not null references book,
  number bigint not null,
  txn_date date not null,
  kind text not null check (kind in ('journal', 'expense', 'check', 'deposit', 'transfer', 'card_payment',
                                     'payroll', 'opening', 'import')),
  memo text,
  doc_number text,
  contact_id uuid references contact,
  source text,                 -- where it came from: 'qbo:Purchase:123', 'statement:<file>#<row>', 'manual'
  replaces_id uuid references entry,
  voided_at timestamptz,
  voided_by uuid references actor,
  void_reason text,
  created_by uuid not null references actor,
  created_at timestamptz not null default now(),
  unique (book_id, number),
  check ((voided_at is null) = (voided_by is null))
);
create unique index entry_source on entry (book_id, source) where source is not null and voided_at is null;
create index entry_book_date on entry (book_id, txn_date);

create table line (
  id uuid primary key default gen_random_uuid(),
  entry_id uuid not null references entry,
  line_no int not null,
  account_id uuid not null references account,
  amount_cents bigint not null check (amount_cents <> 0),
  description text,
  contact_id uuid references contact,
  class_id uuid references class,
  unique (entry_id, line_no)
);
create index line_account on line (account_id);

-- Lines and their accounts, classes and contacts must belong to the entry's book.
create function line_same_book() returns trigger language plpgsql as $$
declare b uuid;
begin
  select book_id into b from entry where id = new.entry_id;
  if not exists (select 1 from account where id = new.account_id and book_id = b) then
    raise exception 'line account is not in this book';
  end if;
  if new.class_id is not null and not exists (select 1 from class where id = new.class_id and book_id = b) then
    raise exception 'line class is not in this book';
  end if;
  if new.contact_id is not null and not exists (select 1 from contact where id = new.contact_id and book_id = b) then
    raise exception 'line contact is not in this book';
  end if;
  return new;
end $$;
create trigger line_same_book before insert on line for each row execute function line_same_book();

-- Lines are permanent.
create function line_frozen() returns trigger language plpgsql as $$
begin
  raise exception 'lines cannot be changed or deleted; void the entry and post a new one';
end $$;
create trigger line_frozen before update or delete on line for each row execute function line_frozen();

-- Every entry balances and has two lines or more, checked when the transaction commits.
create function entry_balanced() returns trigger language plpgsql as $$
declare e uuid := coalesce(new.entry_id, old.entry_id); n int; total bigint;
begin
  select count(*), coalesce(sum(amount_cents), 0) into n, total from line where entry_id = e;
  if n < 2 then raise exception 'entry % needs two lines or more', e; end if;
  if total <> 0 then raise exception 'entry % does not balance: debits and credits differ by % cents', e, total; end if;
  return null;
end $$;
create constraint trigger entry_balanced after insert on line deferrable initially deferred
  for each row execute function entry_balanced();

-- An entry with no lines at commit is refused too.
create function entry_has_lines() returns trigger language plpgsql as $$
begin
  if not exists (select 1 from line where entry_id = new.id) then
    raise exception 'entry % has no lines', new.id;
  end if;
  return null;
end $$;
create constraint trigger entry_has_lines after insert on entry deferrable initially deferred
  for each row execute function entry_has_lines();

-- The closed period: nothing dated on or before closed_through is posted or voided, and an entry's
-- date, book and lines never change. The only change an entry takes is being voided.
create function entry_guard() returns trigger language plpgsql as $$
declare closed date;
begin
  if tg_op = 'DELETE' then raise exception 'entries cannot be deleted; void them'; end if;
  select closed_through into closed from book where id = new.book_id;
  if tg_op = 'INSERT' then
    if closed is not null and new.txn_date <= closed then
      raise exception 'the books are closed through %; this entry is dated %', closed, new.txn_date;
    end if;
    return new;
  end if;
  if (new.book_id, new.number, new.txn_date, new.kind, new.created_by, new.created_at) is distinct from
     (old.book_id, old.number, old.txn_date, old.kind, old.created_by, old.created_at)
     or old.voided_at is not null then
    raise exception 'an entry cannot be changed, only voided once';
  end if;
  if new.voided_at is not null and closed is not null and old.txn_date <= closed then
    raise exception 'the books are closed through %; this entry is dated %', closed, old.txn_date;
  end if;
  return new;
end $$;
create trigger entry_guard before insert or update or delete on entry for each row execute function entry_guard();

create table audit_event (
  id bigserial primary key,
  firm_id uuid not null references firm,
  book_id uuid references book,
  actor_id uuid not null references actor,
  at timestamptz not null default now(),
  action text not null,
  table_name text not null,
  row_id uuid,
  before jsonb,
  after jsonb,
  via text                     -- screen, mcp, cli, import
);
create index audit_row on audit_event (table_name, row_id);
create index audit_book on audit_event (book_id, at);

create function audit_frozen() returns trigger language plpgsql as $$
begin
  raise exception 'the audit trail cannot be changed';
end $$;
create trigger audit_frozen before update or delete on audit_event for each row execute function audit_frozen();

-- Posted lines with what reports need. Voided entries are left out.
create view v_posting as
  select e.book_id, e.id as entry_id, e.number, e.txn_date, e.kind, e.memo, e.doc_number, e.source,
         l.id as line_id, l.line_no, l.account_id, l.amount_cents, l.description, l.class_id,
         coalesce(l.contact_id, e.contact_id) as contact_id,
         a.type, t.statement, t.normal_sign, t.classification
  from entry e join line l on l.entry_id = e.id
  join account a on a.id = l.account_id join account_type t on t.name = a.type
  where e.voided_at is null;
