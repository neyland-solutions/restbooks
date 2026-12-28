"""Bank feeds (ledger/feeds.py) against a fake Plaid. Made-up banks, accounts and transactions only."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from ledger import audit, bank, feeds
from ledger.errors import CommandError


class FakePlaid:
    """Answers the Plaid calls feeds makes from what a test set up. calls keeps (path, body) of each."""
    client_name = "RestBooks"

    def __init__(self):
        self.calls, self.sessions, self.pages, self.fail = [], [], [], {}
        self.accounts = [
            {"account_id": "acc-chk", "name": "Plaid Checking", "mask": "0000", "type": "depository", "subtype": "checking",
             "balances": {"current": 1234.56}},
            {"account_id": "acc-card", "name": "Plaid Credit Card", "mask": "3333", "type": "credit", "subtype": "credit card",
             "balances": {"current": 410.0}},
        ]
        self.n, self.item_error, self.ends = 0, None, None
        self.tag = uuid.uuid4().hex[:8]     # tests share one database: ids must not repeat between them

    def call(self, path, body):
        self.calls.append((path, body))
        if path in self.fail:
            err = self.fail[path]
            if isinstance(err, list):
                if not err:
                    del self.fail[path]
                else:
                    raise err.pop(0)
            else:
                raise err
        if path == "/link/token/create":
            self.n += 1
            return {"link_token": f"link-sandbox-{self.tag}-{self.n}", "hosted_link_url": f"https://hosted.plaid.example/{self.n}",
                    "expiration": "2099-01-01T00:00:00Z"}
        if path == "/link/token/get":
            return {"link_sessions": self.sessions}
        if path == "/item/public_token/exchange":
            return {"access_token": "access-sandbox-secret-token", "item_id": f"item-{self.tag}"}
        if path == "/accounts/get":
            return {"accounts": self.accounts}
        if path == "/transactions/sync":
            page = self.pages.pop(0) if self.pages else {}
            return {"added": [], "modified": [], "removed": [], "has_more": False, "next_cursor": body.get("cursor") or "c0",
                    "accounts": self.accounts, **page}
        if path == "/item/get":
            return {"item": {"item_id": f"item-{self.tag}", "error": self.item_error, "consent_expiration_time": self.ends}}
        if path == "/item/remove":
            return {"request_id": "r"}
        raise AssertionError(path)


def txn(tid, amount, day, account="acc-chk", **extra):
    return {"transaction_id": tid, "account_id": account, "amount": amount, "date": day, "name": f"Made-up {tid}",
            "original_description": f"MADE UP PAYEE {tid.upper()}", "pending": False, **extra}


@pytest.fixture
def plaid(monkeypatch):
    fake = FakePlaid()
    monkeypatch.setattr(feeds, "_provider", lambda: fake)
    monkeypatch.setenv("LEDGER_FEED_KEY", feeds.new_key())
    monkeypatch.setenv("PLAID_CLIENT_ID", "test-client")
    monkeypatch.setenv("PLAID_" + "SECRET", "test-secret")
    return fake


def opened(conn, books, feed=None):
    """A bank link asked for and then opened, as a signed-in staff member does it: what the opening returned."""
    firm, b, actor = books
    asked = feeds.start_reconnect(conn, firm, b, actor, feed) if feed else feeds.start_link(conn, firm, b, actor)
    return feeds.open_link(conn, firm, b, actor, asked["link_id"])


def linked(conn, books, plaid):
    """A book with a finished link: one connection, two bank accounts, none linked to the ledger yet."""
    firm, b, actor = books
    opened(conn, books)
    plaid.sessions = [{"results": {"item_add_results": [{"public_token": "public-sandbox-1", "institution": {"name": "First Platypus Bank"},
                                                         "accounts": plaid.accounts}]}}]
    feeds.check_links(conn, firm, b, actor)
    return {a["mask"]: a["id"] for a in feeds.list_feeds(conn, firm, b)["feeds"][0]["accounts"]}


def test_a_token_is_sealed_and_only_the_same_key_opens_it(monkeypatch):
    monkeypatch.setenv("LEDGER_FEED_KEY", feeds.new_key())
    blob = feeds.seal("access-sandbox-abc")
    assert b"access-sandbox-abc" not in blob
    assert feeds.unseal(blob) == "access-sandbox-abc"
    monkeypatch.setenv("LEDGER_FEED_KEY", feeds.new_key())
    with pytest.raises(CommandError, match="cannot be read"):
        feeds.unseal(blob)
    monkeypatch.setenv("LEDGER_FEED_KEY", "too-short")
    with pytest.raises(CommandError, match="32 random bytes"):
        feeds.seal("x")


def test_without_keys_a_link_is_refused_and_names_what_is_missing(conn, books, monkeypatch):
    for n in ("PLAID_CLIENT_ID", "PLAID_" + "SECRET", "LEDGER_FEED_KEY"):
        monkeypatch.delenv(n, raising=False)
    firm, b, actor = books
    with pytest.raises(CommandError, match="PLAID_CLIENT_ID"):
        feeds.start_link(conn, firm, b, actor)
    assert feeds.list_feeds(conn, firm, b)["set_up"] is False


def test_a_link_reaches_plaid_only_when_it_is_opened(conn, books, plaid):
    firm, b, actor = books
    asked = feeds.start_link(conn, firm, b, actor)
    assert plaid.calls == [] and "url" not in asked and "plaid.example" not in str(asked)
    listed = feeds.list_feeds(conn, firm, b)["open_links"]
    assert [x["id"] for x in listed] == [asked["link_id"]] and not any("url" in x for x in listed)
    assert feeds.check_links(conn, firm, b, actor)["waiting"] == 1 and plaid.calls == []
    assert feeds.open_link(conn, firm, b, actor, asked["link_id"], dry_run=True)["dry_run"] and plaid.calls == []
    out = feeds.open_link(conn, firm, b, actor, asked["link_id"])
    assert out["url"] == "https://hosted.plaid.example/1"
    body = plaid.calls[0][1]
    assert body["hosted_link"] == {"url_lifetime_seconds": 30 * 60} and "webhook" not in body     # no public address here
    assert body["products"] == ["transactions"] and body["user"]["client_user_id"] == str(b)
    # Its address is handed to the person opening it and kept nowhere: not in the row, the trail or the list.
    assert conn.execute("select url from bank_feed_link where book_id = %s", (b,)).fetchall() == [("",)]
    trail = str(conn.execute("select array_agg(row_to_json(e)::text) from audit_event e where book_id = %s", (b,)).fetchone())
    assert "open_bank_link" in trail and "plaid.example" not in trail and "link-sandbox" not in trail
    assert "plaid.example" not in str(feeds.list_feeds(conn, firm, b))
    # Opened again (the tab was closed): a new page, and still one link waiting.
    assert feeds.open_link(conn, firm, b, actor, asked["link_id"])["url"] == "https://hosted.plaid.example/2"
    assert feeds.check_links(conn, firm, b, actor)["waiting"] == 1


def test_opening_a_link_that_was_finished_saves_the_bank_and_asks_for_no_other(conn, books, plaid):
    firm, b, actor = books
    asked = feeds.start_link(conn, firm, b, actor)["link_id"]
    feeds.open_link(conn, firm, b, actor, asked)
    finish(plaid)
    made = plaid.n
    again = feeds.open_link(conn, firm, b, actor, asked)
    assert again["finished"] and len(again["linked"]) == 1 and "url" not in again and plaid.n == made
    with pytest.raises(CommandError, match="already done with"):
        feeds.open_link(conn, firm, b, actor, asked)
    assert len(feeds.list_feeds(conn, firm, b)["feeds"]) == 1


def test_a_link_is_not_opened_when_it_ran_out_or_is_another_books(conn, books, plaid):
    from ledger import commands as cmd
    firm, b, actor = books
    asked = feeds.start_link(conn, firm, b, actor)["link_id"]
    other = cmd.create_book(conn, firm, actor, "Other Made-up Book")
    elsewhere = cmd.create_firm(conn, f"Elsewhere {uuid.uuid4().hex[:8]}")
    stranger = cmd.add_actor(conn, elsewhere, "staff", "Stranger")
    theirs = cmd.create_book(conn, elsewhere, stranger, "Their Made-up Book")
    for f, bk, who, link in ((firm, other, actor, asked), (elsewhere, theirs, stranger, asked), (firm, b, actor, uuid.uuid4()), (firm, b, actor, "x")):
        with pytest.raises(CommandError, match="no such bank link"):
            feeds.open_link(conn, f, bk, who, link)
    conn.execute("update bank_link_request set expires_at = now() - interval '1 second' where id = %s", (asked,))
    with pytest.raises(CommandError, match="has run out"):
        feeds.open_link(conn, firm, b, actor, asked)
    assert plaid.calls == [] and feeds.list_feeds(conn, firm, b)["open_links"] == []


def test_a_dry_run_check_never_spends_the_one_time_token(conn, books, plaid):
    firm, b, actor = books
    opened(conn, books)
    assert feeds.check_links(conn, firm, b, actor)["waiting"] == 1
    plaid.sessions = [{"results": {"item_add_results": [{"public_token": "public-1", "accounts": plaid.accounts}]}}]
    out = feeds.check_links(conn, firm, b, actor, dry_run=True)
    assert out["linked"][0]["accounts"] == 2
    assert not any(p == "/item/public_token/exchange" for p, _ in plaid.calls)
    assert feeds.list_feeds(conn, firm, b)["feeds"] == []


def test_a_finished_link_saves_the_connection_with_the_token_encrypted(conn, books, plaid):
    firm, b, actor = books
    ids = linked(conn, books, plaid)
    assert set(ids) == {"0000", "3333"}
    f = feeds.list_feeds(conn, firm, b)
    assert f["feeds"][0]["institution"] == "First Platypus Bank" and f["open_links"] == []
    raw = conn.execute("select token_enc from bank_feed where book_id = %s", (b,)).fetchone()[0]
    assert b"access-sandbox-secret-token" not in bytes(raw)
    chk = next(a for a in f["feeds"][0]["accounts"] if a["mask"] == "0000")
    assert chk["balance_cents"] == 123456 and chk["account_id"] is None


def test_a_bank_account_feeds_only_a_ledger_account_of_its_kind(conn, books, plaid):
    firm, b, actor = books
    plaid.accounts.append({"account_id": "acc-sav", "name": "Plaid Saving", "mask": "1111", "type": "depository", "subtype": "savings"})
    ids = linked(conn, books, plaid)
    with pytest.raises(CommandError, match="Choose a Credit Card account"):
        feeds.link_account(conn, firm, b, actor, ids["3333"], "Checking")
    with pytest.raises(CommandError, match="Bank or Credit Card"):
        feeds.link_account(conn, firm, b, actor, ids["0000"], "Supplies")
    feeds.link_account(conn, firm, b, actor, ids["0000"], "Checking")
    with pytest.raises(CommandError, match="already has a bank feed"):
        feeds.link_account(conn, firm, b, actor, ids["1111"], "Checking")


def test_the_start_date_defaults_to_the_day_after_the_newest_line_already_in(conn, books, plaid):
    firm, b, actor = books
    bank.import_lines(conn, firm, b, actor, "Checking", [{"date": "2026-11-30", "amount": "-10.00", "description": "From a statement"}],
                      source="statement.pdf")
    ids = linked(conn, books, plaid)
    assert str(feeds.link_account(conn, firm, b, actor, ids["0000"], "Checking")["start_date"]) == "2026-12-01"


def test_sync_brings_settled_lines_in_with_the_sign_from_the_accounts_side(conn, books, plaid):
    firm, b, actor = books
    ids = linked(conn, books, plaid)
    feeds.link_account(conn, firm, b, actor, ids["0000"], "Checking", start_date="2026-12-01")
    feeds.link_account(conn, firm, b, actor, ids["3333"], "Card", start_date="2026-12-01")
    plaid.pages = [{"added": [txn("t1", 84.17, "2026-12-03"), txn("t2", -1500.00, "2026-12-04"),
                              txn("t3", 12.00, "2026-12-05", pending=True), txn("t4", 9.99, "2026-11-20"),
                              txn("t5", 45.10, "2026-12-06", account="acc-card")],
                    "has_more": True, "next_cursor": "c1"},
                   {"added": [txn("t6", 20.00, "2026-12-07", check_number="1001")], "next_cursor": "c2"}]
    out = feeds.sync(conn, firm, b, actor)["feeds"][0]
    assert out["status"] == "active" and out["pending_skipped"] == 1 and out["before_start_date"] == 1
    assert sorted((i["account"], i["added"]) for i in out["imported"]) == [("Card", 1), ("Checking", 3)]
    lines = {r["description"]: r for r in audit.rows(conn, "select description, amount_cents, check_number from bank_line where book_id = %s", (b,))}
    assert lines["MADE UP PAYEE T1"]["amount_cents"] == -8417           # money out
    assert lines["MADE UP PAYEE T2"]["amount_cents"] == 150000          # money in
    assert lines["MADE UP PAYEE T5"]["amount_cents"] == -4510           # a card charge
    assert lines["MADE UP PAYEE T6"]["check_number"] == "1001"
    assert conn.execute("select cursor from bank_feed where book_id = %s", (b,)).fetchone()[0] == "c2"
    assert plaid.calls[-1][1]["cursor"] == "c1"


def test_syncing_again_never_imports_a_line_twice(conn, books, plaid):
    firm, b, actor = books
    ids = linked(conn, books, plaid)
    feeds.link_account(conn, firm, b, actor, ids["0000"], "Checking")
    plaid.pages = [{"added": [txn("t1", 5.00, "2026-12-03")]}, {"added": [txn("t1", 5.00, "2026-12-03")]}]
    feeds.sync(conn, firm, b, actor)
    again = feeds.sync(conn, firm, b, actor)["feeds"][0]["imported"]
    assert again == [{"account": "Checking", "added": 0, "already_imported": 1}]


def test_an_account_linked_later_gets_its_history_from_the_start(conn, books, plaid):
    firm, b, actor = books
    ids = linked(conn, books, plaid)
    plaid.pages = [{"added": [txn("t1", 5.00, "2026-12-03")], "next_cursor": "c1"}]
    assert feeds.sync(conn, firm, b, actor)["feeds"][0]["not_linked"] == 1
    feeds.link_account(conn, firm, b, actor, ids["0000"], "Checking")
    plaid.pages = [{"added": [txn("t1", 5.00, "2026-12-03")], "next_cursor": "c9"}]
    out = feeds.sync(conn, firm, b, actor)["feeds"][0]
    assert "cursor" not in plaid.calls[-1][1]
    assert out["imported"][0]["added"] == 1


def test_a_withdrawn_or_changed_line_is_handled_or_flagged(conn, books, plaid):
    firm, b, actor = books
    ids = linked(conn, books, plaid)
    feeds.link_account(conn, firm, b, actor, ids["0000"], "Checking")
    plaid.pages = [{"added": [txn("t1", 5.00, "2026-12-03"), txn("t2", 7.00, "2026-12-03"), txn("t3", 9.00, "2026-12-03")]}]
    feeds.sync(conn, firm, b, actor)
    t3 = conn.execute("select id from bank_line where dedupe_key = 'fitid:plaid:t3' and book_id = %s", (b,)).fetchone()[0]
    bank.exclude_line(conn, firm, b, actor, t3, "Made-up reason")
    t2 = conn.execute("select id from bank_line where dedupe_key = 'fitid:plaid:t2' and book_id = %s", (b,)).fetchone()[0]
    bank.post_lines(conn, firm, b, actor, [{"line_id": t2, "account": "Supplies"}])
    plaid.pages = [{"modified": [txn("t1", 6.00, "2026-12-04"), txn("t2", 8.00, "2026-12-03")],
                    "removed": [{"transaction_id": "t3", "account_id": "acc-chk"}, {"transaction_id": "t2", "account_id": "acc-chk"}]}]
    out = feeds.sync(conn, firm, b, actor)["feeds"][0]
    t1 = audit.one(conn, "select amount_cents, txn_date, status from bank_line where dedupe_key = 'fitid:plaid:t1' and book_id = %s", (b,))
    assert t1["amount_cents"] == -600 and str(t1["txn_date"]) == "2026-12-04" and t1["status"] == "new"
    assert sorted(x["why"].split(" after")[0] for x in out["look_at"]) == ["The bank changed this line", "The bank withdrew this transaction"]


def test_a_new_line_the_bank_withdraws_is_excluded(conn, books, plaid):
    firm, b, actor = books
    ids = linked(conn, books, plaid)
    feeds.link_account(conn, firm, b, actor, ids["0000"], "Checking")
    plaid.pages = [{"added": [txn("t1", 5.00, "2026-12-03")]}, {"removed": [{"transaction_id": "t1"}]}]
    feeds.sync(conn, firm, b, actor)
    feeds.sync(conn, firm, b, actor)
    assert conn.execute("select status from bank_line where dedupe_key = 'fitid:plaid:t1' and book_id = %s", (b,)).fetchone()[0] == "excluded"


def test_a_bank_that_needs_a_new_login_is_marked_and_nothing_is_lost(conn, books, plaid):
    firm, b, actor = books
    linked(conn, books, plaid)
    plaid.fail["/transactions/sync"] = feeds.FeedError("Plaid refused: log in again (ITEM_LOGIN_REQUIRED)", "ITEM_LOGIN_REQUIRED")
    out = feeds.sync(conn, firm, b, actor)["feeds"][0]
    assert out["status"] == "needs_attention" and "log in again" in out["error"]
    assert feeds.list_feeds(conn, firm, b)["feeds"][0]["status"] == "needs_attention"


def test_a_change_mid_sync_starts_the_pages_over(conn, books, plaid):
    firm, b, actor = books
    ids = linked(conn, books, plaid)
    feeds.link_account(conn, firm, b, actor, ids["0000"], "Checking")
    plaid.fail["/transactions/sync"] = [feeds.FeedError("changed", "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION")]
    plaid.pages = [{"added": [txn("t1", 5.00, "2026-12-03")]}]
    assert feeds.sync(conn, firm, b, actor)["feeds"][0]["imported"][0]["added"] == 1


def test_removing_a_connection_tells_plaid_and_wipes_the_token(conn, books, plaid):
    firm, b, actor = books
    ids = linked(conn, books, plaid)
    feeds.link_account(conn, firm, b, actor, ids["0000"], "Checking")
    feed = feeds.list_feeds(conn, firm, b)["feeds"][0]["id"]
    feeds.remove_feed(conn, firm, b, actor, feed)
    assert plaid.calls[-1] == ("/item/remove", {"access_token": "access-sandbox-secret-token"})
    row = conn.execute("select status, octet_length(token_enc) from bank_feed where id = %s", (feed,)).fetchone()
    assert row == ("removed", 0)
    assert feeds.list_feeds(conn, firm, b)["feeds"] == []


def test_a_connection_cannot_be_reached_from_another_book(conn, books, plaid):
    firm, b, actor = books
    ids = linked(conn, books, plaid)
    from ledger import commands as cmd
    other = cmd.create_book(conn, firm, actor, "Other Made-up Book")
    cmd.add_account(conn, firm, other, actor, "Checking", "Bank")
    with pytest.raises(CommandError, match="not one of this book"):
        feeds.link_account(conn, firm, other, actor, ids["0000"], "Checking")


def test_the_daily_pass_syncs_as_the_bank_feed_actor(conn, books, plaid):
    firm, b, actor = books
    ids = linked(conn, books, plaid)
    feeds.link_account(conn, firm, b, actor, ids["0000"], "Checking")
    plaid.pages = [{"added": [txn("t-daily", 5.00, "2026-12-03")]}]
    out = feeds.sync_all(conn)
    assert out["ran"] and out["added"] >= 1
    who = conn.execute("select a.name, a.kind from import_batch i join actor a on a.id = i.created_by where i.book_id = %s "
                       "and i.format = 'plaid'", (b,)).fetchone()
    assert who == ("Bank feed", "system")


# ---- finished links are collected without anybody asking

def finish(plaid, token="public-hook"):
    plaid.sessions = [{"finished_at": "2026-12-23T10:00:00Z", "results": {"item_add_results": [{"public_token": token, "institution": {"name": "First Platypus Bank"},
                                                         "accounts": plaid.accounts}]}}]


def link_token(conn, b):
    return conn.execute("select link_token from bank_feed_link where book_id = %s", (b,)).fetchone()[0]


def notice(token, **over):
    return {"webhook_type": "LINK", "webhook_code": "SESSION_FINISHED", "status": "success", "link_token": token,
            "public_tokens": ["public-from-the-notice"], "environment": "sandbox", **over}


def traded(plaid):
    return [body["public_token"] for path, body in plaid.calls if path == "/item/public_token/exchange"]


def test_plaid_is_told_where_to_report_only_when_the_site_is_public(conn, books, plaid, monkeypatch):
    firm, b, actor = books
    monkeypatch.setenv("LEDGER_BASE_URL", "https://books.made-up.invalid/")
    opened(conn, books)
    assert plaid.calls[-1][1]["webhook"] == "https://books.made-up.invalid/plaid/webhook"
    monkeypatch.setenv("LEDGER_BASE_URL", "http://localhost:8080")
    opened(conn, books)
    assert "webhook" not in plaid.calls[-1][1]


def test_plaids_notice_saves_the_bank_once_and_nothing_in_it_is_believed(conn, books, plaid):
    firm, b, actor = books
    opened(conn, books)
    token = link_token(conn, b)
    asked = len(plaid.calls)
    for other in (notice("link-sandbox-unknown"), notice(token, webhook_code="EVENTS"), notice(None), notice(["x"]), notice("a\0b"), [], None):
        assert feeds.collect_notice(conn, other) is True
    assert len(plaid.calls) == asked                                # not an open link of ours: Plaid is not even asked
    assert feeds.collect_notice(conn, notice(token)) is False       # Plaid has no result yet: it should send it again
    assert feeds.collect_notice(conn, notice(token, status="exited")) is True
    assert feeds.list_feeds(conn, firm, b)["feeds"] == [] and traded(plaid) == []
    finish(plaid)
    assert feeds.collect_notice(conn, notice(token)) is True
    assert feeds.collect_notice(conn, notice(token)) is True        # sent twice
    assert traded(plaid) == ["public-hook"]                         # once, and Plaid's own answer, not the notice's
    f = feeds.list_feeds(conn, firm, b)
    assert len(f["feeds"]) == 1 and f["open_links"] == []
    who = conn.execute("select a.name, a.kind from bank_feed f join actor a on a.id = f.created_by where f.book_id = %s", (b,)).fetchone()
    assert who == ("Bank feed", "system")


def test_a_notice_that_fails_at_plaid_is_wanted_again(conn, books, plaid):
    firm, b, actor = books
    opened(conn, books)
    finish(plaid)
    plaid.fail["/link/token/get"] = feeds.FeedError("Plaid could not be reached.")
    assert feeds.collect_notice(conn, notice(link_token(conn, b))) is False
    del plaid.fail["/link/token/get"]
    assert feeds.collect_notice(conn, notice(link_token(conn, b))) is True
    assert len(feeds.list_feeds(conn, firm, b)["feeds"]) == 1


def test_a_link_another_request_is_saving_is_left_to_it(conn, books, plaid):
    from ledger import db
    firm, b, actor = books
    opened(conn, books)
    finish(plaid)
    with db.connect() as other, other.transaction():
        other.execute("select 1 from bank_feed_link where book_id = %s for update", (b,))
        out = feeds.check_links(conn, firm, b, actor)
        assert out["linked"] == [] and out["waiting"] == 0 and traded(plaid) == []
    assert len(feeds.check_links(conn, firm, b, actor)["linked"]) == 1


def test_a_link_finished_days_later_is_still_found_and_a_dead_one_holds_up_nothing(conn, books, plaid):
    firm, b, actor = books
    opened(conn, books)
    conn.execute("update bank_feed_link set created_at = now() - interval '6 days', expires_at = now() + interval '1 day' where book_id = %s", (b,))
    plaid.fail["/link/token/get"] = feeds.FeedError("ran out (INVALID_LINK_TOKEN)", "INVALID_LINK_TOKEN")
    assert feeds.check_links(conn, firm, b, actor)["waiting"] == 1
    del plaid.fail["/link/token/get"]
    finish(plaid)
    assert len(feeds.check_links(conn, firm, b, actor)["linked"]) == 1


def test_the_daily_pass_collects_a_finished_link_nobody_checked(conn, books, plaid):
    firm, b, actor = books
    conn.execute("update bank_feed_link set finished_at = now() where finished_at is null")     # left open by other tests
    opened(conn, books)
    finish(plaid)
    assert feeds.sync_all(conn)["linked"] == 1
    assert len(feeds.list_feeds(conn, firm, b)["feeds"]) == 1


def test_the_hosted_site_takes_plaids_notice_without_a_session(conn, books, plaid):
    from starlette.testclient import TestClient
    from ledger import db
    from ledger.web.app import create_app
    from test_signin import SITE, settings
    firm, b, actor = books
    opened(conn, books)
    token = link_token(conn, b)
    db.close_pool()
    try:
        http = TestClient(create_app(settings=settings()), base_url=SITE, follow_redirects=False)
        assert http.post(feeds.WEBHOOK_PATH, json=notice(token)).status_code == 503         # not there yet: Plaid sends it again
        finish(plaid)
        known, unknown = (http.post(feeds.WEBHOOK_PATH, json=notice(t)) for t in (token, "link-sandbox-unknown"))
        assert known.status_code == unknown.status_code == 200 and known.json() == unknown.json()       # no hint
        assert http.post(feeds.WEBHOOK_PATH, content=b"not json").status_code == 400
        assert http.post(feeds.WEBHOOK_PATH, content=b"x" * 70000).status_code == 413
        assert http.get(feeds.WEBHOOK_PATH).status_code == 405
        assert http.post(feeds.WEBHOOK_PATH, json={"webhook_type": "TRANSACTIONS", "webhook_code": "SYNC_UPDATES_AVAILABLE"}).status_code == 200
    finally:
        db.close_pool()
    assert len(feeds.list_feeds(conn, firm, b)["feeds"]) == 1


# ---- a bank that wants a new login is reconnected, not set up again

def broken(conn, books, plaid):
    """A linked, synced connection the bank now wants a new login for. Returns the feed's id."""
    firm, b, actor = books
    ids = linked(conn, books, plaid)
    feeds.link_account(conn, firm, b, actor, ids["0000"], "Checking")
    plaid.pages = [{"added": [txn("r1", 5.00, "2026-12-03")], "next_cursor": "c5"}]
    feeds.sync(conn, firm, b, actor)
    plaid.sessions = []
    plaid.item_error = {"error_code": "ITEM_LOGIN_REQUIRED"}
    plaid.fail["/transactions/sync"] = feeds.FeedError("log in again (ITEM_LOGIN_REQUIRED)", "ITEM_LOGIN_REQUIRED")
    feeds.sync(conn, firm, b, actor)
    return feeds.list_feeds(conn, firm, b)["feeds"][0]["id"]


