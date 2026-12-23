-- The firm's logo: shown in the top left corner of every page, in place of the firm's first letter. One per firm,
-- set and removed on Firm settings (commands.set_firm_logo, commands.remove_firm_logo), each with an audit row.

create table firm_logo (
  firm_id uuid primary key references firm,
  content_type text not null check (content_type in ('image/png', 'image/jpeg', 'image/gif', 'image/webp')),
  data bytea not null check (octet_length(data) between 1 and 524288),
  updated_by uuid not null references actor,
  updated_at timestamptz not null default now()
);
