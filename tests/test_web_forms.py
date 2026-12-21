"""The web client's Expense, Check, Deposit and Transfer screens, and adding an account or a payee from a picker,
with made-up data."""
import pytest
from starlette.testclient import TestClient

from ledger import commands as cmd
from ledger.web.app import create_app

BASE = "http://127.0.0.1:8765"


@pytest.fixture
def web(conn, books):
    """(client, book id, write headers) for a fresh firm's book with a payee, a customer and a class."""
    firm_id, b, actor = books
    cmd.add_contact(conn, firm_id, b, actor, "Molar Supply Co", "vendor")
    cmd.add_contact(conn, firm_id, b, actor, "Sam Example", "customer")
    cmd.add_class(conn, firm_id, b, actor, "Front Office")
    name = conn.execute("select name from firm where id = %s", (firm_id,)).fetchone()[0]
    client = TestClient(create_app(conn, firm=name, staff="Web Tester"), base_url=BASE)
    token = client.get("/api/session").json()["token"]
    return client, str(b), {"X-Ledger-Token": token, "Origin": BASE}


def count(client, b, **params):
    return len(client.get(f"/api/books/{b}/entries", params={"limit": 500, **params}).json())


def signed(lines):
    """(account, cents) per line. A dry run names an account by its own name, a saved entry by its full name."""
    return [(x["account"].split(":")[-1], x["amount_cents"]) for x in lines]


def send(web, kind, body, save=False):
    client, b, ok = web
    return client.post(f"/api/books/{b}/forms/{kind}", json={**body, **({"dry_run": False} if save else {})}, headers=ok)


def dry_then_save(web, kind, body):
    """Run the two steps the screen runs; give back the dry run's lines and the saved entry as GET shows it."""
    client, b, _ = web
    before = count(client, b)
    r = send(web, kind, body)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["dry_run"] is True and d["saved"] is False and d["would_return"]["kind"] == kind
    assert count(client, b) == before                                  # the dry run saved nothing
    r = send(web, kind, body, save=True)
    assert r.status_code == 200 and r.json()["saved"] is True, r.text
    assert count(client, b) == before + 1
    e = client.get(f"/api/books/{b}/entries/{r.json()['result']['number']}").json()
    assert signed(e["lines"]) == signed(d["would_return"]["lines"])
    return d["would_return"]["lines"], e


EXPENSE = {"date": "2026-04-02", "account": "2100", "contact": "Molar Supply Co", "doc_number": "R-88", "memo": "Made up card slip",
           "lines": [{"account": "6100", "amount": "120.00", "description": "gloves", "class": "Front Office"},
                     {"account": "6510", "amount": "30.50", "description": "", "class": ""},
                     {"account": "", "amount": "", "description": "", "class": ""}]}       # an empty grid row is skipped


def test_needs_the_token(web):
    client, b, ok = web
    url = f"/api/books/{b}/forms/expense"
    assert client.post(url, json={**EXPENSE, "dry_run": False}).status_code == 403
    assert client.post(url, json={**EXPENSE, "dry_run": False}, headers={**ok, "Origin": "http://evil.example"}).status_code == 403
    assert count(client, b) == 0


def test_expense_on_a_card(web):
    lines, e = dry_then_save(web, "expense", EXPENSE)
    assert signed(lines) == [("Card", -15_050), ("Supplies", 12_000), ("Wages", 3_050)]     # the card is credited the total
    assert e["kind"] == "expense" and e["contact"] == "Molar Supply Co" and e["doc_number"] == "R-88" and e["memo"] == "Made up card slip"
    assert e["created_by"] == "Web Tester" and e["history"][0]["via"] == "web"
    card, gloves, wages = e["lines"]
    assert (gloves["description"], gloves["class"], gloves["contact"]) == ("gloves", "Front Office", "Molar Supply Co")
    assert (wages["description"], wages["class"], wages["contact"]) == (None, None, "Molar Supply Co")
    assert card["contact"] is None
    assert e["form"] == {"kind": "expense", "account_id": card["account_id"], "contact": "Molar Supply Co", "lines": [
        {"account_id": gloves["account_id"], "amount_cents": 12_000, "description": "gloves", "class": "Front Office"},
        {"account_id": wages["account_id"], "amount_cents": 3_050, "description": None, "class": None}]}


def test_expense_from_the_bank_with_a_negative_line(web):
    body = {"date": "2026-04-03", "account": "Checking", "lines": [{"account": "6100", "amount": "200.00"},
                                                                   {"account": "6100", "amount": "-45.25", "description": "returned box"}]}
    lines, e = dry_then_save(web, "expense", body)
    assert signed(lines) == [("Checking", -15_475), ("Supplies", 20_000), ("Supplies", -4_525)]   # the negative line is a credit
    assert e["contact"] is None and e["total_cents"] == 20_000
    assert [x["amount_cents"] for x in e["form"]["lines"]] == [20_000, -4_525]


