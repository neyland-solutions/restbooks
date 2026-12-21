"""The Banking screen's API: tiles, lists, upload with tie-out, post, match (one line and a group), exclude, undo,
accept-all, rules. Made-up data only."""
import pytest
from starlette.testclient import TestClient

from ledger import commands as cmd
from ledger.web.app import create_app

BASE = "http://127.0.0.1:8765"
CSV = """Date,Description,Amount,Check Number
01/05/2026,DEPOSIT MOBILE 0105,300.00,
01/06/2026,DEPOSIT MOBILE 0106,400.00,
01/07/2026,POS PURCHASE ACME OFFICE SUPPLY #4411,-84.17,
01/09/2026,CHECK 1001,-500.00,1001
01/12/2026,ACH DEBIT VALLEY POWER CO 0112,-212.40,
01/13/2026,ACH DEBIT VALLEY POWER CO 0113,-20.00,
"""
OFX = """OFXHEADER:100
<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS><BANKTRANLIST>
<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20260215120000<TRNAMT>-19.99<FITID>A1<NAME>CLINICSOFT SUBSCRIPTION</STMTTRN>
</BANKTRANLIST><LEDGERBAL><BALAMT>863.44<DTASOF>20260228</LEDGERBAL></STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>
"""


@pytest.fixture
def web(conn, books):
    """(client, book id, write headers). The book has an opening balance, a check already entered (number 1001)
    and January's deposits booked as one $700 deposit."""
    firm_id, b, actor = books
    cmd.add_contact(conn, firm_id, b, actor, "Valley Power Co")
    cmd.add_class(conn, firm_id, b, actor, "Main")
    cmd.post_entry(conn, firm_id, b, actor, "2025-12-31", [{"account": "1000", "debit": "1000.00"}, {"account": "3000", "credit": "1000.00"}],
                   kind="opening")
    cmd.post_entry(conn, firm_id, b, actor, "2026-01-08", [{"account": "6100", "debit": "500.00"}, {"account": "1000", "credit": "500.00"}],
                   kind="check", doc_number="1001", memo="Dental supplies")
    cmd.post_entry(conn, firm_id, b, actor, "2026-01-31", [{"account": "1000", "debit": "700.00"}, {"account": "4000", "credit": "700.00"}],
                   kind="deposit", memo="January deposits")
    name = conn.execute("select name from firm where id = %s", (firm_id,)).fetchone()[0]
    client = TestClient(create_app(conn, firm=name, staff="Web Tester"), base_url=BASE)
    token = client.get("/api/session").json()["token"]
    return client, str(b), {"X-Ledger-Token": token, "Origin": BASE}


def upload(client, b, ok, text=CSV, name="january.csv", **fields):
    return client.post(f"/api/books/{b}/bank/import", files={"file": (name, text.encode(), "text/csv")},
                       data={"account": "1000", **{k: str(v) for k, v in fields.items()}}, headers=ok)


@pytest.fixture
def feed(web):
    """The January file imported: (client, book id, headers, {description: line})."""
    client, b, ok = web
    r = upload(client, b, ok, opening="1000.00", closing="883.43", dry_run="false")
    assert r.status_code == 200, r.text
    return client, b, ok, review(client, b)


def review(client, b, tab="review", **params):
    rows = client.get(f"/api/books/{b}/bank/lines", params={"tab": tab, **params}).json()["lines"]
    return {r["description"]: r for r in rows}


def test_writes_need_the_token_and_the_same_origin(feed):
    client, b, ok, lines = feed
    line = lines["ACH DEBIT VALLEY POWER CO 0112"]["id"]
    body = {"reason": "Not ours", "dry_run": False}
    url = f"/api/books/{b}/bank/lines/{line}/exclude"
    assert client.post(url, json=body).status_code == 403
    assert client.post(url, json=body, headers={**ok, "X-Ledger-Token": "wrong"}).status_code == 403
    assert client.post(url, json=body, headers={**ok, "Origin": "http://evil.example"}).status_code == 403
    # the upload route is not a core route: the same guard still stands in front of it
    r = client.post(f"/api/books/{b}/bank/import", files={"file": ("x.csv", CSV.encode(), "text/csv")}, data={"account": "1000"})
    assert r.status_code == 403
    assert client.post(f"/api/books/{b}/bank/post", json={"items": [{"line_id": line, "account": "6100"}], "dry_run": False}).status_code == 403
    assert len(review(client, b)) == 6                                    # nothing was decided
    assert client.post(url, json=body, headers=ok).status_code == 200


