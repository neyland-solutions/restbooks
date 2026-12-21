"""One made-up book kept from opening balances to a March statement package, every step through the agent tools.

The book and how it is kept: tests/full_book_scenario.py. Every figure expected here is worked out by hand from that
scenario (the arithmetic is in the comments), never read back from what the code produced. Integer cents throughout.
"""
import pytest

from ledger import commands as cmd, server

from full_book_scenario import BOOK, build

AGENT = "Full Book Agent"


@pytest.fixture(scope="module")
def book(conn, tmp_path_factory):
    firm_id = cmd.create_firm(conn, "Full Book Test Firm")
    actor = cmd.add_actor(conn, firm_id, "agent", AGENT)
    out_dir = tmp_path_factory.mktemp("full_book_pdf")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(server, "_state", {"conn": conn, "who": (firm_id, actor, "Full Book Test Firm")})
        seen = build(conn, firm_id, out_dir)
        seen.update(firm_id=firm_id, actor=actor, out_dir=out_dir)
        yield seen


def read(tool, **kw):
    return getattr(server, tool)(book=BOOK, **kw)


def by_number(rows, key="cents"):
    return {r["number"]: r[key] for r in rows}


# ---- the trial balance at each month end

def tb(as_of):
    t = read("trial_balance", as_of=as_of)
    assert t["total_debit_cents"] == t["total_credit_cents"]
    return {(r["number"] or r["account"]): (r["debit_cents"], r["credit_cents"]) for r in t["rows"]}, t["total_debit_cents"]


def test_trial_balance_january(book):
    rows, total = tb("2026-01-31")
    assert rows == {
        # checking: 10,000 - 1,000 rent + 2,500 HOA - 1,500 ck1001 + 3,000 + 700 + 300 - 800 card - 2,000 transfer
        #           - 1,200 ck1002 - 12 service charge = 9,988.00 (the voided 250.00 does not count)
        "1000": (998_800, 0),
        "1010": (700_315, 0),           # 5,000 + 2,000 + 3.15 interest
        "1500": (2_000_000, 0),
        "1510": (0, 30_000),            # the replaced entry: 300, not 330
        "2100": (0, 59_665),            # 800 + 64.25 + 400 + 132.40 - 800
        "2500": (0, 1_500_000),
        "3000": (0, 1_500_000),
        "Retained Earnings": (0, 420_000),  # 2025 revenue in the opening entry, closed into RE by the report
        "4010": (0, 370_000),           # 3,000 + 700
        "4020": (0, 280_000),           # 2,500 HOA + 300
        "6010": (6_425, 0),
        "6020": (13_240, 0),
        "6100": (310_000, 0),           # 1,500 ck1001 + 400 card + 1,200 ck1002
        "6200": (100_000, 0),
        "6300": (1_200, 0),
        "6400": (30_000, 0),
        "7000": (0, 315),
    }
    # debits 9,988 + 7,003.15 + 20,000 + 1,000 + 3,100 + 64.25 + 132.40 + 300 + 12 = 41,599.80
    assert total == 4_159_980


def test_trial_balance_february(book):
    rows, total = tb("2026-02-28")
    assert rows == {
        "1000": (1_015_600, 0),         # 9,988 - 1,000 + 4,100 - 900 - 520 - 1,500 - 12
        "1010": (850_595, 0),           # 7,003.15 + 1,500 + 2.80
        "1500": (2_000_000, 0),
        "1510": (0, 60_000),
        "2100": (0, 114_475),           # 596.65 + 58.10 + 500 - 25 + 15 finance charge
        "2500": (0, 1_455_000),         # 15,000 - 450 principal
        "3000": (0, 1_500_000),
        "Retained Earnings": (0, 420_000),
        "4010": (0, 370_000),
        "4020": (0, 690_000),           # 2,800 + 4,100
        "6010": (12_235, 0),            # 64.25 + 58.10
        "6020": (10_740, 0),            # 132.40 - 25.00 return
        "6100": (450_000, 0),           # 3,100 + 900 ck1003 + 500 card
        "6200": (200_000, 0),
        "6300": (3_900, 0),             # 12 + 12 + 15
        "6400": (60_000, 0),
        "7000": (0, 595),               # 3.15 + 2.80
        "8000": (7_000, 0),
    }
    # credits 600 + 1,144.75 + 14,550 + 15,000 + 4,200 + 3,700 + 6,900 + 5.95 = 46,100.70
    assert total == 4_610_070