def test_a_refund_on_an_expense_puts_money_back(web):
    lines, _ = dry_then_save(web, "expense", {"date": "2026-04-03", "account": "2100", "lines": [{"account": "6100", "amount": "-18.00"}]})
    assert signed(lines) == [("Card", 1_800), ("Supplies", -1_800)]


def test_check_needs_a_bank_account(web):
    client, b, _ = web
    body = {"date": "2026-04-04", "account": "1000", "contact": "Molar Supply Co", "doc_number": "1042",
            "lines": [{"account": "6100", "amount": "75.00", "description": "trays"}]}
    lines, e = dry_then_save(web, "check", body)
    assert signed(lines) == [("Checking", -7_500), ("Supplies", 7_500)]
    assert e["kind"] == "check" and e["doc_number"] == "1042" and e["form"]["kind"] == "check"

    for account, said in (("2100", "A check is paid from a bank account. Card is a Credit Card account."),
                          ("6100", "A check is paid from a bank account. Supplies is an Expense account.")):
        for save in (False, True):
            r = send(web, "check", {**body, "account": account}, save=save)
            assert r.status_code == 400 and r.json()["error"] == said
    r = send(web, "expense", {**body, "account": "2500"})
    assert r.status_code == 400 and "paid from a bank or credit card account" in r.json()["error"]
    assert count(client, b) == 1


def test_deposit(web):
    body = {"date": "2026-04-05", "account": "1000", "memo": "Made up deposit", "lines": [
        {"contact": "Sam Example", "account": "4000", "amount": "900.00", "description": "cleaning", "class": "Front Office"},
        {"contact": "Sam Example", "account": "7000", "amount": "1.25"},
        {"contact": "", "account": "6100", "amount": "-20.00", "description": "less a fee"}]}
    lines, e = dry_then_save(web, "deposit", body)
    assert signed(lines) == [("Checking", 88_125), ("Patient Revenue", -90_000), ("Interest Income", -125), ("Supplies", 2_000)]
    assert e["kind"] == "deposit" and e["contact"] == "Sam Example"          # the one name on the slip
    bank, fee_income, interest, fee = e["lines"]
    assert (fee_income["contact"], fee_income["class"], fee_income["description"]) == ("Sam Example", "Front Office", "cleaning")
    assert bank["contact"] is None and fee["contact"] is None
    form = e["form"]
    assert form["kind"] == "deposit" and form["account_id"] == bank["account_id"]
    assert [(x["amount_cents"], x["contact"]) for x in form["lines"]] == [(90_000, "Sam Example"), (125, "Sam Example"), (-2_000, None)]

    two = {**body, "lines": [body["lines"][0], {"contact": "Molar Supply Co", "account": "6100", "amount": "10.00"}]}
    _, e2 = dry_then_save(web, "deposit", two)
    assert e2["contact"] is None                                             # two names: the entry itself carries none
    r = send(web, "deposit", {**body, "account": "2100"})
    assert r.status_code == 400 and r.json()["error"] == "A deposit goes into a bank account. Card is a Credit Card account."


def test_transfer(web):
    client, b, _ = web
    body = {"date": "2026-04-06", "from_account": "1000", "to_account": "2100", "amount": "250.00", "memo": "Made up card payoff"}
    lines, e = dry_then_save(web, "transfer", body)
    assert signed(lines) == [("Checking", -25_000), ("Card", 25_000)]
    assert e["kind"] == "transfer" and e["memo"] == "Made up card payoff" and e["contact"] is None
    assert e["form"] == {"kind": "transfer", "from_account_id": e["lines"][0]["account_id"], "to_account_id": e["lines"][1]["account_id"],
                         "amount_cents": 25_000}
    lines, _ = dry_then_save(web, "transfer", {**body, "from_account": "2500", "to_account": "3000", "amount": "10"})   # other balance sheet accounts
    assert signed(lines) == [("Loan", -1_000), ("Owner Capital", 1_000)]

    for change, said in (({"to_account": "1000"}, "two different accounts"), ({"to_account": "Checking"}, "two different accounts"),
                         ({"to_account": "6100"}, "Supplies is an Expense account"), ({"from_account": "4000"}, "Patient Revenue is an Income account"),
                         ({"amount": "0"}, "above zero"), ({"amount": "-5.00"}, "above zero"), ({"amount": "abc"}, "not a number"),
                         ({"amount": ""}, "amount is needed"), ({"to_account": ""}, "to_account is needed")):
        for save in (False, True):
            r = send(web, "transfer", {**body, **change}, save=save)
            assert r.status_code == 400 and said in r.json()["error"], (change, r.text)
    assert count(client, b) == 2


