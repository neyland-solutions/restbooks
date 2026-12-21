-- Bank rules as the Rules screen shows them: a name, a place in the order they are tried, and conditions.
--
-- priority: rules are tried from 1 up and the first that matches wins. Null (a rule made before this, or through
--   the older add_rule call) comes after every numbered rule, oldest first, which is the order rules had before.
-- conditions: null keeps the older test (every word of match_text in the description, min_cents, max_cents).
--   Otherwise a list of {field: description | amount, op, value}:
--     description  op contains | not_contains | is            value: text, compared without regard to case
--     amount       op is | greater | less                     value: whole cents, compared to the line's size
--   match_any false: every condition must hold. true: one is enough.
-- Rules still only suggest. auto_post stays false.
alter table bank_rule add column name text;
alter table bank_rule add column priority integer;
alter table bank_rule add column match_any boolean not null default false;
alter table bank_rule add column conditions jsonb;