def test_upload_dry_run_tie_out_and_save(web):
    client, b, ok = web
    assert not any(a["feed"] for a in client.get(f"/api/books/{b}/bank/accounts").json())   # every money account has a card; no feed yet
    # a dry run reads the file, checks the tie-out and saves nothing
    r = upload(client, b, ok, opening="1000.00", closing="883.43")
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["dry_run"] is True and out["saved"] is False
    assert out["would_return"]["added"] == 6 and out["would_return"]["net_cents"] == -11_657
    assert out["would_return"]["suggested"] == {"match": 3, "none": 3}     # the check, and two deposits as a group
    assert review(client, b) == {}
    # balances that do not tie refuse the import, also when asked to save
    r = upload(client, b, ok, opening="1000.00", closing="900.00", dry_run="false")
    assert r.status_code == 400 and "do not tie" in r.json()["error"] and review(client, b) == {}
    # no file, an empty file, no account, one balance without the other
    assert client.post(f"/api/books/{b}/bank/import", data={"account": "1000"}, headers=ok).status_code == 400
    assert upload(client, b, ok, text="  ").status_code == 400
    r = client.post(f"/api/books/{b}/bank/import", files={"file": ("a.csv", CSV.encode(), "text/csv")}, headers=ok)
    assert r.status_code == 400 and "account" in r.json()["error"]
    assert "both" in upload(client, b, ok, opening="1000.00").json()["error"]
    assert "Bank or Credit Card" in upload(client, b, ok, account="6100").json()["error"]
    # the save
    r = upload(client, b, ok, opening="1000.00", closing="883.43", dry_run="false")
    assert r.json()["saved"] is True and r.json()["result"]["added"] == 6
    assert len(review(client, b)) == 6
    again = upload(client, b, ok, dry_run="false").json()["result"]
    assert again["added"] == 0 and again["already_imported"] == 6          # the same file twice adds nothing
    # an OFX file brings its own closing balance; the source is the file's own name, not a temp path
    r = upload(client, b, ok, text=OFX, name="C:\\Users\\someone\\feb.qfx", opening="883.43", dry_run="false")
    assert r.status_code == 200 and r.json()["result"]["added"] == 1, r.text
    assert any(a["after"].get("source") == "feb.qfx" for a in client.get(f"/api/books/{b}/audit").json() if a["action"] == "import")


def test_tiles_lists_and_candidates(feed):
    client, b, ok, lines = feed
    [tile] = [a for a in client.get(f"/api/books/{b}/bank/accounts").json() if a["feed"]]
    assert tile["name"] == "Checking" and tile["type"] == "Bank" and tile["open"] == 6 and tile["ready"] == 1
    assert tile["book_balance_cents"] == 120_000 and tile["statement_balance_cents"] is None and tile["done"] == 0
    assert client.get(f"/api/books/{b}/bank/inbox").json()[0]["open"] == 6
    # newest first, with the suggestion spelled out
    rows = client.get(f"/api/books/{b}/bank/lines", params={"tab": "review", "account": tile["id"]}).json()["lines"]
    assert [r["txn_date"] for r in rows] == sorted((r["txn_date"] for r in rows), reverse=True) and len(rows) == 6
    check = lines["CHECK 1001"]["suggestion"]
    assert check["kind"] == "match" and check["confidence"] == 0.99 and check["entry"]["category"] == "Supplies"
    assert check["entry"]["memo"] == "Dental supplies"
    group = lines["DEPOSIT MOBILE 0105"]["suggestion"]
    assert group["kind"] == "match" and sorted(group["group"]) == sorted([lines["DEPOSIT MOBILE 0105"]["id"], lines["DEPOSIT MOBILE 0106"]["id"]])
    assert lines["ACH DEBIT VALLEY POWER CO 0112"]["suggestion"] is None
    assert list(review(client, b, text="acme")) == ["POS PURCHASE ACME OFFICE SUPPLY #4411"]
    assert client.get(f"/api/books/{b}/bank/lines", params={"tab": "nope"}).status_code == 400
    # the check's candidates: the entry already in the books, marked as the suggested one
    c = client.get(f"/api/books/{b}/bank/lines/{lines['CHECK 1001']['id']}/candidates", params={"date": "2026-01-09"}).json()
    assert [(x["how"], x["suggested"], x["doc_number"], x["amount_cents"]) for x in c["candidates"]] == [("same", True, "1001", -50_000)]
    assert c["candidates"][0]["ledger_line_id"] == check["line_id"]
    # a $300 deposit could be part of the $700 one: a group, with the other open deposit offered
    c = client.get(f"/api/books/{b}/bank/lines/{lines['DEPOSIT MOBILE 0105']['id']}/candidates").json()
    assert [(x["how"], x["needs_cents"], x["suggested"]) for x in c["candidates"]] == [("group", 70_000, True)]
    assert [x["description"] for x in c["open_lines"]] == ["DEPOSIT MOBILE 0106"]
    r = client.get(f"/api/books/{b}/bank/lines/00000000-0000-0000-0000-000000000000/candidates")
    assert r.status_code == 400 and "not open" in r.json()["error"]


