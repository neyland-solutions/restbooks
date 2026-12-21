"""One bank line matched to several entries, with a difference posted to an account (Find other matches), the list
of free ledger lines behind that screen, and the one bank balance Home and Bank transactions share. Made-up data only."""
from datetime import date

import pytest
from starlette.testclient import TestClient

from ledger import bank, commands as cmd, queries, recon
from ledger.errors import CommandError
from ledger.web.app import create_app

BASE = "http://127.0.0.1:8765"


@pytest.fixture
def book(conn, books):
    """A book with two deposits (600 and 400), a deposit of 100, a check of 100 and a card charge already entered,
    and bank lines for 1,000.00 in, 97.00 in and 103.00 out."""
    firm_id, b, actor = books
    cmd.add_contact(conn, firm_id, b, actor, "Northside Sample Group")

    def post(day, debit, credit, amount, **kw):
        return cmd.post_entry(conn, firm_id, b, actor, day, [{"account": debit, "debit": amount}, {"account": credit, "credit": amount}], **kw)
    post("2025-06-30", "1000", "3000", "5000.00", kind="opening")
    e = {"a": post("2026-02-02", "1000", "4000", "600.00", kind="deposit", contact="Northside Sample Group"),
         "b": post("2026-02-03", "1000", "4000", "400.00", kind="deposit", memo="Second made up deposit"),
         "c": post("2026-02-10", "1000", "4000", "100.00", kind="deposit"),
         "d": post("2026-02-11", "6100", "1000", "100.00", kind="check", doc_number="2044"),
         "card": post("2026-02-05", "6100", "2100", "45.00", kind="expense")}
    bank.import_lines(conn, firm_id, b, actor, "1000", [
        {"date": "2026-02-04", "amount": "1000.00", "description": "MADE UP COMBINED DEPOSIT"},
        {"date": "2026-02-12", "amount": "97.00", "description": "MADE UP CARD BATCH LESS FEE"},
        {"date": "2026-02-13", "amount": "-103.00", "description": "CHECK 2044 MADE UP"}], source="made-up-feb.csv")
    lines = {r["description"]: r for r in bank.list_lines(conn, firm_id, b)}

    def ledger_line(key, account="1000"):
        return next(x["line_id"] for x in queries.get_entry(conn, firm_id, b, str(e[key]["entry_id"]))["lines"] if x["account"].endswith(
            {"1000": "Checking", "2100": "Card"}[account]))
    return firm_id, b, actor, lines, e, ledger_line


def balance(conn, firm_id, b, number):
    return next(a["balance_cents"] for a in queries.find_accounts(conn, firm_id, b) if a["number"] == number)


def test_one_bank_line_matched_to_two_entries_and_undone(conn, book):
    firm_id, b, actor, lines, e, ledger_line = book
    big = lines["MADE UP COMBINED DEPOSIT"]
    assert big["suggestion"] is None and big["also_entries"] == []
    free = bank.match_records(conn, firm_id, b, big["id"])
    assert [r["entry_number"] for r in free["records"]] == [e["a"]["number"], e["b"]["number"], e["c"]["number"]]   # money in only
    assert free["records"][0]["contact"] == "Northside Sample Group" and free["records"][0]["shown_cents"] == 60_000
    assert free["kinds"] == ["deposit"] and free["start"] == date(2026, 11, 4).replace(year=2025) and free["end"] == date(2026, 3, 7)

    # two entries that do not add up are refused, and so is a line on another account
    with pytest.raises(CommandError, match="off by"):
        bank.match_line(conn, firm_id, b, actor, big["id"], ledger_line("a"), also_lines=[ledger_line("c")])
    with pytest.raises(CommandError, match="another account"):
        bank.match_line(conn, firm_id, b, actor, big["id"], ledger_line("a"), also_lines=[ledger_line("card", "2100")])
    with pytest.raises(CommandError, match="not both"):
        bank.match_line(conn, firm_id, b, actor, big["id"], ledger_line("a"), also_lines=[ledger_line("b")],
                        with_lines=[lines["MADE UP CARD BATCH LESS FEE"]["id"]])

    before = balance(conn, firm_id, b, "1000")
    out = bank.match_line(conn, firm_id, b, actor, big["id"], ledger_line("a"), also_lines=[ledger_line("b")])
    assert out["matched"] and out["ledger_lines"] == 2 and out["entry_numbers"] == [e["a"]["number"], e["b"]["number"]]
    assert out["adjustment"] is None and balance(conn, firm_id, b, "1000") == before        # nothing posted
    [row] = bank.list_lines(conn, firm_id, b, status="matched")
    assert row["entry_number"] == e["a"]["number"]
    assert [(x["number"], x["adjustment"]) for x in row["also_entries"]] == [(e["b"]["number"], False)]
    # both entries are taken now: not offered again, not suggested, not matchable by another line
    assert [r["entry_number"] for r in bank.match_records(conn, firm_id, b, lines["MADE UP CARD BATCH LESS FEE"]["id"])["records"]] == [e["c"]["number"]]
    with pytest.raises(CommandError, match="already matched"):
        bank.match_line(conn, firm_id, b, actor, lines["MADE UP CARD BATCH LESS FEE"]["id"], ledger_line("c"), also_lines=[ledger_line("b")])
    assert any(a["action"] == "match" and a["after"].get("ledger_lines") == 2 for a in queries.audit_log(conn, firm_id, b))

    undone = bank.undo_line(conn, firm_id, b, actor, big["id"], "Matched the wrong deposits")
    assert undone["status"] == "new"
    assert conn.execute("select also_line_ids from bank_line where id = %s", (big["id"],)).fetchone()[0] == []
    assert len(bank.match_records(conn, firm_id, b, big["id"])["records"]) == 3
    assert not queries.get_entry(conn, firm_id, b, str(e["b"]["entry_id"]))["voided_at"]     # the entries stay


