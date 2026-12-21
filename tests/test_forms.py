"""Expense, check, deposit and transfer as their forms give them (ledger/forms.py): the lines and signs each builds,
what is refused, a correction, and an entry read back in its form's shape. Made-up data."""
import psycopg
import pytest

from ledger import commands as cmd, forms, queries, reports
from ledger.errors import CommandError


@pytest.fixture
def bk(conn, books):
    firm_id, b, actor = books
    cmd.add_contact(conn, firm_id, b, actor, "Molar Supply Co", "vendor")
    cmd.add_contact(conn, firm_id, b, actor, "Sam Example", "customer")
    cmd.add_class(conn, firm_id, b, actor, "Front Office")
    return firm_id, b, actor


def post(conn, bk, kind, date="2026-04-02", **form):
    firm_id, b, actor = bk
    out = forms.post_transaction(conn, firm_id, b, actor, kind, date, via="test", **form)
    return queries.get_entry(conn, firm_id, b, out["entry_id"])


def signed(e):
    return [(x["account"].split(":")[-1], x["amount_cents"]) for x in e["lines"]]


def balances(conn, bk):
    firm_id, b, _ = bk
    return {r["account"].split(":")[-1]: r["debit_cents"] - r["credit_cents"] for r in reports.trial_balance(conn, firm_id, b, "2026-12-31")["rows"]}


def test_an_expense_paid_by_card_credits_the_card(conn, bk):
    firm_id, b, _ = bk
    e = post(conn, bk, "expense", account="2100", contact="Molar Supply Co", doc_number="R-88", memo="Made up card slip", lines=[
        {"account": "6100", "amount": "120.00", "description": "gloves", "class": "Front Office"},
        {"account": "6510", "amount": "30.50", "description": "", "class": ""},
        {"account": "", "amount": "", "description": "", "class": ""}])          # an empty grid row is skipped
    assert signed(e) == [("Card", -15_050), ("Supplies", 12_000), ("Wages", 3_050)]
    assert (e["kind"], e["contact"], e["doc_number"], e["memo"]) == ("expense", "Molar Supply Co", "R-88", "Made up card slip")
    assert e["history"][0]["via"] == "test"                                      # post_entry wrote the audit row
    card, gloves, wages = e["lines"]
    assert (gloves["description"], gloves["class"], gloves["contact"]) == ("gloves", "Front Office", "Molar Supply Co")
    assert (wages["description"], wages["class"], wages["contact"]) == (None, None, "Molar Supply Co") and card["contact"] is None
    t = balances(conn, bk)
    assert (t["Card"], t["Supplies"], t["Wages"]) == (-15_050, 12_000, 3_050)   # the card owes more, expenses are up
    assert forms.shape(conn, e) == {"kind": "expense", "account_id": card["account_id"], "contact": "Molar Supply Co", "lines": [
        {"account_id": gloves["account_id"], "amount_cents": 12_000, "description": "gloves", "class": "Front Office"},
        {"account_id": wages["account_id"], "amount_cents": 3_050, "description": None, "class": None}]}


def test_a_negative_line_turns_round_and_a_refund_puts_money_back(conn, bk):
    e = post(conn, bk, "expense", account="Checking", lines=[{"account": "6100", "amount": "200.00"},
                                                             {"account": "6100", "amount": "-45.25", "description": "returned box"}])
    assert signed(e) == [("Checking", -15_475), ("Supplies", 20_000), ("Supplies", -4_525)]
    assert e["contact"] is None and [x["amount_cents"] for x in forms.shape(conn, e)["lines"]] == [20_000, -4_525]
    refund = post(conn, bk, "expense", account="2100", lines=[{"account": "6100", "amount": "-18.00"}])
    assert signed(refund) == [("Card", 1_800), ("Supplies", -1_800)]             # the card owes less
    assert forms.shape(conn, refund)["lines"][0]["amount_cents"] == -1_800


