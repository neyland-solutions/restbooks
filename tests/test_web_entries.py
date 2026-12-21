"""The web client's entry screens (journal entry, register, all transactions, payees and classes), with made-up data."""
import pytest
from starlette.testclient import TestClient

from ledger import commands as cmd, recon
from ledger.web.app import create_app

BASE = "http://127.0.0.1:8765"


@pytest.fixture
def web(conn, books):
    """(client, book id, write headers, numbers of the entries posted) for a fresh firm's book with a few entries."""
    firm_id, b, actor = books
    cmd.add_contact(conn, firm_id, b, actor, "Molar Supply Co", "vendor")
    cmd.add_class(conn, firm_id, b, actor, "Front Office")
    numbers = {}
    for key, d, kind, lines in [
        ("capital", "2026-01-05", "deposit", [("1000", "debit", "10000.00"), ("3000", "credit", "10000.00")]),
        ("revenue", "2026-02-10", "deposit", [("1000", "debit", "4200.00"), ("4000", "credit", "4200.00")]),
        ("card", "2026-02-12", "expense", [("6100", "debit", "315.50"), ("2100", "credit", "315.50")]),
        ("payroll", "2026-03-02", "check", [("6510", "debit", "1500.00"), ("6100", "debit", "300.00"), ("1000", "credit", "1800.00")]),
        ("interest", "2026-03-15", "journal", [("1000", "debit", "12.34"), ("7000", "credit", "12.34")]),
    ]:
        out = cmd.post_entry(conn, firm_id, b, actor, d, [{"account": a, side: amt} for a, side, amt in lines], kind=kind,
                             memo=f"Made up {key}", contact="Molar Supply Co" if key == "card" else None)
        numbers[key] = out["number"]
    name = conn.execute("select name from firm where id = %s", (firm_id,)).fetchone()[0]
    client = TestClient(create_app(conn, firm=name, staff="Web Tester"), base_url=BASE)
    token = client.get("/api/session").json()["token"]
    return client, str(b), {"X-Ledger-Token": token, "Origin": BASE}, numbers


JE = {"date": "2026-04-01", "memo": "Made up accrual", "doc_number": "JE-7", "lines": [
    {"account": "6100", "debit": "125.00", "description": "gloves", "contact": "Molar Supply Co", "class": "Front Office"},
    {"account": "2100", "credit": "125.00", "description": "", "contact": "", "class": ""}]}


def count(client, b, **params):
    return len(client.get(f"/api/books/{b}/entries", params={"limit": 500, **params}).json())


def test_post_needs_the_token(web):
    client, b, ok, _ = web
    url = f"/api/books/{b}/entries"
    assert client.post(url, json={**JE, "dry_run": False}).status_code == 403
    assert client.post(url, json={**JE, "dry_run": False}, headers={**ok, "X-Ledger-Token": "wrong"}).status_code == 403
    assert client.post(url, json={**JE, "dry_run": False}, headers={**ok, "Origin": "http://evil.example"}).status_code == 403
    assert count(client, b) == 5


def test_post_dry_run_then_save(web):
    client, b, ok, _ = web
    url = f"/api/books/{b}/entries"
    r = client.post(url, json=JE, headers=ok)                      # no dry_run sent: a dry run
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["dry_run"] is True and d["saved"] is False
    w = d["would_return"]
    assert w["txn_date"] == "2026-04-01" and w["kind"] == "journal" and w["doc_number"] == "JE-7"
    assert [(x["line_no"], x["account"], x["amount_cents"]) for x in w["lines"]] == [(1, "Supplies", 12_500), (2, "Card", -12_500)]
    assert count(client, b) == 5                                    # nothing was saved

    r = client.post(url, json={**JE, "dry_run": False}, headers=ok)
    assert r.status_code == 200 and r.json()["saved"] is True
    number = r.json()["result"]["number"]
    e = client.get(f"/api/books/{b}/entries/{number}").json()
    assert e["kind"] == "journal" and e["memo"] == "Made up accrual" and e["doc_number"] == "JE-7" and e["total_cents"] == 12_500
    assert e["created_by"] == "Web Tester" and e["history"][0]["via"] == "web"
    first, second = e["lines"]
    assert (first["account"], first["amount_cents"], first["description"], first["contact"], first["class"]) == \
        ("Supplies", 12_500, "gloves", "Molar Supply Co", "Front Office")
    assert (second["account"], second["amount_cents"], second["description"], second["contact"], second["class"]) == \
        ("Card", -12_500, None, None, None)
    assert count(client, b) == 6
    assert "journal" in client.get(f"/api/books/{b}/entry-kinds").json()


