"""One made-up book kept for a quarter, every step through the agent tools (ledger/server.py), for tests/test_full_book.py.

Mesquite Ridge Landscaping LLC (invented), calendar year 2026, January to March. Every name is made up.

Every write goes through a tool exactly as an agent calls it: first with dry_run (checked to write nothing at all),
then for real (checked to leave at least one audit row). Refusals are checked to change nothing.

The books, in dollars (the tests hold the arithmetic):

  Opening 2025-12-31: checking 10,000.00, savings 5,000.00, equipment 20,000.00; card owes 800.00, loan 15,000.00,
  owner equity 15,000.00, and 4,200.00 of 2025 revenue (which every 2026 report shows in Retained Earnings).

  Operating Checking (1000)            Jan                     Feb                       Mar
    rent, Palo Verde (rule)           -1,000.00 (bank)        -1,000.00 (bank)          -1,000.00 (post_suggested)
    Copper Canyon HOA deposit         +2,500.00 (bank)        +4,100.00 (bank)
    Ruth Example deposit                                                                +3,300.00 (bank)
    check 1001 Arroyo                 -1,500.00 (matched)
    check 1002 Arroyo (01-28)         -1,200.00 (uncleared in Jan, matched and cleared in Feb)
    check 1003 Ocotillo                                       -  900.00 (matched)
    check 1004 Arroyo (03-27)                                                           -  650.00 (outstanding at 3/31)
    deposit 3,000.00 = two bank lines +3,000.00 (group match: 1,800 + 1,200)
    deposits 700 + 300 = one bank line  +1,000.00 (one line to two entries)
    pending hold -45 / release +45      excluded, both
    card payment                      -  800.00 (matched)                               -1,144.75 (bank, to the card)
    transfer to savings               -2,000.00 (matched)     -1,500.00 (bank)
    equipment finance payment                                 -  520.00 (split: loan 450, interest 70)
    service charge (from statement)   -   12.00               -   12.00                 -   12.00
    duplicate supplies JE -250.00 on 01-10: voided
    book balance                       9,988.00               10,156.00                 10,649.25
    statement ending                  11,188.00               10,156.00                 11,299.25

  Payroll Savings (1010): +2,000.00 and interest 3.15 (Jan) = 7,003.15; +1,500.00 and 2.80 (Feb) = 8,505.95;
  owner draw -500.00 and interest 2.95 (Mar) = 8,008.90.

  Desert Rewards Card (2100, owed): 800.00 + fuel 64.25 + Arroyo 400.00 + Saguaro 132.40 - payment 800.00 = 596.65 (Jan);
  + fuel 58.10 + Arroyo 500.00 - Saguaro return 25.00 + finance charge 15.00 = 1,144.75 (Feb);
  + fuel 88.88 - payment 1,144.75 = 88.88 (Mar).

  Journal entries: depreciation 300.00 each month (January's posted as 330.00 and replaced), owner draw 500.00 (Mar).
"""
import pytest

from ledger import server

BOOK = "Mesquite Ridge Landscaping LLC"
LEGAL = "Mesquite Ridge Landscaping, LLC"
ToolError = server.ToolError

ACCOUNTS = [  # number, name, type, parent
    ("1000", "Operating Checking", "Bank", None),
    ("1010", "Payroll Savings", "Bank", None),
    ("1500", "Equipment", "Fixed Asset", None),
    ("1510", "Accumulated Depreciation", "Fixed Asset", "1500"),
    ("2100", "Desert Rewards Card", "Credit Card", None),
    ("2500", "Equipment Loan", "Long Term Liability", None),
    ("3000", "Owner Equity", "Equity", None),
    ("3010", "Owner Draws", "Equity", "3000"),
    ("4000", "Landscaping Revenue", "Income", None),
    ("4010", "Design Fees", "Income", "4000"),
    ("4020", "Maintenance Fees", "Income", "4000"),
    ("6000", "Operating Expenses", "Expense", None),
    ("6010", "Fuel", "Expense", "6000"),
    ("6020", "Supplies", "Expense", "6000"),
    ("6100", "Subcontractors", "Expense", None),
    ("6200", "Rent", "Expense", None),
    ("6300", "Bank Service Charges", "Expense", None),
    ("6400", "Depreciation Expense", "Expense", None),
    ("7000", "Interest Income", "Other Income", None),
    ("8000", "Interest Expense", "Other Expense", None),
]
CONTACTS = [  # name, kind, 1099 at first
    ("Arroyo Stoneworks", "vendor", True),
    ("Palo Verde Properties", "vendor", True),
    ("Ocotillo Design Studio", "vendor", False),     # marked for a 1099 later, with update_contact
    ("Gila Fuel Stop", "vendor", False),
    ("Saguaro Supply Co", "vendor", False),
    ("Copper Canyon HOA", "customer", False),
    ("Ruth Example", "customer", False),
]

