"""Bank and card import: reading files, tie-out, de-duplication, suggestions, posting, matching, rules. Made-up data."""
import pytest

from ledger import audit, bank, commands as cmd, reports
from ledger.errors import CommandError

CSV_AMOUNT = """Account: ****1234
Date,Description,Amount,Check Number
01/05/2026,DEPOSIT MOBILE 0105,"1,200.00",
01/07/2026,POS PURCHASE ACME OFFICE SUPPLY #4411 PHOENIX AZ,-84.17,
01/09/2026,CHECK 1001,-500.00,1001
01/12/2026,ACH DEBIT VALLEY POWER CO 0112 PPD,-212.40,
"""
CSV_DEBIT_CREDIT = """Posting Date,Description,Debit,Credit
2026-01-03,TRANSFER FROM SAVINGS,,250.00
2026-01-04,ACME OFFICE SUPPLY,40.00,
"""
CARD_CSV = """Transaction Date,Description,Amount
01/10/2026,ACME OFFICE SUPPLY,35.00
01/11/2026,ACME OFFICE SUPPLY,15.50
01/20/2026,PAYMENT THANK YOU,-20.00
"""
OFX = """OFXHEADER:100
<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS><BANKTRANLIST>
<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20260115120000<TRNAMT>-19.99<FITID>A1<NAME>CLINICSOFT SUBSCRIPTION</STMTTRN>
<STMTTRN><TRNTYPE>CREDIT<DTPOSTED>20260116<TRNAMT>300.00<FITID>A2<NAME>DEPOSIT</STMTTRN>
</BANKTRANLIST><LEDGERBAL><BALAMT>1280.01<DTASOF>20260131</LEDGERBAL></STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>
"""


@pytest.fixture
def bk(conn, firm):
    firm_id, actor = firm
    b = cmd.create_book(conn, firm_id, actor, "Bank Test Clinic")
    for name, typ, num in [("Checking", "Bank", "1010"), ("Savings", "Bank", "1020"), ("Card", "Credit Card", "2100"),
                           ("Capital", "Equity", "3000"), ("Revenue", "Income", "4000"), ("Office", "Expense", "6100"),
                           ("Utilities", "Expense", "6200"), ("Wages", "Expense", "6300"), ("Software", "Expense", "6400")]:
        cmd.add_account(conn, firm_id, b, actor, name, typ, number=num)
    cmd.add_contact(conn, firm_id, b, actor, "Valley Power Co")
    cmd.add_class(conn, firm_id, b, actor, "Main")
    cmd.post_entry(conn, firm_id, b, actor, "2025-12-31", [{"account": "1010", "debit": "1000.00"}, {"account": "3000", "credit": "1000.00"}],
                   kind="opening")
    return firm_id, b, actor


def test_parsers():
    rows = bank.parse_csv(CSV_AMOUNT)
    assert [r["amount_cents"] for r in rows] == [120_000, -8_417, -50_000, -21_240]
    assert rows[2]["check_number"] == "1001" and str(rows[0]["date"]) == "2026-01-05"
    dc = bank.parse_csv(CSV_DEBIT_CREDIT)
    assert [r["amount_cents"] for r in dc] == [25_000, -4_000]
    ofx, info = bank.parse_ofx(OFX)
    assert [(r["amount_cents"], r["fitid"]) for r in ofx] == [(-1_999, "A1"), (30_000, "A2")]
    assert info["closing_cents"] == 128_001
    assert bank.payee_key("POS PURCHASE ACME OFFICE SUPPLY #4411 PHOENIX AZ") == "ACME OFFICE SUPPLY"
    assert bank.payee_key("ACH DEBIT VALLEY POWER CO 0112 PPD") == "VALLEY POWER"