def test_refused_entries(web, conn, books):
    client, b, ok, _ = web
    url = f"/api/books/{b}/entries"

    def refused(body):
        r = client.post(url, json={**body, "dry_run": False}, headers=ok)
        assert r.status_code == 400, r.text
        return r.json()["error"]

    off = {**JE, "lines": [{"account": "6100", "debit": "125.00"}, {"account": "2100", "credit": "120.00"}]}
    assert "does not balance" in refused(off) and "$5.00" in refused(off)
    assert "two lines" in refused({**JE, "lines": [{"account": "6100", "debit": "125.00"}]})
    assert "exactly one of" in refused({**JE, "lines": [{"account": "6100", "debit": "5.00", "credit": "5.00"}, {"account": "2100", "credit": "5.00"}]})
    assert "no account" in refused({**JE, "lines": [{"account": "9999", "debit": "5.00"}, {"account": "2100", "credit": "5.00"}]})
    assert "no contact" in refused({**JE, "lines": [{"account": "6100", "debit": "5.00", "contact": "Nobody Inc"}, {"account": "2100", "credit": "5.00"}]})
    assert "lines must be a list" in refused({**JE, "lines": "6100 125.00"})
    assert "date is needed" in refused({**JE, "date": ""})
    assert "YYYY-MM-DD" in refused({**JE, "date": "April 1"})
    assert "kind is one of" in refused({**JE, "kind": "invoice"})
    assert count(client, b) == 5


def test_closed_period_is_refused(web, conn, books):
    client, b, ok, numbers = web
    firm_id, book_id, actor = books
    cmd.close_books(conn, firm_id, book_id, actor, "2026-02-28")
    url = f"/api/books/{b}/entries"
    for dry in (True, False):
        r = client.post(url, json={**JE, "date": "2026-02-28", "dry_run": dry}, headers=ok)
        assert r.status_code == 400 and "closed through 2026-02-28" in r.json()["error"]
    assert client.post(url, json={**JE, "date": "2026-03-01", "dry_run": True}, headers=ok).status_code == 200
    # an entry in the closed period is not voided or replaced, and a replacement cannot land in it
    r = client.post(f"{url}/{numbers['revenue']}/void", json={"reason": "wrong", "dry_run": False}, headers=ok)
    assert r.status_code == 400 and "closed through" in r.json()["error"]
    r = client.post(f"{url}/{numbers['revenue']}/replace", json={**JE, "reason": "wrong", "dry_run": True}, headers=ok)
    assert r.status_code == 400 and "closed through" in r.json()["error"]
    r = client.post(f"{url}/{numbers['interest']}/replace", json={**JE, "date": "2026-02-01", "reason": "wrong", "dry_run": False}, headers=ok)
    assert r.status_code == 400 and "closed through" in r.json()["error"]
    assert client.get(f"{url}/{numbers['interest']}").json()["voided_at"] is None      # the refused replace voided nothing
    assert count(client, b) == 5