def test_trial_balance_march(book):
    rows, total = tb("2026-03-31")
    assert rows == {
        "1000": (1_064_925, 0),         # 10,156 - 1,000 + 3,300 - 650 ck1004 - 1,144.75 card - 12
        "1010": (800_890, 0),           # 8,505.95 - 500 draw + 2.95
        "1500": (2_000_000, 0),
        "1510": (0, 90_000),
        "2100": (0, 8_888),             # 1,144.75 + 88.88 - 1,144.75
        "2500": (0, 1_455_000),
        "3000": (0, 1_500_000),
        "3010": (50_000, 0),
        "Retained Earnings": (0, 420_000),
        "4010": (0, 700_000),           # 3,700 + 3,300
        "4020": (0, 690_000),
        "6010": (21_123, 0),            # 122.35 + 88.88
        "6020": (10_740, 0),
        "6100": (515_000, 0),           # 4,500 + 650
        "6200": (300_000, 0),
        "6300": (5_100, 0),             # 39 + 12
        "6400": (90_000, 0),
        "7000": (0, 890),               # 5.95 + 2.95
        "8000": (7_000, 0),
    }
    # debits 10,649.25 + 8,008.90 + 20,000 + 500 + 3,000 + 5,150 + 211.23 + 107.40 + 900 + 51 + 70 = 48,647.78
    assert total == 4_864_778


# ---- profit and loss

def test_profit_and_loss_by_month(book):
    pl = read("profit_loss", start="2026-01-01", end="2026-03-31", by="month")
    assert pl["columns"] == ["Jan 2026", "Feb 2026", "Mar 2026", "Total"]
    assert {r["number"]: r["cents"] for r in pl["sections"]["Income"]} == {
        "4010": [370_000, 0, 330_000, 700_000], "4020": [280_000, 410_000, 0, 690_000]}
    assert {r["number"]: r["cents"] for r in pl["sections"]["Expense"]} == {
        "6010": [6_425, 5_810, 8_888, 21_123],
        "6020": [13_240, -2_500, 0, 10_740],
        "6100": [310_000, 140_000, 65_000, 515_000],     # Feb: 900 + 500; Mar: 650
        "6200": [100_000, 100_000, 100_000, 300_000],
        "6300": [1_200, 2_700, 1_200, 5_100],            # Feb: 12 checking + 15 card
        "6400": [30_000, 30_000, 30_000, 90_000]}
    assert {r["number"]: r["cents"] for r in pl["sections"]["Other Income"]} == {"7000": [315, 280, 295, 890]}
    assert {r["number"]: r["cents"] for r in pl["sections"]["Other Expense"]} == {"8000": [0, 7_000, 0, 7_000]}
    t = pl["totals"]
    assert t["Income"] == [650_000, 410_000, 330_000, 1_390_000]
    assert t["Expense"] == [460_865, 276_010, 205_088, 941_963]
    # Jan: 6,500 + 3.15 - (1,000 + 3,100 + 64.25 + 132.40 + 300 + 12) = 6,503.15 - 4,608.65 = 1,894.50
    # Feb: 4,100 + 2.80 - (1,000 + 1,400 + 58.10 - 25 + 300 + 27) - 70 = 4,102.80 - 2,830.10 = 1,272.70
    # Mar: 3,300 + 2.95 - (1,000 + 650 + 88.88 + 300 + 12) = 3,302.95 - 2,050.88 = 1,252.07
    assert t["Net Income"] == [189_450, 127_270, 125_207, 441_927]


def test_profit_and_loss_by_class(book):
    pl = read("profit_loss", start="2026-01-01", end="2026-03-31", by="class")
    assert pl["columns"] == ["Commercial", "HOA", "Residential", "Not specified", "Total"]
    # Commercial: ck1002 1,200. HOA: 2,500 + 4,100. Residential: 3,300 - (1,500 + 900 + 64.25 + 58.10 + 88.88) = 688.77.
    # Not specified: 3,700 + 300 + 8.90 - (3,000 + 400 + 500 + 650 + 107.40 + 900 + 51 + 70) = 4,008.90 - 5,678.40
    assert pl["totals"]["Net Income"] == [-120_000, 660_000, 68_877, -166_950, 441_927]
    pl = read("profit_loss", start="2026-01-01", end="2026-03-31", class_name="HOA")
    assert pl["totals"]["Income"] == [660_000] and pl["totals"]["Expense"] == [0]


