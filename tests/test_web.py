"""The web client's API, with made-up data: the local-only guards, and that each screen's calls answer."""
import pytest
from starlette.testclient import TestClient

from ledger import commands as cmd
from ledger.web.app import create_app, serve

BASE = "http://127.0.0.1:8765"


@pytest.fixture
def web(conn, books):
    """(client, book id, write headers) for a fresh firm's book with a few entries."""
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
    app = create_app(conn, firm=name, staff="Web Tester")
    client = TestClient(app, base_url=BASE)
    token = client.get("/api/session").json()["token"]
    return client, str(b), {"X-Ledger-Token": token, "Origin": BASE}


def test_only_local_hosts_are_answered(web):
    client, b, _ = web
    assert client.get("/api/books").status_code == 200
    assert client.get("/api/books", headers={"Host": "localhost:8765"}).status_code == 200
    for host in ("evil.example", "evil.example:8765", "127.0.0.1.evil.example", "192.168.1.20:8765"):
        r = client.get("/api/books", headers={"Host": host})
        assert r.status_code == 403 and "127.0.0.1" in r.json()["error"]
        assert client.get("/", headers={"Host": host}).status_code == 403
    # a page on another site asking the API (the browser says so) is refused, reads included
    assert client.get("/api/books", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403


def test_writes_need_the_token_and_the_same_origin(web):
    client, b, ok = web
    new = {"name": "Lab Fees", "type": "Expense", "number": "6150", "dry_run": False}
    url = f"/api/books/{b}/accounts"
    assert client.post(url, json=new).status_code == 403                                       # no token
    assert client.post(url, json=new, headers={"X-Ledger-Token": "wrong"}).status_code == 403
    assert client.post(url, json=new, headers={**ok, "Origin": "http://evil.example"}).status_code == 403
    assert client.post(url, json=new, headers={**ok, "Origin": "http://localhost:8765"}).status_code == 403   # not this host
    assert client.get(f"/api/books/{b}/accounts", params={"text": "Lab Fees"}).json() == []    # nothing was saved
    assert client.post(url, json=new, headers=ok).status_code == 200
    assert client.post(url, json={**new, "name": "Lab Fees 2", "number": "6151"},
                       headers={"X-Ledger-Token": ok["X-Ledger-Token"]}).status_code == 200     # no Origin (not a browser): the token decides


def test_pages_and_static_files(web):
    client, _, _ = web
    r = client.get("/")
    assert r.status_code == 200 and "RestBooks" in r.text and "default-src 'self'" in r.headers["content-security-policy"]
    for path in ("app.js", "ui.js", "api.js", "app.css", "pages/dashboard.js", "pages/accounts.js", "pages/reports.js",
                 "pages/banking.js", "pages/reconcile.js", "pages/journal.js", "pages/register.js"):
        assert client.get(f"/static/{path}").status_code == 200, path
    assert client.get("/api/nothing-here").status_code == 404


def test_session_books_and_dashboard(web):
    client, b, _ = web
    s = client.get("/api/session").json()
    assert s["staff"] == "Web Tester" and s["firm"].startswith("Test firm") and s["product"] == "RestBooks"
    books = client.get("/api/books").json()
    assert [x["name"] for x in books] == ["Sample Dental PLLC"] and books[0]["id"] == b and books[0]["entries"] == 5
    assert client.get(f"/api/books/{b}").json()["accounts"] == 10
    assert client.get("/api/books/Sample").json()["name"] == "Sample Dental PLLC"              # by name, as the tools allow
    r = client.get("/api/books/00000000-0000-0000-0000-000000000000")
    assert r.status_code == 400 and "error" in r.json()
    d = client.get(f"/api/books/{b}/dashboard", params={"month": "2026-03"}).json()
    money = {a["name"]: a for a in d["money_accounts"]}
    assert money["Checking"]["balance_cents"] == 1_241_234 and money["Card"]["balance_cents"] == 31_550   # owed shown positive
    assert d["pl"]["month"] == {"label": "March 2026", "start": "2026-03-01", "end": "2026-03-31", "income_cents": 1_234,
                                "expense_cents": 180_000, "net_cents": -178_766}
    assert d["pl"]["ytd"]["income_cents"] == 421_234 and d["pl"]["ytd"]["net_cents"] == 421_234 - 211_550
    assert {x["account"] for x in d["readiness"]["not_reconciled_through_month_end"]} == {"Checking", "Card"}
    assert d["recent"] and d["book"]["entries"] == 5
    assert client.get(f"/api/books/{b}/dashboard", params={"month": "March"}).status_code == 400


def test_accounts_list_add_and_edit(web, conn):
    client, b, ok = web
    url = f"/api/books/{b}/accounts"
    accts = client.get(url, params={"as_of": "2026-12-31"}).json()
    by = {a["number"]: a for a in accts if a["number"]}
    assert by["1000"]["balance_cents"] == 1_241_234 and by["6510"]["name"] == "Payroll Expenses:Wages"
    assert [a["number"] for a in client.get(url, params={"type": "Expense"}).json()] == ["6100", "6500", "6510"]
    assert len(client.get("/api/account-types").json()) == conn.execute("select count(*) from account_type").fetchone()[0]

    new = {"name": "Benefits", "type": "Expense", "number": "6520", "parent": "Payroll Expenses", "tax_line": "1065:L19"}
    dry = client.post(url, json=new, headers=ok).json()                                         # dry run unless told otherwise
    assert dry["dry_run"] and not dry["saved"] and dry["would_return"]
    assert client.get(url, params={"text": "Benefits"}).json() == []
    saved = client.post(url, json={**new, "dry_run": False}, headers=ok).json()
    assert saved["saved"] and saved["result"]
    one = client.get(f"{url}/{saved['result']}").json()
    assert one["full_name"] == "Payroll Expenses:Benefits" and one["parent"] == "Payroll Expenses" and one["tax_line"] == "1065:L19"
    r = client.post(url, json={**new, "dry_run": False}, headers=ok)                            # a refusal reads as one
    assert r.status_code == 400 and "already an account" in r.json()["error"]
    assert client.post(url, json={"name": "No type"}, headers=ok).status_code == 400

    edit = f"{url}/{saved['result']}"
    assert client.post(edit, json={"name": "Employee Benefits", "tax_line": ""}, headers=ok).json()["dry_run"]
    assert client.get(edit).json()["name"] == "Benefits"
    assert client.post(edit, json={"name": "Employee Benefits", "tax_line": "", "active": False, "dry_run": False},
                       headers=ok).json()["saved"]
    one = client.get(edit).json()
    assert (one["name"], one["tax_line"], one["active"]) == ("Employee Benefits", None, False)
    assert "Employee Benefits" not in str(client.get(url).json())
    assert "Employee Benefits" in str(client.get(url, params={"include_inactive": "1"}).json())
    r = client.post(f"{url}/1000", json={"active": False, "dry_run": False}, headers=ok)        # it has a balance
    assert r.status_code == 400 and "balance" in r.json()["error"]
    assert client.post(edit, json={}, headers=ok).status_code == 400
    # the write is in the audit log under the staff member, as arriving from the web
    log = client.get(f"/api/books/{b}/audit", params={"limit": 3}).json()
    assert log[0]["actor"] == "Web Tester" and log[0]["actor_kind"] == "staff" and log[0]["via"] == "web"


def test_reports_answer_and_balance(web):
    client, b, _ = web
    rp = f"/api/books/{b}/reports"
    tb = client.get(f"{rp}/trial-balance", params={"as_of": "2026-03-31"}).json()
    assert tb["total_debit_cents"] == tb["total_credit_cents"] == 1_241_234 + 31_550 + 180_000
    assert sum(r["debit_cents"] for r in tb["rows"]) == sum(r["credit_cents"] for r in tb["rows"])

    pl = client.get(f"{rp}/profit-loss", params={"start": "2026-01-01", "end": "2026-03-31"}).json()
    assert pl["columns"] == ["Total"] and pl["totals"]["Net Income"] == [421_234 - 211_550]
    by_month = client.get(f"{rp}/profit-loss", params={"start": "2026-01-01", "end": "2026-03-31", "by": "month"}).json()
    assert by_month["columns"] == ["Jan 2026", "Feb 2026", "Mar 2026", "Total"]
    assert sum(by_month["totals"]["Net Income"][:3]) == by_month["totals"]["Net Income"][3] == pl["totals"]["Net Income"][0]
    assert client.get(f"{rp}/profit-loss", params={"start": "2026-01-01", "end": "2026-03-31", "by": "class"}).json()["columns"][-1] == "Total"
    assert client.get(f"{rp}/profit-loss", params={"start": "2026-01-01"}).status_code == 400
    assert client.get(f"{rp}/profit-loss", params={"start": "2026-01-01", "end": "2026-03-31", "by": "week"}).status_code == 400

    bs = client.get(f"{rp}/balance-sheet", params={"as_of": "2026-03-31"}).json()
    assert bs["balanced"] and bs["total_assets_cents"] == bs["total_liabilities_cents"] + bs["total_equity_cents"]
    assert bs["net_income_cents"] == pl["totals"]["Net Income"][0]

    gl = client.get(f"{rp}/general-ledger", params={"start": "2026-01-01", "end": "2026-03-31"}).json()
    assert sum(a["closing_cents"] for a in gl) == 0 and sum(r["amount_cents"] for a in gl for r in a["rows"]) == 0
    one = client.get(f"{rp}/general-ledger", params={"start": "2026-02-01", "end": "2026-03-31", "account": "1000"}).json()
    assert len(one) == 1 and one[0]["opening_cents"] == 1_000_000 and one[0]["closing_cents"] == 1_241_234
    assert [r["balance_cents"] for r in one[0]["rows"]] == [1_420_000, 1_240_000, 1_241_234]

    r99 = client.get(f"{rp}/1099", params={"year": "2026"}).json()
    assert r99["year"] == 2026 and r99["threshold_cents"] == 200_000 and r99["file"] == []
    assert client.get(f"{rp}/1099", params={"year": "soon"}).status_code == 400

    pdf = client.get(f"{rp}/statement-package.pdf", params={"month": "2026-03"})
    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf" and pdf.content[:5] == b"%PDF-"
    assert "attachment" in pdf.headers["content-disposition"] and '"pages": 3' in pdf.headers["x-package-info"]


def test_search_and_one_entry(web):
    client, b, _ = web
    found = client.get(f"/api/books/{b}/entries", params={"text": "2026-02"}).json()
    assert [e["memo"] for e in found] == ["Made up 2026-02-12", "Made up 2026-02-10"] and found[0]["total_cents"] == 31_550
    e = client.get(f"/api/books/{b}/entries/{found[0]['id']}").json()
    assert [ln["account"] for ln in e["lines"]] == ["Supplies", "Card"] and e["history"][0]["action"]
    assert client.get(f"/api/books/{b}/entries/{e['number']}").json()["id"] == e["id"]
    assert client.get(f"/api/books/{b}/entries/999999").status_code == 400
    assert client.get(f"/api/books/{b}/classes").json() == [] and client.get(f"/api/books/{b}/contacts").json() == []


def test_closing_the_books(web):
    client, b, ok = web
    url = f"/api/books/{b}/close"
    assert client.post(url, json={"through": "2026-01-31"}, headers=ok).json()["dry_run"]
    assert client.get(f"/api/books/{b}").json()["closed_through"] is None
    assert client.post(url, json={"through": "2026-01-31", "dry_run": False}, headers=ok).json()["saved"]
    assert client.get(f"/api/books/{b}").json()["closed_through"] == "2026-01-31"
    r = client.post(url, json={"through": "2025-12-31", "dry_run": False}, headers=ok)
    assert r.status_code == 400 and "reason" in r.json()["error"]


def test_a_plain_run_does_not_open_the_real_books(monkeypatch, capsys):
    monkeypatch.delenv("LEDGER_DEV_HOME", raising=False)
    monkeypatch.delenv("LEDGER_DATABASE_URL", raising=False)
    assert serve() == 1
    out = capsys.readouterr().out
    assert "Not started" in out and "restbooks-demo" in out and "--real" in out


def test_nothing_outside_the_static_folder_is_served(web):
    client, _, _ = web
    for path in ("/static/../core.py", "/static/%2e%2e/core.py", "/static/..%2fcore.py", "/static/pages/../../app.py",
                 "/static/%2e%2e%5ccore.py"):
        r = client.get(path)
        assert r.status_code in (400, 404) and "def " not in r.text, path
    page = client.get("/").text
    for sheet in ("app.css", "banking.css", "reconcile.css", "journal.css"):          # every screen's styles, loaded once
        assert f"/static/{sheet}" in page and client.get(f"/static/{sheet}").status_code == 200