def test_refused_forms(web, conn, books):
    client, b, _ = web
    firm_id, book_id, actor = books
    for kind, change, said in (
            ("expense", {"lines": []}, "at least one line"),
            ("expense", {"lines": [{"account": "", "amount": ""}]}, "at least one line"),
            ("expense", {"lines": "6100"}, "lines must be a list"),
            ("expense", {"lines": [{"amount": "5.00"}]}, "Line 1 needs an account"),
            ("expense", {"lines": [{"account": "6100"}]}, "Line 1 needs an amount"),
            ("expense", {"lines": [{"account": "6100", "amount": "1.005"}]}, "more than two decimals"),
            ("expense", {"lines": [{"account": "6100", "amount": "5.00"}, {"account": "6510", "amount": "-5.00"}]}, "add up to zero"),
            ("expense", {"lines": [{"account": "9999", "amount": "5.00"}]}, "no account"),
            ("expense", {"contact": "Nobody Known"}, "no contact"),
            ("expense", {"date": ""}, "date is needed"),
            ("expense", {"account": ""}, "account is needed"),
            ("payroll", {}, "no 'payroll' screen")):
        for save in (False, True):
            r = send(web, kind, {**EXPENSE, **change}, save=save)
            assert r.status_code == 400 and said in r.json()["error"], (kind, change, r.text)
    cmd.close_books(conn, firm_id, book_id, actor, "2026-04-30")
    r = send(web, "expense", EXPENSE, save=True)
    assert r.status_code == 400 and "closed through" in r.json()["error"]
    assert count(client, b) == 0


def test_edit_is_a_replace(web):
    client, b, ok = web
    _, old = dry_then_save(web, "expense", EXPENSE)
    fixed = {**EXPENSE, "account": "1000", "lines": [{"account": "6100", "amount": "99.00", "description": "gloves, fewer"}],
             "replaces": old["id"]}
    r = send(web, "expense", fixed, save=True)
    assert r.status_code == 400 and r.json()["error"] == "reason is needed."
    fixed["reason"] = "Made up: paid from checking, wrong amount"
    r = send(web, "expense", fixed)
    assert r.status_code == 200 and r.json()["dry_run"] is True
    assert signed(r.json()["would_return"]["lines"]) == [("Checking", -9_900), ("Supplies", 9_900)]
    assert client.get(f"/api/books/{b}/entries/{old['id']}").json()["voided_at"] is None          # the dry run voided nothing
    assert count(client, b) == 1

    r = send(web, "expense", fixed, save=True)
    assert r.status_code == 200 and r.json()["saved"] is True, r.text
    new = client.get(f"/api/books/{b}/entries/{r.json()['result']['number']}").json()
    was = client.get(f"/api/books/{b}/entries/{old['id']}").json()
    assert was["voided_at"] and was["void_reason"] == "Made up: paid from checking, wrong amount"
    assert new["replaces_id"] == old["id"] and new["kind"] == "expense" and new["contact"] == "Molar Supply Co"
    assert signed(new["lines"]) == [("Checking", -9_900), ("Supplies", 9_900)]
    assert count(client, b) == 1 and count(client, b, include_void=1) == 2

    r = send(web, "expense", fixed, save=True)                                                   # the old one is void now
    assert r.status_code == 400 and "already void" in r.json()["error"]
    r = send(web, "expense", {**fixed, "replaces": "424242"}, save=True)
    assert r.status_code == 400 and "no entry" in r.json()["error"]
    # by its number, and onto another screen: the corrected entry takes that screen's kind
    r = send(web, "check", {**fixed, "replaces": str(new["number"]), "doc_number": "1043"}, save=True)
    assert r.status_code == 200, r.text
    assert client.get(f"/api/books/{b}/entries/{r.json()['result']['number']}").json()["kind"] == "check"


def test_form_shape_of_entries_made_elsewhere(web, conn, books):
    client, b, _ = web
    firm_id, book_id, actor = books

    def shape(kind, lines):
        out = cmd.post_entry(conn, firm_id, book_id, actor, "2026-05-01", [{"account": a, side: amt} for a, side, amt in lines], kind=kind)
        return client.get(f"/api/books/{b}/entries/{out['number']}").json()["form"]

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
    assert f["amount_cents"] == 500 and f["from_account_id"] != f["to_account_id"]
    names = {a["id"]: a["name"] for a in client.get(f"/api/books/{b}/accounts").json()}
    assert (names[f["from_account_id"]], names[f["to_account_id"]]) == ("Checking", "Card")