def repair(plaid):
    finish(plaid, "public-reconnect")
    plaid.item_error = None
    del plaid.fail["/transactions/sync"]


def test_a_reconnect_keeps_the_connection_its_accounts_and_its_place(conn, books, plaid):
    firm, b, actor = books
    feed = broken(conn, books, plaid)
    before = feeds.list_feeds(conn, firm, b)["feeds"][0]["accounts"]
    opened(conn, books, feed)
    body = plaid.calls[-1][1]
    assert body["access_token"] == "access-sandbox-secret-token" and "products" not in body and "transactions" not in body
    assert body["hosted_link"] == {"url_lifetime_seconds": 30 * 60}
    link = feeds.list_feeds(conn, firm, b)["open_links"][0]
    assert "url" not in link and link["feed_id"] == feed and link["reconnects"] == "First Platypus Bank"
    assert feeds.check_links(conn, firm, b, actor)["waiting"] == 1                      # nobody has opened it
    finish(plaid)
    assert feeds.check_links(conn, firm, b, actor)["waiting"] == 1                      # Plaid says the bank still has the error
    assert feeds.list_feeds(conn, firm, b)["feeds"][0]["status"] == "needs_attention"
    repair(plaid)
    opened(conn, books, feed)                                   # a second link nobody needs now
    spent = len(traded(plaid))
    assert feeds.check_links(conn, firm, b, actor, dry_run=True)["linked"][0]["reconnects"] == feed
    done = feeds.check_links(conn, firm, b, actor)
    assert done["linked"] == [{"feed_id": feed, "institution": "First Platypus Bank", "reconnected": True, "no_longer_shared": []}]
    assert len(traded(plaid)) == spent                                                  # the token stays: nothing is traded
    now = feeds.list_feeds(conn, firm, b)
    assert len(now["feeds"]) == 1 and now["open_links"] == []
    f = now["feeds"][0]
    assert f["status"] == "active" and f["last_error"] is None
    assert [(a["id"], a["account_id"]) for a in f["accounts"]] == [(a["id"], a["account_id"]) for a in before]
    plaid.pages = [{"added": [txn("r2", 6.00, "2026-12-09")]}]
    assert feeds.sync(conn, firm, b, actor)["feeds"][0]["imported"][0]["added"] == 1
    assert plaid.calls[-1][1]["cursor"] == "c5"                                         # goes on from where it stopped


