"""A transfer seen on both of its accounts is booked once: the first side posts, the other side matches."""
import pytest

from ledger import audit, bank, commands as cmd
from ledger.errors import CommandError


@pytest.fixture
def bk(conn, firm):
    firm_id, actor = firm
    b = cmd.create_book(conn, firm_id, actor, "Transfer Test Clinic")
    for name, typ, num in [("Checking", "Bank", "1010"), ("Savings", "Bank", "1020"), ("Card", "Credit Card", "2100"),
                           ("Office", "Expense", "6100")]:
        cmd.add_account(conn, firm_id, b, actor, name, typ, number=num)
    return firm_id, b, actor


def line(conn, bk, account, day, amount, text):
    """Import one bank line and give back its id."""
    firm_id, b, actor = bk
    before = {x["id"] for x in bank.list_lines(conn, firm_id, b)}
    bank.import_lines(conn, firm_id, b, actor, account, [{"date": day, "amount": amount, "description": text}], source=text)
    return next(x["id"] for x in bank.list_lines(conn, firm_id, b) if x["id"] not in before)


def balances(conn, b):
    return dict(conn.execute("select a.name, sum(l.amount_cents)::bigint from line l join entry e on e.id = l.entry_id and e.voided_at is null "
                             "join account a on a.id = l.account_id where e.book_id = %s group by a.name", (b,)).fetchall())


def suggestion(conn, line_id):
    return audit.one(conn, "select suggestion from bank_line where id = %s", (line_id,))["suggestion"]


@pytest.fixture
def both(conn, bk):
    """Both sides open at once: $300 from checking to savings."""
    return (line(conn, bk, "Checking", "2026-02-01", "-300.00", "TRANSFER TO SAVINGS"),
            line(conn, bk, "Savings", "2026-02-02", "300.00", "TRANSFER FROM CHECKING"))


def test_rules_on_both_sides_post_one_transfer(conn, bk, both):
    firm_id, b, actor = bk
    bank.add_rule(conn, firm_id, b, actor, "TRANSFER TO SAVINGS", "Savings")
    bank.add_rule(conn, firm_id, b, actor, "TRANSFER FROM CHECKING", "Checking")
    assert bank.post_suggested(conn, firm_id, b, actor) == {"posted": 1, "matched": 1, "left_for_review": 0}
    assert balances(conn, b) == {"Checking": -30_000, "Savings": 30_000}


@pytest.mark.parametrize("first", [0, 1])
def test_other_side_is_matched_even_when_an_account_is_given(conn, bk, both, first):
    firm_id, b, actor = bk
    names = ["Savings", "Checking"]      # the account on the other side of each line
    a = bank.post_lines(conn, firm_id, b, actor, [{"line_id": both[first], "account": names[first]}])[0]
    r = bank.post_lines(conn, firm_id, b, actor, [{"line_id": both[1 - first], "account": names[1 - first]}])[0]
    assert r["matched"] and r["transfer_in_books"] and r["entry_id"] == a["entry_id"]
    assert balances(conn, b) == {"Checking": -30_000, "Savings": 30_000}


def test_other_side_is_suggested_as_a_match_at_once(conn, bk, both):
    firm_id, b, actor = bk
    r = bank.post_lines(conn, firm_id, b, actor, [{"line_id": both[0], "account": "Savings"}])[0]
    s = suggestion(conn, both[1])
    assert s["kind"] == "match" and s["entry_id"] == str(r["entry_id"])


def test_two_equal_transfers_are_both_booked(conn, bk, both):
    firm_id, b, actor = bk
    more = (line(conn, bk, "Checking", "2026-02-03", "-300.00", "SECOND TO SAVINGS"),
            line(conn, bk, "Savings", "2026-02-03", "300.00", "SECOND FROM CHECKING"))
    out = bank.post_lines(conn, firm_id, b, actor, [{"line_id": i, "account": n} for i, n in
                                                   [(both[0], "Savings"), (more[0], "Savings"), (both[1], "Checking"), (more[1], "Checking")]])
    assert [bool(r.get("posted")) for r in out] == [True, True, False, False]
    assert len({r["entry_id"] for r in out}) == 2
    assert balances(conn, b) == {"Checking": -60_000, "Savings": 60_000}


def test_card_payment_is_booked_once(conn, bk):
    firm_id, b, actor = bk
    paid = line(conn, bk, "Checking", "2026-03-05", "-120.00", "CARD AUTOPAY")
    got = line(conn, bk, "Card", "2026-03-06", "120.00", "PAYMENT THANK YOU")
    out = bank.post_lines(conn, firm_id, b, actor, [{"line_id": got, "account": "Checking"}, {"line_id": paid, "account": "Card"}])
    assert out[0]["posted"] and out[1]["matched"]
    assert balances(conn, b) == {"Checking": -12_000, "Card": 12_000}