# ---- adding an account or a payee from a picker: the calls the "+ Add new" drawers make

def test_add_an_account_from_a_picker(web):
    client, b, ok = web
    url = f"/api/books/{b}/accounts"
    new = {"name": "Lab Fees", "type": "Expense", "number": "6200", "parent": ""}
    r = client.post(url, json=new, headers=ok)                                                    # Review
    assert r.status_code == 200 and r.json()["dry_run"] is True
    assert not [a for a in client.get(url).json() if a["name"] == "Lab Fees"]
    r = client.post(url, json={**new, "dry_run": False}, headers=ok)                              # Save
    assert r.status_code == 200 and r.json()["saved"] is True
    added = [a for a in client.get(url).json() if a["id"] == r.json()["result"]]                  # how the picker finds it again
    assert len(added) == 1 and (added[0]["number"], added[0]["name"], added[0]["type"]) == ("6200", "Lab Fees", "Expense")

    sub = {"name": "Crowns", "type": "Expense", "number": "", "parent": added[0]["id"]}
    r = client.post(url, json={**sub, "dry_run": False}, headers=ok)
    assert r.status_code == 200, r.text
    assert [a["name"] for a in client.get(url).json() if a["id"] == r.json()["result"]] == ["Lab Fees:Crowns"]
    for bad, said in (({**new}, "already an account"), ({**new, "name": "Other Lab", "number": "6200"}, "is taken"),
                      ({**sub, "name": "Mixed", "type": "Bank"}, "parent's type"), ({"name": "No Type", "type": ""}, "type is needed")):
        r = client.post(url, json=bad, headers=ok)
        assert r.status_code == 400 and said in r.json()["error"], r.text

    # and it can be used straight away, by the id the picker holds
    lines, _ = dry_then_save(web, "expense", {"date": "2026-04-07", "account": "1000", "lines": [{"account": added[0]["id"], "amount": "61.00"}]})
    assert signed(lines) == [("Checking", -6_100), ("Lab Fees", 6_100)]


def test_add_a_payee_from_a_picker(web):
    client, b, ok = web
    url = f"/api/books/{b}/contacts"
    new = {"name": "Enamel Lab LLC", "kind": "vendor", "vendor_1099": True}
    r = client.post(url, json=new, headers=ok)                                                    # Review
    assert r.status_code == 200 and r.json()["dry_run"] is True
    assert not client.get(url, params={"text": "Enamel"}).json()
    r = client.post(url, json={**new, "dry_run": False}, headers=ok)                              # Save
    assert r.status_code == 200 and r.json()["saved"] is True
    added = [x for x in client.get(url, params={"limit": 5000}).json() if x["id"] == r.json()["result"]]
    assert len(added) == 1 and (added[0]["name"], added[0]["kind"], added[0]["vendor_1099"], added[0]["active"]) == \
        ("Enamel Lab LLC", "vendor", True, True)
    for bad, said in ((new, "already a vendor"), ({"name": "", "kind": "vendor"}, "name is needed"),
                      ({"name": "Sam Other", "kind": "customer", "vendor_1099": True}, "Only a vendor"),
                      ({"name": "Sam Other", "kind": "friend"}, "one of")):
        r = client.post(url, json=bad, headers=ok)
        assert r.status_code == 400 and said in r.json()["error"], r.text

    _, e = dry_then_save(web, "check", {"date": "2026-04-08", "account": "1000", "contact": added[0]["id"], "doc_number": "1044",
                                        "lines": [{"account": "6100", "amount": "410.00"}]})
    assert e["contact"] == "Enamel Lab LLC"


def test_the_form_page_is_served_and_routed(web):
    client, _, _ = web
    assert client.get("/static/pages/moneyform.js").status_code == 200
    shell = client.get("/static/app.js").text
    for kind in ("expense", "check", "deposit", "transfer"):
        assert f"{{ path: '{kind}', page: 'moneyform.js'" in shell, kind
    ui = client.get("/static/ui.js").text
    assert "export function contactPicker(" in ui and "export function accountPicker(" in ui and "allowAdd" in ui


# ---- credit card credit, pay down credit card, the journal entry's next number, the full-screen frame

