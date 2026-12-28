-- When a bank is reconnected, the person ticks again which accounts to share. One they leave out stops sending
-- lines without any error, so it is marked with the time that was seen; sharing it again clears the mark.
alter table bank_feed_account add column not_shared_since timestamptz;