def test_an_account_left_out_of_a_reconnect_is_named_and_marked_until_shared_again(conn, books, plaid):
    firm, b, actor = books
    feed = broken(conn, books, plaid)
    everything = plaid.accounts
    plaid.accounts = [a for a in everything if a["mask"] != "0000"]
    opened(conn, books, feed)
    repair(plaid)
    assert feeds.check_links(conn, firm, b, actor)["linked"][0]["no_longer_shared"] == ["Plaid Checking 0000"]
    marked = lambda: {a["mask"]: a["not_shared_since"] is not None for a in feeds.list_feeds(conn, firm, b)["feeds"][0]["accounts"]}  # noqa: E731
    assert marked() == {"0000": True, "3333": False}
    feeds.sync(conn, firm, b, actor)
    assert marked()["0000"] is True                     # a sync that works does not hide it
    plaid.accounts = everything
    opened(conn, books, feed)
    assert feeds.check_links(conn, firm, b, actor)["linked"][0]["no_longer_shared"] == []
    assert marked() == {"0000": False, "3333": False}


def test_a_password_only_reconnect_counts_though_plaid_shows_the_link_open_and_empty(conn, books, plaid):
    firm, b, actor = books
    feed = broken(conn, books, plaid)
    opened(conn, books, feed)
    repair(plaid)
    plaid.sessions = [{"started_at": "2026-12-23T10:00:00Z", "results": {"item_add_results": []}}]     # as Plaid's Sandbox answers
    assert feeds.check_links(conn, firm, b, actor)["linked"][0]["reconnected"]
    assert feeds.list_feeds(conn, firm, b)["feeds"][0]["status"] == "active"