def test_a_difference_is_posted_to_an_account_and_goes_with_the_undo(conn, book):
    firm_id, b, actor, lines, e, ledger_line = book
    net = lines["MADE UP CARD BATCH LESS FEE"]
    before = balance(conn, firm_id, b, "1000")
    with pytest.raises(CommandError, match="same account for the same amount"):
        bank.match_line(conn, firm_id, b, actor, net["id"], ledger_line("c"))                    # 100.00 is not 97.00: the plain match refuses
    with pytest.raises(CommandError, match="must be that amount"):
        bank.match_line(conn, firm_id, b, actor, net["id"], ledger_line("c"), adjustment={"account": "6100", "amount": "3.00"})
    with pytest.raises(CommandError, match="another account"):
        bank.match_line(conn, firm_id, b, actor, net["id"], ledger_line("c"), adjustment={"account": "1000"})
    out = bank.match_line(conn, firm_id, b, actor, net["id"], ledger_line("c"), adjustment={"account": "6100", "amount": "-3.00", "memo": "Made up card fee"})
    adj = out["adjustment"]
    assert out["ledger_lines"] == 2 and adj["amount_cents"] == -300 and adj["account"] == "Supplies"
    posted = queries.get_entry(conn, firm_id, b, str(adj["entry_id"]))
    assert posted["txn_date"] == date(2026, 2, 12) and posted["memo"] == "Made up card fee" and posted["kind"] == "expense"
    assert sorted(x["amount_cents"] for x in posted["lines"]) == [-300, 300]
    assert balance(conn, firm_id, b, "1000") == before - 300                                  # the books now show the 97.00 the bank did
    [row] = bank.list_lines(conn, firm_id, b, status="matched")
    assert [(x["number"], x["adjustment"], x["void"]) for x in row["also_entries"]] == [(adj["entry_number"], True, False)]

    # money out: the check was entered for 100.00 and cleared for 103.00; the amount may be left out
    out2 = bank.match_line(conn, firm_id, b, actor, lines["CHECK 2044 MADE UP"]["id"], ledger_line("d"), adjustment={"account": "6100"})
    assert out2["adjustment"]["amount_cents"] == 300 and balance(conn, firm_id, b, "1000") == before - 600

    bank.undo_line(conn, firm_id, b, actor, net["id"], "Wrong fee account")
    assert queries.get_entry(conn, firm_id, b, str(adj["entry_id"]))["voided_at"] is not None    # the difference entry is voided
    assert not queries.get_entry(conn, firm_id, b, str(e["c"]["entry_id"]))["voided_at"]
    assert balance(conn, firm_id, b, "1000") == before - 300
    # and it can be matched again, with a fresh difference entry
    again = bank.match_line(conn, firm_id, b, actor, net["id"], ledger_line("c"), adjustment={"account": "6100"})
    assert again["adjustment"]["entry_number"] != adj["entry_number"]
    # an adjustment with nothing left over is refused
    with pytest.raises(CommandError, match="no difference"):
        bank.match_line(conn, firm_id, b, actor, lines["MADE UP COMBINED DEPOSIT"]["id"], ledger_line("a"), also_lines=[ledger_line("b")],
                        adjustment={"account": "6100"})


