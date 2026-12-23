-- A file a tool made for a caller over HTTP (the statement package PDF), held for one download by link.
-- The link's token is never stored, only its sha256. A link is good once, for a few minutes; the file is
-- deleted when it is downloaded, and expired ones are swept whenever a new link is made. See ledger/downloads.py.
-- (013 is taken by another branch in progress; files apply in name order, once each.)

create table download_link (
  token_hash text primary key,
  firm_id uuid not null references firm,
  book_id uuid not null references book,
  actor_id uuid not null references actor,
  via text,
  filename text not null,
  media_type text not null,
  data bytea not null check (octet_length(data) between 1 and 4194304),
  created_at timestamptz not null default now(),
  expires_at timestamptz not null
);
create index on download_link (expires_at);