def test_quitting_an_early_reconnect_of_a_working_bank_is_not_a_reconnect(conn, books, plaid):
    firm, b, actor = books
    linked(conn, books, plaid)
    feed = feeds.list_feeds(conn, firm, b)["feeds"][0]["id"]
    opened(conn, books, feed)
    for session in ({"started_at": "2026-12-23T10:00:00Z"}, {"finished_at": "2026-12-23T10:01:00Z", "exit": {"error": None}}):
        plaid.sessions = [session]
        assert feeds.check_links(conn, firm, b, actor)["waiting"] == 1
    plaid.sessions.append({"finished_at": "2026-12-23T10:05:00Z", "results": {"item_add_results": []}})      # came back and did it
    assert feeds.check_links(conn, firm, b, actor)["linked"][0]["feed_id"] == feed


def test_plaids_notice_finishes_a_reconnect(conn, books, plaid):
    firm, b, actor = books
    feed = broken(conn, books, plaid)
    opened(conn, books, feed)
    token = conn.execute("select link_token from bank_feed_link where feed_id = %s and finished_at is null", (feed,)).fetchone()[0]
    assert feeds.collect_notice(conn, notice(token)) is False           # not there yet: send it again
    repair(plaid)
    assert feeds.collect_notice(conn, notice(token)) is True
    assert feeds.list_feeds(conn, firm, b)["feeds"][0]["status"] == "active"


