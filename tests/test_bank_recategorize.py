"""Recategorize a bank line already posted, in place: void and repost, the line pointed at the new entry. Made-up data."""
import psycopg
import pytest

from ledger import audit, bank, commands as cmd, queries, recon, reports
from ledger.errors import CommandError

CSV = """Date,Description,Amount,Check Number
01/05/2026,DEPOSIT MOBILE 0105,"1,200.00",
01/07/2026,POS PURCHASE ACME OFFICE SUPPLY #4411 PHOENIX AZ,-84.17,
01/09/2026,CHECK 1001,-500.00,1001
01/12/2026,ACH DEBIT VALLEY POWER CO 0112 PPD,-212.40,
02/03/2026,WEB PMT VALLEY POWER CO 0203,-190.00,
"""


@pytest.fixture
def bk(conn, firm):
    """(firm, book, actor, {start of description: bank line}): a January and February feed, nothing decided yet."""
    firm_id, actor = firm
    b = cmd.create_book(conn, firm_id, actor, "Recategorize Test Clinic")
    for name, typ, num in [("Checking", "Bank", "1010"), ("Savings", "Bank", "1020"), ("Capital", "Equity", "3000"),
                           ("Revenue", "Income", "4000"), ("Office", "Expense", "6100"), ("Utilities", "Expense", "6200"),
                           ("Wages", "Expense", "6300"), ("Software", "Expense", "6400")]:
        cmd.add_account(conn, firm_id, b, actor, name, typ, number=num)
    cmd.add_contact(conn, firm_id, b, actor, "Valley Power Co")
    cmd.add_contact(conn, firm_id, b, actor, "Acme Office Supply")
    cmd.add_class(conn, firm_id, b, actor, "Main")
    cmd.post_entry(conn, firm_id, b, actor, "2025-12-31", [{"account": "1010", "debit": "1000.00"}, {"account": "3000", "credit": "1000.00"}],
                   kind="opening")
    cmd.post_entry(conn, firm_id, b, actor, "2026-01-09", [{"account": "Wages", "debit": "500.00"}, {"account": "1010", "credit": "500.00"}],
                   kind="payroll", doc_number="1001")
    bank.import_lines(conn, firm_id, b, actor, "1010", bank.parse_csv(CSV), source="feed.csv", format="csv")
    return firm_id, b, actor, {x["description"][:12]: x for x in bank.list_lines(conn, firm_id, b)}


def state(conn, line_id):
    return audit.one(conn, "select status, entry_id, line_id from bank_line where id = %s", (line_id,))


def tb(conn, firm_id, b):
    return {r["account"]: r["debit_cents"] - r["credit_cents"] for r in reports.trial_balance(conn, firm_id, b, "2026-12-31")["rows"]}


def test_dry_run_saves_nothing(conn, bk):
    firm_id, b, actor, by = bk
    pos = by["POS PURCHASE"]["id"]
    first = bank.post_lines(conn, firm_id, b, actor, [{"line_id": pos, "account": "Office"}])[0]
    before = state(conn, pos)
    entries = conn.execute("select count(*) from entry where book_id = %s", (b,)).fetchone()[0]
    with conn.transaction() as tx:       # the dry run the agent tools and the web run: in full, then rolled back
        out = bank.recategorize_line(conn, firm_id, b, actor, pos, account="Software", reason="It was a subscription")
        raise psycopg.Rollback(tx)
    assert out["recategorized"] and out["replaced_entry_number"] == first["entry_number"] and out["entry_number"] != first["entry_number"]
    assert [x["account"] for x in out["lines"]] == ["Checking", "Software"]
    assert state(conn, pos) == before
    assert conn.execute("select count(*) from entry where book_id = %s", (b,)).fetchone()[0] == entries
    assert audit.one(conn, "select voided_at from entry where id = %s", (first["entry_id"],))["voided_at"] is None
    assert not [a for a in audit.trail(conn, "bank_line", pos) if a["action"] == "recategorize"]


