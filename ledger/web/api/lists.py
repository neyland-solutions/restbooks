"""Payees (contacts) and classes: the writes. The reads are in books.py (GET .../contacts, GET .../classes).

The same calls the add_contact, update_contact and add_class tools in ledger/server.py make.
"""
from ..core import post
from ... import commands as cmd
from ...errors import CommandError

routes = []


@post(routes, "/api/books/{book}/contacts")
def add_contact(c):
    """Add a vendor, customer, employee or other name. Body: name, kind (vendor), vendor_1099, email."""
    return c.write(cmd.add_contact, c.need("name"), c.text("kind", "vendor"), vendor_1099=c.flag("vendor_1099"),
                   email=c.text("email"))


@post(routes, "/api/books/{book}/contacts/{contact}")
def update_contact(c):
    """Change what the body names: name, email, vendor_1099, active. The contact is its id or its name."""
    changes = {k: c.text(k) for k in ("name", "email") if c.text(k)}
    for k in ("vendor_1099", "active"):
        if c.body.get(k) is not None:
            changes[k] = c.flag(k)
    if not changes:
        raise CommandError("Nothing to change.")
    return c.write(cmd.update_contact, c.path["contact"], **changes)


@post(routes, "/api/books/{book}/classes")
def add_class(c):
    """Add a class, optionally under a parent class. Body: name, parent."""
    return c.write(cmd.add_class, c.need("name"), parent=c.text("parent"))
