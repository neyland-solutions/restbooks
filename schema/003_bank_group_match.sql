-- Several bank lines may be one ledger line: a month's deposits that QuickBooks booked as one deposit line, a
-- transfer the bank split in two. The one-bank-line-per-ledger-line index goes; in its place, the bank lines on
-- a ledger line must add up to it exactly, all from one bank or card account. A line on that account must equal
-- their total; a line on another account (one line of a lumped entry) must equal it with the sign reversed.
--
-- The check runs after each statement, so a group is matched or undone in one UPDATE.

drop index bank_line_one_per_ledger_line;
create index bank_line_ledger_line on bank_line (line_id) where line_id is not null;

create function bank_line_check_total() returns trigger language plpgsql as $$
declare
  lid uuid;
  total bigint;
  accounts int;
  bank_account uuid;
  l_account uuid;
  l_amount bigint;
begin
  foreach lid in array array_remove(array[new.line_id, case when tg_op = 'UPDATE' then old.line_id end], null) loop
    select sum(amount_cents), count(distinct account_id), min(account_id::text)::uuid
      into total, accounts, bank_account from bank_line where line_id = lid;
    continue when total is null;
    if accounts > 1 then
      raise exception 'Bank lines from more than one account are matched to ledger line %', lid;
    end if;
    select account_id, amount_cents into l_account, l_amount from line where id = lid;
    if (l_account = bank_account and total <> l_amount) or (l_account <> bank_account and total <> -l_amount) then
      raise exception 'The bank lines on ledger line % add up to %, which does not equal it (%)', lid, total, l_amount;
    end if;
  end loop;
  return null;
end $$;

create trigger bank_line_total after insert or update of line_id, amount_cents, account_id on bank_line
  for each row execute function bank_line_check_total();