def test_prior_year_is_retained_earnings_not_this_years_income(book):
    pl = read("profit_loss", start="2025-01-01", end="2025-12-31")
    assert {r["number"]: r["cents"] for r in pl["sections"]["Income"]} == {"4000": [420_000]}
    assert pl["totals"]["Net Income"] == [420_000]


# ---- balance sheet

@pytest.mark.parametrize("as_of, assets, liabilities, equity, net_income", [
    # assets 9,988 + 7,003.15 + 20,000 - 300; liabilities 596.65 + 15,000; equity 15,000 + 4,200 + 1,894.50
    ("2026-01-31", 3_669_115, 1_559_665, 2_109_450, 189_450),
    # assets 10,156 + 8,505.95 + 20,000 - 600; liabilities 1,144.75 + 14,550; equity 15,000 + 4,200 + 3,167.20
    ("2026-02-28", 3_806_195, 1_569_475, 2_236_720, 316_720),
    # assets 10,649.25 + 8,008.90 + 20,000 - 900; liabilities 88.88 + 14,550; equity 15,000 - 500 + 4,200 + 4,419.27
    ("2026-03-31", 3_775_815, 1_463_888, 2_311_927, 441_927),
])
def test_balance_sheet(book, as_of, assets, liabilities, equity, net_income):
    bs = read("balance_sheet", as_of=as_of)
    assert bs["balanced"] is True
    assert (bs["total_assets_cents"], bs["total_liabilities_cents"], bs["total_equity_cents"], bs["net_income_cents"]) == \
        (assets, liabilities, equity, net_income)
    assert assets == liabilities + equity


def test_balance_sheet_march_lines(book):
    bs = read("balance_sheet", as_of="2026-03-31")
    s = bs["sections"]
    assert {r["account"]: r["cents"] for r in s["Asset"]} == {
        "Operating Checking": 1_064_925, "Payroll Savings": 800_890, "Equipment": 2_000_000,
        "Equipment:Accumulated Depreciation": -90_000}
    assert {r["account"]: r["cents"] for r in s["Liability"]} == {"Desert Rewards Card": 8_888, "Equipment Loan": 1_455_000}
    assert {r["account"]: r["cents"] for r in s["Equity"]} == {
        "Owner Equity": 1_500_000, "Owner Equity:Owner Draws": -50_000, "Retained Earnings": 420_000}


# ---- general ledger for one account

def test_general_ledger_checking_january(book):
    [acct] = read("general_ledger", start="2026-01-01", end="2026-01-31", account="1000")
    assert acct["account"] == "Operating Checking" and acct["opening_cents"] == 1_000_000
    assert [(r["date"], r["amount_cents"], r["balance_cents"]) for r in acct["rows"]] == [
        ("2026-01-02", -100_000, 900_000),       # rent
        ("2026-01-06", 250_000, 1_150_000),      # HOA
        ("2026-01-08", -150_000, 1_000_000),     # check 1001
        ("2026-01-20", 300_000, 1_300_000),      # the deposit two bank lines make up
        ("2026-01-25", 70_000, 1_370_000),
        ("2026-01-26", 30_000, 1_400_000),
        ("2026-01-28", -120_000, 1_280_000),     # check 1002
        ("2026-01-29", -80_000, 1_200_000),      # card payment
        ("2026-01-30", -200_000, 1_000_000),     # transfer to savings
        ("2026-01-31", -1_200, 998_800),         # service charge from the statement
    ]                                            # the voided 01-10 entry is not there
    assert acct["closing_cents"] == 998_800
    assert [r["doc_number"] for r in acct["rows"] if r["kind"] == "check"] == ["1001", "1002"]


def test_general_ledger_card_quarter(book):
    [acct] = read("general_ledger", start="2026-01-01", end="2026-03-31", account="2100")
    # debit-positive: the card opens owing 800 (-80,000) and closes owing 88.88
    assert acct["opening_cents"] == -80_000 and acct["closing_cents"] == -8_888
    assert sum(r["amount_cents"] for r in acct["rows"]) == -8_888 + 80_000


# ---- 1099

