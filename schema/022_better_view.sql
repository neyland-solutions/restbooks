-- Two views of the same books. Familiar is everyone's. Better is offered person by person (Manage users); a person
-- it is offered to picks the view they work in, and the choice follows them to any computer.
-- Only an addition, so the code that is live while this runs keeps working.
alter table actor add column better_offered boolean not null default false;
alter table actor add column screen_view text not null default 'familiar'
  constraint actor_screen_view_check check (screen_view in ('familiar', 'better'));
