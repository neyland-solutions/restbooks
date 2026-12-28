-- Two-step sign-in becomes each person's own choice, with one setting per firm for where a code is needed anyway
-- (ledger/mfa.py, POLICIES). Whoever has an authenticator set up always enters its code.
--   optional    nowhere else
--   bank_links  also before a bank is connected, reconnected or a bank link opened
--   everyone    at every sign-in
-- Only an addition, so the code that is live while this runs keeps working.
alter table firm add column mfa_policy text not null default 'bank_links'
  constraint firm_mfa_policy_check check (mfa_policy in ('optional', 'bank_links', 'everyone'));