def test_report_1099(book):
    r = read("report_1099", year=2026)
    assert r["threshold_cents"] == 200_000
    got = [(v["contact"], v["paid_cents"], v["payments"], v["box"]) for v in r["file"]]
    assert got == [
        ("Arroyo Stoneworks", 335_000, 3, "NEC 1"),          # checks 1,500 + 1,200 + 650; card 400 + 500 left out
        ("Palo Verde Properties", 300_000, 3, "MISC 1 (rents)")]   # rent 1,000 x 3 from checking
    assert r["file_total_cents"] == 635_000
    assert r["review"] == [] and r["unmarked_paid_only_for_never_1099"] == 0
    assert r["marked_but_under_threshold"] == 1                    # Ocotillo: 900 < 2,000
    assert r["payroll_left_out_cents"] == 0
    # bank payments with no vendor: the 70.00 interest on the loan payment and three 12.00 service charges
    assert r["unnamed"]["count"] == 4 and r["unnamed"]["total_cents"] == 10_600
    assert r["unnamed"]["largest"][0]["amount_cents"] == 7_000


# ---- statement package

def test_statement_package(book):
    p = book["package"]
    assert p["month"] == "2026-03" and p["sections"] == ["Cover", "Balance Sheet", "Profit and Loss", "Profit and Loss by Class"]
    assert (p["net_income_month_cents"], p["net_income_ytd_cents"], p["total_assets_cents"]) == (125_207, 441_927, 3_775_815)
    assert p["ready"] is True and p["not_reconciled_through_month_end"] == [] and p["bank_lines_in_inbox"] == 0
    pdf = book["out_dir"] / f"{BOOK} 2026-03 statements.pdf"
    assert p["path"] == str(pdf) and pdf.read_bytes()[:5] == b"%PDF-" and pdf.stat().st_size > 1000
    f = book["package_feb"]
    assert (f["net_income_month_cents"], f["net_income_ytd_cents"], f["total_assets_cents"]) == (127_270, 316_720, 3_806_195)
    assert f["sections"] == ["Cover", "Balance Sheet", "Profit and Loss"]


# ---- the steps on the way

def test_void_and_replace(book):
    dup = read("get_entry", entry=book["voided"]["entry_id"])
    assert dup["voided_at"] and dup["void_reason"] == "Duplicate of the card charge"
    assert [h["action"] for h in dup["history"]] == ["post", "void"]
    old = read("get_entry", entry=book["depreciation_replaced"]["entry_id"])
    new = read("get_entry", entry=book["depreciation_jan"]["entry_id"])
    assert old["voided_at"] and old["void_reason"] == "Wrong amount: straight line is 300.00 a month"
    assert new["replaces_id"] == old["id"] and not new["voided_at"] and new["total_cents"] == 30_000
    assert new["number"] == old["number"] + 1
    voided = read("find_entries", include_void=True, text="depreciation", limit=10)
    assert sorted(e["total_cents"] for e in voided) == [30_000, 30_000, 30_000, 33_000]


def test_bank_suggestions(book):
    s = book["jan_suggestions"]
    rent = s[("01-02", "ACH PALO VERDE PROPERTIES RENT")]
    assert (rent["kind"], rent["by"], rent["confidence"], rent["account"], rent["contact"]) == \
        ("post", "rule", 0.95, "Rent", "Palo Verde Properties")
    ck = s[("01-12", "CHECK 1001")]
    assert (ck["kind"], ck["confidence"]) == ("match", 0.99)          # same amount and check number, 4 days apart
    assert (s[("01-29", "DESERT REWARDS PAYMENT")]["kind"], s[("01-29", "DESERT REWARDS PAYMENT")]["confidence"]) == ("match", 0.97)
    assert s[("01-30", "ONLINE TRANSFER TO SAVINGS")]["confidence"] == 0.97
    # the two mobile deposits are found as the 3,000.00 deposit together
    a, b = book["jan_mobile"]
    assert a["kind"] == b["kind"] == "match" and a["confidence"] == b["confidence"] == 0.8
    assert sorted(a["group"]) == sorted(b["group"]) == sorted(book["jan_mobile_ids"])
    assert book["card_payment_suggestion"]["kind"] == "match" and book["card_payment_suggestion"]["confidence"] == 0.9
    f = book["feb_suggestions"]
    assert f[("02-02", "ACH PALO VERDE PROPERTIES RENT")]["by"] == "rule"
    assert f[("02-02", "CHECK 1002")]["confidence"] == 0.99 and f[("02-13", "CHECK 1003")]["confidence"] == 0.99
    assert book["savings_feb_suggestion"]["kind"] == "match"
    m = book["mar_card_suggestions"]
    fuel = m["GILA FUEL STOP #12"]
    # coded Fuel, Residential, Gila twice before: history, 2 of 2, confidence min(0.9, 1 x 2/3)
    assert (fuel["by"], fuel["account"], fuel["class"], fuel["contact"], fuel["confidence"]) == \
        ("history", "Operating Expenses:Fuel", "Residential", "Gila Fuel Stop", 0.67)
    assert m["PAYMENT THANK YOU"]["kind"] == "match"