def test_post_dry_run_save_split_exclude_and_undo(feed):
    client, b, ok, lines = feed
    power, small, acme = (lines["ACH DEBIT VALLEY POWER CO 0112"], lines["ACH DEBIT VALLEY POWER CO 0113"],
                          lines["POS PURCHASE ACME OFFICE SUPPLY #4411"])
    url = f"/api/books/{b}/bank/post"
    item = {"line_id": power["id"], "account": "6100", "contact": "Valley Power Co", "class": "Main", "memo": "January power"}
    # the dry run says what would post and leaves the line open
    r = client.post(url, json={"items": [item]}, headers=ok).json()
    assert r["dry_run"] is True and r["would_return"][0]["posted"] is True and len(review(client, b)) == 6
    r = client.post(url, json={"items": [item], "dry_run": False}, headers=ok).json()
    assert r["saved"] is True and r["result"][0]["posted"] is True
    entry = client.get(f"/api/books/{b}/entries/{r['result'][0]['entry_number']}").json()
    assert entry["contact"] == "Valley Power Co" and entry["memo"] == "January power" and entry["total_cents"] == 21_240
    assert {ln["class"] for ln in entry["lines"] if ln["account"] == "Supplies"} == {"Main"}
    # a split must add up to the line
    bad = {"line_id": acme["id"], "splits": [{"account": "6100", "amount": "50.00"}, {"account": "6510", "amount": "30.00"}]}
    r = client.post(url, json={"items": [bad], "dry_run": False}, headers=ok)
    assert r.status_code == 400 and "add up" in r.json()["error"]
    good = {"line_id": acme["id"], "splits": [{"account": "6100", "amount": "50.00"}, {"account": "6510", "amount": "34.17", "memo": "Uniforms"}]}
    assert client.post(url, json={"items": [good], "dry_run": False}, headers=ok).json()["saved"] is True
    done = client.get(f"/api/books/{b}/bank/lines", params={"tab": "done"}).json()["lines"]
    assert [(d["status"], d["entry"]["category"]) for d in done] == [("posted", "Supplies"), ("posted", "Split (2 accounts)")]
    # a line with nothing suggested and no account is refused; so is a request with no items
    assert "no suggestion" in client.post(url, json={"items": [{"line_id": small["id"]}], "dry_run": False}, headers=ok).json()["error"]
    assert client.post(url, json={"items": []}, headers=ok).status_code == 400
    # exclude needs a reason; undo puts the line back
    ex = f"/api/books/{b}/bank/lines/{small['id']}/exclude"
    assert client.post(ex, json={"dry_run": False}, headers=ok).status_code == 400
    assert client.post(ex, json={"reason": "Owner's own bill"}, headers=ok).json()["dry_run"] is True
    assert review(client, b, tab="excluded") == {}
    assert client.post(ex, json={"reason": "Owner's own bill", "dry_run": False}, headers=ok).json()["result"]["excluded"] is True
    [gone] = client.get(f"/api/books/{b}/bank/lines", params={"tab": "excluded"}).json()["lines"]
    assert gone["exclude_reason"] == "Owner's own bill" and gone["id"] == small["id"]
    un = f"/api/books/{b}/bank/lines/{small['id']}/undo"
    assert client.post(un, json={"dry_run": False}, headers=ok).status_code == 400            # needs a reason
    assert client.post(un, json={"reason": "It is ours"}, headers=ok).json()["would_return"]["status"] == "new"
    assert len(review(client, b, tab="excluded")) == 1                                         # that was the dry run
    assert client.post(un, json={"reason": "It is ours", "dry_run": False}, headers=ok).json()["saved"] is True
    assert review(client, b, tab="excluded") == {}
    # undoing a posted line voids its entry and the line is open again
    un = f"/api/books/{b}/bank/lines/{power['id']}/undo"
    assert client.post(un, json={"reason": "Wrong account", "dry_run": False}, headers=ok).json()["result"]["status"] == "new"
    assert client.get(f"/api/books/{b}/entries/{entry['number']}").json()["voided_at"] is not None
    tile = [a for a in client.get(f"/api/books/{b}/bank/accounts").json() if a["feed"]][0]
    assert (tile["open"], tile["done"], tile["excluded"]) == (5, 1, 0)