def test_a_check_is_written_on_a_bank_account(conn, bk):
    firm_id, b, actor = bk
    e = post(conn, bk, "check", account="1000", contact="Molar Supply Co", doc_number="1042", lines=[{"account": "6100", "amount": "75.00"}])
    assert signed(e) == [("Checking", -7_500), ("Supplies", 7_500)] and (e["kind"], e["doc_number"]) == ("check", "1042")
    for account, said in (("2100", "A check is paid from a bank account. Card is a Credit Card account."),
                          ("6100", "A check is paid from a bank account. Supplies is an Expense account.")):
        with pytest.raises(CommandError) as err:
            post(conn, bk, "check", account=account, lines=[{"account": "6100", "amount": "75.00"}])
        assert str(err.value) == said
    with pytest.raises(CommandError, match="paid from a bank or credit card account"):
        post(conn, bk, "expense", account="2500", lines=[{"account": "6100", "amount": "75.00"}])
    with pytest.raises(CommandError, match="A deposit goes into a bank account. Card is a Credit Card account."):
        post(conn, bk, "deposit", account="2100", lines=[{"account": "4000", "amount": "75.00"}])


def test_a_deposit_with_a_name_on_each_line(conn, bk):
    lines = [{"contact": "Sam Example", "account": "4000", "amount": "900.00", "description": "cleaning", "class": "Front Office"},
             {"contact": "Sam Example", "account": "7000", "amount": "1.25"},
             {"contact": "", "account": "6100", "amount": "-20.00", "description": "less a fee"}]
    e = post(conn, bk, "deposit", account="1000", memo="Made up deposit", lines=lines)
    assert signed(e) == [("Checking", 88_125), ("Patient Revenue", -90_000), ("Interest Income", -125), ("Supplies", 2_000)]
    assert e["kind"] == "deposit" and e["contact"] == "Sam Example"             # the one name on the slip
    bank, income, interest, fee = e["lines"]
    assert (income["contact"], income["class"], income["description"]) == ("Sam Example", "Front Office", "cleaning")
    assert bank["contact"] is None and fee["contact"] is None
    form = forms.shape(conn, e)
    assert form["kind"] == "deposit" and form["account_id"] == bank["account_id"] and "contact" in form
    assert [(x["amount_cents"], x["contact"]) for x in form["lines"]] == [(90_000, "Sam Example"), (125, "Sam Example"), (-2_000, None)]
    two = post(conn, bk, "deposit", account="1000", lines=[lines[0], {"contact": "Molar Supply Co", "account": "6100", "amount": "10.00"}])
    assert two["contact"] is None                                               # two names: the entry itself carries none
    assert [x["contact"] for x in two["lines"]] == [None, "Sam Example", "Molar Supply Co"]
    assert post(conn, bk, "deposit", account="1000", contact="Molar Supply Co", lines=[{"account": "4000", "amount": "5.00"}])["contact"] is None


def test_a_transfer_between_bank_card_and_loan(conn, bk):
    pay_card = post(conn, bk, "transfer", from_account="1000", to_account="2100", amount="250.00", memo="Made up card payoff")
    assert signed(pay_card) == [("Checking", -25_000), ("Card", 25_000)]         # cash down, the card owes less
    assert (pay_card["kind"], pay_card["memo"], pay_card["contact"]) == ("transfer", "Made up card payoff", None)
    assert forms.shape(conn, pay_card) == {"kind": "transfer", "from_account_id": pay_card["lines"][0]["account_id"],
                                           "to_account_id": pay_card["lines"][1]["account_id"], "amount_cents": 25_000}
    advance = post(conn, bk, "transfer", from_account="Card", to_account="Checking", amount="40")
    assert signed(advance) == [("Card", -4_000), ("Checking", 4_000)]            # a cash advance: the card owes more
    loan = post(conn, bk, "transfer", from_account="2500", to_account="1000", amount="1,000.00")
    assert signed(loan) == [("Loan", -100_000), ("Checking", 100_000)]           # loan proceeds: the loan and the cash both up
    pay_loan = post(conn, bk, "transfer", from_account="1000", to_account="2500", amount="300.00")
    assert signed(pay_loan) == [("Checking", -30_000), ("Loan", 30_000)]
    t = balances(conn, bk)
    assert (t["Checking"], t["Card"], t["Loan"]) == (-25_000 + 4_000 + 100_000 - 30_000, 25_000 - 4_000, -100_000 + 30_000)

    for change, said in (({"to_account": "1000"}, "two different accounts"), ({"to_account": "Checking"}, "two different accounts"),
                         ({"to_account": "6100"}, "Supplies is an Expense account"), ({"from_account": "4000"}, "Patient Revenue is an Income account"),
                         ({"amount": "0"}, "above zero"), ({"amount": "-5.00"}, "above zero"), ({"amount": "abc"}, "not a number"),
                         ({"amount": ""}, "amount is needed"), ({"to_account": None}, "to_account is needed")):
        with pytest.raises(CommandError, match=said):
            post(conn, bk, "transfer", **{"from_account": "1000", "to_account": "2100", "amount": "250.00", **change})