def test_replace_voids_the_original_and_posts_a_new_entry(web):
    client, b, ok, numbers = web
    url = f"/api/books/{b}/entries"
    old = client.get(f"{url}/{numbers['card']}").json()
    fixed = {"date": "2026-02-13", "memo": "Made up card, corrected", "contact": "Molar Supply Co", "reason": "wrong amount",
             "lines": [{"account": "6100", "debit": "351.50"}, {"account": "2100", "credit": "351.50"}]}

    assert client.post(f"{url}/{old['id']}/replace", json={**fixed, "reason": ""}, headers=ok).status_code == 400
    r = client.post(f"{url}/{old['id']}/replace", json=fixed, headers=ok)             # the dry run does it all, then rolls back
    assert r.status_code == 200 and r.json()["dry_run"] is True and r.json()["would_return"]["kind"] == "expense"
    assert client.get(f"{url}/{old['id']}").json()["voided_at"] is None and count(client, b, include_void=1) == 5

    r = client.post(f"{url}/{numbers['card']}/replace", json={**fixed, "dry_run": False}, headers=ok)   # by its number too
    assert r.status_code == 200 and r.json()["saved"] is True
    new = client.get(f"{url}/{r.json()['result']['number']}").json()
    assert new["replaces_id"] == old["id"] and new["kind"] == "expense" and new["txn_date"] == "2026-02-13"
    assert new["total_cents"] == 35_150 and new["contact"] == "Molar Supply Co" and new["memo"] == "Made up card, corrected"
    gone = client.get(f"{url}/{old['id']}").json()
    assert gone["voided_at"] and gone["void_reason"] == "wrong amount"
    assert [x["amount_cents"] for x in gone["lines"]] == [31_550, -31_550]             # its lines are untouched
    assert count(client, b) == 5 and count(client, b, include_void=1) == 6
    card = {a["name"]: a for a in client.get(f"/api/books/{b}/accounts", params={"as_of": "2026-12-31"}).json()}["Card"]
    assert card["balance_cents"] == -35_150
    r = client.post(f"{url}/{old['id']}/replace", json={**fixed, "dry_run": False}, headers=ok)
    assert r.status_code == 400 and "already void" in r.json()["error"]


def test_void(web):
    client, b, ok, numbers = web
    url = f"/api/books/{b}/entries/{numbers['interest']}"
    r = client.post(f"{url}/void", json={"dry_run": False}, headers=ok)
    assert r.status_code == 400 and "reason is needed" in r.json()["error"]
    r = client.post(f"{url}/void", json={"reason": "posted twice"}, headers=ok)
    assert r.status_code == 200 and r.json()["dry_run"] is True
    assert client.get(url).json()["voided_at"] is None
    r = client.post(f"{url}/void", json={"reason": "posted twice", "dry_run": False}, headers=ok)
    assert r.status_code == 200 and r.json()["saved"] is True
    e = client.get(url).json()
    assert e["voided_at"] and e["void_reason"] == "posted twice" and [x["action"] for x in e["history"]] == ["post", "void"]
    r = client.post(f"{url}/void", json={"reason": "again", "dry_run": False}, headers=ok)
    assert r.status_code == 400 and "already void" in r.json()["error"]
    assert client.post(f"/api/books/{b}/entries/9999/void", json={"reason": "x"}, headers=ok).status_code == 400
    assert count(client, b) == 4 and count(client, b, include_void=1) == 5