def test_the_database_keeps_a_ledger_line_from_being_matched_twice(conn, book):
    firm_id, b, actor, lines, e, ledger_line = book
    bank.match_line(conn, firm_id, b, actor, lines["MADE UP COMBINED DEPOSIT"]["id"], ledger_line("a"), also_lines=[ledger_line("b")])
    with pytest.raises(Exception, match="matched"):
        with conn.transaction():
            conn.execute("update bank_line set status = 'matched', line_id = %s, entry_id = %s where id = %s",
                         (ledger_line("b"), e["b"]["entry_id"], lines["MADE UP CARD BATCH LESS FEE"]["id"]))
    with pytest.raises(Exception, match="add up"):
        with conn.transaction():
            conn.execute("update bank_line set also_line_ids = '{}' where id = %s", (lines["MADE UP COMBINED DEPOSIT"]["id"],))


def test_match_records_filters(conn, book):
    firm_id, b, actor, lines, e, ledger_line = book
    line = lines["MADE UP COMBINED DEPOSIT"]["id"]
    numbers = lambda **kw: [r["entry_number"] for r in bank.match_records(conn, firm_id, b, line, **kw)["records"]]
    assert numbers(text="second made") == [e["b"]["number"]] and numbers(text="600.00") == [e["a"]["number"]]
    assert numbers(text="sample group") == [e["a"]["number"]] and numbers(text="nothing like this") == []
    assert numbers(start="2026-02-03", end="2026-02-09") == [e["b"]["number"]]
    assert e["d"]["number"] in numbers(both_ways=True) and numbers(both_ways=True, kind="check") == [e["d"]["number"]]
    assert numbers(all_dates=True)[0] != e["a"]["number"]                 # the opening entry of the year before shows up
    out = bank.match_records(conn, firm_id, b, line, both_ways=True, kind="check")
    assert out["kinds"] == ["check", "deposit"] and out["records"][0]["shown_cents"] == -10_000 and out["records"][0]["doc_number"] == "2044"
    with pytest.raises(CommandError, match="ends before"):
        bank.match_records(conn, firm_id, b, line, start="2026-03-01", end="2026-02-01")


def test_one_bank_balance_for_home_and_bank_transactions(conn, book):
    firm_id, b, actor, lines, e, ledger_line = book
    name = conn.execute("select name from firm where id = %s", (firm_id,)).fetchone()[0]
    client = TestClient(create_app(conn, firm=name, staff="Web Tester"), base_url=BASE)
    cards = {a["number"]: a for a in client.get(f"/api/books/{b}/bank/accounts").json()}
    assert set(cards) == {"1000", "2100"} and cards["1000"]["feed"] and not cards["2100"]["feed"]      # every money account has a card
    assert cards["1000"]["bank_balance_cents"] is None and cards["2100"]["book_balance_cents"] == 4_500 and cards["2100"]["open"] == 0
    # a bank file that gives a closing balance sets it, for both screens
    bank.import_lines(conn, firm_id, b, actor, "1000", [{"date": "2026-03-02", "amount": "-10.00", "description": "MADE UP FEE"}],
                      source="made-up-mar.csv", opening="6000.00", closing="5990.00")
    bank.import_lines(conn, firm_id, b, actor, "2100", [{"date": "2026-03-03", "amount": "-45.00", "description": "MADE UP CARD CHARGE"}],
                      source="made-up-card.csv", opening="0.00", closing="45.00")
    cards = {a["number"]: a for a in client.get(f"/api/books/{b}/bank/accounts").json()}
    home = {a["number"]: a for a in queries.client_home(conn, firm_id, b, today="2026-03-20")["money_accounts"]}
    for number, cents, day in (("1000", 599_000, "2026-03-02"), ("2100", 4_500, "2026-03-03")):       # a card: what is owed, positive
        assert (cards[number]["bank_balance_cents"], cards[number]["bank_balance_date"], cards[number]["bank_balance_from"]) == (cents, day, "file")
        assert (home[number]["bank_balance_cents"], str(home[number]["bank_balance_date"])) == (cents, day)
    # an earlier finished reconciliation changes nothing; a later one takes over
    said = bank.bank_balances(conn, b)
    recon.set_baseline(conn, firm_id, b, actor, "2100", "2026-02-28", "45.00")
    assert bank.bank_balances(conn, b) == said
    recon.set_baseline(conn, firm_id, b, actor, "1000", "2026-03-31", "6000.00")
    checking = next(a["id"] for a in queries.find_accounts(conn, firm_id, b) if a["number"] == "1000")
    assert bank.bank_balances(conn, b)[checking] == {"bank_balance_cents": 600_000, "bank_balance_date": date(2026, 3, 31),
                                                     "bank_balance_from": "reconciliation"}
    assert next(a for a in queries.client_home(conn, firm_id, b, today="2026-04-02")["money_accounts"]
                if a["number"] == "1000")["bank_balance_cents"] == 600_000


