-- Providers (classes, in the bookkeeping software's words): an account's default class, and changing the class on
-- a posted line.
--
-- A class is a reporting tag, not an amount. A posted line's class may change in place, with an audit row holding
-- before and after (commands.reclassify_lines); its account, amount, description and contact still never change,
-- and neither does anything on a void entry or one dated in a closed period.

-- The class a new line on this account takes when it is given none (commands._lines). Imports are left as their
-- source has them.
alter table account add column default_class_id uuid references class;

create function account_class_same_book() returns trigger language plpgsql as $$
begin
  if new.default_class_id is not null
     and not exists (select 1 from class where id = new.default_class_id and book_id = new.book_id) then
    raise exception 'the default class is not in this book';
  end if;
  return new;
end $$;
create trigger account_class_same_book before insert or update of default_class_id on account
  for each row execute function account_class_same_book();

-- Lines are permanent, except for their class.
create or replace function line_frozen() returns trigger language plpgsql as $$
declare e record;
begin
  if tg_op = 'DELETE' then
    raise exception 'lines cannot be changed or deleted; void the entry and post a new one';
  end if;
  if (new.id, new.entry_id, new.line_no, new.account_id, new.amount_cents, new.description, new.contact_id) is distinct from
     (old.id, old.entry_id, old.line_no, old.account_id, old.amount_cents, old.description, old.contact_id) then
    raise exception 'lines cannot be changed or deleted; void the entry and post a new one';
  end if;
  select en.voided_at, en.txn_date, en.book_id, b.closed_through into e
    from entry en join book b on b.id = en.book_id where en.id = old.entry_id;
  if e.voided_at is not null then
    raise exception 'a void entry''s lines do not change';
  end if;
  if e.closed_through is not null and e.txn_date <= e.closed_through then
    raise exception 'the books are closed through %; this entry is dated %', e.closed_through, e.txn_date;
  end if;
  if new.class_id is not null and not exists (select 1 from class where id = new.class_id and book_id = e.book_id) then
    raise exception 'line class is not in this book';
  end if;
  return new;
end $$;
