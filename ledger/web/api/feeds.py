"""Bank feeds (Plaid) on the Banking page: connect a bank, link its accounts to ledger accounts, sync, remove.

Every call here goes to ledger/feeds.py as the feed tools in ledger/server.py do. Writes have a dry run (the
default); for the ones that reach Plaid itself (a link, finishing links, removing a connection) the dry run
asks Plaid for nothing, so nothing outside the database changes either.

    GET  /bank/feeds                          feeds.list_feeds
    POST /bank/feeds/link                     a hosted link to open or send to the client (feeds.start_link)
    POST /bank/feeds/check                    finish links the person completed (feeds.check_links)
    POST /bank/feeds/accounts/{fa}/link       account, start_date (feeds.link_account)
    POST /bank/feeds/accounts/{fa}/unlink     (feeds.unlink_account)
    POST /bank/feeds/sync                     feed? (feeds.sync)
    POST /bank/feeds/{feed}/reconnect         a hosted link to log the bank in again (feeds.start_reconnect)
    POST /bank/feeds/{feed}/remove            (feeds.remove_feed)
"""
from ..core import get, post
from ... import feeds

routes = []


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
    return _direct(c, feeds.start_link)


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
    return _direct(c, feeds.start_reconnect, c.path["feed"])


@post(routes, "/api/books/{book}/bank/feeds/{feed}/remove")
def remove(c):
    return _direct(c, feeds.remove_feed, c.path["feed"])
