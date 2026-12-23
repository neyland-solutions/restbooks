-- Roles: a staff member is an admin or staff. Only admins see the firm's users and change them (add someone,
-- change an email, turn them off or on, reset a sign-in, change a role). A firm always keeps at least one
-- active admin (ledger/commands.py set_staff_signin enforces it). Agents and the system have no role.
alter table actor add column role text not null default 'staff' check (role in ('admin', 'staff'));

-- Every firm starts with one admin: the first active staff member who can sign in (has an email), else the
-- first active staff member. Change it afterwards with python -m ledger staff --name ... --role admin.
update actor set role = 'admin'
where id in (
  select distinct on (a.firm_id) a.id
  from actor a
  where a.kind = 'staff' and a.active
    and not exists (select 1 from actor b where b.firm_id = a.firm_id and b.kind = 'staff' and b.role = 'admin')
  order by a.firm_id, (a.email is null), a.created_at, a.name
);
