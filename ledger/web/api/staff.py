"""The firm's team: who may sign in to the hosted app, and who is an admin (the staff_members and set_staff_signin
tools, and python -m ledger staff). Firm-wide, not per book. Admins only: anyone else is refused (403)."""
from ..core import get, post
from ... import commands as cmd, mfa, signin
from ...errors import CommandError

routes = []


@get(routes, "/api/firm/staff")
def staff_members(c):
    """Every staff member: name, sign-in email, role, active, linked (has signed in), mfa (has an authenticator set up),
    open sessions. `me` marks the
    person this screen acts as."""
    c.need_admin()
    return [{**s, "me": s["name"] == c.staff} for s in signin.staff_list(c.conn, c.firm_id)]


@post(routes, "/api/firm/staff")
def set_staff(c):
    """Add a staff member (a new name with an email), change the email someone signs in with, turn them off
    (active false) or back on, forget the account linked at their first sign-in (reset_link), or set their role
    (admin or staff). A changed email, a reset or turning off ends their sessions. The firm always keeps one active
    admin. Dry run unless dry_run is false.

    On the hosted site the person signed in cannot turn themselves off, change their own email, reset their own link
    or change their own role: another admin, or the command line, can."""
    c.need_admin()
    name = c.need("name")
    email = c.text("email")
    role = c.text("role")
    active = c.body.get("active")
    if active is not None and not isinstance(active, bool):
        raise CommandError("active is true or false.")
    reset_link = c.flag("reset_link")
    if c.site.hosted and name == c.staff:
        mine = _email_of(c, name)
        if active is False or reset_link or (email is not None and email.strip().lower() != (mine or "")) \
                or (role is not None and role.strip().lower() != c.role):
            raise CommandError("You cannot turn off, re-email, reset or change the role of your own sign-in from here. "
                               "Ask another admin to do it.")
    return c.firm_write(cmd.set_staff_signin, name, email=email, active=active, reset_link=reset_link, role=role)


@post(routes, "/api/firm/staff/view")
def offer_better(c):
    """Offer someone the Better view, or take the offer back ({"name", "offered": true or false}); without it they work
    in Familiar and see no Switch view button (the set_staff_view tool). Dry run unless dry_run is false."""
    c.need_admin()
    offered = c.body.get("offered")
    if not isinstance(offered, bool):
        raise CommandError("offered is true or false.")
    return c.firm_write(cmd.set_staff_view, c.need("name"), offered=offered)


@post(routes, "/api/firm/staff/reset-mfa")
def reset_mfa(c):
    """Forget the authenticator of someone who lost their phone ({"name"}). Their sessions and connectors end,
    and two-step sign-in is off for them until they set it up again. Dry run unless dry_run is false. Not for oneself: another admin, or
    the command line, can. There is no agent tool for this, on purpose: it takes a person."""
    c.need_admin()
    name = c.need("name")
    if c.site.hosted and name == c.staff:
        raise CommandError("You cannot reset your own authenticator from here. Ask another admin to do it.")
    return c.firm_write(mfa.reset, name)


@post(routes, "/api/firm/two-step")
def set_two_step(c):
    """Where the firm needs an authenticator code ({"policy"}: optional, bank_links or everyone; mfa.POLICIES). On the
    hosted site this session must have entered one itself, so a session somebody left open cannot loosen it, and nobody
    asks of everyone what they have not set up. Dry run unless dry_run is false. No agent tool, on purpose; the command
    line does it too (staff --two-step)."""
    c.need_admin()
    c.need_code("Changing this")
    return c.firm_write(mfa.set_policy, c.need("policy"))


def _email_of(c, name) -> str | None:
    for s in signin.staff_list(c.conn, c.firm_id):
        if s["name"] == name:
            return (s["email"] or "").lower() or None
    return None
