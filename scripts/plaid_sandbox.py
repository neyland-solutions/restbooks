"""Try the bank feeds (ledger/feeds.py) against Plaid's real Sandbox: made-up banks, a throwaway local database.

  python scripts/plaid_sandbox.py api     no browser: make a link, connect a test bank, sync, add transactions,
                                          sync again, force a new login, remove the bank
  python scripts/plaid_sandbox.py link    prints a hosted link; open it, choose First Platypus Bank and sign in as
                                          user_good / pass_good. Waits for it, then syncs and removes the bank

The Plaid keys are read from plaid-sandbox.env in the development folder (~/restbooks-dev), or --settings FILE:
PLAID_ENV=sandbox, PLAID_CLIENT_ID, PLAID_SECRET, LEDGER_FEED_KEY. Never prints a key or a token. Refuses anything
but Sandbox, and never uses LEDGER_DATABASE_URL: the database is made in a temporary folder and deleted at the end.
"""
import argparse
import os
import pathlib
import shutil
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from ledger import bank, commands as cmd, db, feeds   # noqa: E402

NAMES = ("PLAID_ENV", "PLAID_CLIENT_ID", "PLAID_" + "SECRET", "LEDGER_FEED_KEY")
BANK_ID, BANK = "ins_109508", "First Platypus Bank"     # a Sandbox bank that does not use OAuth
failed = 0


def check(what, ok, detail=""):
    global failed
    failed += 0 if ok else 1
    print(f"{'PASS' if ok else 'FAIL'}  {what}" + (f": {detail}" if detail else ""), flush=True)
    return ok


def load(path):
    """Put the settings in the environment. Problems are told by name only, never by value."""
    if not path.exists():
        sys.exit(f"There is no settings file at {path}.")
    found = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        name, eq, value = line.partition("=")
        if eq and name.strip() in NAMES:
            found[name.strip()] = value.strip().strip("\"'")
    missing = [n for n in NAMES if not found.get(n)]
    if missing:
        sys.exit("Not filled in: " + ", ".join(missing))
    if found["PLAID_ENV"].lower() != "sandbox":
        sys.exit("PLAID_ENV is not sandbox. Nothing was done.")
    os.environ.update(found)
    os.environ.pop("LEDGER_DATABASE_URL", None)


class TestBank(feeds.Plaid):
    """Plaid's Sandbox, except that the person who would finish the hosted link is replaced by a test bank made
    through the API. Every other call is the real one."""

    def call(self, path, body):
        if path != "/link/token/get":
            return super().call(path, body)
        made = super().call("/sandbox/public_token/create", {
            "institution_id": BANK_ID, "initial_products": ["transactions"],
            "options": {"override_username": "user_transactions_dynamic", "override_password": "made-up"}})
        return {"link_sessions": [{"results": {"item_add_results": [
            {"public_token": made["public_token"], "institution": {"name": BANK}, "accounts": []}]}}]}


def a_book(conn):
    firm = cmd.create_firm(conn, "Sandbox firm")
    actor = cmd.add_actor(conn, firm, "staff", "Sandbox Preparer")
    b = cmd.create_book(conn, firm, actor, "Sandbox Sample LLC")
    for name, kind in (("Checking", "Bank"), ("Card", "Credit Card"), ("Owner Capital", "Equity"), ("Sales", "Income"), ("Supplies", "Expense")):
        cmd.add_account(conn, firm, b, actor, name, kind)
    return firm, b, actor


def token_of(conn, feed_id):
    return feeds.unseal(conn.execute("select token_enc from bank_feed where id = %s", (feed_id,)).fetchone()[0])


def at_plaid(p, token, external_ids):
    """The settled transactions Plaid holds for these accounts, read apart from the code under test:
    {transaction id: cents, money out negative}."""
    out, cursor = {}, None
    while True:
        page = p.call("/transactions/sync", {"access_token": token, "count": 500, **({"cursor": cursor} if cursor else {})})
        for t in page["added"] + page["modified"]:
            if t["account_id"] in external_ids and not t["pending"] and t["amount"]:
                out[t["transaction_id"]] = -int(round(Decimal(str(t["amount"])) * 100))
        for t in page["removed"]:
            out.pop(t["transaction_id"], None)
        cursor = page["next_cursor"]
        if not page["has_more"]:
            return out