def test_the_daily_pass_brings_a_repaired_bank_back_even_if_the_link_was_missed(conn, books, plaid):
    firm, b, actor = books
    feed = broken(conn, books, plaid)
    assert feeds.sync_all(conn)["ran"] and feeds.list_feeds(conn, firm, b)["feeds"][0]["status"] == "needs_attention"
    repair(plaid)
    plaid.sessions = []                                 # Plaid no longer has the finished link
    feeds.sync_all(conn)
    assert feeds.list_feeds(conn, firm, b)["feeds"][0]["status"] == "active"
    assert conn.execute("select status from bank_feed where id = %s", (feed,)).fetchone()[0] == "active"


def test_a_reconnect_is_refused_for_another_book_a_removed_bank_or_one_plaid_forgot(conn, books, plaid):
    from ledger import commands as cmd
    firm, b, actor = books
    feed = broken(conn, books, plaid)
    other = cmd.create_book(conn, firm, actor, "Another Made-up Book")
    asked = len(plaid.calls)
    with pytest.raises(CommandError, match="not one of this book"):
        feeds.start_reconnect(conn, firm, other, actor, feed)
    assert feeds.start_reconnect(conn, firm, b, actor, feed, dry_run=True)["dry_run"] and len(plaid.calls) == asked
    plaid.fail["/link/token/create"] = feeds.FeedError("gone (ITEM_NOT_FOUND)", "ITEM_NOT_FOUND")
    with pytest.raises(CommandError, match="Remove it and connect the bank again"):
        opened(conn, books, feed)
    del plaid.fail["/link/token/create"]
    opened(conn, books, feed)
    feeds.remove_feed(conn, firm, b, actor, feed)
    assert feeds.list_feeds(conn, firm, b)["open_links"] == []          # its link goes with it
    with pytest.raises(CommandError, match="not one of this book"):
        opened(conn, books, feed)


