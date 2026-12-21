"""The firm level of the web client: the shell and its pages, the client list figures, the client home, Add client.
Made-up data."""
from datetime import date

import pytest
from starlette.testclient import TestClient

from ledger import bank, commands as cmd, queries
from ledger.web.app import create_app

BASE = "http://127.0.0.1:8765"


@pytest.fixture
def web(conn, books):
    """(client, firm id, book id, actor id, write headers) for a fresh firm's book with a few entries."""
    firm_id, b, actor = books
    for d, lines in [
        ("2026-01-05", [("1000", "debit", "10000.00"), ("3000", "credit", "10000.00")]),
        ("2026-02-10", [("1000", "debit", "4200.00"), ("4000", "credit", "4200.00")]),
        ("2026-02-12", [("6100", "debit", "315.50"), ("2100", "credit", "315.50")]),
        ("2026-03-02", [("6510", "debit", "1800.00"), ("1000", "credit", "1800.00")]),
        ("2026-03-15", [("1000", "debit", "12.34"), ("7000", "credit", "12.34")]),
    ]:
        cmd.post_entry(conn, firm_id, b, actor, d, [{"account": a, side: amt} for a, side, amt in lines], memo=f"Made up {d}")
    name = conn.execute("select name from firm where id = %s", (firm_id,)).fetchone()[0]
    client = TestClient(create_app(conn, firm=name, staff="Web Tester"), base_url=BASE)
    token = client.get("/api/session").json()["token"]
    return client, firm_id, b, actor, {"X-Ledger-Token": token, "Origin": BASE}


def test_the_shell_and_its_pages_are_served(web):
    client = web[0]
    r = client.get("/")
    assert r.status_code == 200 and "<title>RestBooks</title>" in r.text
    for part in ('id="rail"', 'id="topbar"', 'id="page"', "/static/app.js"):
        assert part in r.text, part
    low = r.text.lower()
    assert "quickbooks" not in low and "intuit" not in low
    assert "default-src 'self'" in r.headers["content-security-policy"]
    for path in ("pages/firm.js", "pages/clients.js", "pages/home.js", "pages/rules.js", "pages/dashboard.js"):
        assert client.get(f"/static/{path}").status_code == 200, path
    app_js = client.get("/static/app.js").text
    for word in ("Bank transactions", "Chart of accounts", "Payees and classes", "Pay down credit card", "Back to firm"):
        assert word in app_js, word
    css = client.get("/static/app.css").text
    for var in ("--rail:", "--green:", "--link:", "--line:"):
        assert var in css, var


def test_firm_client_list_figures(web, conn):
    client, firm_id, b, actor, _ = web
    quiet = cmd.create_book(conn, firm_id, actor, "Aardvark Made Up LLC")

    out = queries.firm_clients(conn, firm_id, today="2026-04-10")
    assert out["month_end"] == date(2026, 3, 31)
    assert [c["name"] for c in out["clients"]] == ["Aardvark Made Up LLC", "Sample Dental PLLC"]
    empty, c = out["clients"]
    assert (empty["id"], empty["money_accounts"], empty["unreconciled_accounts"], empty["to_review"]) == (quiet, 0, 0, 0)
    assert empty["last_entry_date"] is None and empty["closed_through"] is None
    # checking and the card both have postings by the month end; the loan is not a money account
    assert (c["money_accounts"], c["unreconciled_accounts"], c["never_reconciled_accounts"]) == (2, 2, 2)
    assert c["reconciled_through_oldest"] is None and c["to_review"] == 0 and c["last_entry_date"] == date(2026, 3, 15)

    # before anything was posted to the card, only checking counts
    early = queries.firm_clients(conn, firm_id, today="2026-02-05")["clients"][1]
    assert early["money_accounts"] == 1 and queries.firm_clients(conn, firm_id, today="2026-02-05")["month_end"] == date(2026, 1, 31)

    bank.import_lines(conn, firm_id, b, actor, "1000", [
        {"date": "2026-03-20", "amount": "250.00", "description": "MADE UP DEPOSIT"},
        {"date": "2026-03-21", "amount": "-40.00", "description": "MADE UP SUPPLY STORE"}],
        source="made-up.csv", opening="100.00", closing="310.00")
    cmd.close_books(conn, firm_id, b, actor, "2026-02-28")
    c = queries.firm_clients(conn, firm_id, text="dental", today="2026-04-10")["clients"]
    assert len(c) == 1 and c[0]["to_review"] == 2 and c[0]["closed_through"] == date(2026, 2, 28)

    # the web route gives the same rows, and another firm sees none of them
    r = client.get("/api/firm/clients")
    assert r.status_code == 200 and [x["name"] for x in r.json()["clients"]] == ["Aardvark Made Up LLC", "Sample Dental PLLC"]
    assert r.json()["clients"][1]["to_review"] == 2
    other = cmd.create_firm(conn, "Another made up firm for the client list")
    assert queries.firm_clients(conn, other)["clients"] == []


