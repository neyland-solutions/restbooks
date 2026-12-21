-- One bank line may be several ledger lines: a deposit the bank shows as one amount that the books hold as two
-- entries, or an entry plus a small difference (a bank fee taken out of a deposit) posted as its own entry when
-- the line is matched. The first ledger line stays in bank_line.line_id; the others go in also_line_ids.
--
-- Rules, checked after each statement as before:
--   - a bank line with also_line_ids is matched on its own (no other bank line shares its ledger line), and every
--     one of its ledger lines is on the bank line's own account; together they add up to the bank line exactly;
--   - a ledger line is claimed once: it is not the line_id or in the also_line_ids of two bank lines.
-- With also_line_ids empty (every line so far) the check is the one 003 made.

alter table bank_line add column also_line_ids uuid[] not null default '{}';
alter table bank_line add constraint bank_line_also_needs_first check (also_line_ids = '{}' or line_id is not null);
create index bank_line_also_lines on bank_line using gin (also_line_ids) where also_line_ids <> '{}';

create or replace function bank_line_check_total() returns trigger language plpgsql as $$
declare
  lid uuid;
  total bigint;
  accounts int;
  holders int;
  bank_account uuid;
  l_account uuid;
  l_amount bigint;
  extra bigint;
  extras int;
  stray int;
begin
  if new.also_line_ids <> '{}' then
    if new.line_id = any(new.also_line_ids)
       or (select count(distinct u) from unnest(new.also_line_ids) u) <> cardinality(new.also_line_ids)
       or exists (select 1 from bank_line o where o.id <> new.id
                  and (o.line_id = any(new.also_line_ids) or o.also_line_ids && new.also_line_ids)) then
      raise exception 'A ledger line of bank line % is matched more than once', new.id;
    end if;
  end if;
  if new.line_id is not null and exists (select 1 from bank_line o where o.id <> new.id and new.line_id = any(o.also_line_ids)) then
    raise exception 'Ledger line % is already one of several matched to another bank line', new.line_id;
  end if;
  foreach lid in array array_remove(array[new.line_id, case when tg_op = 'UPDATE' then old.line_id end], null) loop
    select sum(amount_cents), count(distinct account_id), min(account_id::text)::uuid, count(*)
      into total, accounts, bank_account, holders from bank_line where line_id = lid;
    continue when total is null;
    if accounts > 1 then
      raise exception 'Bank lines from more than one account are matched to ledger line %', lid;
    end if;
    select account_id, amount_cents into l_account, l_amount from line where id = lid;
    select coalesce(sum(x.amount_cents), 0), count(*), count(*) filter (where x.account_id <> bank_account)
      into extra, extras, stray
      from bank_line b cross join lateral unnest(b.also_line_ids) u join line x on x.id = u where b.line_id = lid;
    if extras > 0 and (holders > 1 or stray > 0 or l_account <> bank_account) then
      raise exception 'A bank line matched to several ledger lines must be matched alone, to lines on its own account (ledger line %)', lid;
    end if;
    if (l_account = bank_account and total <> l_amount + extra) or (l_account <> bank_account and total <> -l_amount) then
      raise exception 'The bank lines on ledger line % add up to %, which does not equal it (%)', lid, total, l_amount + extra;
    end if;
  end loop;
  return null;
end $$;

drop trigger bank_line_total on bank_line;
create trigger bank_line_total after insert or update of line_id, also_line_ids, amount_cents, account_id on bank_line
  for each row execute function bank_line_check_total();