def test_import_ties_out_and_dedupes(conn, bk):
    firm_id, b, actor = bk
    rows = bank.parse_csv(CSV_AMOUNT)
    with pytest.raises(CommandError, match="do not tie"):
        bank.import_lines(conn, firm_id, b, actor, "1010", rows, source="jan.csv", format="csv", opening="1000.00", closing="1400.00")
    assert conn.execute("select count(*) from bank_line where book_id = %s", (b,)).fetchone()[0] == 0
    r = bank.import_lines(conn, firm_id, b, actor, "1010", rows, source="jan.csv", format="csv", opening="1000.00", closing="1403.43")
    assert r["added"] == 4 and r["already_imported"] == 0 and not r["sign_flipped"]
    again = bank.import_lines(conn, firm_id, b, actor, "1010", rows, source="jan.csv", format="csv")
    assert again["added"] == 0 and again["already_imported"] == 4
    with pytest.raises(CommandError, match="Bank or Credit Card"):
        bank.import_lines(conn, firm_id, b, actor, "6100", rows, source="x", format="csv")


def test_card_csv_flips_and_ties(conn, bk):
    firm_id, b, actor = bk
    r = bank.import_lines(conn, firm_id, b, actor, "Card", bank.parse_csv(CARD_CSV), source="card.csv", format="csv",
                          opening="0.00", closing="30.50")
    assert r["sign_flipped"] and r["added"] == 3
    lines = bank.list_lines(conn, firm_id, b, account="Card")
    assert [x["amount_cents"] for x in lines] == [-3_500, -1_550, 2_000]


def test_post_match_exclude_undo(conn, bk):
    firm_id, b, actor = bk
    # payroll already posted as a journal entry; its bank line should match it
    cmd.post_entry(conn, firm_id, b, actor, "2026-01-09", [{"account": "Wages", "debit": "500.00"}, {"account": "1010", "credit": "500.00"}],
                   kind="payroll", doc_number="1001")
    bank.import_lines(conn, firm_id, b, actor, "1010", bank.parse_csv(CSV_AMOUNT), source="jan.csv", format="csv")
    by = {x["description"][:12]: x for x in bank.list_lines(conn, firm_id, b)}
    chk = by["CHECK 1001"]
    assert chk["suggestion"]["kind"] == "match" and chk["suggestion"]["confidence"] == 0.99
    assert by["ACH DEBIT VA"]["suggestion"] is None         # contact named, but no history yet

    out = bank.post_lines(conn, firm_id, b, actor, [
        {"line_id": chk["id"]},                                                       # takes the match
        {"line_id": by["DEPOSIT MOBI"]["id"], "account": "Revenue", "class": "Main"},
        {"line_id": by["POS PURCHASE"]["id"], "splits": [{"account": "Office", "amount": "50.00"}, {"account": "Software", "amount": "34.17"}]},
    ])
    assert out[0]["matched"] and out[1]["posted"] and out[2]["posted"]
    tb = {r["account"]: r for r in reports.trial_balance(conn, firm_id, b, "2026-01-31")["rows"]}
    assert tb["Checking"]["debit_cents"] == 100_000 - 50_000 + 120_000 - 8_417   # the match added nothing new
    assert tb["Software"]["debit_cents"] == 3_417
    entry = audit.one(conn, "select kind from entry where source = %s", (f"bank:{by['DEPOSIT MOBI']['id']}",))
    assert entry["kind"] == "deposit"

    with pytest.raises(CommandError, match="splits add up"):
        bank.post_lines(conn, firm_id, b, actor, [{"line_id": by["ACH DEBIT VA"]["id"], "splits": [{"account": "Utilities", "amount": "200.00"}]}])
    with pytest.raises(CommandError, match="already posted"):
        bank.post_lines(conn, firm_id, b, actor, [{"line_id": by["DEPOSIT MOBI"]["id"], "account": "Revenue"}])

    bank.exclude_line(conn, firm_id, b, actor, by["ACH DEBIT VA"]["id"], "Paid from the owner's account by mistake")
    bank.undo_line(conn, firm_id, b, actor, by["ACH DEBIT VA"]["id"], "Owner says it was the clinic's")
    dep = by["DEPOSIT MOBI"]["id"]
    bank.undo_line(conn, firm_id, b, actor, dep, "Wrong class")
    assert audit.one(conn, "select status, entry_id from bank_line where id = %s", (dep,)) == {"status": "new", "entry_id": None}
    assert audit.one(conn, "select voided_at from entry where source = %s", (f"bank:{dep}",))["voided_at"]
    bank.post_lines(conn, firm_id, b, actor, [{"line_id": dep, "account": "Revenue"}])   # can post again after undo

    cmd.close_books(conn, firm_id, b, actor, "2026-01-31")
    with pytest.raises(CommandError, match="closed through"):
        bank.post_lines(conn, firm_id, b, actor, [{"line_id": by["ACH DEBIT VA"]["id"], "account": "Utilities"}])


