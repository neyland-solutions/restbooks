"""The Banking screen's recategorize calls: read a posted line's coding, change it in place (dry run, then save),
the token guard. Made-up data only."""
import pytest
from starlette.testclient import TestClient

from ledger import commands as cmd
from ledger.web.app import create_app

BASE = "http://127.0.0.1:8765"
CSV = """Date,Description,Amount,Check Number
01/07/2026,POS PURCHASE ACME OFFICE SUPPLY #4411,-84.17,
01/09/2026,CHECK 1001,-500.00,1001
01/12/2026,ACH DEBIT VALLEY POWER CO 0112,-212.40,
"""


@pytest.fixture
def web(conn, books):
    """(client, book id, write headers, {description: bank line}): the office purchase added under Supplies, the
    check matched to the entry already in the books, the power bill still open."""
    firm_id, b, actor = books
    cmd.add_contact(conn, firm_id, b, actor, "Valley Power Co")
    cmd.add_class(conn, firm_id, b, actor, "Main")
    cmd.post_entry(conn, firm_id, b, actor, "2025-12-31", [{"account": "1000", "debit": "1000.00"}, {"account": "3000", "credit": "1000.00"}],
                   kind="opening")
    cmd.post_entry(conn, firm_id, b, actor, "2026-01-08", [{"account": "6100", "debit": "500.00"}, {"account": "1000", "credit": "500.00"}],
                   kind="check", doc_number="1001")
    name = conn.execute("select name from firm where id = %s", (firm_id,)).fetchone()[0]
    client = TestClient(create_app(conn, firm=name, staff="Web Tester"), base_url=BASE)
    ok = {"X-Ledger-Token": client.get("/api/session").json()["token"], "Origin": BASE}
    b = str(b)
    r = client.post(f"/api/books/{b}/bank/import", files={"file": ("january.csv", CSV.encode(), "text/csv")},
                    data={"account": "1000", "dry_run": "false"}, headers=ok)
    assert r.status_code == 200, r.text
    lines = {x["description"]: x for x in client.get(f"/api/books/{b}/bank/lines", params={"tab": "review"}).json()["lines"]}
    items = [{"line_id": lines["POS PURCHASE ACME OFFICE SUPPLY #4411"]["id"], "account": "6100"}, {"line_id": lines["CHECK 1001"]["id"]}]
    r = client.post(f"/api/books/{b}/bank/post", json={"items": items, "dry_run": False}, headers=ok)
    assert r.status_code == 200 and [bool(x.get("posted")) for x in r.json()["result"]] == [True, False], r.text
    return client, b, ok, lines


def done(client, b):
    return {r["description"]: r for r in client.get(f"/api/books/{b}/bank/lines", params={"tab": "done"}).json()["lines"]}


def test_recategorize_dry_run_then_save(web):
    client, b, ok, lines = web
    line = lines["POS PURCHASE ACME OFFICE SUPPLY #4411"]["id"]
    url = f"/api/books/{b}/bank/lines/{line}/recategorize"
    first = done(client, b)["POS PURCHASE ACME OFFICE SUPPLY #4411"]["entry"]
    assert first["category"] == "Supplies"
    accounts = {a["number"]: a["id"] for a in client.get(f"/api/books/{b}/accounts").json()}
    coding = client.get(f"/api/books/{b}/bank/lines/{line}/coding").json()
    assert coding["can_recategorize"] and coding["why_not"] is None and coding["account_id"] == accounts["6100"]
    assert coding["entry"]["number"] == first["number"] and coding["splits"] is None and coding["memo"] is None

    body = {"account": accounts["6510"], "contact": "Valley Power Co", "class": "Main", "memo": "Temp help", "reason": "Wrong category"}
    # a dry run is the default: it says what would happen and saves nothing
    r = client.post(url, json=body, headers=ok)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["dry_run"] is True and out["saved"] is False
    assert out["would_return"]["replaced_entry_number"] == first["number"] and out["would_return"]["entry_number"] == first["number"] + 1
    assert done(client, b)["POS PURCHASE ACME OFFICE SUPPLY #4411"]["entry"]["number"] == first["number"]
    assert client.get(f"/api/books/{b}/entries/{first['id']}").json()["voided_at"] is None

    r = client.post(url, json={**body, "dry_run": False}, headers=ok)
    assert r.status_code == 200 and r.json()["saved"] is True, r.text
    new = r.json()["result"]
    row = done(client, b)["POS PURCHASE ACME OFFICE SUPPLY #4411"]
    assert row["status"] == "posted" and row["entry"]["id"] == new["entry_id"] and row["entry"]["void"] is False
    assert row["entry"]["category"] == "Payroll Expenses:Wages" and row["entry"]["contact"] == "Valley Power Co"
    old = client.get(f"/api/books/{b}/entries/{first['id']}").json()
    assert old["voided_at"] and "Wrong category" in old["void_reason"] and old["bank_lines"] == []
    entry = client.get(f"/api/books/{b}/entries/{new['entry_id']}").json()
    assert entry["replaces_id"] == first["id"] and entry["memo"] == "Temp help"
    assert [(x["id"], x["status"]) for x in entry["bank_lines"]] == [(line, "posted")]
    audit = [a for a in client.get(f"/api/books/{b}/audit").json() if a["action"] == "recategorize"]
    assert len(audit) == 1 and audit[0]["via"] == "web" and audit[0]["after"]["reason"] == "Wrong category"

    # splits, sent as the post call takes them
    split = {"reason": "Two things", "dry_run": False, "splits": [{"account": "6100", "amount": "50.00", "class": "Main"},
                                                                  {"account": "6510", "amount": "34.17", "memo": "Half day"}]}
    r = client.post(url, json=split, headers=ok)
    assert r.status_code == 200, r.text
    coding = client.get(f"/api/books/{b}/bank/lines/{line}/coding").json()
    assert coding["account_id"] is None and [(s["account_id"], s["amount_cents"], s["memo"]) for s in coding["splits"]] == [
        (accounts["6100"], 5_000, None), (accounts["6510"], 3_417, "Half day")]
    assert done(client, b)["POS PURCHASE ACME OFFICE SUPPLY #4411"]["entry"]["category"] == "Split (2 accounts)"