def test_credit_card_credit(web):
    client, b, _ = web
    lines, e = dry_then_save_as(web, "card_credit", "expense", {"date": "2026-04-05", "account": "2100", "contact": "Molar Supply Co", "doc_number": "CR-7",
                                                                "lines": [{"account": "6100", "amount": "45.25", "description": "returned box"}]})
    assert signed(lines) == [("Card", 4_525), ("Supplies", -4_525)]
    assert e["kind"] == "expense" and e["contact"] == "Molar Supply Co" and e["doc_number"] == "CR-7"
    assert e["form"]["kind"] == "expense" and [x["amount_cents"] for x in e["form"]["lines"]] == [-4_525]   # the screen turns the signs back
    r = send(web, "card_credit", {"date": "2026-04-05", "account": "1000", "lines": [{"account": "6100", "amount": "5.00"}]})
    assert r.status_code == 400 and "credit card account" in r.json()["error"]


def test_pay_down_credit_card(web):
    client, b, _ = web
    lines, e = dry_then_save_as(web, "card_payment", "card_payment", {"date": "2026-04-06", "from_account": "1000", "to_account": "2100", "amount": "842.17",
                                                                      "contact": "Molar Supply Co", "memo": "Made up card payment"})
    assert signed(lines) == [("Checking", -84_217), ("Card", 84_217)]
    assert e["kind"] == "card_payment" and e["contact"] == "Molar Supply Co"
    assert e["form"]["kind"] == "card_payment" and e["form"]["amount_cents"] == 84_217 and e["form"]["contact"] == "Molar Supply Co"
    for change, said in (({"from_account": "2100"}, "paid from a bank account"), ({"to_account": "1000"}, "credit card account"), ({"amount": ""}, "amount is needed")):
        r = send(web, "card_payment", {"date": "2026-04-06", "from_account": "1000", "to_account": "2100", "amount": "5.00", **change})
        assert r.status_code == 400 and said in r.json()["error"], r.text
    fixed = {"date": "2026-04-06", "from_account": "1000", "to_account": "2100", "amount": "800.00", "replaces": e["id"], "reason": "Made up: wrong amount"}
    r = send(web, "card_payment", fixed, save=True)
    assert r.status_code == 200, r.text
    new = client.get(f"/api/books/{b}/entries/{r.json()['result']['number']}").json()
    assert new["replaces_id"] == e["id"] and new["kind"] == "card_payment" and signed(new["lines"]) == [("Checking", -80_000), ("Card", 80_000)]


def dry_then_save_as(web, kind, entry_kind, body):
    """dry_then_save for a form whose entry is kept under another kind (a card credit is an expense)."""
    client, b, _ = web
    before = count(client, b)
    d = send(web, kind, body)
    assert d.status_code == 200 and d.json()["dry_run"] is True and d.json()["would_return"]["kind"] == entry_kind, d.text
    assert count(client, b) == before
    r = send(web, kind, body, save=True)
    assert r.status_code == 200 and r.json()["saved"] is True, r.text
    assert count(client, b) == before + 1
    e = client.get(f"/api/books/{b}/entries/{r.json()['result']['number']}").json()
    assert signed(e["lines"]) == signed(d.json()["would_return"]["lines"])
    return d.json()["would_return"]["lines"], e


def test_next_entry_number_route(web):
    client, b, ok = web
    n = client.get(f"/api/books/{b}/next-entry-number").json()["number"]
    r = send(web, "transfer", {"date": "2026-04-04", "from_account": "1000", "to_account": "2100", "amount": "1.00"})      # a dry run takes no number
    assert r.status_code == 200 and client.get(f"/api/books/{b}/next-entry-number").json()["number"] == n
    r = send(web, "transfer", {"date": "2026-04-04", "from_account": "1000", "to_account": "2100", "amount": "1.00"}, save=True)
    assert r.json()["result"]["number"] == n and client.get(f"/api/books/{b}/next-entry-number").json()["number"] == n + 1


def test_the_full_screen_forms_are_served_and_routed(web):
    client, _, _ = web
    shell = client.get("/static/app.js").text
    for kind in ("cc-credit", "cc-payment"):
        assert f"{{ path: '{kind}', page: 'moneyform.js'" in shell, kind
        assert f"href('{kind}', {{ new: 1 }})" in shell, kind                                     # the Create flyout opens them
    assert "page.fullScreen" in shell
    for page in ("pages/journal.js", "pages/moneyform.js"):
        text = client.get(f"/static/{page}").text
        assert "export const fullScreen = true" in text and "/static/txnform.js" in text, page
    kit = client.get("/static/txnform.js")
    assert kit.status_code == 200 and "export function footer(" in kit.text and "Save and close" in kit.text
    assert ".shell.full-screen" in client.get("/static/journal.css").text
    forms_js = client.get("/static/pages/moneyform.js").text
    assert "card_credit" in forms_js and "card_payment" in forms_js