def test_register(web, conn, books):
    client, b, _, numbers = web
    firm_id, book_id, actor = books
    url = f"/api/books/{b}/register"
    r = client.get(url, params={"account": "1000", "start": "2026-01-01", "end": "2026-12-31"}).json()
    assert r["account"]["name"] == "Checking" and r["account"]["type"] == "Bank"
    assert (r["opening_cents"], r["closing_cents"]) == (0, 1_241_234)
    rows = r["rows"]
    assert [(x["date"], x["amount_cents"], x["balance_cents"]) for x in rows] == [
        ("2026-01-05", 1_000_000, 1_000_000), ("2026-02-10", 420_000, 1_420_000),
        ("2026-03-02", -180_000, 1_240_000), ("2026-03-15", 1_234, 1_241_234)]
    assert [(x["other_account"], x["split"]) for x in rows] == [
        ("Owner Capital", False), ("Patient Revenue", False), (None, True), ("Interest Income", False)]
    assert [x["number"] for x in rows] == [numbers[k] for k in ("capital", "revenue", "payroll", "interest")]
    assert all(x["entry_id"] and x["line_id"] and x["reconciled"] is False for x in rows)
    assert rows[2]["kind"] == "check" and rows[2]["memo"] == "Made up payroll"

    # a later start brings the balance forward; an account by id; a sub-account's other side
    by = {a["number"]: a["id"] for a in client.get(f"/api/books/{b}/accounts").json()}
    r = client.get(url, params={"account": by["1000"], "start": "2026-03-01", "end": "2026-03-31"}).json()
    assert r["opening_cents"] == 1_420_000 and len(r["rows"]) == 2 and r["closing_cents"] == 1_241_234
    r = client.get(url, params={"account": "2100", "start": "2026-01-01", "end": "2026-12-31"}).json()
    assert [(x["payee"], x["other_account"], x["amount_cents"], x["balance_cents"]) for x in r["rows"]] == \
        [("Molar Supply Co", "Supplies", -31_550, -31_550)]
    r = client.get(url, params={"account": "6510", "start": "2026-01-01", "end": "2026-12-31"}).json()
    assert [(x["other_account"], x["split"]) for x in r["rows"]] == [(None, True)]
    empty = client.get(url, params={"account": "2500", "start": "2026-01-01", "end": "2026-12-31"}).json()
    assert empty["rows"] == [] and empty["closing_cents"] == 0 and empty["account"]["name"] == "Loan"
    assert client.get(url).status_code == 400 and client.get(url, params={"account": "9999"}).status_code == 400
    assert client.get(url, params={"account": "1000", "start": "soon"}).status_code == 400

    # lines in a finished reconciliation are marked: here a baseline through February
    recon.set_baseline(conn, firm_id, book_id, actor, "1000", "2026-02-28", "14200.00")
    r = client.get(url, params={"account": "1000", "start": "2026-01-01", "end": "2026-12-31"}).json()
    assert [x["reconciled"] for x in r["rows"]] == [True, True, False, False]


def test_register_reads_a_busy_account_in_steps(web, conn, books, monkeypatch):
    client, b, _, _ = web
    from ledger.web.api import entries
    monkeypatch.setattr(entries, "PAGE", 2)
    r = client.get(f"/api/books/{b}/register", params={"account": "1000", "start": "2026-01-01", "end": "2026-12-31"}).json()
    assert [x["other_account"] for x in r["rows"]] == ["Owner Capital", "Patient Revenue", None, "Interest Income"]
    assert all(x["line_id"] for x in r["rows"])


def test_transactions_filters(web):
    client, b, ok, numbers = web
    url = f"/api/books/{b}/entries"

    def found(**params):
        return [e["number"] for e in client.get(url, params=params).json()]

    n = numbers
    assert found() == [n["interest"], n["payroll"], n["card"], n["revenue"], n["capital"]]      # newest first
    assert found(start="2026-02-01", end="2026-02-28") == [n["card"], n["revenue"]]
    assert found(kind="deposit") == [n["revenue"], n["capital"]]
    assert found(account="6100") == [n["payroll"], n["card"]]
    assert found(contact="molar") == [n["card"]]
    assert found(text="payroll") == [n["payroll"]]
    assert found(min_amount="1000", max_amount="5000") == [n["payroll"], n["revenue"]]
    assert found(kind="deposit", account="4000", text="revenue") == [n["revenue"]]
    assert found(limit=2) == [n["interest"], n["payroll"]]
    client.post(f"{url}/{n['interest']}/void", json={"reason": "made up", "dry_run": False}, headers=ok)
    assert n["interest"] not in found() and found(include_void=1)[0] == n["interest"]
    assert client.get(url, params={"account": "9999"}).status_code == 400