FINGERPRINT = """
select
 (select md5(b::text) from book b where b.id = %(b)s),
 (select count(*) from book where firm_id = %(f)s),
 (select md5(coalesce(string_agg(t::text, ',' order by t.id), '')) from account t where t.book_id = %(b)s),
 (select md5(coalesce(string_agg(t::text, ',' order by t.id), '')) from class t where t.book_id = %(b)s),
 (select md5(coalesce(string_agg(t::text, ',' order by t.id), '')) from contact t where t.book_id = %(b)s),
 (select md5(coalesce(string_agg(t::text, ',' order by t.id), '')) from entry t where t.book_id = %(b)s),
 (select md5(coalesce(string_agg(l::text, ',' order by l.id), '')) from line l join entry e on e.id = l.entry_id where e.book_id = %(b)s),
 (select md5(coalesce(string_agg(t::text, ',' order by t.id), '')) from import_batch t where t.book_id = %(b)s),
 (select md5(coalesce(string_agg(t::text, ',' order by t.id), '')) from bank_line t where t.book_id = %(b)s),
 (select md5(coalesce(string_agg(t::text, ',' order by t.id), '')) from bank_rule t where t.book_id = %(b)s),
 (select md5(coalesce(string_agg(t::text, ',' order by t.id), '')) from reconciliation t where t.book_id = %(b)s),
 (select md5(coalesce(string_agg(c::text, ',' order by c.line_id), '')) from cleared_line c
    join reconciliation r on r.id = c.reconciliation_id where r.book_id = %(b)s),
 (select count(*) from audit_event where firm_id = %(f)s)
"""


class Agent:
    """Calls the tools in ledger/server.py in this process, as the agent the module fixture set up."""

    def __init__(self, conn, firm_id):
        self.conn, self.firm_id, self.book_id = conn, firm_id, None
        self.writes = 0          # real writes made through tools
        self.dry_runs = 0

    def fingerprint(self):
        return self.conn.execute(FINGERPRINT, {"b": self.book_id, "f": self.firm_id}).fetchone()

    def audit_count(self):
        return self.conn.execute("select count(*) from audit_event where firm_id = %s", (self.firm_id,)).fetchone()[0]

    def read(self, tool, **kw):
        return getattr(server, tool)(book=BOOK, **kw)

    def write(self, tool, book=True, **kw):
        """Dry run (must change nothing, audit included), then the real write (must leave an audit row)."""
        args = {"book": BOOK, **kw} if book else kw
        before = self.fingerprint()
        dry = getattr(server, tool)(**args, dry_run=True)
        assert dry["dry_run"] is True and dry["saved"] is False, tool
        assert self.fingerprint() == before, f"dry run of {tool} wrote something"
        self.dry_runs += 1
        n = self.audit_count()
        out = getattr(server, tool)(**args, dry_run=False)
        assert out["saved"] is True, tool
        assert self.audit_count() > n, f"{tool} left no audit row"
        self.writes += 1
        return out["result"]

    def refused(self, tool, match, **kw):
        """A write the tool must refuse, dry run or not, changing nothing. Returns the message."""
        before = self.fingerprint()
        msgs = []
        for dry_run in (True, False):
            with pytest.raises(ToolError, match=match) as e:
                getattr(server, tool)(book=BOOK, **kw, dry_run=dry_run)
            msgs.append(str(e.value))
        assert self.fingerprint() == before, f"refused {tool} changed something"
        return msgs[-1]

    # small helpers

    def line_on(self, entry_id, number):
        """The ledger line id of an entry's line on the account with this number."""
        e = self.read("get_entry", entry=entry_id)
        acct = next(a["id"] for a in self.read("find_accounts", text=number) if a["number"] == number)
        [ln] = [x for x in e["lines"] if x["account_id"] == acct]
        return ln["line_id"]

    def bank_lines(self, account, status="new"):
        return {(r["txn_date"], r["description"]): r for r in self.read("list_bank_lines", account=account, status=status, limit=500)}