def in_book(conn, b):
    return {k.removeprefix("fitid:plaid:"): c for k, c in conn.execute(
        "select dedupe_key, amount_cents from bank_line where book_id = %s and status <> 'excluded'", (b,))}


def sync(conn, who):
    out = feeds.sync(conn, *who)["feeds"][0]
    return out, sum(i["added"] for i in out.get("imported", []))


def connect_accounts(conn, who):
    """Link the bank's first checking and first card account to the book. Returns their ids at Plaid."""
    rows = conn.execute("select id, external_id, type, subtype from bank_feed_account order by created_at, name").fetchall()
    chosen = []
    for want, ledger in (("checking", "Checking"), ("credit card", "Card")):
        r = next((r for r in rows if r[3] == want), None)
        if check(f"the bank has a {want} account", r is not None):
            feeds.link_account(conn, *who, r[0], ledger, start_date=(date.today() - timedelta(days=800)).isoformat())
            chosen.append(r[1])
    return chosen


def settle(conn, who, p, token, ext, minutes=3):
    """Plaid prepares a new bank's history in the background: sync until the book agrees with what Plaid holds."""
    end = time.monotonic() + minutes * 60
    while True:
        out, _ = sync(conn, who)
        theirs, ours = at_plaid(p, token, ext), in_book(conn, who[1])
        if (theirs and theirs == ours) or out.get("error") or time.monotonic() > end:
            return out, theirs, ours
        time.sleep(5)


def first_sync(conn, who, p, feed_id):
    token = token_of(conn, feed_id)
    ext = connect_accounts(conn, who)
    out, theirs, ours = settle(conn, who, p, token, ext)
    check("first sync brings in exactly the settled transactions Plaid holds, signs flipped", bool(ours) and ours == theirs,
          f"{len(ours)} in the book, {len(theirs)} at Plaid" + (f"; {out['error']}" if out.get("error") else ""))
    check("money in and money out both came through", any(c > 0 for c in ours.values()) and any(c < 0 for c in ours.values()))
    _, added = sync(conn, who)
    check("syncing again adds nothing", added == 0, f"{added} added")
    return token, ext


def remove(conn, who, p, feed_id, token):
    before = len(in_book(conn, who[1]))
    feeds.remove_feed(conn, *who, feed_id)
    try:
        p.call("/accounts/get", {"access_token": token})
        gone = "still answers"
    except feeds.FeedError as e:
        gone = e.code
    check("removing the bank ends it at Plaid", gone in ("ITEM_NOT_FOUND", "INVALID_ACCESS_TOKEN"), gone)
    blank = conn.execute("select length(token_enc) from bank_feed where id = %s", (feed_id,)).fetchone()[0] == 0
    check("the stored token is wiped and the lines stay", blank and len(in_book(conn, who[1])) == before)


def run_api(conn, who, state):
    p = TestBank.from_env()
    feeds._provider = lambda: p
    link = feeds.open_link(conn, *who, feeds.start_link(conn, *who)["link_id"])
    check("Plaid makes a hosted link", link["url"].startswith("https://"))
    minutes = (link["expires_at"] - datetime.now(timezone.utc)).total_seconds() / 60
    check(f"Plaid keeps it open {feeds.OPEN_MINUTES} minutes", abs(minutes - feeds.OPEN_MINUTES) < 2, f"{minutes:.1f} minutes")
    done = feeds.check_links(conn, *who)["linked"]
    if not check("a finished link becomes a bank connection", len(done) == 1):
        return
    feed_id = done[0]["feed_id"]
    state.update(p=p, feed_id=feed_id, token=token_of(conn, feed_id))
    stored = bytes(conn.execute("select token_enc from bank_feed where id = %s", (feed_id,)).fetchone()[0])
    check("the access token is stored encrypted", state["token"].encode() not in stored)
    token, ext = first_sync(conn, who, p, feed_id)

    today = date.today().isoformat()
    p.call("/sandbox/transactions/create", {"access_token": token, "transactions": [
        {"amount": 12.34, "date_transacted": today, "date_posted": today, "description": "RESTBOOKS TEST OUT", "iso_currency_code": "USD"},
        {"amount": -56.78, "date_transacted": today, "date_posted": today, "description": "RESTBOOKS TEST IN", "iso_currency_code": "USD"}]})
    got, end = {}, time.monotonic() + 90
    while len(got) < 2 and time.monotonic() < end:
        out, _ = sync(conn, who)
        got = {r["description"]: r["amount_cents"] for r in bank.list_lines(conn, who[0], who[1], text="RESTBOOKS TEST")}
        if out.get("error"):
            break
        if len(got) < 2:
            time.sleep(5)
    check("two new transactions arrive with the right signs", sorted(got.values()) == [-1234, 5678], str(sorted(got.values())))

    before = in_book(conn, who[1])
    p.call("/sandbox/item/reset_login", {"access_token": token})
    out, _ = sync(conn, who)
    check("a bank that wants a new login is marked needs_attention", out["status"] == "needs_attention", out["status"])
    check("nothing already in the book is lost", in_book(conn, who[1]) == before)
    remove(conn, who, p, feed_id, token)
    state.clear()


