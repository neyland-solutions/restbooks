-- Reconciliation: a bank or card account agreed to a statement. Ledger lines on the account are cleared into a
-- reconciliation; it finishes only when opening + cleared = the statement's ending balance, and is then frozen,
-- with its report kept. Undoing the latest one is the only way back.
--
-- Balances are the account's own way round: a bank account's balance is its debits less credits, a card's is what
-- is owed (credits less debits). A baseline is a converted book's starting point: every line on the account up to
-- a date counts as cleared before this system, except the items still outstanding then.

create table reconciliation (
  id uuid primary key default gen_random_uuid(),
  book_id uuid not null references book,
  account_id uuid not null references account,
  kind text not null check (kind in ('baseline', 'statement')),
  statement_date date not null,
  opening_cents bigint not null,
  ending_cents bigint not null,
  status text not null default 'open' check (status in ('open', 'finished', 'undone')),
  report jsonb,
  created_by uuid not null references actor,
  created_at timestamptz not null default now(),
  finished_by uuid references actor,
  finished_at timestamptz,
  undone_by uuid references actor,
  undone_at timestamptz,
  undo_reason text,
  check ((status = 'finished') = (finished_at is not null) or status = 'undone'),
  check ((status = 'undone') = (undone_at is not null))
);
create unique index reconciliation_one_open on reconciliation (account_id) where status = 'open';
create unique index reconciliation_one_per_date on reconciliation (account_id, statement_date) where status <> 'undone';

create table cleared_line (
  line_id uuid primary key references line,
  reconciliation_id uuid not null references reconciliation,
  cleared_by uuid not null references actor,
  cleared_at timestamptz not null default now()
);
create index cleared_line_rec on cleared_line (reconciliation_id);

-- the account's balance from signed line amounts: +1 for a bank account, -1 for a card (what is owed)
create function recon_factor(acct uuid) returns int language sql stable as $$
  select case when t.normal_sign < 0 then -1 else 1 end from account a join account_type t on t.name = a.type where a.id = acct
$$;

-- A line is cleared only into an open reconciliation of its own account, and only while its entry stands;
-- lines of a finished reconciliation stay cleared.
create function cleared_line_guard() returns trigger language plpgsql as $$
declare
  r reconciliation;
  l_account uuid;
  voided timestamptz;
begin
  if tg_op = 'DELETE' then
    select * into r from reconciliation where id = old.reconciliation_id;
    if r.status = 'finished' then
      raise exception 'that line is in a finished reconciliation (%); undo the reconciliation first', r.statement_date;
    end if;
    return old;
  end if;
  if tg_op = 'UPDATE' then
    raise exception 'a cleared line is cleared or uncleared, not changed';
  end if;
  select * into r from reconciliation where id = new.reconciliation_id;
  select l.account_id, e.voided_at into l_account, voided from line l join entry e on e.id = l.entry_id where l.id = new.line_id;
  if r.status <> 'open' then
    raise exception 'lines are cleared only into an open reconciliation';
  end if;
  if l_account <> r.account_id then
    raise exception 'that line is not on the account being reconciled';
  end if;
  if voided is not null then
    raise exception 'that line''s entry is void';
  end if;
  return new;
end $$;
create trigger cleared_line_guard before insert or update or delete on cleared_line
  for each row execute function cleared_line_guard();

-- Finishing needs a zero difference; a finished reconciliation changes only by being undone.
create function reconciliation_guard() returns trigger language plpgsql as $$
declare
  cleared bigint;
begin
  if tg_op = 'DELETE' then
    raise exception 'a reconciliation is undone, not deleted';
  end if;
  if old.status = 'undone' then
    raise exception 'an undone reconciliation cannot change';
  end if;
  if old.status = 'finished' then
    if new.status <> 'undone' or (new.account_id, new.statement_date, new.opening_cents, new.ending_cents, new.report::text)
        is distinct from (old.account_id, old.statement_date, old.opening_cents, old.ending_cents, old.report::text) then
      raise exception 'a finished reconciliation cannot change, only be undone';
    end if;
    return new;
  end if;
  if new.status = 'finished' then
    select coalesce(sum(l.amount_cents), 0) * recon_factor(new.account_id) into cleared
      from cleared_line c join line l on l.id = c.line_id where c.reconciliation_id = new.id;
    if new.opening_cents + cleared <> new.ending_cents then
      raise exception 'the reconciliation is off by %: opening % + cleared % is not the ending balance %',
        new.ending_cents - new.opening_cents - cleared, new.opening_cents, cleared, new.ending_cents;
    end if;
  end if;
  return new;
end $$;
create trigger reconciliation_guard before update or delete on reconciliation
  for each row execute function reconciliation_guard();

-- An entry with a line in a reconciliation (open or finished) is not voided: unclear it, or undo the reconciliation.
create function entry_not_reconciled() returns trigger language plpgsql as $$
begin
  if new.voided_at is not null and old.voided_at is null and exists (
      select 1 from cleared_line c join line l on l.id = c.line_id where l.entry_id = new.id) then
    raise exception 'entry % has a line cleared in a reconciliation; unclear it or undo the reconciliation first', new.number;
  end if;
  return new;
end $$;
create trigger entry_not_reconciled before update of voided_at on entry
  for each row execute function entry_not_reconciled();