def test_the_web_routes_for_find_other_matches(conn, book):
    firm_id, b, actor, lines, e, ledger_line = book
    name = conn.execute("select name from firm where id = %s", (firm_id,)).fetchone()[0]
    client = TestClient(create_app(conn, firm=name, staff="Web Tester"), base_url=BASE)
    ok = {"X-Ledger-Token": client.get("/api/session").json()["token"], "Origin": BASE}
    net = lines["MADE UP CARD BATCH LESS FEE"]["id"]
    r = client.get(f"/api/books/{b}/bank/lines/{net}/records", params={"text": "100.00"})
    assert r.status_code == 200 and [x["entry_number"] for x in r.json()["records"]] == [e["c"]["number"]]
    assert r.json()["line"]["account"] == "Checking" and r.json()["line"]["amount_cents"] == 9_700
    pick = r.json()["records"][0]["ledger_line_id"]
    url = f"/api/books/{b}/bank/lines/{net}/match"
    body = {"ledger_line_ids": [pick], "adjustment": {"account": "6100", "amount": "-3.00"}}
    assert client.post(url, json={**body, "dry_run": False}).status_code == 403                       # no token
    assert client.post(url, json={"ledger_line_ids": [pick], "adjustment": "6100"}, headers=ok).status_code == 400
    dry = client.post(url, json=body, headers=ok).json()
    assert dry["dry_run"] is True and dry["would_return"]["adjustment"]["amount_cents"] == -300
    assert bank.list_lines(conn, firm_id, b, status="matched") == []                                 # the dry run saved nothing
    assert not any(x["memo"] and "Difference on matching" in x["memo"] for x in queries.find_entries(conn, firm_id, b))
    saved = client.post(url, json={**body, "dry_run": False}, headers=ok).json()
    assert saved["saved"] is True and saved["result"]["ledger_lines"] == 2
    done = client.get(f"/api/books/{b}/bank/lines", params={"tab": "done"}).json()["lines"]
    assert len(done) == 1 and done[0]["also_entries"][0]["adjustment"] is True and done[0]["entry"]["number"] == e["c"]["number"]
    # two entries through the same route, no adjustment
    big = lines["MADE UP COMBINED DEPOSIT"]["id"]
    two = client.post(f"/api/books/{b}/bank/lines/{big}/match", headers=ok,
                      json={"ledger_line_ids": [str(ledger_line("a")), str(ledger_line("b"))], "dry_run": False}).json()
    assert two["result"]["entry_numbers"] == [e["a"]["number"], e["b"]["number"]]
    # the older call still works: one ledger line, the same amount
    r = client.post(f"/api/books/{b}/bank/lines/{lines['CHECK 2044 MADE UP']['id']}/match", headers=ok,
                    json={"ledger_line_id": str(ledger_line("d")), "dry_run": False})
    assert r.status_code == 400 and "same account for the same amount" in r.json()["error"]


def test_a_line_matched_to_several_entries_proves_each_of_them_in_reconcile_and_the_entry_shows_it(conn, book):
    firm_id, b, actor, lines, e, ledger_line = book
    bank.match_line(conn, firm_id, b, actor, lines["MADE UP COMBINED DEPOSIT"]["id"], ledger_line("a"), also_lines=[ledger_line("b")])
    out = bank.match_line(conn, firm_id, b, actor, lines["MADE UP CARD BATCH LESS FEE"]["id"], ledger_line("c"), adjustment={"account": "6100"})
    ev = recon._evidence(conn, b, conn.execute("select account_id from line where id = %s", (ledger_line("a"),)).fetchone()[0])
    adj_line = next(x["line_id"] for x in queries.get_entry(conn, firm_id, b, str(out["adjustment"]["entry_id"]))["lines"] if x["account"].endswith("Checking"))
    assert ev[ledger_line("a")][0] == 60_000 and ev[ledger_line("b")][0] == 40_000                 # each entry by its own amount
    assert ev[ledger_line("c")][0] == 10_000 and ev[adj_line][0] == -300
    # the second entry's screen lists the bank line it was matched in
    name = conn.execute("select name from firm where id = %s", (firm_id,)).fetchone()[0]
    client = TestClient(create_app(conn, firm=name, staff="Web Tester"), base_url=BASE)
    got = client.get(f"/api/books/{b}/entries/{e['b']['entry_id']}").json()
    assert [x["description"] for x in got["bank_lines"]] == ["MADE UP COMBINED DEPOSIT"]