# ---- a bank whose permission runs out

def in_days(n):
    return (datetime.now(timezone.utc) + timedelta(days=n)).strftime("%Y-%m-%dT%H:%M:%SZ")


def ending(conn, books, plaid, days):
    """A connected bank whose permission runs out in so many days."""
    firm, b, actor = books
    plaid.ends = in_days(days)
    linked(conn, books, plaid)
    plaid.sessions = []
    return feeds.list_feeds(conn, firm, b)["feeds"][0]


def waiting(conn, books):
    """What the client list and the overview's list say: (count, [bank names])."""
    from ledger import queries
    firm, b, _ = books
    c = next(c for c in queries.firm_clients(conn, firm)["clients"] if c["id"] == b)
    return c["banks_to_reconnect"], [f["institution"] for f in feeds.to_reconnect(conn, b)]


def test_a_bank_is_shown_as_one_to_reconnect_only_in_its_last_week(conn, books, plaid):
    firm, b, actor = books
    f = ending(conn, books, plaid, 8)
    assert f["access_ends_at"] is not None and not f["reconnect_soon"] and waiting(conn, books) == (0, [])
    plaid.ends = in_days(6)
    feeds.sync(conn, firm, b, actor)                    # each sync reads the date again
    f = feeds.list_feeds(conn, firm, b)["feeds"][0]
    assert f["reconnect_soon"] and f["status"] == "active" and waiting(conn, books) == (1, ["First Platypus Bank"])
    plaid.ends = None
    feeds.sync(conn, firm, b, actor)
    f = feeds.list_feeds(conn, firm, b)["feeds"][0]
    assert f["access_ends_at"] is None and f["reconnect_soon"] is False and waiting(conn, books) == (0, [])