def test_payees_and_classes(web):
    client, b, ok, _ = web
    url = f"/api/books/{b}/contacts"
    new = {"name": "Crown Lab LLC", "kind": "vendor", "vendor_1099": True, "email": "lab@example.com"}
    assert client.post(url, json=new).status_code == 403                                         # no token
    r = client.post(url, json=new, headers=ok)
    assert r.status_code == 200 and r.json()["dry_run"] is True
    assert client.get(url, params={"text": "Crown"}).json() == []
    assert client.post(url, json={**new, "dry_run": False}, headers=ok).json()["saved"] is True
    c = client.get(url, params={"text": "Crown"}).json()[0]
    assert (c["kind"], c["vendor_1099"], c["email"], c["active"]) == ("vendor", True, "lab@example.com", True)
    r = client.post(url, json={**new, "dry_run": False}, headers=ok)
    assert r.status_code == 400 and "already a vendor" in r.json()["error"]
    r = client.post(url, json={"name": "Sam Patient", "kind": "customer", "vendor_1099": True, "dry_run": False}, headers=ok)
    assert r.status_code == 400 and "Only a vendor" in r.json()["error"]
    assert client.post(url, json={"name": "Sam Patient", "kind": "customer", "dry_run": False}, headers=ok).status_code == 200
    assert client.post(url, json={"kind": "vendor", "dry_run": False}, headers=ok).status_code == 400

    one = f"{url}/{c['id']}"
    assert client.post(one, json={"dry_run": False}, headers=ok).status_code == 400              # nothing to change
    r = client.post(one, json={"name": "Crown Dental Lab LLC", "vendor_1099": False, "active": False}, headers=ok)
    assert r.status_code == 200 and r.json()["dry_run"] is True
    assert client.get(url, params={"text": "Crown"}).json()[0]["name"] == "Crown Lab LLC"
    r = client.post(one, json={"name": "Crown Dental Lab LLC", "vendor_1099": False, "active": False, "dry_run": False}, headers=ok)
    assert r.status_code == 200 and r.json()["saved"] is True
    c = client.get(url, params={"text": "Crown"}).json()[0]
    assert (c["name"], c["vendor_1099"], c["active"], c["email"]) == ("Crown Dental Lab LLC", False, False, "lab@example.com")
    assert [x["name"] for x in client.get(url, params={"kind": "customer"}).json()] == ["Sam Patient"]

    url = f"/api/books/{b}/classes"
    assert client.post(url, json={"name": "Hygiene"}, headers=ok).json()["dry_run"] is True
    assert [x["name"] for x in client.get(url).json()] == ["Front Office"]
    assert client.post(url, json={"name": "Hygiene", "dry_run": False}, headers=ok).status_code == 200
    assert client.post(url, json={"name": "Recall", "parent": "Hygiene", "dry_run": False}, headers=ok).status_code == 200
    assert [(x["name"], x["parent"]) for x in client.get(url).json()] == [("Front Office", None), ("Hygiene", None), ("Recall", "Hygiene")]
    r = client.post(url, json={"name": "Hygiene", "dry_run": False}, headers=ok)
    assert r.status_code == 400 and "already a class" in r.json()["error"]


def test_new_pages_are_served(web):
    client, _, _, _ = web
    for path in ("journal.css", "entry.js", "pages/journal.js", "pages/register.js", "pages/transactions.js", "pages/contacts.js"):
        assert client.get(f"/static/{path}").status_code == 200, path
    assert "journal.css" in client.get("/").text


def test_register_marks_what_is_cleared_in_the_reconciliation_in_progress(web, conn, books):
    client, b, _, numbers = web
    firm_id, book_id, actor = books
    recon.start(conn, firm_id, book_id, actor, "1000", "2026-02-28", "14200.00", opening="0.00")
    now = recon.status(conn, firm_id, book_id, "1000")
    capital = next(x for x in now["uncleared"] if x["amount_cents"] == 1_000_000)
    recon.set_cleared(conn, firm_id, book_id, actor, "1000", [capital["line_id"]])
    rows = client.get(f"/api/books/{b}/register", params={"account": "1000", "start": "2026-01-01", "end": "2026-12-31"}).json()["rows"]
    assert [(x["cleared"], x["reconciled"]) for x in rows] == [(True, False), (False, False), (False, False), (False, False)]