def test_bank_decisions(book):
    assert book["import_jan"]["added"] == 10 and book["import_jan"]["net_cents"] == 120_000
    assert book["reimport_jan"]["added"] == 0 and book["reimport_jan"]["already_imported"] == 10
    assert "do not tie" in book["card_untied"]
    g = book["group_match"]
    assert g["matched"] and g["lines"] == 2 and g["entry_number"] == book["deposit_3000"]["number"]
    m = book["many_match"]
    assert m["matched"] and m["ledger_lines"] == 2 and m["adjustment"] is None
    assert book["match_1001"]["entry_number"] == book["check_1001"]["number"]
    feb = book["feb_posted"]
    assert [x.get("posted", False) for x in feb] == [True, False, True, False, True, True]     # checks matched, the rest posted
    assert [x.get("matched", False) for x in feb] == [False, True, False, True, False, False]
    assert book["post_suggested_mar"] == {"posted": 1, "matched": 0, "left_for_review": 2}
    # the split loan payment: 450 to the loan, 70 to interest
    pay = read("get_entry", entry=feb[4]["entry_id"])
    assert sorted((x["account"], x["amount_cents"]) for x in pay["lines"]) == [
        ("Equipment Loan", 45_000), ("Interest Expense", 7_000), ("Operating Checking", -52_000)]
    rows = read("list_bank_lines", status="all", limit=500)
    count = {}
    for r in rows:
        count[r["status"]] = count.get(r["status"], 0) + 1
    # 31 lines: checking 10 + 6 + 3, card 4 + 3 + 2, savings 1 + 1 + 1
    # posted 16: checking rent, HOA (Jan), rent, HOA, loan, transfer (Feb), rent, Ruth, card payment (Mar); card 3 + 3 + 1
    # matched 13: checking 1001, two mobile deposits, batch, card payment, transfer, 1002, 1003; card payments 2; savings 3
    assert count == {"posted": 16, "matched": 13, "excluded": 2}
    assert {r["exclude_reason"] for r in rows if r["status"] == "excluded"} == {"Hold and its release: never posted by the bank"}
    batch = next(r for r in rows if r["description"] == "DEPOSIT BATCH")
    assert [x["amount_cents"] for x in batch["also_entries"]] == [30_000]
    assert all(i["open"] == 0 for i in read("bank_inbox"))
    assert [r["name"] for r in read("list_bank_rules")] == ["Palo Verde rent"]


def test_reconciliations(book):
    s = book["rec_jan_1000_start"]
    # proven by the feed: rent, HOA, ck1001, the 3,000 deposit, 700, 300, card payment, transfer
    assert s["auto_cleared"] == 8 and [p["amount_cents"] for p in s["posted"]] == [1_200]
    assert [(u["date"], u["amount_cents"], u["doc_number"]) for u in s["uncleared"]] == [("2026-01-28", -120_000, "1002")]
    assert s["difference_cents"] == 0
    jan = book["rec_jan_1000"]
    assert jan["finished"] and jan["ties_to_books"] and jan["outstanding_count"] == 1
    # in: 2,500 + 3,000 + 700 + 300; out: 1,000 + 1,500 + 800 + 2,000 + 12
    assert jan["cleared_in"] == {"count": 4, "total_cents": 650_000}
    assert jan["cleared_out"] == {"count": 5, "total_cents": -531_200}
    assert (jan["book_balance_cents"], jan["outstanding_total_cents"], jan["ending_cents"]) == (998_800, -120_000, 1_118_800)
    feb = book["rec_feb_1000"]
    # January's uncleared check clears in February; nothing is outstanding at 2/28
    assert feb["ties_to_books"] and feb["outstanding_count"] == 0 and feb["book_balance_cents"] == feb["ending_cents"] == 1_015_600
    assert feb["cleared_out"] == {"count": 6, "total_cents": -513_200}      # 1,000 + 1,200 + 900 + 520 + 1,500 + 12
    mar = book["rec_mar_1000"]
    assert mar["ties_to_books"] and mar["outstanding_count"] == 1 and mar["outstanding_total_cents"] == -65_000
    assert (mar["book_balance_cents"], mar["ending_cents"]) == (1_064_925, 1_129_925)
    assert [u["doc_number"] for u in book["rec_mar_1000_status"]["uncleared"]] == ["1004"]
    for key, ending in (("rec_jan_1010", 700_315), ("rec_feb_1010", 850_595), ("rec_mar_1010", 800_890),
                        ("rec_jan_2100", 59_665), ("rec_feb_2100", 114_475), ("rec_mar_2100", 8_888)):
        r = book[key]
        assert r["finished"] and r["ties_to_books"] and r["outstanding_count"] == 0, key
        assert r["ending_cents"] == r["book_balance_cents"] == ending, key
    assert book["rec_jan_2100"]["cleared_out"] == {"count": 3, "total_cents": -59_665}     # 64.25 + 400 + 132.40
    recs = read("list_reconciliations")
    assert sorted((r["account"], r["kind"], r["statement_date"], r["status"]) for r in recs) == sorted(
        [(a, "baseline", "2025-12-31", "finished") for a in ("Operating Checking", "Payroll Savings", "Desert Rewards Card")] +
        [(a, "statement", d, "finished") for a in ("Operating Checking", "Payroll Savings", "Desert Rewards Card")
         for d in ("2026-01-31", "2026-02-28", "2026-03-31")])
    report = read("reconciliation_report", reconciliation_id=jan["reconciliation_id"])
    assert [(o["entry_number"], o["amount_cents"]) for o in report["outstanding"]] == [(book["check_1002"]["number"], -120_000)]