def test_a_stopped_bank_waits_too_and_a_removed_one_does_not(conn, books, plaid):
    firm, b, actor = books
    feed = broken(conn, books, plaid)
    assert waiting(conn, books) == (1, ["First Platypus Bank"])
    assert not feeds.list_feeds(conn, firm, b)["feeds"][0]["reconnect_soon"]        # it stopped: not "soon"
    feeds.remove_feed(conn, firm, b, actor, feed)
    assert waiting(conn, books) == (0, [])


def test_an_end_date_that_cannot_be_read_stops_nothing_and_keeps_the_warning(conn, books, plaid):
    firm, b, actor = books
    before = ending(conn, books, plaid, 5)
    plaid.fail["/item/get"] = feeds.FeedError("busy (INTERNAL_SERVER_ERROR)", "INTERNAL_SERVER_ERROR")
    assert feeds.sync(conn, firm, b, actor)["feeds"][0]["status"] == "active"
    after = feeds.list_feeds(conn, firm, b)["feeds"][0]
    assert after["access_ends_at"] == before["access_ends_at"] and after["reconnect_soon"]


def test_a_new_bank_is_saved_though_its_end_date_cannot_be_read(conn, books, plaid):
    firm, b, _ = books
    plaid.fail["/item/get"] = feeds.FeedError("busy (INTERNAL_SERVER_ERROR)", "INTERNAL_SERVER_ERROR")
    linked(conn, books, plaid)
    assert feeds.list_feeds(conn, firm, b)["feeds"][0]["access_ends_at"] is None


@pytest.mark.parametrize("seen_by", ("check", "sync"))
def test_an_early_reconnect_clears_the_warning_though_plaid_shows_the_link_empty(conn, books, plaid, seen_by):
    firm, b, actor = books
    feed = ending(conn, books, plaid, 5)["id"]
    everything = plaid.accounts
    feeds.link_account(conn, firm, b, actor, next(a["id"] for a in feeds.list_feeds(conn, firm, b)["feeds"][0]["accounts"] if a["mask"] == "0000"), "Checking")
    opened(conn, books, feed)
    plaid.sessions = [{"started_at": "2026-12-28T10:00:00Z", "results": {"item_add_results": []}}]
    assert feeds.check_links(conn, firm, b, actor)["waiting"] == 1                  # opened, the date has not moved
    plaid.ends = in_days(365)
    plaid.accounts = [a for a in everything if a["mask"] != "0000"]                  # and left checking out
    if seen_by == "check":
        assert feeds.check_links(conn, firm, b, actor)["linked"][0]["no_longer_shared"] == ["Plaid Checking 0000"]
    else:
        feeds.sync(conn, firm, b, actor)
    out = feeds.list_feeds(conn, firm, b)
    assert not out["feeds"][0]["reconnect_soon"] and out["open_links"] == [] and waiting(conn, books) == (0, [])
    assert {a["mask"]: a["not_shared_since"] is not None for a in out["feeds"][0]["accounts"]} == {"0000": True, "3333": False}


