"""The firm's team: who may sign in to the hosted app (the staff_members and set_staff_signin tools, and
python -m ledger staff). Firm-wide, not per book."""
from ..core import get, post
from ... import commands as cmd, signin
from ...errors import CommandError

routes = []


@get(routes, "/api/firm/staff")
def staff_members(c):
    """Every staff member: name, sign-in email, active, linked (has signed in), open sessions. `me` marks the
    person this screen acts as."""
    return [{**s, "me": s["name"] == c.staff} for s in signin.staff_list(c.conn, c.firm_id)]


@post(routes, "/api/firm/staff")
def set_staff(c):
    """Add a staff member (a new name with an email), change the email someone signs in with, turn them off
    (active false) or back on, or forget the account linked at their first sign-in (reset_link). A changed email,
    a reset or turning off ends their sessions. Dry run unless dry_run is false.

    On the hosted site the person signed in cannot turn themselves off, change their own email or reset their own link: each
    would end the session they are using. Another staff member, an agent or the command line can."""
    name = c.need("name")
    email = c.text("email")
    active = c.body.get("active")
    if active is not None and not isinstance(active, bool):
        raise CommandError("active is true or false.")
    reset_link = c.flag("reset_link")
    if c.site.hosted and name == c.staff:
        mine = _email_of(c, name)
        if active is False or reset_link or (email is not None and email.strip().lower() != (mine or "")):
            raise CommandError("You cannot turn off, re-email or reset your own sign-in from here: it would end the session "
                               "you are using. Ask another staff member to do it.")
    return c.firm_write(cmd.set_staff_signin, name, email=email, active=active, reset_link=reset_link)


def _email_of(c, name) -> str | None:
    for s in signin.staff_list(c.conn, c.firm_id):
        if s["name"] == name:
            return (s["email"] or "").lower() or None
    return None
