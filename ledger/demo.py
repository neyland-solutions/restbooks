"""A made-up demo book, for showing the ledger and for the Workbench while it runs on test clients.

    set LEDGER_DEV_HOME=%USERPROFILE%\\restbooks-demo
    python -m ledger demo

Creates firm "Demo firm" with one book, "Saguaro Family Clinic PLLC" (invented), and eleven months of 2026
activity: patient deposits, payroll entries by provider class, rent, supplies on a card, the card payment,
a loan payment split into interest and principal, a 1099 contractor and utilities. Books closed through
2026-09-30. Everything here is made up.

Refuses to run against a database that holds any firm but the demo one, so it never lands next to real books.
"""
import random
from datetime import date, timedelta

from . import commands as cmd

FIRM = "Demo firm"
BOOK = "Saguaro Family Clinic PLLC"

CHART = [  # name, type, number, tax line, parent
    ("Operating Checking", "Bank", "1010", "1065:L1", None),
    ("Payroll Checking", "Bank", "1020", "1065:L1", None),
    ("Medical Equipment", "Fixed Asset", "1500", "1065:L9a", None),
    ("Accumulated Depreciation", "Fixed Asset", "1590", "1065:L9b", None),
    ("Business Card", "Credit Card", "2100", "1065:L17", None),
    ("Payroll Liabilities", "Other Current Liability", "2200", "1065:L17", None),
    ("Equipment Loan", "Long Term Liability", "2500", "1065:L19b", None),
    ("Member Capital", "Equity", "3000", "1065:L21", None),
    ("Member Distributions", "Equity", "3100", "1065:M2-6", None),
    ("Patient Revenue", "Income", "4000", "1065:1a", None),
    ("Medical Supplies", "Cost of Goods Sold", "5000", "1065:2", None),
    ("Payroll Expenses", "Expense", "6000", None, None),
    ("Provider Wages", "Expense", "6010", "1065:9", "Payroll Expenses"),
    ("Staff Wages", "Expense", "6020", "1065:9", "Payroll Expenses"),
    ("Payroll Taxes", "Expense", "6030", "1065:14", "Payroll Expenses"),
    ("Rent", "Expense", "6100", "1065:13", None),
    ("Utilities", "Expense", "6200", "1065:20", None),
    ("Billing Services", "Expense", "6300", "1065:20", None),
    ("Software", "Expense", "6400", "1065:20", None),
    ("Interest Expense", "Expense", "6500", "1065:15", None),
    ("Bank Fees", "Expense", "6600", "1065:20", None),
]
VENDORS = [("Desert Ridge Properties", False), ("Sonoran Medical Supply", False), ("Valley Power Co", False),
           ("Mesa Billing Partners", True), ("ClinicSoft", False), ("First Saguaro Bank", False),
           ("Paycheck Pro", False), ("J. Ortega Consulting", True)]
CLASSES = ["Dr. Alvarez", "Dr. Chen", "Admin"]