def build(conn, firm_id, out_dir) -> dict:
    """Keep the books for January to March. Returns what the tests look at that the reports do not show."""
    a = Agent(conn, firm_id)
    seen = {"agent": a}

    # ---- set up the client
    a.book_id = None
    before = a.conn.execute("select count(*) from book where firm_id = %s", (firm_id,)).fetchone()[0]
    dry = server.add_book(name=BOOK, legal_name=LEGAL, dry_run=True)
    assert dry["dry_run"] and a.conn.execute("select count(*) from book where firm_id = %s", (firm_id,)).fetchone()[0] == before
    a.book_id = server.add_book(name=BOOK, legal_name=LEGAL, dry_run=False)["result"]
    a.writes += 1
    for number, name, typ, parent in ACCOUNTS:
        a.write("add_account", name=name, type=typ, number=number, parent=parent or "")
    a.write("add_class", name="Residential")
    a.write("add_class", name="Commercial")
    a.write("add_class", name="HOA", parent="Commercial")
    for name, kind, is_1099 in CONTACTS:
        a.write("add_contact", name=name, kind=kind, vendor_1099=is_1099)
    a.write("update_contact", contact="Ocotillo Design Studio", vendor_1099=True)
    rule = a.write("add_bank_rule", name="Palo Verde rent", conditions=[{"field": "description", "op": "contains", "value": "PALO VERDE"}],
                   account="6200", bank_account="1000", direction="out", contact="Palo Verde Properties")
    seen["rule_id"] = rule["rule_id"]

    # ---- opening balances, and where each money account's statements start
    seen["opening"] = a.write("post_entry", date="2025-12-31", kind="opening", memo="Opening balances", lines=[
        {"account": "1000", "debit": "10000.00"}, {"account": "1010", "debit": "5000.00"},
        {"account": "1500", "debit": "20000.00"}, {"account": "2100", "credit": "800.00"},
        {"account": "2500", "credit": "15000.00"}, {"account": "3000", "credit": "15000.00"},
        {"account": "4000", "credit": "4200.00", "description": "2025 revenue not yet closed"}])
    for acct, bal in (("1000", "10000.00"), ("1010", "5000.00"), ("2100", "800.00")):
        a.write("set_reconciliation_baseline", account=acct, as_of="2025-12-31", balance=bal)

    # ---- January: what the books have before the bank feed comes in
    chk = lambda day, no, payee, amt, cls="": a.write(
        "post_transaction", kind="check", date=day, account="1000", contact=payee, doc_number=no,
        lines=[{"account": "6100", "amount": amt, "class": cls}] if cls else [{"account": "6100", "amount": amt}])
    seen["check_1001"] = chk("2026-01-08", "1001", "Arroyo Stoneworks", "1500.00", "Residential")
    dup = a.write("post_entry", date="2026-01-10", memo="Supplies entered twice",
                  lines=[{"account": "6020", "debit": "250.00"}, {"account": "1000", "credit": "250.00"}])
    a.write("void_entry", entry_id=dup["entry_id"], reason="Duplicate of the card charge")
    seen["voided"] = dup
    seen["deposit_3000"] = a.write("post_transaction", kind="deposit", date="2026-01-20", account="1000",
                                   lines=[{"account": "4010", "amount": "3000.00", "description": "Two mobile deposits"}])
    dep700 = a.write("post_transaction", kind="deposit", date="2026-01-25", account="1000",
                     lines=[{"account": "4010", "amount": "700.00", "contact": "Ruth Example"}])
    dep300 = a.write("post_transaction", kind="deposit", date="2026-01-26", account="1000",
                     lines=[{"account": "4020", "amount": "300.00", "contact": "Ruth Example"}])
    seen["check_1002"] = chk("2026-01-28", "1002", "Arroyo Stoneworks", "1200.00", "Commercial")
    card_pay = a.write("post_transaction", kind="card_payment", date="2026-01-29", from_account="1000", to_account="2100",
                       amount="800.00", contact="")
    transfer = a.write("post_transaction", kind="transfer", date="2026-01-30", from_account="1000", to_account="1010",
                       amount="2000.00")
    dep_wrong = a.write("post_entry", date="2026-01-31", memo="January depreciation",
                        lines=[{"account": "6400", "debit": "330.00"}, {"account": "1510", "credit": "330.00"}])
    seen["depreciation_replaced"] = dep_wrong
    seen["depreciation_jan"] = a.write("replace_entry", entry_id=dep_wrong["entry_id"], date="2026-01-31",
                                       reason="Wrong amount: straight line is 300.00 a month", memo="January depreciation",
                                       lines=[{"account": "6400", "debit": "300.00"}, {"account": "1510", "credit": "300.00"}])

    # ---- January bank feed
    jan_rows = [
        {"date": "2026-01-02", "amount": "-1000.00", "description": "ACH PALO VERDE PROPERTIES RENT"},
        {"date": "2026-01-06", "amount": "2500.00", "description": "DEPOSIT COPPER CANYON HOA"},
        {"date": "2026-01-12", "amount": "-1500.00", "description": "CHECK 1001", "check_number": "1001"},
        {"date": "2026-01-15", "amount": "-45.00", "description": "PENDING AUTHORIZATION HOLD"},
        {"date": "2026-01-16", "amount": "45.00", "description": "AUTHORIZATION HOLD RELEASED"},
        {"date": "2026-01-19", "amount": "1800.00", "description": "MOBILE DEPOSIT"},
        {"date": "2026-01-20", "amount": "1200.00", "description": "MOBILE DEPOSIT"},
        {"date": "2026-01-27", "amount": "1000.00", "description": "DEPOSIT BATCH"},
        {"date": "2026-01-29", "amount": "-800.00", "description": "DESERT REWARDS PAYMENT"},
        {"date": "2026-01-30", "amount": "-2000.00", "description": "ONLINE TRANSFER TO SAVINGS"},
    ]
    seen["import_jan"] = a.write("import_bank_rows", account="1000", rows=jan_rows, source="made-up-checking-jan.pdf",
                                 opening="10000.00", closing="11200.00")      # the feed alone: 10,000 + 1,200 net
    seen["reimport_jan"] = a.write("import_bank_rows", account="1000", rows=jan_rows, source="made-up-checking-jan.pdf")
    card_jan = [
        {"date": "2026-01-07", "amount": "-64.25", "description": "GILA FUEL STOP #12"},
        {"date": "2026-01-14", "amount": "-400.00", "description": "ARROYO STONEWORKS"},
        {"date": "2026-01-21", "amount": "-132.40", "description": "SAGUARO SUPPLY CO"},
        {"date": "2026-01-30", "amount": "800.00", "description": "PAYMENT THANK YOU"},
    ]
    seen["card_untied"] = a.refused("import_bank_rows", "do not tie", account="2100", rows=card_jan, source="made-up-card-jan.pdf",
                                    opening="800.00", closing="600.00")
    a.write("import_bank_rows", account="2100", rows=card_jan, source="made-up-card-jan.pdf", opening="800.00", closing="596.65")
    a.write("import_bank_rows", account="1010", rows=[
        {"date": "2026-01-30", "amount": "2000.00", "description": "ONLINE TRANSFER FROM CHECKING"}], source="made-up-savings-jan.pdf")

    lines = a.bank_lines("1000")
    L = lambda day, desc: lines[(f"2026-{day}", desc)]
    seen["jan_suggestions"] = {k: L(*k)["suggestion"] for k in [
        ("01-02", "ACH PALO VERDE PROPERTIES RENT"), ("01-12", "CHECK 1001"), ("01-29", "DESERT REWARDS PAYMENT"),
        ("01-30", "ONLINE TRANSFER TO SAVINGS")]}
    seen["jan_mobile"] = [L("01-19", "MOBILE DEPOSIT")["suggestion"], L("01-20", "MOBILE DEPOSIT")["suggestion"]]
    seen["jan_mobile_ids"] = [L("01-19", "MOBILE DEPOSIT")["id"], L("01-20", "MOBILE DEPOSIT")["id"]]
    # rent on its rule's suggestion; the HOA deposit coded by hand
    a.write("post_bank_lines", items=[{"line_id": L("01-02", "ACH PALO VERDE PROPERTIES RENT")["id"]},
                                      {"line_id": L("01-06", "DEPOSIT COPPER CANYON HOA")["id"], "account": "4020",
                                       "contact": "Copper Canyon HOA", "class": "HOA"}])
    # a single match, given the ledger line
    seen["match_1001"] = a.write("match_bank_line", line_id=L("01-12", "CHECK 1001")["id"],
                                 ledger_line_id=a.line_on(seen["check_1001"]["entry_id"], "1000"))
    for d, desc in (("01-15", "PENDING AUTHORIZATION HOLD"), ("01-16", "AUTHORIZATION HOLD RELEASED")):
        a.write("exclude_bank_line", line_id=L(d, desc)["id"], reason="Hold and its release: never posted by the bank")
    # two bank lines that make up one deposit in the books (many to one)
    seen["group_match"] = a.write("match_bank_line", line_id=L("01-19", "MOBILE DEPOSIT")["id"],
                                  ledger_line_id=a.line_on(seen["deposit_3000"]["entry_id"], "1000"),
                                  with_line_ids=[L("01-20", "MOBILE DEPOSIT")["id"]])
    # one bank line that is two entries in the books
    seen["many_match"] = a.write("match_bank_line", line_id=L("01-27", "DEPOSIT BATCH")["id"],
                                 ledger_line_id=a.line_on(dep700["entry_id"], "1000"),
                                 also_ledger_line_ids=[a.line_on(dep300["entry_id"], "1000")])
    for d, desc in (("01-29", "DESERT REWARDS PAYMENT"), ("01-30", "ONLINE TRANSFER TO SAVINGS")):
        a.write("post_bank_lines", items=[{"line_id": L(d, desc)["id"]}])        # their match suggestions
    cl = a.bank_lines("2100")
    seen["card_payment_suggestion"] = cl[("2026-01-30", "PAYMENT THANK YOU")]["suggestion"]
    a.write("post_bank_lines", items=[
        {"line_id": cl[("2026-01-07", "GILA FUEL STOP #12")]["id"], "account": "6010", "contact": "Gila Fuel Stop", "class": "Residential"},
        {"line_id": cl[("2026-01-14", "ARROYO STONEWORKS")]["id"], "account": "6100", "contact": "Arroyo Stoneworks"},
        {"line_id": cl[("2026-01-21", "SAGUARO SUPPLY CO")]["id"], "account": "6020", "contact": "Saguaro Supply Co"},
        {"line_id": cl[("2026-01-30", "PAYMENT THANK YOU")]["id"]}])
    [sav] = a.bank_lines("1010").values()
    a.write("match_bank_line", line_id=sav["id"])                                  # its suggestion: the transfer's savings side
    seen["inbox_after_jan"] = a.read("bank_inbox")

    # ---- January reconciliations
    seen["rec_jan_1000_start"] = a.write("start_reconciliation", account="1000", statement_date="2026-01-31", ending_balance="11188.00",
                                         service_charge="12.00", service_charge_account="6300")
    seen["rec_jan_1000"] = a.write("finish_reconciliation", account="1000")
    seen["rec_jan_1010_start"] = a.write("start_reconciliation", account="1010", statement_date="2026-01-31", ending_balance="7003.15",
                                         interest_earned="3.15", interest_account="7000")
    seen["rec_jan_1010"] = a.write("finish_reconciliation", account="1010")
    seen["rec_jan_2100_start"] = a.write("start_reconciliation", account="2100", statement_date="2026-01-31", ending_balance="596.65")
    seen["rec_jan_2100"] = a.write("finish_reconciliation", account="2100")

    # ---- February
    seen["check_1003"] = chk("2026-02-10", "1003", "Ocotillo Design Studio", "900.00", "Residential")
    seen["depreciation_feb"] = a.write("post_entry", date="2026-02-28", memo="February depreciation",
                                       lines=[{"account": "6400", "debit": "300.00"}, {"account": "1510", "credit": "300.00"}])
    a.write("import_bank_rows", account="1000", source="made-up-checking-feb.pdf", opening="11188.00", closing="10168.00", rows=[
        {"date": "2026-02-02", "amount": "-1000.00", "description": "ACH PALO VERDE PROPERTIES RENT"},
        {"date": "2026-02-02", "amount": "-1200.00", "description": "CHECK 1002", "check_number": "1002"},
        {"date": "2026-02-09", "amount": "4100.00", "description": "DEPOSIT COPPER CANYON HOA"},
        {"date": "2026-02-13", "amount": "-900.00", "description": "CHECK 1003", "check_number": "1003"},
        {"date": "2026-02-25", "amount": "-520.00", "description": "EQUIPMENT FINANCE PMT"},
        {"date": "2026-02-26", "amount": "-1500.00", "description": "ONLINE TRANSFER TO SAVINGS"}])
    lines = a.bank_lines("1000")
    seen["feb_suggestions"] = {k: lines[("2026-" + k[0], k[1])]["suggestion"] for k in [
        ("02-02", "ACH PALO VERDE PROPERTIES RENT"), ("02-02", "CHECK 1002"), ("02-13", "CHECK 1003")]}
    F = lambda day, desc: lines[(f"2026-{day}", desc)]["id"]
    posted = a.write("post_bank_lines", items=[
        {"line_id": F("02-02", "ACH PALO VERDE PROPERTIES RENT")},                          # rule
        {"line_id": F("02-02", "CHECK 1002")},                                              # match to January's check
        {"line_id": F("02-09", "DEPOSIT COPPER CANYON HOA"), "account": "4020", "contact": "Copper Canyon HOA", "class": "HOA"},
        {"line_id": F("02-13", "CHECK 1003")},                                              # match
        {"line_id": F("02-25", "EQUIPMENT FINANCE PMT"), "splits": [{"account": "2500", "amount": "450.00"},
                                                                     {"account": "8000", "amount": "70.00"}]},
        {"line_id": F("02-26", "ONLINE TRANSFER TO SAVINGS"), "account": "1010"}])
    seen["feb_posted"] = posted
    a.write("import_bank_rows", account="1010", source="made-up-savings-feb.pdf",
            rows=[{"date": "2026-02-26", "amount": "1500.00", "description": "ONLINE TRANSFER FROM CHECKING"}])
    [sav] = a.bank_lines("1010").values()
    seen["savings_feb_suggestion"] = sav["suggestion"]
    a.write("post_bank_lines", items=[{"line_id": sav["id"]}])
    a.write("import_bank_rows", account="2100", source="made-up-card-feb.pdf", opening="596.65", closing="1129.75", rows=[
        {"date": "2026-02-04", "amount": "-58.10", "description": "GILA FUEL STOP #12"},
        {"date": "2026-02-18", "amount": "-500.00", "description": "ARROYO STONEWORKS"},
        {"date": "2026-02-24", "amount": "25.00", "description": "SAGUARO SUPPLY CO RETURN"}])
    cl = a.bank_lines("2100")
    a.write("post_bank_lines", items=[
        {"line_id": cl[("2026-02-04", "GILA FUEL STOP #12")]["id"], "account": "6010", "contact": "Gila Fuel Stop", "class": "Residential"},
        {"line_id": cl[("2026-02-18", "ARROYO STONEWORKS")]["id"], "account": "6100", "contact": "Arroyo Stoneworks"},
        {"line_id": cl[("2026-02-24", "SAGUARO SUPPLY CO RETURN")]["id"], "account": "6020", "contact": "Saguaro Supply Co"}])

    seen["rec_feb_1000_start"] = a.write("start_reconciliation", account="1000", statement_date="2026-02-28", ending_balance="10156.00",
                                         service_charge="12.00", service_charge_account="6300")
    seen["rec_feb_1000"] = a.write("finish_reconciliation", account="1000")
    a.write("start_reconciliation", account="1010", statement_date="2026-02-28", ending_balance="8505.95",
            interest_earned="2.80", interest_account="7000")
    seen["rec_feb_1010"] = a.write("finish_reconciliation", account="1010")
    a.write("start_reconciliation", account="2100", statement_date="2026-02-28", ending_balance="1144.75",
            service_charge="15.00", service_charge_account="6300")
    seen["rec_feb_2100"] = a.write("finish_reconciliation", account="2100")

    # ---- close January and February, then try to change them
    a.write("close_books", through="2026-02-28", reason="January and February reconciled and reviewed")
    seen["closed_post"] = a.refused("post_entry", "closed through 2026-02-28", date="2026-02-15", memo="Late accrual",
                                    lines=[{"account": "6200", "debit": "10.00"}, {"account": "1000", "credit": "10.00"}])
    seen["closed_void"] = a.refused("void_entry", "closed through 2026-02-28", entry_id=seen["depreciation_feb"]["entry_id"],
                                    reason="Try to change a closed month")
    seen["closed_replace"] = a.refused("replace_entry", "closed through 2026-02-28", entry_id=seen["depreciation_jan"]["entry_id"],
                                       date="2026-01-31", reason="Try to change a closed month",
                                       lines=[{"account": "6400", "debit": "301.00"}, {"account": "1510", "credit": "301.00"}])
    seen["closed_moved_in"] = a.refused("replace_entry", "closed through 2026-02-28", entry_id=seen["check_1003"]["entry_id"],
                                        date="2026-03-02", reason="Move it out of February",
                                        lines=[{"account": "6100", "debit": "900.00"}, {"account": "1000", "credit": "900.00"}])
    seen["closed_check"] = a.refused("post_transaction", "closed through 2026-02-28", kind="check", date="2026-01-31",
                                     account="1000", contact="Arroyo Stoneworks", lines=[{"account": "6100", "amount": "5.00"}])
    seen["reopen_no_reason"] = a.refused("close_books", "Reopening needs a reason", through="2026-01-31")

    # ---- March
    seen["draw"] = a.write("post_entry", date="2026-03-20", memo="Owner draw",
                           lines=[{"account": "3010", "debit": "500.00"}, {"account": "1010", "credit": "500.00"}])
    seen["check_1004"] = chk("2026-03-27", "1004", "Arroyo Stoneworks", "650.00")
    seen["depreciation_mar"] = a.write("post_entry", date="2026-03-31", memo="March depreciation",
                                       lines=[{"account": "6400", "debit": "300.00"}, {"account": "1510", "credit": "300.00"}])
    a.write("import_bank_rows", account="1000", source="made-up-checking-mar.pdf", opening="10156.00", closing="11311.25", rows=[
        {"date": "2026-03-02", "amount": "-1000.00", "description": "ACH PALO VERDE PROPERTIES RENT"},
        {"date": "2026-03-05", "amount": "3300.00", "description": "DEPOSIT RUTH EXAMPLE"},
        {"date": "2026-03-27", "amount": "-1144.75", "description": "DESERT REWARDS PAYMENT"}])
    seen["post_suggested_mar"] = a.write("post_suggested_bank_lines", account="1000")
    lines = a.bank_lines("1000")
    a.write("post_bank_lines", items=[
        {"line_id": lines[("2026-03-05", "DEPOSIT RUTH EXAMPLE")]["id"], "account": "4010", "contact": "Ruth Example", "class": "Residential"},
        {"line_id": lines[("2026-03-27", "DESERT REWARDS PAYMENT")]["id"], "account": "2100"}])
    a.write("import_bank_rows", account="2100", source="made-up-card-mar.pdf", opening="1144.75", closing="88.88", rows=[
        {"date": "2026-03-09", "amount": "-88.88", "description": "GILA FUEL STOP #12"},
        {"date": "2026-03-28", "amount": "1144.75", "description": "PAYMENT THANK YOU"}])
    cl = a.bank_lines("2100")
    seen["mar_card_suggestions"] = {k[1]: v["suggestion"] for k, v in cl.items()}
    a.write("post_bank_lines", items=[{"line_id": v["id"]} for v in cl.values()])     # history and match suggestions
    a.write("import_bank_rows", account="1010", source="made-up-savings-mar.pdf",
            rows=[{"date": "2026-03-20", "amount": "-500.00", "description": "ONLINE TRANSFER OWNER DRAW"}])
    [sav] = a.bank_lines("1010").values()
    a.write("match_bank_line", line_id=sav["id"])

    a.write("start_reconciliation", account="1000", statement_date="2026-03-31", ending_balance="11299.25",
            service_charge="12.00", service_charge_account="6300")
    seen["rec_mar_1000_status"] = a.read("reconciliation_status", account="1000")
    seen["rec_mar_1000"] = a.write("finish_reconciliation", account="1000")
    a.write("start_reconciliation", account="1010", statement_date="2026-03-31", ending_balance="8008.90",
            interest_earned="2.95", interest_account="7000")
    seen["rec_mar_1010"] = a.write("finish_reconciliation", account="1010")
    a.write("start_reconciliation", account="2100", statement_date="2026-03-31", ending_balance="88.88")
    seen["rec_mar_2100"] = a.write("finish_reconciliation", account="2100")

    seen["package"] = server.statement_package(book=BOOK, month="2026-03", by_class=True, out_dir=str(out_dir))
    seen["package_feb"] = server.statement_package(book=BOOK, month="2026-02", out_dir=str(out_dir))
    return seen