def test_what_is_not_the_other_side_still_posts(conn, bk, both):
    """Another category, or a transfer too far away in time, is its own entry."""
    firm_id, b, actor = bk
    bank.post_lines(conn, firm_id, b, actor, [{"line_id": both[0], "account": "Savings"}])
    late = line(conn, bk, "Savings", "2026-02-20", "300.00", "LATER TRANSFER")
    assert bank.post_lines(conn, firm_id, b, actor, [{"line_id": late, "account": "Checking"}])[0]["posted"]
    assert bank.post_lines(conn, firm_id, b, actor, [{"line_id": both[1], "account": "Office"}])[0]["posted"]


def test_recategorizing_into_a_booked_transfer_is_refused(conn, bk, both):
    firm_id, b, actor = bk
    bank.post_lines(conn, firm_id, b, actor, [{"line_id": both[0], "account": "Office"}, {"line_id": both[1], "account": "Checking"}])
    with pytest.raises(CommandError, match="already books this transfer"):
        bank.recategorize_line(conn, firm_id, b, actor, both[0], account="Savings", reason="It was a transfer")


# ---- a suggestion never points at a void entry

def test_undoing_a_transfer_clears_the_match_it_gave_the_other_side(conn, bk, both):
    firm_id, b, actor = bk
    bank.post_lines(conn, firm_id, b, actor, [{"line_id": both[0], "account": "Savings"}])
    assert suggestion(conn, both[1])["kind"] == "match"
    bank.undo_line(conn, firm_id, b, actor, both[0], "Wrong account")
    assert suggestion(conn, both[1]) is None
    # both sides matched up, then undone one after the other
    r = bank.post_lines(conn, firm_id, b, actor, [{"line_id": both[0], "account": "Savings"}])
    bank.match_line(conn, firm_id, b, actor, both[1])
    bank.undo_line(conn, firm_id, b, actor, both[1], "Start over")
    assert suggestion(conn, both[1])["entry_id"] == str(r[0]["entry_id"])                # that entry still stands
    bank.undo_line(conn, firm_id, b, actor, both[0], "Start over")
    assert suggestion(conn, both[1]) is None and balances(conn, b) == {}


def test_voiding_the_entry_itself_falls_back_to_the_rule(conn, bk, both):
    firm_id, b, actor = bk
    bank.add_rule(conn, firm_id, b, actor, "TRANSFER FROM CHECKING", "Checking")
    r = bank.post_lines(conn, firm_id, b, actor, [{"line_id": both[0], "account": "Savings"}])[0]
    assert suggestion(conn, both[1])["kind"] == "match"
    cmd.void_entry(conn, firm_id, b, actor, r["entry_id"], "Entered by mistake")
    s = suggestion(conn, both[1])
    assert (s["kind"], s["by"]) == ("post", "rule")


def test_editing_the_entry_moves_the_match_to_the_new_one_or_drops_it(conn, bk, both):
    firm_id, b, actor = bk
    r = bank.post_lines(conn, firm_id, b, actor, [{"line_id": both[0], "account": "Savings"}])[0]
    edit = lambda entry, to: cmd.replace_entry(conn, firm_id, b, actor, entry, "2026-02-01", [
        {"account": "Checking", "credit": "300.00"}, {"account": to, "debit": "300.00"}], reason="Corrected")
    new = edit(r["entry_id"], "Savings")
    assert suggestion(conn, both[1])["entry_id"] == str(new["entry_id"])
    edit(new["entry_id"], "Office")
    assert suggestion(conn, both[1]) is None


def test_a_line_undone_later_does_not_bring_back_a_void_match(conn, bk, both):
    """Its match suggestion was passed over for a category, and the entry it named was voided meanwhile."""
    firm_id, b, actor = bk
    r = bank.post_lines(conn, firm_id, b, actor, [{"line_id": both[0], "account": "Savings"}])[0]
    bank.post_lines(conn, firm_id, b, actor, [{"line_id": both[1], "account": "Office"}])
    cmd.void_entry(conn, firm_id, b, actor, r["entry_id"], "Entered by mistake")
    bank.undo_line(conn, firm_id, b, actor, both[1], "Wrong category")
    assert suggestion(conn, both[1]) is None


def test_a_persons_suggestion_is_left_alone(conn, bk, both):
    firm_id, b, actor = bk
    bank.set_suggestion(conn, firm_id, b, actor, both[1], "Office", reason="Asked the client")
    r = bank.post_lines(conn, firm_id, b, actor, [{"line_id": both[0], "account": "Savings"}])[0]
    before = suggestion(conn, both[1])
    cmd.void_entry(conn, firm_id, b, actor, r["entry_id"], "Entered by mistake")
    assert suggestion(conn, both[1]) == before and before["kind"] == "post"
