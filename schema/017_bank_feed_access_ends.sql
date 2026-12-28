-- Some banks let Plaid in for a limited time (often a year) and then stop until the person logs in again. This is
-- when, as Plaid gives it, read at each sync; null when the bank set no end. See feeds.WARN_DAYS.
alter table bank_feed add column access_ends_at timestamptz;