def test_what_is_refused(conn, bk):
    firm_id, b, actor = bk
    good = {"account": "2100", "contact": "Molar Supply Co", "lines": [{"account": "6100", "amount": "5.00"}]}
    for kind, change, said in (
            ("expense", {"lines": []}, "at least one line"),
            ("expense", {"lines": [{"account": "", "amount": ""}]}, "at least one line"),
            ("expense", {"lines": None}, "lines must be a list"),
            ("expense", {"lines": "6100"}, "lines must be a list"),
            ("expense", {"lines": [{"amount": "5.00"}]}, "Line 1 needs an account"),
            ("expense", {"lines": [{"account": "6100"}]}, "Line 1 needs an amount"),
            ("expense", {"lines": [{"account": "6100", "amount": 5}]}, "dollars in a string"),
            ("expense", {"lines": [{"account": "6100", "amount": "1.005"}]}, "more than two decimals"),
            ("expense", {"lines": [{"account": "6100", "amount": "5.00"}, {"account": "6510", "amount": "-5.00"}]}, "add up to zero"),
            ("expense", {"lines": [{"account": "9999", "amount": "5.00"}]}, "no account"),
            ("expense", {"contact": "Nobody Known"}, "no contact"),
            ("expense", {"account": ""}, "account is needed"),
            ("expense", {"date": ""}, "date is needed"),
            ("payroll", {}, "kind is one of")):
        with pytest.raises(CommandError, match=said):
            post(conn, bk, kind, **{**good, **change})
    cmd.close_books(conn, firm_id, b, actor, "2026-04-30")
    with pytest.raises(CommandError, match="closed through"):
        post(conn, bk, "expense", **good)
    assert queries.find_entries(conn, firm_id, b, limit=500) == []


def test_a_dry_run_saves_nothing(conn, bk):
    firm_id, b, actor = bk
    with conn.transaction() as tx:      # the dry run the tool server and the web run: in full, then rolled back
        out = forms.post_transaction(conn, firm_id, b, actor, "check", "2026-04-04", account="1000", doc_number="1042",
                                     lines=[{"account": "6100", "amount": "75.00"}])
        raise psycopg.Rollback(tx)
    assert out["kind"] == "check" and [x["amount_cents"] for x in out["lines"]] == [-7_500, 7_500]
    assert queries.find_entries(conn, firm_id, b, limit=500) == []


def test_replaces_corrects_an_entry(conn, bk):
    firm_id, b, actor = bk
    old = post(conn, bk, "expense", account="2100", contact="Molar Supply Co", lines=[{"account": "6100", "amount": "120.00"}])
    fixed = {"account": "1000", "contact": "Molar Supply Co", "lines": [{"account": "6100", "amount": "99.00", "description": "gloves, fewer"}],
             "replaces": old["id"]}
    with pytest.raises(CommandError, match="reason is needed"):
        post(conn, bk, "expense", **fixed)
    new = post(conn, bk, "expense", reason="Made up: paid from checking", **fixed)
    was = queries.get_entry(conn, firm_id, b, old["id"])
    assert was["voided_at"] and was["void_reason"] == "Made up: paid from checking"
    assert new["replaces_id"] == old["id"] and signed(new) == [("Checking", -9_900), ("Supplies", 9_900)]
    assert [h["action"] for h in was["history"]] == ["post", "void"]              # both writes left their audit rows
    with pytest.raises(CommandError, match="already void"):
        post(conn, bk, "expense", reason="Again", **fixed)
    with pytest.raises(CommandError, match="no entry"):
        post(conn, bk, "expense", reason="x", **{**fixed, "replaces": "424242"})
    # by its number, and as another kind: the corrected entry takes that kind
    check = post(conn, bk, "check", reason="It was a check", doc_number="1043", **{**fixed, "replaces": str(new["number"])})
    assert check["kind"] == "check" and check["replaces_id"] == new["id"]
    assert len(queries.find_entries(conn, firm_id, b, limit=500)) == 1