def test_undo_after_entry_voided_or_replaced(conn, bk):
    """An entry Banking added, then voided or replaced by hand: undo releases the line instead of failing."""
    firm_id, b, actor = bk
    bank.import_lines(conn, firm_id, b, actor, "1010", bank.parse_csv(CSV_AMOUNT), source="jan.csv", format="csv")
    by = {x["description"][:12]: x for x in bank.list_lines(conn, firm_id, b)}
    dep, pos = by["DEPOSIT MOBI"]["id"], by["POS PURCHASE"]["id"]
    bank.post_lines(conn, firm_id, b, actor, [{"line_id": dep, "account": "Revenue"}, {"line_id": pos, "account": "Office"}])
    dep_entry = audit.one(conn, "select id from entry where source = %s", (f"bank:{dep}",))["id"]
    pos_entry = audit.one(conn, "select id from entry where source = %s", (f"bank:{pos}",))["id"]

    cmd.void_entry(conn, firm_id, b, actor, dep_entry, "Entered twice")
    cmd.replace_entry(conn, firm_id, b, actor, pos_entry, "2026-01-07",
                      [{"account": "Software", "debit": "84.17"}, {"account": "1010", "credit": "84.17"}], reason="Wrong account")
    voids = conn.execute("select count(*) from entry where book_id = %s and voided_at is not null", (b,)).fetchone()[0]

    for line in (dep, pos):
        assert bank.undo_line(conn, firm_id, b, actor, line, "Redo it")["status"] == "new"
        assert audit.one(conn, "select status, entry_id from bank_line where id = %s", (line,)) == {"status": "new", "entry_id": None}
    assert conn.execute("select count(*) from entry where book_id = %s and voided_at is not null", (b,)).fetchone()[0] == voids
    bank.post_lines(conn, firm_id, b, actor, [{"line_id": dep, "account": "Revenue"}])   # can post again


def test_history_rules_and_post_suggested(conn, bk):
    firm_id, b, actor = bk
    # three months of the power bill coded by hand
    for m in (1, 2, 3):
        bank.import_lines(conn, firm_id, b, actor, "1010", [{"date": f"2026-0{m}-12", "amount": f"-21{m}.00",
                                                            "description": f"ACH DEBIT VALLEY POWER CO 0{m}12 PPD"}], source=f"m{m}")
        ln = bank.list_lines(conn, firm_id, b, text="VALLEY")[0]
        bank.post_lines(conn, firm_id, b, actor, [{"line_id": ln["id"], "account": "Utilities", "contact": "Valley Power Co"}])
    r = bank.import_lines(conn, firm_id, b, actor, "1010", [
        {"date": "2026-04-12", "amount": "-230.00", "description": "ACH DEBIT VALLEY POWER CO 0412 PPD"},
        {"date": "2026-04-15", "amount": "-19.99", "description": "CLINICSOFT SUBSCRIPTION"},
        {"date": "2026-04-20", "amount": "-75.00", "description": "SOMETHING NEW"}], source="apr")
    assert r["suggested"] == {"history": 1, "none": 2}
    v = bank.list_lines(conn, firm_id, b, text="VALLEY")[0]["suggestion"]
    assert v["account"] == "Utilities" and v["confidence"] == 0.9 and v["contact"] == "Valley Power Co"
    assert bank.propose_rules(conn, firm_id, b) == [{"match_text": "VALLEY POWER", "account": "Utilities", "bank_account": "Checking",
                                                    "times": 3, "example": "ACH DEBIT VALLEY POWER CO 0112 PPD"}]
    bank.add_rule(conn, firm_id, b, actor, "clinicsoft", "Software", direction="out")
    soft = bank.list_lines(conn, firm_id, b, text="CLINICSOFT")[0]["suggestion"]
    assert soft["by"] == "rule" and soft["account"] == "Software"
    # an agent's suggestion for the new one is kept, and not overwritten by suggest
    new = bank.list_lines(conn, firm_id, b, text="SOMETHING")[0]
    bank.set_suggestion(conn, firm_id, b, actor, new["id"], "Office", reason="Receipt in the packet: printer toner", confidence=0.7)
    bank.suggest(conn, firm_id, b)
    assert bank.list_lines(conn, firm_id, b, text="SOMETHING")[0]["suggestion"]["by"] == "agent"
    assert len(bank.list_lines(conn, firm_id, b, max_confidence=0.95)) == 2      # needs review: history 0.9 and agent 0.7
    done = bank.post_suggested(conn, firm_id, b, actor, min_confidence=0.95)
    assert done == {"posted": 1, "matched": 0, "left_for_review": 2}