def test_save_replaces_the_entry_and_repoints_the_line(conn, bk):
    firm_id, b, actor, by = bk
    pos = by["POS PURCHASE"]["id"]
    first = bank.post_lines(conn, firm_id, b, actor, [{"line_id": pos, "account": "Office"}])[0]
    assert tb(conn, firm_id, b)["Office"] == 8_417
    out = bank.recategorize_line(conn, firm_id, b, actor, pos, account="Software", contact="Acme Office Supply", class_="Main",
                                 memo="Design software", reason="It was a subscription", via="test")
    now = state(conn, pos)
    assert now["status"] == "posted" and now["entry_id"] == out["entry_id"] != first["entry_id"]
    old = queries.get_entry(conn, firm_id, b, first["entry_id"])
    new = queries.get_entry(conn, firm_id, b, out["entry_id"])
    assert old["voided_at"] and old["void_reason"] == "Bank line recategorized: It was a subscription"
    assert new["replaces_id"] == first["entry_id"] and new["voided_at"] is None and new["source"] == f"bank:{pos}"
    assert new["kind"] == "expense" and new["memo"] == "Design software" and new["contact"] == "Acme Office Supply"
    assert str(new["txn_date"]) == "2026-01-07"
    assert [(x["account"], x["amount_cents"], x["class"], x["contact"]) for x in new["lines"]] == [
        ("Checking", -8_417, None, None), ("Software", 8_417, "Main", "Acme Office Supply")]
    assert now["line_id"] == new["lines"][0]["line_id"]        # the bank side of the new entry
    t = tb(conn, firm_id, b)
    assert t["Software"] == 8_417 and t.get("Office", 0) == 0 and t["Checking"] == 100_000 - 50_000 - 8_417
    trail = [a for a in audit.trail(conn, "bank_line", pos) if a["action"] == "recategorize"]
    assert len(trail) == 1 and trail[0]["via"] == "test" and trail[0]["after"]["reason"] == "It was a subscription"
    assert trail[0]["before"]["number"] == first["entry_number"] and trail[0]["after"]["number"] == out["entry_number"]
    # the reading the screen prefills from gives back what was saved
    coding = bank.line_coding(conn, firm_id, b, pos)
    assert coding["can_recategorize"] and coding["entry"]["number"] == out["entry_number"] and coding["splits"] is None
    assert coding["memo"] == "Design software"
    names = queries.find_accounts(conn, firm_id, b)
    assert next(a["name"] for a in names if a["id"] == coding["account_id"]) == "Software"
    # a second time works on the new entry; a category that makes it a transfer changes the kind
    again = bank.recategorize_line(conn, firm_id, b, actor, pos, account="Savings", reason="Moved to savings after all")
    assert queries.get_entry(conn, firm_id, b, again["entry_id"])["kind"] == "transfer"
    assert queries.get_entry(conn, firm_id, b, out["entry_id"])["voided_at"]
    assert state(conn, pos)["entry_id"] == again["entry_id"]