def test_match_one_line(feed):
    client, b, ok, lines = feed
    check = lines["CHECK 1001"]
    url = f"/api/books/{b}/bank/lines/{check['id']}/match"
    target = check["suggestion"]["line_id"]
    r = client.post(url, json={"ledger_line_id": target}, headers=ok).json()
    assert r["dry_run"] is True and r["would_return"]["matched"] is True and "CHECK 1001" in review(client, b)
    # a ledger line for another amount is refused
    other = client.get(f"/api/books/{b}/bank/lines/{lines['DEPOSIT MOBILE 0105']['id']}/candidates").json()["candidates"][0]
    r = client.post(url, json={"ledger_line_id": other["ledger_line_id"], "dry_run": False}, headers=ok)
    assert r.status_code == 400 and "same amount" in r.json()["error"]
    r = client.post(url, json={"ledger_line_id": target, "dry_run": False}, headers=ok).json()
    assert r["saved"] is True and r["result"]["lines"] == 1
    [done] = client.get(f"/api/books/{b}/bank/lines", params={"tab": "done"}).json()["lines"]
    assert done["status"] == "matched" and done["entry"]["category"] == "Supplies" and done["matched_with"] == []
    assert done["entry"]["number"] == r["result"]["entry_number"]
    # nothing new was posted: the books still hold the three entries of the fixture
    assert client.get(f"/api/books/{b}").json()["entries"] == 3
    assert client.post(url, json={"ledger_line_id": target, "dry_run": False}, headers=ok).status_code == 400   # already matched


def test_match_a_group(feed):
    client, b, ok, lines = feed
    first, second = lines["DEPOSIT MOBILE 0105"], lines["DEPOSIT MOBILE 0106"]
    target = client.get(f"/api/books/{b}/bank/lines/{first['id']}/candidates").json()["candidates"][0]["ledger_line_id"]
    url = f"/api/books/{b}/bank/lines/{first['id']}/match"
    # alone, $300 is not the $700 deposit
    r = client.post(url, json={"ledger_line_id": target, "with_line_ids": [], "dry_run": False}, headers=ok)
    assert r.status_code == 400 and "$700.00" in r.json()["error"]
    assert client.post(url, json={"ledger_line_id": target, "with_line_ids": "x"}, headers=ok).status_code == 400
    r = client.post(url, json={"ledger_line_id": target, "with_line_ids": [second["id"]]}, headers=ok).json()
    assert r["dry_run"] is True and r["would_return"]["lines"] == 2 and len(review(client, b)) == 6
    r = client.post(url, json={"ledger_line_id": target, "with_line_ids": [second["id"]], "dry_run": False}, headers=ok).json()
    assert r["saved"] is True and sorted(r["result"]["line_ids"]) == sorted([first["id"], second["id"]])
    done = {d["description"]: d for d in client.get(f"/api/books/{b}/bank/lines", params={"tab": "done"}).json()["lines"]}
    assert done["DEPOSIT MOBILE 0105"]["matched_with"] == [second["id"]] and done["DEPOSIT MOBILE 0106"]["matched_with"] == [first["id"]]
    assert done["DEPOSIT MOBILE 0105"]["entry"]["memo"] == "January deposits"
    # undoing one puts the whole group back
    r = client.post(f"/api/books/{b}/bank/lines/{second['id']}/undo", json={"reason": "Check again", "dry_run": False}, headers=ok).json()
    assert r["result"]["lines"] == 2 and len(review(client, b)) == 6
    # the group suggestion, accepted through post, matches both at once
    r = client.post(f"/api/books/{b}/bank/post", json={"items": [{"line_id": first["id"]}, {"line_id": second["id"]}], "dry_run": False},
                    headers=ok).json()
    assert [x["lines"] for x in r["result"]] == [2] and len(review(client, b)) == 4