def test_transfer_between_accounts_matches_the_other_side(conn, bk):
    firm_id, b, actor = bk
    bank.import_lines(conn, firm_id, b, actor, "1010", [{"date": "2026-02-01", "amount": "-300.00", "description": "TRANSFER TO SAVINGS"}], source="c")
    out_line = bank.list_lines(conn, firm_id, b)[0]
    bank.post_lines(conn, firm_id, b, actor, [{"line_id": out_line["id"], "account": "Savings"}])
    assert audit.one(conn, "select kind from entry where source = %s", (f"bank:{out_line['id']}",))["kind"] == "transfer"
    bank.import_lines(conn, firm_id, b, actor, "Savings", [{"date": "2026-02-02", "amount": "300.00", "description": "TRANSFER FROM CHECKING"}], source="s")
    s = bank.list_lines(conn, firm_id, b, account="Savings")[0]["suggestion"]
    assert s["kind"] == "match" and s["confidence"] == 0.9


def test_undo_refused_while_the_other_side_is_matched_to_the_entry(conn, bk):
    """Undoing the posted side of a transfer would void the entry under the matched side: refused until that match is undone."""
    firm_id, b, actor = bk
    bank.import_lines(conn, firm_id, b, actor, "1010", [{"date": "2026-02-01", "amount": "-300.00", "description": "TRANSFER TO SAVINGS"}], source="c")
    out_line = bank.list_lines(conn, firm_id, b)[0]["id"]
    bank.post_lines(conn, firm_id, b, actor, [{"line_id": out_line, "account": "Savings"}])
    bank.import_lines(conn, firm_id, b, actor, "Savings", [{"date": "2026-02-02", "amount": "300.00", "description": "TRANSFER FROM CHECKING"}], source="s")
    sav = bank.list_lines(conn, firm_id, b, account="Savings")[0]
    bank.match_line(conn, firm_id, b, actor, sav["id"], sav["suggestion"]["line_id"])
    entry = audit.one(conn, "select entry_id from bank_line where id = %s", (out_line,))["entry_id"]

    with pytest.raises(CommandError, match="Another bank line is matched to entry"):
        bank.undo_line(conn, firm_id, b, actor, out_line, "Wrong account")
    assert audit.one(conn, "select voided_at from entry where id = %s", (entry,))["voided_at"] is None

    bank.undo_line(conn, firm_id, b, actor, sav["id"], "Redo the transfer")     # the matched side goes first
    assert bank.undo_line(conn, firm_id, b, actor, out_line, "Wrong account")["status"] == "new"
    assert audit.one(conn, "select voided_at from entry where id = %s", (entry,))["voided_at"] is not None


def test_ofx_import_uses_its_balance(conn, bk, tmp_path):
    firm_id, b, actor = bk
    f = tmp_path / "jan.qfx"
    f.write_text(OFX, encoding="utf-8")
    with pytest.raises(CommandError, match="do not tie"):
        bank.import_file(conn, firm_id, b, actor, "1010", str(f), opening="999.00")
    r = bank.import_file(conn, firm_id, b, actor, "1010", str(f), opening="1000.00")
    assert r["added"] == 2 and r["net_cents"] == 28_001
    assert bank.import_file(conn, firm_id, b, actor, "1010", str(f))["already_imported"] == 2   # same FITIDs