def test_shape_of_entries_made_elsewhere(conn, bk):
    firm_id, b, actor = bk

    def shape(kind, lines, contact=None):
        out = cmd.post_entry(conn, firm_id, b, actor, "2026-05-01", [{"account": a, side: amt, **more} for a, side, amt, *rest in lines
                                                                     for more in [rest[0] if rest else {}]], kind=kind, contact=contact)
        return forms.shape(conn, queries.get_entry(conn, firm_id, b, out["entry_id"]))

    assert shape("journal", [("6100", "debit", "5.00"), ("1000", "credit", "5.00")]) is None
    assert shape("payroll", [("6510", "debit", "5.00"), ("1000", "credit", "5.00")]) is None
    f = shape("check", [("6510", "debit", "1500.00"), ("6100", "debit", "300.00"), ("1000", "credit", "1800.00")])   # bank side last
    assert f["kind"] == "check" and [x["amount_cents"] for x in f["lines"]] == [150_000, 30_000]
    assert shape("check", [("6100", "debit", "5.00"), ("2100", "credit", "5.00")]) is None        # a check with no bank side
    assert shape("expense", [("6100", "debit", "5.00"), ("3000", "credit", "5.00")]) is None
    f = shape("deposit", [("1000", "debit", "40.00"), ("4000", "credit", "40.00")])
    assert f["kind"] == "deposit" and f["lines"][0]["amount_cents"] == 4_000
    assert shape("transfer", [("1000", "debit", "5.00"), ("4000", "credit", "5.00")]) is None      # not two balance sheet accounts
    assert shape("transfer", [("2100", "debit", "5.00"), ("1000", "credit", "3.00"), ("2500", "credit", "2.00")]) is None
    f = shape("transfer", [("2100", "debit", "5.00"), ("1000", "credit", "5.00")])                 # either order
    names = {a["id"]: a["name"] for a in queries.find_accounts(conn, firm_id, b)}
    assert f["amount_cents"] == 500 and (names[f["from_account_id"]], names[f["to_account_id"]]) == ("Checking", "Card")
    # an expense with a line under another name than the payee does not fit: the form would put the payee on it
    billed = [("1000", "credit", "5.00"), ("6100", "debit", "5.00", {"contact": "Sam Example"})]
    assert shape("expense", billed, contact="Molar Supply Co") is None
    assert shape("expense", [billed[0], ("6100", "debit", "5.00", {"contact": "Molar Supply Co"})], contact="Molar Supply Co")["contact"] == "Molar Supply Co"
    assert shape("expense", [billed[0], ("6100", "debit", "5.00")], contact="Molar Supply Co")["kind"] == "expense"


# ---- credit card credit and credit card payment

def test_a_card_credit_debits_the_card_and_is_kept_as_an_expense(conn, bk):
    e = post(conn, bk, "card_credit", account="2100", contact="Molar Supply Co", doc_number="CR-7", memo="Made up return", lines=[
        {"account": "6100", "amount": "45.25", "description": "returned box", "class": "Front Office"}, {"account": "6510", "amount": "4.75"}])
    assert signed(e) == [("Card", 5_000), ("Supplies", -4_525), ("Wages", -475)]      # the card owes less, the expenses are down
    assert (e["kind"], e["contact"], e["doc_number"], e["memo"]) == ("expense", "Molar Supply Co", "CR-7", "Made up return")
    assert e["history"][0]["via"] == "test"
    assert balances(conn, bk)["Card"] == 5_000
    f = forms.shape(conn, e)                                                           # it reads back as an expense with the signs turned
    assert f["kind"] == "expense" and [x["amount_cents"] for x in f["lines"]] == [-4_525, -475]
    with pytest.raises(CommandError, match="goes on a credit card account"):
        post(conn, bk, "card_credit", account="1000", lines=[{"account": "6100", "amount": "5.00"}])
    with pytest.raises(CommandError, match="add up to zero"):
        post(conn, bk, "card_credit", account="2100", lines=[{"account": "6100", "amount": "5.00"}, {"account": "6510", "amount": "-5.00"}])