def test_the_screen_sends_the_whole_coding_so_what_it_leaves_out_is_cleared(web):
    client, b, ok, lines = web
    line = lines["POS PURCHASE ACME OFFICE SUPPLY #4411"]["id"]
    url = f"/api/books/{b}/bank/lines/{line}/recategorize"
    full = {"account": "6510", "contact": "Valley Power Co", "class": "Main", "memo": "Temp help", "reason": "Wrong category", "dry_run": False}
    assert client.post(url, json=full, headers=ok).status_code == 200
    coding = client.get(f"/api/books/{b}/bank/lines/{line}/coding").json()
    assert coding["contact_id"] and coding["class_id"] and coding["memo"] == "Temp help"
    # the editor with Payee, Class and Memo emptied sends none of them (or sends them empty): they are cleared, not kept
    r = client.post(url, json={"account": "6510", "memo": "", "reason": "No payee after all", "dry_run": False}, headers=ok)
    assert r.status_code == 200, r.text
    coding = client.get(f"/api/books/{b}/bank/lines/{line}/coding").json()
    assert (coding["contact_id"], coding["class_id"], coding["memo"]) == (None, None, None)
    entry = client.get(f"/api/books/{b}/entries/{r.json()['result']['entry_id']}").json()
    assert entry["contact"] is None and entry["lines"][1]["class"] is None and entry["lines"][1]["contact"] is None
    r = client.post(url, json={"reason": "No category sent"}, headers=ok)
    assert r.status_code == 400 and "which account" in r.json()["error"]


def test_recategorize_refusals(web):
    client, b, ok, lines = web
    line = lines["POS PURCHASE ACME OFFICE SUPPLY #4411"]["id"]
    url = f"/api/books/{b}/bank/lines/{line}/recategorize"
    r = client.post(url, json={"account": "6510", "dry_run": False}, headers=ok)
    assert r.status_code == 400 and "reason is needed" in r.json()["error"]
    r = client.post(url, json={"reason": "x", "dry_run": False}, headers=ok)
    assert r.status_code == 400 and "which account" in r.json()["error"]
    r = client.post(url, json={"reason": "x", "splits": "6100", "dry_run": False}, headers=ok)
    assert r.status_code == 400 and "splits is a list" in r.json()["error"]
    r = client.post(url, json={"reason": "x", "account": "6100", "dry_run": False}, headers=ok)
    assert r.status_code == 400 and "Nothing would change" in r.json()["error"]
    # a matched line points at an entry Banking did not make
    matched = lines["CHECK 1001"]["id"]
    r = client.post(f"/api/books/{b}/bank/lines/{matched}/recategorize", json={"reason": "x", "account": "6510", "dry_run": False}, headers=ok)
    assert r.status_code == 400 and "ndo the match instead" in r.json()["error"]
    coding = client.get(f"/api/books/{b}/bank/lines/{matched}/coding").json()
    assert coding["can_recategorize"] is False and "match" in coding["why_not"] and coding["entry"] is None
    # an open line, and a line that is not there
    still_open = lines["ACH DEBIT VALLEY POWER CO 0112"]["id"]
    r = client.post(f"/api/books/{b}/bank/lines/{still_open}/recategorize", json={"reason": "x", "account": "6510"}, headers=ok)
    assert r.status_code == 400 and "still open" in r.json()["error"]
    assert client.get(f"/api/books/{b}/bank/lines/nope/coding").status_code == 400
    # a closed period
    r = client.post(f"/api/books/{b}/close", json={"through": "2026-01-31", "dry_run": False}, headers=ok)
    assert r.status_code == 200, r.text
    r = client.post(url, json={"reason": "x", "account": "6510", "dry_run": False}, headers=ok)
    assert r.status_code == 400 and "closed through 2026-01-31" in r.json()["error"]
    assert "closed through" in client.get(f"/api/books/{b}/bank/lines/{line}/coding").json()["why_not"]


def test_recategorize_needs_the_token_and_the_same_origin(web):
    client, b, ok, lines = web
    line = lines["POS PURCHASE ACME OFFICE SUPPLY #4411"]["id"]
    url = f"/api/books/{b}/bank/lines/{line}/recategorize"
    body = {"account": "6510", "reason": "Wrong category", "dry_run": False}
    before = done(client, b)["POS PURCHASE ACME OFFICE SUPPLY #4411"]["entry"]["id"]
    assert client.post(url, json=body).status_code == 403
    assert client.post(url, json=body, headers={**ok, "X-Ledger-Token": "wrong"}).status_code == 403
    assert client.post(url, json=body, headers={**ok, "Origin": "http://evil.example"}).status_code == 403
    assert done(client, b)["POS PURCHASE ACME OFFICE SUPPLY #4411"]["entry"]["id"] == before     # nothing changed
    assert client.post(url, json=body, headers=ok).status_code == 200
    assert done(client, b)["POS PURCHASE ACME OFFICE SUPPLY #4411"]["entry"]["id"] != before