def test_closed_period_refuses(book):
    assert read("book_summary")["closed_through"] == "2026-02-28"
    for k in ("closed_post", "closed_void", "closed_replace", "closed_moved_in", "closed_check"):
        assert "closed through 2026-02-28" in book[k], k
    assert "Reopening needs a reason" in book["reopen_no_reason"]
    # nothing dated in January or February came after the close: March's work only
    assert read("find_entries", start="2026-01-01", end="2026-02-28", text="Late accrual") == []


def test_every_write_left_an_audit_row_and_dry_runs_wrote_nothing(book, conn):
    a = book["agent"]
    b = a.book_id
    one = lambda sql: conn.execute(sql, (b,)).fetchone()[0]
    # 39 entries were posted (2 of them later voided): every one has its post row, every void its void row
    assert one("select count(*) from entry where book_id = %s") == 39
    assert one("select count(*) from audit_event where book_id = %s and table_name = 'entry' and action = 'post'") == 39
    assert one("select count(*) from entry where book_id = %s and voided_at is not null") == 2
    assert one("select count(*) from audit_event where book_id = %s and table_name = 'entry' and action = 'void'") == 2
    assert one("select count(*) from entry e where book_id = %s and not exists (select 1 from audit_event x "
               "where x.table_name = 'entry' and x.row_id = e.id and x.action = 'post')") == 0
    # every bank line decided has its decision in the trail
    assert one("select count(*) from bank_line l where book_id = %s and status <> 'new' and not exists (select 1 from audit_event x "
               "where x.table_name = 'bank_line' and x.row_id = l.id and x.action in ('post', 'match', 'exclude'))") == 0
    # every reconciliation: a baseline row, or a start and a finish
    assert one("select count(*) from reconciliation r where book_id = %s and not exists (select 1 from audit_event x "
               "where x.table_name = 'reconciliation' and x.row_id = r.id and x.action in ('baseline', 'finish'))") == 0
    # every account, class and contact made by a tool is in the trail
    for t in ("account", "class", "contact"):
        assert conn.execute(f"select count(*) from {t} r where book_id = %s and not r.retained_earnings and not exists "
                            f"(select 1 from audit_event x where x.table_name = '{t}' and x.row_id = r.id and x.action = 'create')"
                            if t == "account" else
                            f"select count(*) from {t} r where book_id = %s and not exists (select 1 from audit_event x "
                            f"where x.table_name = '{t}' and x.row_id = r.id and x.action = 'create')", (b,)).fetchone()[0] == 0
    # all of it by the agent, through the tools
    rows = read("audit_log", limit=500)
    assert len(rows) == one("select count(*) from audit_event where book_id = %s") >= a.writes
    assert {(r["actor"], r["actor_kind"], r["via"]) for r in rows} == {(AGENT, "agent", "mcp")}
    assert a.dry_runs == a.writes - 1          # every write but the book itself was dry run first (add_book checked apart)