def test_exclude_several_at_once(feed):
    client, b, ok, lines = feed
    ids = [lines["DEPOSIT MOBILE 0105"]["id"], lines["CHECK 1001"]["id"]]
    url = f"/api/books/{b}/bank/exclude"
    assert client.post(url, json={"line_ids": ids}, headers=ok).status_code == 400              # no reason
    assert client.post(url, json={"line_ids": [], "reason": "x"}, headers=ok).status_code == 400
    r = client.post(url, json={"line_ids": ids, "reason": "Other entity"}, headers=ok).json()
    assert r["dry_run"] is True and len(r["would_return"]) == 2 and len(review(client, b)) == 6
    # all or none: one bad id and nothing is excluded
    r = client.post(url, json={"line_ids": ids + ["00000000-0000-0000-0000-000000000000"], "reason": "Other entity", "dry_run": False}, headers=ok)
    assert r.status_code == 400 and len(review(client, b)) == 6
    assert client.post(url, json={"line_ids": ids, "reason": "Other entity", "dry_run": False}, headers=ok).json()["saved"] is True
    assert len(review(client, b)) == 4 and len(review(client, b, tab="excluded")) == 2


def test_accept_all_above_a_confidence(feed):
    client, b, ok, lines = feed
    url = f"/api/books/{b}/bank/post-suggested"
    # the preview counts and changes nothing
    r = client.post(url, json={"min_confidence": 0.95, "account": "1000"}, headers=ok).json()
    assert r == {"dry_run": True, "saved": False, "would_return": {"posted": 0, "matched": 1, "left_for_review": 5}}
    r = client.post(url, json={"min_confidence": 0.8}, headers=ok).json()
    assert r["would_return"] == {"posted": 0, "matched": 3, "left_for_review": 3} and len(review(client, b)) == 6
    assert client.post(url, json={"min_confidence": 95}, headers=ok).status_code == 400         # a fraction, not a percent
    assert client.post(url, json={"min_confidence": "high"}, headers=ok).status_code == 400
    r = client.post(url, json={"min_confidence": 0.95, "dry_run": False}, headers=ok).json()
    assert r["saved"] is True and r["result"] == {"posted": 0, "matched": 1, "left_for_review": 5}
    assert "CHECK 1001" not in review(client, b) and len(review(client, b, tab="done")) == 1


def test_rules(feed):
    client, b, ok, lines = feed
    url = f"/api/books/{b}/bank/rules"
    assert client.get(url).json() == [] and client.get(f"{url}/proposed").json() == []
    rule = {"match_text": "valley power", "account": "6100", "bank_account": "1000", "direction": "out", "contact": "Valley Power Co",
            "class": "Main", "memo": "Power"}
    assert client.post(url, json={"account": "6100"}, headers=ok).status_code == 400            # no words to look for
    assert "direction" in client.post(url, json={**rule, "direction": "sideways"}, headers=ok).json()["error"]
    r = client.post(url, json=rule, headers=ok).json()
    assert r["dry_run"] is True and r["would_return"]["resuggested"]["rule"] == 2 and client.get(url).json() == []
    r = client.post(url, json={**rule, "dry_run": False}, headers=ok).json()
    [listed] = client.get(url).json()
    assert listed["id"] == r["result"]["rule_id"] and listed["account"] == "Supplies" and listed["bank_account"] == "Checking"
    assert listed["hits_open"] == 2 and listed["active"] is True and listed["contact"] == "Valley Power Co"
    s = next(x for x in client.get(f"/api/books/{b}/bank/lines").json()["lines"] if x["amount_cents"] == -21_240)["suggestion"]
    assert (s["kind"], s["by"], s["account"], s["contact"], s["class"], s["confidence"]) == ("post", "rule", "Supplies", "Valley Power Co", "Main", 0.95)
    # the rule's lines are now sure enough for accept-all
    r = client.post(f"/api/books/{b}/bank/post-suggested", json={"min_confidence": 0.95}, headers=ok).json()
    assert r["would_return"] == {"posted": 2, "matched": 1, "left_for_review": 3}
    # off and on again
    act = f"{url}/{listed['id']}/active"
    assert client.post(act, json={"dry_run": False}, headers=ok).status_code == 400
    assert client.post(act, json={"active": False}, headers=ok).json()["dry_run"] is True and client.get(url).json()[0]["active"] is True
    assert client.post(act, json={"active": False, "dry_run": False}, headers=ok).json()["saved"] is True
    assert client.get(url).json()[0]["active"] is False
    assert client.post(f"/api/books/{b}/bank/suggest", headers=ok).json() == {"match": 3, "none": 3}   # worked out again without the rule
    assert client.post(f"{url}/00000000-0000-0000-0000-000000000000/active", json={"active": True, "dry_run": False}, headers=ok).status_code == 400
    # payees coded the same way often enough are offered as rules
    assert client.post(act, json={"active": True, "dry_run": False}, headers=ok).status_code == 200
    client.post(f"/api/books/{b}/bank/suggest", headers=ok)
    client.post(f"/api/books/{b}/bank/post-suggested", json={"min_confidence": 0.95, "dry_run": False}, headers=ok)
    assert client.get(f"{url}/proposed", params={"min_times": 2}).json() == []                  # the rule already covers them
    client.post(act, json={"active": False, "dry_run": False}, headers=ok)
    [p] = client.get(f"{url}/proposed", params={"min_times": 2}).json()
    assert p["match_text"] == "VALLEY POWER" and p["account"] == "Supplies" and p["times"] == 2