def seed(conn) -> dict:
    others = [r[0] for r in conn.execute("select name from firm where name <> %s", (FIRM,))]
    if others:
        raise SystemExit(f"This database holds other firms ({len(others)}). Point LEDGER_DEV_HOME at an empty demo folder.")
    if conn.execute("select 1 from book b join firm f on f.id = b.firm_id where f.name = %s and b.name = %s", (FIRM, BOOK)).fetchone():
        raise SystemExit("The demo book is already there.")
    rnd = random.Random(2026)
    firm = (conn.execute("select id from firm where name = %s", (FIRM,)).fetchone() or [None])[0] or cmd.create_firm(conn, FIRM)
    me = cmd.add_actor(conn, firm, "staff", "Demo Preparer")
    b = cmd.create_book(conn, firm, me, BOOK, legal_name=BOOK)
    for name, typ, num, tax, parent in CHART:
        cmd.add_account(conn, firm, b, me, name, typ, number=num, tax_line=tax, parent=parent)
    for c in CLASSES:
        cmd.add_class(conn, firm, b, me, c)
    for v, is1099 in VENDORS:
        cmd.add_contact(conn, firm, b, me, v, "vendor", vendor_1099=is1099)

    def post(d, lines, **kw):
        cmd.post_entry(conn, firm, b, me, d, [{"account": a, ("debit" if amt > 0 else "credit"): f"{abs(amt):.2f}", **x}
                                              for a, amt, *rest in lines for x in [rest[0] if rest else {}]], **kw)

    post(date(2025, 12, 31), [("1010", 84_250.00), ("1020", 12_000.00), ("1500", 96_000.00), ("1590", -38_400.00),
                              ("2100", -3_115.42), ("2500", -61_200.00), ("3000", -40_000.00), ("Retained Earnings", -49_534.58)],
         kind="opening", memo="Opening balances from the 2025 return")
    loan = 61_200.00
    for m in range(1, 12):
        first = date(2026, m, 1)
        # patient deposits, weekly
        for week in range(4):
            d = first + timedelta(days=3 + 7 * week)
            amt = round(rnd.uniform(17_000, 24_000), 2)
            split = round(amt * rnd.uniform(0.52, 0.6), 2)
            post(d, [("1010", amt), ("4000", -split, {"class": "Dr. Alvarez"}), ("4000", -(amt - split), {"class": "Dr. Chen"})],
                 kind="deposit", memo="Patient collections", doc_number=f"DEP-{m:02}{week + 1}")
        # payroll, twice a month, funded from operating
        for day in (15, 28 if m == 2 else 30):
            d = date(2026, m, day)
            prov_a, prov_c = round(rnd.uniform(9_800, 10_400), 2), round(rnd.uniform(8_900, 9_600), 2)
            staff = round(rnd.uniform(6_100, 6_700), 2)
            taxes = round((prov_a + prov_c + staff) * 0.0765, 2)
            post(d, [("Provider Wages", prov_a, {"class": "Dr. Alvarez"}), ("Provider Wages", prov_c, {"class": "Dr. Chen"}),
                     ("Staff Wages", staff, {"class": "Admin"}), ("Payroll Taxes", taxes, {"class": "Admin"}),
                     ("1010", -(prov_a + prov_c + staff + taxes))],
                 kind="payroll", memo=f"Payroll {d:%m/%d} per Paycheck Pro register", contact="Paycheck Pro")
        post(first + timedelta(days=1), [("6100", 6_500.00), ("1010", -6_500.00)], kind="check", doc_number=str(3000 + m * 3),
             contact="Desert Ridge Properties", memo="Suite rent")
        util = round(rnd.uniform(610, 940), 2)
        post(first + timedelta(days=11), [("6200", util), ("1010", -util)], kind="check", doc_number=str(3001 + m * 3),
             contact="Valley Power Co")
        billing = round(rnd.uniform(2_800, 3_600), 2)
        post(first + timedelta(days=9), [("6300", billing), ("1010", -billing)], kind="check", doc_number=str(3002 + m * 3),
             contact="Mesa Billing Partners", memo="Billing services, prior month")
        card = 0.0
        for _ in range(rnd.randint(3, 6)):
            s = round(rnd.uniform(180, 1_450), 2)
            card += s
            post(first + timedelta(days=rnd.randint(2, 26)), [("5000", s, {"class": rnd.choice(["Dr. Alvarez", "Dr. Chen"])}), ("2100", -s)],
                 kind="expense", contact="Sonoran Medical Supply", memo="Exam room supplies")
        post(first + timedelta(days=4), [("6400", 349.00), ("2100", -349.00)], kind="expense", contact="ClinicSoft", memo="EHR subscription")
        pay = round(card * rnd.uniform(0.9, 1.0), 2)
        post(first + timedelta(days=24), [("2100", pay), ("1010", -pay)], kind="card_payment", memo="Card payment")
        interest = round(loan * 0.075 / 12, 2)
        principal = round(1_850.00 - interest, 2)
        loan = round(loan - principal, 2)
        post(first + timedelta(days=19), [("6500", interest), ("2500", principal), ("1010", -1_850.00)], kind="check",
             contact="First Saguaro Bank", memo="Equipment loan payment")
        post(date(2026, m, 28 if m == 2 else 30), [("6600", 35.00), ("1010", -35.00)], kind="expense", memo="Monthly service fee")
        if m % 3 == 0:
            post(first + timedelta(days=20), [("3100", 15_000.00), ("1010", -15_000.00)], kind="check", memo="Quarterly member distribution")
        if m in (3, 7, 10):
            fee = 2_400.00
            post(first + timedelta(days=16), [("6300", fee, {"class": "Admin"}), ("1010", -fee)], kind="check",
                 contact="J. Ortega Consulting", memo="Compliance review")
    cmd.close_books(conn, firm, b, me, "2026-09-30")
    n = conn.execute("select count(*) from entry where book_id = %s", (b,)).fetchone()[0]
    return {"firm": FIRM, "book": BOOK, "entries": n, "bank": seed_bank(conn)}