def test_client_home_figures(web, conn):
    client, firm_id, b, actor, _ = web
    out = queries.client_home(conn, firm_id, b, today="2026-03-20")
    accts = {a["number"]: a for a in out["money_accounts"]}
    assert set(accts) == {"1000", "2100"}
    assert accts["1000"]["book_balance_cents"] == 1_241_234 and accts["2100"]["book_balance_cents"] == 31_550   # owed, positive
    assert accts["1000"]["bank_balance_cents"] is None and accts["1000"]["to_review"] == 0
    assert out["total_bank_balance_cents"] is None and out["total_book_balance_cents"] == 1_241_234
    assert (out["pl"]["month"], out["pl"]["start"], out["pl"]["end"]) == ("February", date(2026, 2, 1), date(2026, 2, 28))
    assert (out["pl"]["income_cents"], out["pl"]["expense_cents"], out["pl"]["net_cents"]) == (420_000, 31_550, 388_450)
    # the last 30 days, by top-level category: wages roll up into Payroll Expenses; February's supplies are too old
    assert out["expenses"]["total_cents"] == 180_000 and out["expenses"]["top"] == [{"name": "Payroll Expenses", "amount_cents": 180_000}]

    bank.import_lines(conn, firm_id, b, actor, "1000", [
        {"date": "2026-03-18", "amount": "250.00", "description": "MADE UP DEPOSIT"},
        {"date": "2026-03-19", "amount": "-40.00", "description": "MADE UP SUPPLY STORE"}],
        source="made-up.csv", opening="100.00", closing="310.00")
    out = queries.client_home(conn, firm_id, b, today="2026-03-20")
    checking = next(a for a in out["money_accounts"] if a["number"] == "1000")
    assert checking["bank_balance_cents"] == 31_000 and checking["to_review"] == 2 and checking["feed_through"] == date(2026, 3, 19)
    assert out["total_bank_balance_cents"] == 31_000

    r = client.get(f"/api/books/{b}/home")
    assert r.status_code == 200
    j = r.json()
    assert j["book"]["name"] == "Sample Dental PLLC" and len(j["money_accounts"]) == 2 and {"pl", "expenses"} <= set(j)


def test_add_client_dry_run_then_save(web, conn):
    client, firm_id, b, actor, ok = web
    new = {"name": "Made Up Orchard LLC", "legal_name": "Made Up Orchard, L.L.C.", "fiscal_year_start_month": 7}
    assert client.post("/api/books", json=new).status_code == 403                                  # no token

    dry = client.post("/api/books", json=new, headers=ok)                                           # dry run by default
    assert dry.status_code == 200 and dry.json()["dry_run"] and not dry.json()["saved"]
    assert [x["name"] for x in client.get("/api/books").json()] == ["Sample Dental PLLC"]

    saved = client.post("/api/books", json={**new, "dry_run": False}, headers=ok)
    assert saved.status_code == 200 and saved.json()["saved"]
    new_id = saved.json()["result"]
    row = conn.execute("select name, legal_name, fiscal_year_start_month from book where id = %s and firm_id = %s",
                       (new_id, firm_id)).fetchone()
    assert tuple(row) == ("Made Up Orchard LLC", "Made Up Orchard, L.L.C.", 7)
    log = conn.execute("select action, table_name, via from audit_event where book_id = %s", (new_id,)).fetchall()
    assert [tuple(x) for x in log] == [("create", "book", "web")]
    names = [x["name"] for x in client.get("/api/firm/clients").json()["clients"]]
    assert names == ["Made Up Orchard LLC", "Sample Dental PLLC"]
    assert client.get(f"/api/books/{new_id}/home").json()["money_accounts"] == []

    again = client.post("/api/books", json={**new, "dry_run": False}, headers=ok)                   # the name is taken
    assert again.status_code == 400 and "already a book" in again.json()["error"]
    assert client.post("/api/books", json={"name": " ", "dry_run": False}, headers=ok).status_code == 400
    bad = client.post("/api/books", json={"name": "Made Up Thirteen", "fiscal_year_start_month": 13, "dry_run": False}, headers=ok)
    assert bad.status_code == 400 and "1 to 12" in bad.json()["error"]