def test_what_is_refused(conn, bk):
    firm_id, b, actor, by = bk
    pos, chk, ach = by["POS PURCHASE"]["id"], by["CHECK 1001"]["id"], by["ACH DEBIT VA"]["id"]
    with pytest.raises(CommandError, match="still open"):
        bank.recategorize_line(conn, firm_id, b, actor, pos, account="Office", reason="x")
    bank.post_lines(conn, firm_id, b, actor, [{"line_id": chk}, {"line_id": pos, "account": "Office", "memo": "Paper"}])
    assert state(conn, chk)["status"] == "matched"
    with pytest.raises(CommandError, match="[Uu]ndo the match instead"):
        bank.recategorize_line(conn, firm_id, b, actor, chk, account="Office", reason="x")
    assert not bank.line_coding(conn, firm_id, b, chk)["can_recategorize"]
    bank.exclude_line(conn, firm_id, b, actor, ach, "Not ours")
    with pytest.raises(CommandError, match="excluded"):
        bank.recategorize_line(conn, firm_id, b, actor, ach, account="Utilities", reason="x")
    with pytest.raises(CommandError, match="needs a reason"):
        bank.recategorize_line(conn, firm_id, b, actor, pos, account="Software", reason="  ")
    with pytest.raises(CommandError, match="Nothing would change"):          # nothing given: everything stays
        bank.recategorize_line(conn, firm_id, b, actor, pos, reason="x")
    with pytest.raises(CommandError, match="Nothing would change"):
        bank.recategorize_line(conn, firm_id, b, actor, pos, account="Office", memo="Paper", reason="x")
    two = [{"account": "Office", "amount": "50.00"}, {"account": "Software", "amount": "34.17"}]
    with pytest.raises(CommandError, match="not both"):
        bank.recategorize_line(conn, firm_id, b, actor, pos, account="Office", splits=two, reason="x")
    with pytest.raises(CommandError, match="class on each split"):
        bank.recategorize_line(conn, firm_id, b, actor, pos, splits=two, class_="Main", reason="x")
    with pytest.raises(CommandError, match="no account"):
        bank.recategorize_line(conn, firm_id, b, actor, pos, account="No Such Account", reason="x")
    with pytest.raises(CommandError, match="no bank line"):
        bank.recategorize_line(conn, firm_id, b, actor, "not-a-line", account="Office", reason="x")
    before = state(conn, pos)
    # an entry voided by hand: the line is not in the books, so there is nothing to recategorize
    cmd.void_entry(conn, firm_id, b, actor, before["entry_id"], "By hand")
    with pytest.raises(CommandError, match="is void"):
        bank.recategorize_line(conn, firm_id, b, actor, pos, account="Software", reason="x")
    assert state(conn, pos) == before


def test_splits_and_back_to_one_category(conn, bk):
    firm_id, b, actor, by = bk
    pos = by["POS PURCHASE"]["id"]
    bank.post_lines(conn, firm_id, b, actor, [{"line_id": pos, "account": "Office", "contact": "Acme Office Supply"}])
    with pytest.raises(CommandError, match="splits add up"):
        bank.recategorize_line(conn, firm_id, b, actor, pos, splits=[{"account": "Office", "amount": "50.00"}], reason="x")
    out = bank.recategorize_line(conn, firm_id, b, actor, pos, contact="Acme Office Supply", reason="Part of it was software", splits=[
        {"account": "Office", "amount": "50.00", "class": "Main"}, {"account": "Software", "amount": "34.17", "memo": "Plug-in"}])
    new = queries.get_entry(conn, firm_id, b, out["entry_id"])
    assert [(x["account"], x["amount_cents"], x["class"], x["description"]) for x in new["lines"]] == [
        ("Checking", -8_417, None, by["POS PURCHASE"]["description"]),
        ("Office", 5_000, "Main", by["POS PURCHASE"]["description"]), ("Software", 3_417, None, "Plug-in")]
    assert new["contact"] == "Acme Office Supply" and all(x["contact"] == "Acme Office Supply" for x in new["lines"][1:])
    t = tb(conn, firm_id, b)
    assert (t["Office"], t["Software"]) == (5_000, 3_417)
    coding = bank.line_coding(conn, firm_id, b, pos)
    assert coding["account_id"] is None and [(s["amount_cents"], s["memo"]) for s in coding["splits"]] == [(5_000, None), (3_417, "Plug-in")]
    assert coding["splits"][0]["class_id"] and coding["contact_id"] and coding["memo"] is None
    # and back to one category: the payee stays, the classes went with the split lines
    one = bank.recategorize_line(conn, firm_id, b, actor, pos, account="Office", reason="All paper after all")
    new = queries.get_entry(conn, firm_id, b, one["entry_id"])
    assert len(new["lines"]) == 2 and new["contact"] == "Acme Office Supply" and new["lines"][1]["class"] is None
    assert tb(conn, firm_id, b).get("Software", 0) == 0