def wait_for(conn, who, minutes):
    """What check_links finishes, once the person is done at Plaid; [] when they were not in time."""
    end, done = time.monotonic() + minutes * 60, []
    while not done and time.monotonic() < end:
        time.sleep(5)
        done = feeds.check_links(conn, *who)["linked"]
    return done


def run_link(conn, who, state, minutes):
    p = feeds.Plaid.from_env()
    feeds._provider = lambda: p
    print(f"Open this, choose {BANK} (not the OAuth one), sign in as user_good / pass_good:\n\n{feeds.open_link(conn, *who, feeds.start_link(conn, *who)['link_id'])['url']}\n", flush=True)
    done = wait_for(conn, who, minutes)
    if not check("the finished link is found and becomes a bank connection", bool(done)):
        return
    feed_id = done[0]["feed_id"]
    state.update(p=p, feed_id=feed_id, token=token_of(conn, feed_id))
    check("the bank's name came with it", BANK in done[0]["institution"], done[0]["institution"])
    token, _ = first_sync(conn, who, p, feed_id)

    before = in_book(conn, who[1])
    fed = conn.execute("select external_id, account_id from bank_feed_account order by external_id").fetchall()
    p.call("/sandbox/item/reset_login", {"access_token": token})
    check("a bank that wants a new login is marked needs_attention", sync(conn, who)[0]["status"] == "needs_attention")
    print(f"\nNow reconnect it: open this and sign in the same way, sharing every account:\n\n{feeds.open_link(conn, *who, feeds.start_reconnect(conn, *who, feed_id)['link_id'])['url']}\n", flush=True)
    done = wait_for(conn, who, minutes)
    if check("the finished reconnect is found", bool(done) and done[0].get("reconnected") and done[0]["feed_id"] == feed_id):
        check("every linked account is still shared", done[0]["no_longer_shared"] == [], str(done[0]["no_longer_shared"]))
    out, _ = sync(conn, who)
    check("the reconnected bank syncs again", out["status"] == "active", out.get("error", ""))
    check("the accounts still feed what they fed", fed == conn.execute(
        "select external_id, account_id from bank_feed_account order by external_id").fetchall())
    now = in_book(conn, who[1])
    check("nothing is lost, and the book still agrees with Plaid", before.items() <= now.items() and now == at_plaid(p, token, [r[0] for r in fed if r[1]]))
    remove(conn, who, p, feed_id, token)
    state.clear()


def main():
    ap = argparse.ArgumentParser(description="Try the bank feeds against Plaid's Sandbox.")
    ap.add_argument("part", choices=("api", "link"))
    ap.add_argument("--settings", type=pathlib.Path, help="the settings file (default plaid-sandbox.env in the development folder)")
    ap.add_argument("--minutes", type=int, default=20, help="link: how long to wait for the person")
    a = ap.parse_args()
    load(a.settings or db.dev_home() / "plaid-sandbox.env")
    folder = tempfile.mkdtemp(prefix="restbooks-plaid-")
    os.environ["LEDGER_DEV_HOME"] = folder
    state, conn = {}, None
    try:
        conn = db.connect()
        db.migrate(conn)
        who = a_book(conn)
        run_api(conn, who, state) if a.part == "api" else run_link(conn, who, state, a.minutes)
    except feeds.CommandError as e:
        check("no refusals", False, str(e))
    finally:
        if state:       # stopped part way: do not leave the test bank connected at Plaid
            try:
                state["p"].call("/item/remove", {"access_token": state["token"]})
            except feeds.FeedError:
                pass
        if conn is not None:
            conn.close()
        if db._server is not None:
            db._server.cleanup()
        shutil.rmtree(folder, ignore_errors=True)
    print(f"\n{'All passed.' if not failed else f'{failed} failed.'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
