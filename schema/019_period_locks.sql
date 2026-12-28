-- Hold a shared lock on the book until the write commits. Closing or reopening
-- changes that row, so even direct SQL must wait and check the committed cutoff.
-- Keep the other entry and line invariants from 001 and 009 intact.

create or replace function entry_guard() returns trigger language plpgsql as $$
declare closed date;
begin
  if tg_op = 'DELETE' then raise exception 'entries cannot be deleted; void them'; end if;
  select closed_through into closed from book where id = new.book_id for share;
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
    from entry en join book b on b.id = en.book_id where en.id = old.entry_id for share of b;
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

-- A balanced pair of new lines on an existing entry also changes its period.
create or replace function line_same_book() returns trigger language plpgsql as $$
declare b uuid; d date; closed date;
begin
  select en.book_id, en.txn_date, bk.closed_through into b, d, closed
    from entry en join book bk on bk.id = en.book_id where en.id = new.entry_id for share of bk;
  if closed is not null and d <= closed then
    raise exception 'the books are closed through %; this entry is dated %', closed, d;
  end if;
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