def test_the_screen_files_are_served(web):
    client, b, ok = web
    page = client.get("/static/pages/banking.js")
    assert page.status_code == 200 and "—" not in page.text
    assert client.get("/static/banking.css").status_code == 200 and "banking.css" in client.get("/").text


def test_the_newest_lines_come_first_however_many_there_are(feed, monkeypatch):
    """bank.list_lines gives the oldest lines first and stops at its limit; the screen must still show the newest."""
    client, b, ok, lines = feed
    from ledger.web.api import banking
    monkeypatch.setattr(banking, "STEP", 2)
    newest = sorted((r["txn_date"] for r in lines.values()), reverse=True)
    out = client.get(f"/api/books/{b}/bank/lines", params={"tab": "review", "limit": 4}).json()
    assert [r["txn_date"] for r in out["lines"]] == newest[:4] and out["more"] is True and out["limit"] == 4
    out = client.get(f"/api/books/{b}/bank/lines", params={"tab": "review"}).json()
    assert [r["txn_date"] for r in out["lines"]] == newest and out["more"] is False


def test_a_line_whose_entry_was_voided_says_so(feed):
    """Voiding an entry outside Banking leaves its bank line decided: the list marks it, and the entry names the line."""
    client, b, ok, lines = feed
    power = lines["ACH DEBIT VALLEY POWER CO 0112"]
    r = client.post(f"/api/books/{b}/bank/post", json={"items": [{"line_id": power["id"], "account": "6100"}], "dry_run": False}, headers=ok)
    number = r.json()["result"][0]["entry_number"]
    entry = client.get(f"/api/books/{b}/entries/{number}").json()
    assert [(x["id"], x["status"], x["amount_cents"]) for x in entry["bank_lines"]] == [(power["id"], "posted", -21_240)]
    assert review(client, b, tab="done")[power["description"]]["entry"]["void"] is False
    assert client.post(f"/api/books/{b}/entries/{number}/void", json={"reason": "made up", "dry_run": False}, headers=ok).status_code == 200
    assert review(client, b, tab="done")[power["description"]]["entry"]["void"] is True
    # a matched line is named on the entry it was matched to; an entry no bank line touched names none
    check = lines["CHECK 1001"]
    r = client.post(f"/api/books/{b}/bank/lines/{check['id']}/match", json={"ledger_line_id": check["suggestion"]["line_id"], "dry_run": False},
                    headers=ok)
    assert r.status_code == 200, r.text
    entry = client.get(f"/api/books/{b}/entries/{check['suggestion']['entry']['number']}").json()
    assert [(x["id"], x["status"]) for x in entry["bank_lines"]] == [(check["id"], "matched")]
    opening = next(e for e in client.get(f"/api/books/{b}/entries", params={"limit": 50}).json() if e["kind"] == "opening")
    assert client.get(f"/api/books/{b}/entries/{opening['number']}").json()["bank_lines"] == []


def test_an_upload_that_is_too_big_or_has_no_size_is_refused_unread(web):
    client, b, ok = web
    url = f"/api/books/{b}/bank/import"
    big = "Date,Description,Amount\n" + "01/05/2026,MADE UP,1.00\n" * 480_000        # a little over 10 MB
    r = upload(client, b, ok, text=big, dry_run="false")
    assert r.status_code == 413 and "10 MB" in r.json()["error"]
    # no Content-Length (a chunked body): nothing is read
    whole = client.build_request("POST", url, files={"file": ("january.csv", CSV.encode(), "text/csv")}, data={"account": "1000"})
    r = client.post(url, content=iter([whole.read()]), headers={**ok, "Content-Type": whole.headers["content-type"]})
    assert r.status_code == 411
    assert not any(a["feed"] for a in client.get(f"/api/books/{b}/bank/accounts").json())