def test_agent_split_suggestion_posts_as_split(conn, bk):
    firm_id, b, actor = bk
    bank.import_lines(conn, firm_id, b, actor, "1010", bank.parse_csv(CSV_AMOUNT), source="jan.csv", format="csv")
    pos = next(x for x in bank.list_lines(conn, firm_id, b) if x["description"].startswith("POS"))
    with pytest.raises(CommandError, match="add up to"):
        bank.set_suggestion(conn, firm_id, b, actor, pos["id"], reason="split", splits=[{"account": "Office", "amount": "50.00"}])
    s = bank.set_suggestion(conn, firm_id, b, actor, pos["id"], reason="receipt shows paper and a license", confidence=0.95,
                            splits=[{"account": "Office", "amount": "50.00"}, {"account": "Software", "amount": "34.17", "class": "Main"}])
    assert len(s["splits"]) == 2
    bank.suggest(conn, firm_id, b)                                # an agent's suggestion is never overwritten
    again = next(x for x in bank.list_lines(conn, firm_id, b) if x["id"] == pos["id"])
    assert again["suggestion"]["by"] == "agent" and len(again["suggestion"]["splits"]) == 2
    out = bank.post_suggested(conn, firm_id, b, actor)
    assert out["posted"] == 1
    tb = {r["account"]: r["debit_cents"] for r in reports.trial_balance(conn, firm_id, b, "2026-01-31")["rows"]}
    assert tb["Office"] == 5_000 and tb["Software"] == 3_417


def test_lumped_deposit_lines_match_one_by_one(conn, bk):
    firm_id, b, actor = bk
    # the books show the month's two deposits as one deposit on the 31st, a line per bank deposit
    cmd.post_entry(conn, firm_id, b, actor, "2026-01-31", [{"account": "1010", "debit": "1500.00"},
                   {"account": "Revenue", "credit": "1200.00"}, {"account": "Revenue", "credit": "300.00"}], kind="deposit")
    bank.import_lines(conn, firm_id, b, actor, "1010", [
        {"date": "2026-01-05", "amount": "1200.00", "description": "DEPOSIT"},
        {"date": "2026-01-16", "amount": "300.00", "description": "DEPOSIT"},
        {"date": "2026-01-17", "amount": "-300.00", "description": "WITHDRAWAL"}], source="jan.pdf")
    lines = bank.list_lines(conn, firm_id, b)
    by = {(x["description"], x["amount_cents"]): x for x in lines}
    assert by[("DEPOSIT", 120_000)]["suggestion"]["kind"] == "match"
    assert by[("DEPOSIT", 30_000)]["suggestion"]["kind"] == "match"
    assert by[("WITHDRAWAL", -30_000)]["suggestion"] is None        # wrong direction: not part of the deposit
    out = bank.post_suggested(conn, firm_id, b, actor, min_confidence=0.85)
    assert out == {"posted": 0, "matched": 2, "left_for_review": 1}
    tb = {r["account"]: r["debit_cents"] for r in reports.trial_balance(conn, firm_id, b, "2026-01-31")["rows"]}
    assert tb["Checking"] == 250_000                                   # nothing posted twice
    with pytest.raises(CommandError, match="same amount"):
        bank.match_line(conn, firm_id, b, actor, by[("WITHDRAWAL", -30_000)]["id"], by[("DEPOSIT", 30_000)]["suggestion"]["line_id"])


def test_subsets():
    found, done = bank._subsets([100, 200, 300], 300)
    assert found == [[0, 1]] and done                                   # 300 alone is a single match, not a group
    found, done = bank._subsets([100, 200, 100, 200], 300)
    assert len(found) == 2 and done                                     # two ways: ambiguous
    assert bank._subsets([100, 200], 50) == ([], True)
    assert bank._subsets(list(range(1, 25)), 150, budget=5)[1] is False