def test_a_card_payment_credits_the_bank_and_debits_the_card(conn, bk):
    e = post(conn, bk, "card_payment", from_account="1000", to_account="2100", amount="842.17", contact="Molar Supply Co", memo="Made up card payment")
    assert signed(e) == [("Checking", -84_217), ("Card", 84_217)]
    assert (e["kind"], e["contact"], e["memo"]) == ("card_payment", "Molar Supply Co", "Made up card payment")
    bank, card = e["lines"]
    assert forms.shape(conn, e) == {"kind": "card_payment", "from_account_id": bank["account_id"], "to_account_id": card["account_id"],
                                    "amount_cents": 84_217, "contact": "Molar Supply Co"}
    plain = post(conn, bk, "card_payment", from_account="Checking", to_account="Card", amount="10.00")      # no payee is fine
    assert plain["contact"] is None and forms.shape(conn, plain)["contact"] is None
    for change, said in (({"from_account": "2100"}, "paid from a bank account"), ({"to_account": "1000"}, "pays down a credit card account"),
                         ({"amount": "0"}, "above zero"), ({"amount": "-5.00"}, "above zero"), ({"amount": None}, "amount is needed"),
                         ({"to_account": None}, "to_account is needed"), ({"contact": "Nobody Known"}, "no contact")):
        with pytest.raises(CommandError, match=said):
            post(conn, bk, "card_payment", **{"from_account": "1000", "to_account": "2100", "amount": "5.00", **change})


def test_a_card_payment_made_elsewhere_and_a_correction(conn, bk):
    firm_id, b, actor = bk
    out = cmd.post_entry(conn, firm_id, b, actor, "2026-05-01", [{"account": "2100", "debit": "5.00"}, {"account": "2500", "credit": "5.00"}], kind="card_payment")
    assert forms.shape(conn, queries.get_entry(conn, firm_id, b, out["entry_id"])) is None          # not paid from a bank account
    old = post(conn, bk, "card_payment", from_account="1000", to_account="2100", amount="100.00")
    before = len(queries.find_entries(conn, firm_id, b, limit=500, include_void=True))
    with conn.transaction() as tx:      # the dry run: in full, then rolled back
        dry = forms.post_transaction(conn, firm_id, b, actor, "card_payment", "2026-04-03", from_account="1000", to_account="2100", amount="120.00",
                                     replaces=old["id"], reason="Made up: wrong amount")
        raise psycopg.Rollback(tx)
    assert dry["kind"] == "card_payment" and len(queries.find_entries(conn, firm_id, b, limit=500, include_void=True)) == before
    assert not queries.get_entry(conn, firm_id, b, old["id"])["voided_at"]
    new = forms.post_transaction(conn, firm_id, b, actor, "card_payment", "2026-04-03", from_account="1000", to_account="2100", amount="120.00",
                                 replaces=old["id"], reason="Made up: wrong amount")
    new = queries.get_entry(conn, firm_id, b, new["entry_id"])
    assert new["replaces_id"] == old["id"] and signed(new) == [("Checking", -12_000), ("Card", 12_000)]
    assert queries.get_entry(conn, firm_id, b, old["id"])["voided_at"]


def test_next_entry_number(conn, bk):
    firm_id, b, _ = bk
    n = queries.next_entry_number(conn, firm_id, b)
    e = post(conn, bk, "transfer", from_account="1000", to_account="2100", amount="1.00")
    assert e["number"] == n and queries.next_entry_number(conn, firm_id, b) == n + 1