def seed_bank(conn) -> dict:
    """December 1-12 statement lines for Operating Checking and the Business Card, waiting in the bank inbox.
    The rent check is already entered, so its line suggests a match; the rest suggest from history or not at all."""
    from . import bank
    row = conn.execute("select b.id, b.firm_id from book b join firm f on f.id = b.firm_id where f.name = %s and b.name = %s",
                       (FIRM, BOOK)).fetchone()
    if not row:
        raise SystemExit("Seed the demo book first: python -m ledger demo")
    b, firm = row
    if conn.execute("select 1 from bank_line where book_id = %s", (b,)).fetchone():
        raise SystemExit("The demo bank feed is already there.")
    me = cmd.add_actor(conn, firm, "staff", "Demo Preparer")
    if not conn.execute("select 1 from entry where book_id = %s and doc_number = '3036' and voided_at is null", (b,)).fetchone():
        cmd.post_entry(conn, firm, b, me, "2026-12-02", [{"account": "6100", "debit": "6500.00"}, {"account": "1010", "credit": "6500.00"}],
                       kind="check", doc_number="3036", contact="Desert Ridge Properties", memo="Suite rent")

    def balance(number, through):
        return int(conn.execute("select coalesce(sum(p.amount_cents), 0) from v_posting p join account a on a.id = p.account_id "
                            "where p.book_id = %s and a.number = %s and p.txn_date <= %s", (b, number, through)).fetchone()[0])

    checking = [("2026-12-03", "CHECK 3036", -6_500.00, "3036"),
                ("2026-12-04", "MOBILE DEPOSIT", 19_842.17, None),
                ("2026-12-07", "ACH PAYCHECK PRO PAYROLL", -27_118.40, None),
                ("2026-12-10", "CHECK 3037", -3_212.55, "3037"),
                ("2026-12-11", "MOBILE DEPOSIT", 21_306.90, None),
                ("2026-12-11", "ACH VALLEY POWER CO UTIL", -788.14, None),
                ("2026-12-12", "ONLINE TRANSFER TO PAYROLL CHK", -5_000.00, None)]
    card = [("2026-12-02", "SONORAN MEDICAL SUPPLY #44", 612.37),
            ("2026-12-05", "CLINICSOFT SUBSCRIPTION", 349.00),
            ("2026-12-08", "AMAZON MKTPLACE PMTS", 86.21),
            ("2026-12-09", "SONORAN MEDICAL SUPPLY #44", 1_104.80)]
    open_chk = balance("1010", "2026-11-30") / 100
    chk_total = sum(r[2] for r in checking)
    out = {"checking": bank.import_lines(
        conn, firm, b, me, "1010",
        [{"date": d, "description": t, "amount": f"{a:.2f}", "check_number": c} for d, t, a, c in checking],
        source="demo-checking-2026-12.csv", format="csv", opening=f"{open_chk:.2f}", closing=f"{open_chk + chk_total:.2f}")}
    owed = -balance("2100", "2026-11-30") / 100
    card_total = sum(r[2] for r in card)
    out["card"] = bank.import_lines(
        conn, firm, b, me, "2100", [{"date": d, "description": t, "amount": f"{a:.2f}"} for d, t, a in card],
        source="demo-card-2026-12.csv", format="csv", opening=f"{owed:.2f}", closing=f"{owed + card_total:.2f}")
    return out