def test_lumped_deposit_line_matched_by_a_group(conn, bk):
    import psycopg
    firm_id, b, actor = bk
    # one deposit on the 31st: a line for three bank deposits together, a line for one more
    cmd.post_entry(conn, firm_id, b, actor, "2026-01-31", [{"account": "1010", "debit": "2012.34"},
                   {"account": "Revenue", "credit": "1500.00"}, {"account": "Revenue", "credit": "512.34"}], kind="deposit")
    bank.import_lines(conn, firm_id, b, actor, "1010", [
        {"date": "2026-01-04", "amount": "700.00", "description": "TRANSFER FROM X6126"},
        {"date": "2026-01-11", "amount": "450.00", "description": "TRANSFER FROM X6126"},
        {"date": "2026-01-12", "amount": "-80.00", "description": "WITHDRAWAL"},
        {"date": "2026-01-20", "amount": "350.00", "description": "TRANSFER FROM X6126"},
        {"date": "2026-01-25", "amount": "512.34", "description": "DDA REGULAR DEPOSIT"}], source="jan.pdf")
    lines = {x["amount_cents"]: x for x in bank.list_lines(conn, firm_id, b)}
    grp = [lines[c] for c in (70_000, 45_000, 35_000)]
    assert all(x["suggestion"]["kind"] == "match" and len(x["suggestion"]["group"]) == 3 for x in grp)
    assert {x["suggestion"]["confidence"] for x in grp} == {0.8}
    assert len({x["suggestion"]["line_id"] for x in grp}) == 1
    assert lines[51_234]["suggestion"]["confidence"] == 0.85 and "group" not in lines[51_234]["suggestion"]
    assert lines[-8_000]["suggestion"] is None
    # matching one member matches the group; the others are skipped, not refused
    out = bank.post_lines(conn, firm_id, b, actor, [{"line_id": x["id"]} for x in grp])
    assert len(out) == 1 and out[0]["lines"] == 3
    assert {x["status"] for x in bank.list_lines(conn, firm_id, b, status="all") if x["amount_cents"] in (70_000, 45_000, 35_000)} == {"matched"}
    # undoing one member puts the whole group back
    assert bank.undo_line(conn, firm_id, b, actor, grp[1]["id"], "check")["lines"] == 3
    assert len(bank.list_lines(conn, firm_id, b)) == 5
    target = grp[0]["suggestion"]["line_id"]
    with pytest.raises(CommandError, match="add up to"):
        bank.match_line(conn, firm_id, b, actor, grp[0]["id"], target, with_lines=[grp[1]["id"]])
    # the database refuses a group that does not add up, whatever writes it
    with pytest.raises(psycopg.errors.RaiseException, match="does not equal"):
        conn.execute("update bank_line set status = 'matched', line_id = %s where id = %s", (target, grp[0]["id"]))
    r = bank.match_line(conn, firm_id, b, actor, grp[0]["id"], target, with_lines=[grp[1]["id"], grp[2]["id"]])
    assert r["lines"] == 3
    out = bank.post_suggested(conn, firm_id, b, actor, min_confidence=0.85)
    assert out == {"posted": 0, "matched": 1, "left_for_review": 1}
    tb = {r["account"]: r["debit_cents"] for r in reports.trial_balance(conn, firm_id, b, "2026-01-31")["rows"]}
    assert tb["Checking"] == 301_234                                   # nothing posted twice


def test_bank_side_line_matched_by_a_group(conn, bk):
    firm_id, b, actor = bk
    cmd.post_entry(conn, firm_id, b, actor, "2026-01-30", [{"account": "1010", "debit": "900.00"},
                   {"account": "Revenue", "credit": "900.00"}], kind="deposit")
    bank.import_lines(conn, firm_id, b, actor, "1010", [
        {"date": "2026-01-28", "amount": "400.00", "description": "DEPOSIT"},
        {"date": "2026-01-29", "amount": "500.00", "description": "DEPOSIT"}], source="jan.pdf")
    lines = bank.list_lines(conn, firm_id, b)
    assert all(x["suggestion"]["kind"] == "match" and len(x["suggestion"]["group"]) == 2 for x in lines)
    out = bank.post_suggested(conn, firm_id, b, actor, min_confidence=0.8)
    assert out == {"posted": 0, "matched": 2, "left_for_review": 0}