# ---- the screens and the agent tools

def test_the_screens_connect_link_and_sync_a_bank(conn, books, plaid):
    from starlette.testclient import TestClient
    from ledger.web.app import create_app
    firm, b, actor = books
    base = "http://127.0.0.1:8765"
    name = conn.execute("select name from firm where id = %s", (firm,)).fetchone()[0]
    client = TestClient(create_app(conn, firm=name, staff="Web Tester"), base_url=base)
    ok = {"X-Ledger-Token": client.get("/api/session").json()["token"], "Origin": base}
    root = f"/api/books/{b}/bank/feeds"

    dry = client.post(f"{root}/link", json={}, headers=ok).json()           # dry run by default: Plaid is not asked
    assert dry["dry_run"] and not any(p == "/link/token/create" for p, _ in plaid.calls)
    link = client.post(f"{root}/link", json={"dry_run": False}, headers=ok).json()["result"]["link_id"]
    assert client.get(root).json()["open_links"][0]["id"] == link and not any(p == "/link/token/create" for p, _ in plaid.calls)
    assert client.post(f"{root}/links/{link}/open", json={"dry_run": False}).status_code == 403       # without the page's write token
    assert client.post(f"{root}/links/{link}/open", json={"dry_run": False}, headers=ok).json()["result"]["url"].startswith("https://hosted.plaid.example/")
    plaid.sessions = [{"finished_at": "2026-12-23T10:00:00Z", "results": {"item_add_results": [{"public_token": "public-web", "accounts": plaid.accounts}]}}]
    assert client.post(f"{root}/check", json={"dry_run": False}, headers=ok).json()["result"]["linked"]
    fa = next(a for a in client.get(root).json()["feeds"][0]["accounts"] if a["mask"] == "0000")
    r = client.post(f"{root}/accounts/{fa['id']}/link", json={"account": "Checking", "start_date": "2026-12-01", "dry_run": False}, headers=ok)
    assert r.json()["result"]["account"] == "Checking"
    plaid.pages = [{"added": [txn("w1", 30.00, "2026-12-02")]}]
    out = client.post(f"{root}/sync", json={"dry_run": False}, headers=ok).json()["result"]["feeds"][0]
    assert out["imported"] == [{"account": "Checking", "added": 1, "already_imported": 0}]
    feed = client.get(root).json()["feeds"][0]["id"]
    made = sum(p == "/link/token/create" for p, _ in plaid.calls)
    assert client.post(f"{root}/{feed}/reconnect", json={}, headers=ok).json()["dry_run"]
    assert sum(p == "/link/token/create" for p, _ in plaid.calls) == made
    plaid.ends = in_days(3)
    client.post(f"{root}/sync", json={"dry_run": False}, headers=ok)
    assert client.get(root).json()["feeds"][0]["reconnect_soon"] is True
    assert [f["id"] for f in client.get(f"/api/books/{b}/dashboard").json()["banks_to_reconnect"]] == [feed]
    assert next(c for c in client.get("/api/firm/clients").json()["clients"] if c["id"] == str(b))["banks_to_reconnect"] == 1
    again = client.post(f"{root}/{feed}/reconnect", json={"dry_run": False}, headers=ok).json()["result"]["link_id"]
    assert client.get(root).json()["open_links"][0]["id"] == again
    assert client.post(f"{root}/links/{again}/open", json={"dry_run": False}, headers=ok).json()["result"]["url"]
    assert client.post(f"{root}/check", json={"dry_run": False}, headers=ok).json()["result"]["linked"][0]["reconnected"]
    assert client.post(f"{root}/{feed}/remove", json={}, headers=ok).json()["dry_run"]
    assert not any(p == "/item/remove" for p, _ in plaid.calls)
    assert client.post(f"{root}/{feed}/remove", json={"dry_run": False}, headers=ok).json()["result"]["removed"]


def test_the_feed_tools_are_offered_and_say_when_plaid_is_not_set_up(conn):
    import os
    from test_server import _session
    from ledger import commands as cmd, db
    firm_id = cmd.create_firm(conn, "Feed Tool Firm")
    staff = cmd.add_actor(conn, firm_id, "staff", "Preparer")
    cmd.create_book(conn, firm_id, staff, "Quokka Cafe LLC")
    env = {**os.environ, "LEDGER_DATABASE_URL": db.url(), "LEDGER_FIRM": "Feed Tool Firm", "LEDGER_AGENT": "Test Agent"}
    for unset in ("PLAID_CLIENT_ID", "PLAID_" + "SECRET", "LEDGER_FEED_KEY"):
        env.pop(unset, None)
    names, out = _session(env, [("list_bank_feeds", {"book": "Quokka"}), ("start_bank_link", {"book": "Quokka"})])
    assert {"list_bank_feeds", "start_bank_link", "check_bank_links", "link_bank_feed_account", "unlink_bank_feed_account",
            "sync_bank_feeds", "reconnect_bank_feed", "remove_bank_feed"} <= set(names)
    (e1, listed), (e2, refused) = out
    assert not e1 and listed["set_up"] is False and listed["feeds"] == []
    assert e2 and "PLAID_CLIENT_ID" in refused
