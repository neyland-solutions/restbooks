"""Bank feeds (Plaid) on the Banking page: connect a bank, link its accounts to ledger accounts, sync, remove.

Every call here goes to ledger/feeds.py as the feed tools in ledger/server.py do. Writes have a dry run (the
default); for the ones that reach Plaid itself (opening a link, finishing links, removing a connection) the dry run
asks Plaid for nothing, so nothing outside the database changes either.

Opening a link is the only way to a Plaid address; the agent tools get the request, not the address. On the hosted site
asking for one, opening it and reconnecting take a session that entered an authenticator code, unless the firm's setting
is "optional" (mfa.check_bank_link).

    GET  /bank/feeds                          feeds.list_feeds
    POST /bank/feeds/link                     ask for a bank to be connected (feeds.start_link)
    POST /bank/feeds/links/{id}/open          the Plaid page for that, made now for this person (feeds.open_link)
    POST /bank/feeds/check                    finish links the person completed (feeds.check_links)
    POST /bank/feeds/accounts/{fa}/link       account, start_date (feeds.link_account)
    POST /bank/feeds/accounts/{fa}/unlink     (feeds.unlink_account)
    POST /bank/feeds/sync                     feed? (feeds.sync)
    POST /bank/feeds/{feed}/reconnect         ask for the bank to be logged in again (feeds.start_reconnect)
    POST /bank/feeds/{feed}/remove            (feeds.remove_feed)
"""
from ..core import get, post
from ... import feeds, mfa

routes = []


def _may_link(c):
    if c.site.hosted:
        mfa.check_bank_link(c.mfa_at, c.mfa_policy)


def _direct(c, fn, *args):
    """A write that handles its own dry run because it reaches Plaid: same answer shape as c.write."""
    dry_run = c.flag("dry_run", True)
    out = fn(c.conn, c.firm_id, c.book_id, c.actor_id, *args, dry_run=dry_run, via="web")
    return {"dry_run": True, "saved": False, "would_return": out} if dry_run else {"saved": True, "result": out}


@get(routes, "/api/books/{book}/bank/feeds")
def list_feeds(c):
    return feeds.list_feeds(c.conn, c.firm_id, c.book_id)


@post(routes, "/api/books/{book}/bank/feeds/link")
def start_link(c):
    _may_link(c)
    return _direct(c, feeds.start_link)


@post(routes, "/api/books/{book}/bank/feeds/links/{id}/open")
def open_link(c):
    _may_link(c)
    return _direct(c, feeds.open_link, c.path["id"])


@post(routes, "/api/books/{book}/bank/feeds/check")
def check_links(c):
    return _direct(c, feeds.check_links)


@post(routes, "/api/books/{book}/bank/feeds/accounts/{fa}/link")
def link_account(c):
    return c.write(feeds.link_account, c.path["fa"], c.need("account"), start_date=c.text("start_date"))


@post(routes, "/api/books/{book}/bank/feeds/accounts/{fa}/unlink")
def unlink_account(c):
    return c.write(feeds.unlink_account, c.path["fa"])


@post(routes, "/api/books/{book}/bank/feeds/sync")
def sync(c):
    return c.write(feeds.sync, c.text("feed"))


@post(routes, "/api/books/{book}/bank/feeds/{feed}/reconnect")
def reconnect(c):
    _may_link(c)
    return _direct(c, feeds.start_reconnect, c.path["feed"])


@post(routes, "/api/books/{book}/bank/feeds/{feed}/remove")
def remove(c):
    return _direct(c, feeds.remove_feed, c.path["feed"])