def test_what_is_left_out_carries_over_and_an_empty_string_clears(conn, bk):
    firm_id, b, actor, by = bk
    pos, desc = by["POS PURCHASE"]["id"], by["POS PURCHASE"]["description"]
    bank.post_lines(conn, firm_id, b, actor, [{"line_id": pos, "account": "Office", "contact": "Acme Office Supply", "class": "Main",
                                               "memo": "Paper"}])

    def now(**change):
        out = bank.recategorize_line(conn, firm_id, b, actor, pos, reason="Made up", **change)
        e = queries.get_entry(conn, firm_id, b, out["entry_id"])
        return e, [(x["account"], x["amount_cents"], x["class"], x["contact"], x["description"]) for x in e["lines"][1:]]

    e, rest = now(account="Software")                               # "move this to Software" keeps payee, class and memo
    assert (e["contact"], e["memo"]) == ("Acme Office Supply", "Paper")
    assert rest == [("Software", 8_417, "Main", "Acme Office Supply", "Paper")]
    e, rest = now(contact="")                                       # an empty string clears, the rest stays
    assert (e["contact"], e["memo"]) == (None, "Paper") and rest == [("Software", 8_417, "Main", None, "Paper")]
    e, rest = now(contact="Valley Power Co", class_="", memo="")    # no memo: the bank's description again
    assert (e["contact"], e["memo"]) == ("Valley Power Co", desc) and rest == [("Software", 8_417, None, "Valley Power Co", desc)]
    e, rest = now(memo="Design software", class_="Main")            # only these two: category and payee stay
    assert (e["contact"], e["memo"]) == ("Valley Power Co", "Design software")
    assert rest == [("Software", 8_417, "Main", "Valley Power Co", "Design software")]

    e, rest = now(splits=[{"account": "Office", "amount": "50.00", "class": "Main"}, {"account": "Software", "amount": "34.17", "memo": "Plug-in"}])
    assert (e["contact"], e["memo"]) == ("Valley Power Co", "Design software")      # payee and memo carry onto the split
    assert rest == [("Office", 5_000, "Main", "Valley Power Co", "Design software"), ("Software", 3_417, None, "Valley Power Co", "Plug-in")]
    e, rest = now(contact="Acme Office Supply")                     # only the payee: the split stays line for line
    assert e["contact"] == "Acme Office Supply"
    assert rest == [("Office", 5_000, "Main", "Acme Office Supply", "Design software"), ("Software", 3_417, None, "Acme Office Supply", "Plug-in")]
    with pytest.raises(CommandError, match="Nothing would change"):
        now(contact="Acme Office Supply", memo="Design software")
    e, rest = now(account="Office")                                 # one category replaces the split
    assert rest == [("Office", 8_417, None, "Acme Office Supply", "Design software")]
    assert tb(conn, firm_id, b)["Office"] == 8_417 and tb(conn, firm_id, b).get("Software", 0) == 0


def test_refused_while_another_bank_line_is_matched_to_the_entry(conn, bk):
    firm_id, b, actor, by = bk
    pos = by["POS PURCHASE"]["id"]
    out = bank.post_lines(conn, firm_id, b, actor, [{"line_id": pos, "account": "Savings"}])[0]        # a transfer to savings
    other = bank.import_lines(conn, firm_id, b, actor, "1020", [{"date": "2026-01-08", "amount": "84.17", "description": "TRANSFER IN"}],
                              source="savings.pdf")
    assert other["added"] == 1
    sav = next(x for x in bank.list_lines(conn, firm_id, b) if x["description"] == "TRANSFER IN")["id"]
    side = queries.get_entry(conn, firm_id, b, out["entry_id"])["lines"][1]["line_id"]
    assert bank.match_line(conn, firm_id, b, actor, sav, side)["matched"]
    before = state(conn, pos)
    with pytest.raises(CommandError, match="Another bank line is matched"):
        bank.recategorize_line(conn, firm_id, b, actor, pos, account="Office", reason="x")
    assert "Another bank line" in bank.line_coding(conn, firm_id, b, pos)["why_not"]
    assert state(conn, pos) == before and state(conn, sav)["entry_id"] == out["entry_id"]
    bank.undo_line(conn, firm_id, b, actor, sav, "To fix the other side")
    assert bank.recategorize_line(conn, firm_id, b, actor, pos, account="Office", reason="Not a transfer")["recategorized"]


def test_closed_period_refused(conn, bk):
    firm_id, b, actor, by = bk
    pos, feb = by["POS PURCHASE"]["id"], next(x for x in by.values() if str(x["txn_date"]) == "2026-02-03")["id"]
    bank.post_lines(conn, firm_id, b, actor, [{"line_id": pos, "account": "Office"}, {"line_id": feb, "account": "Office"}])
    cmd.close_books(conn, firm_id, b, actor, "2026-01-31")
    before = state(conn, pos)
    with pytest.raises(CommandError, match="closed through 2026-01-31"):
        bank.recategorize_line(conn, firm_id, b, actor, pos, account="Software", reason="x")
    coding = bank.line_coding(conn, firm_id, b, pos)
    assert not coding["can_recategorize"] and "closed through" in coding["why_not"]
    assert state(conn, pos) == before and audit.one(conn, "select voided_at from entry where id = %s", (before["entry_id"],))["voided_at"] is None
    # February is open
    assert bank.recategorize_line(conn, firm_id, b, actor, feb, account="Utilities", contact="Valley Power Co", reason="Power bill")["recategorized"]


def test_cleared_in_a_reconciliation_refused(conn, bk):
    firm_id, b, actor, by = bk
    pos, dep = by["POS PURCHASE"]["id"], by["DEPOSIT MOBI"]["id"]
    bank.post_lines(conn, firm_id, b, actor, [{"line_id": by["CHECK 1001"]["id"]}, {"line_id": pos, "account": "Office"},
                                               {"line_id": dep, "account": "Revenue"},
                                               {"line_id": by["ACH DEBIT VA"]["id"], "account": "Utilities"}])
    recon.set_baseline(conn, firm_id, b, actor, "1010", "2025-12-31", "1000.00")
    s = recon.start(conn, firm_id, b, actor, "1010", "2026-01-31", "1403.43")
    assert s["difference_cents"] == 0
    before = state(conn, pos)
    for _ in range(2):          # while the reconciliation is under way, and once it is finished
        with pytest.raises(CommandError, match="cleared in a reconciliation"):
            bank.recategorize_line(conn, firm_id, b, actor, pos, account="Software", reason="x")
        assert "cleared in a reconciliation" in bank.line_coding(conn, firm_id, b, pos)["why_not"]
        if _ == 0:
            recon.finish(conn, firm_id, b, actor, "1010")
    assert state(conn, pos) == before
    recon.undo(conn, firm_id, b, actor, "1010", "To fix a category")
    assert bank.recategorize_line(conn, firm_id, b, actor, pos, account="Software", reason="Subscription")["recategorized"]


def test_undo_after_recategorize(conn, bk):
    firm_id, b, actor, by = bk
    pos = by["POS PURCHASE"]["id"]
    first = bank.post_lines(conn, firm_id, b, actor, [{"line_id": pos, "account": "Office"}])[0]
    out = bank.recategorize_line(conn, firm_id, b, actor, pos, account="Software", reason="Subscription")
    bank.undo_line(conn, firm_id, b, actor, pos, "Not the clinic's at all")
    assert state(conn, pos) == {"status": "new", "entry_id": None, "line_id": None}
    assert all(audit.one(conn, "select voided_at from entry where id = %s", (i,))["voided_at"] for i in (first["entry_id"], out["entry_id"]))
    t = tb(conn, firm_id, b)
    assert t.get("Software", 0) == 0 and t.get("Office", 0) == 0 and t["Checking"] == 100_000 - 50_000
    # free again: it can be added, and then recategorized, once more
    again = bank.post_lines(conn, firm_id, b, actor, [{"line_id": pos, "account": "Office"}])[0]
    assert again["posted"] and bank.recategorize_line(conn, firm_id, b, actor, pos, account="Software", reason="x")["recategorized"]
