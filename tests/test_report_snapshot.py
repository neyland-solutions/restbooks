"""A second connection commits at a known point between report queries."""
import json

import pytest
from psycopg.pq import TransactionStatus
from starlette.testclient import TestClient

from ledger import bank, commands as cmd, db, package, reports
from ledger.errors import CommandError
from ledger.web.app import create_app
from test_core import je


def receipt(conn, books, amount, name="East"):
    return je(conn, books, "2026-01-05", ("Checking", amount), ("Patient Revenue", -amount, {"class": name}))


@pytest.fixture
def sales(conn, books):
    for name in ("East", "West"):
        cmd.add_class(conn, *books, name)
    receipt(conn, books, 20, "West")
    return receipt(conn, books, 10)["entry_id"]


def web(conn, books):
    firm = conn.execute("select name from firm where id = %s", (books[0],)).fetchone()[0]
    return TestClient(create_app(conn, firm=firm, staff="Tester"), base_url="http://127.0.0.1:8765")


@pytest.mark.parametrize("change,expected", [("post", 3500), ("void", 2000), ("replace", 2700)])
def test_months_and_total(conn, books, sales, monkeypatch, change, expected):
    sums = reports._sums
    route = f"/api/books/{books[1]}/reports/profit-loss"
    params = dict(start="2026-01-01", end="2026-02-28", by="month")
    with db.connect() as writer, web(conn, books) as client:
        def after_january(*args, **kwargs):
            result = sums(*args, **kwargs)
            monkeypatch.setattr(reports, "_sums", sums)
            if change == "post":
                receipt(writer, books, 5)
            elif change == "void":
                cmd.void_entry(writer, *books, sales, "Duplicate")
            else:
                cmd.replace_entry(writer, *books, sales, "2026-01-05",
                                  [{"account": "Checking", "debit": "7"},
                                   {"account": "Patient Revenue", "credit": "7", "class": "East"}], reason="Correction")
            return result

        monkeypatch.setattr(reports, "_sums", after_january)
        first = client.get(route, params=params).json()
        assert first["totals"]["Net Income"] == [3000, 0, 3000]
        assert all(sum(row[:-1]) == row[-1] for row in first["totals"].values())
        assert client.get(route, params=params).json()["totals"]["Net Income"] == [expected, 0, expected]


def test_download_sections_and_readiness(conn, books, sales, monkeypatch):
    route = f"/api/books/{books[1]}/reports/statement-package.pdf"
    params = dict(month="2026-01", by_class="1", by_provider="1")
    profit_loss, pl_pages, provider_page = reports.profit_loss, package._pl_pages, package._provider_page
    printed = []

    def pl(doc, data, *args):
        assert conn.info.transaction_status == TransactionStatus.IDLE
        printed.append(data["totals"]["Net Income"])
        return pl_pages(doc, data, *args)

    def provider(doc, data, *args):
        printed.append(data["totals"]["Contribution"])
        return provider_page(doc, data, *args)

    monkeypatch.setattr(package, "_pl_pages", pl)
    monkeypatch.setattr(package, "_provider_page", provider)
    with db.connect() as writer, web(conn, books) as client:
        def before_classes(*args, **kwargs):
            if kwargs.get("by") == "class":
                monkeypatch.setattr(reports, "profit_loss", profit_loss)
                cmd.reclassify_lines(writer, *books, "West", account="Patient Revenue", current="East")
                receipt(writer, books, 5)
                bank.import_lines(writer, *books, "Checking", [dict(date="2026-01-06", amount="5", description="Sale")],
                                  source="sale.csv")
            return profit_loss(*args, **kwargs)

        monkeypatch.setattr(reports, "profit_loss", before_classes)
        for total, east, west, count in [(3000, 1000, 2000, 0), (3500, 500, 3000, 1)]:
            printed.clear()
            response = client.get(route, params=params)
            assert response.content.startswith(b"%PDF")
            info = json.loads(response.headers["X-Package-Info"])
            assert info["net_income_month_cents"] == info["net_income_ytd_cents"] == info["total_assets_cents"] == total
            assert info["bank_lines_in_inbox"] == count
            assert printed == [[total, total]] + [[east, west, total]] * 3


def test_existing_transaction_keeps_own_writes(conn, books, sales, monkeypatch):
    sums = reports._sums
    with db.connect() as writer, conn.transaction(force_rollback=True):
        writer.execute("set lock_timeout = '3s'")
        conn.execute("update class set name = 'East Side' where book_id = %s and name = 'East'", (books[1],))

        def after_january(*args, **kwargs):
            result = sums(*args, **kwargs)
            monkeypatch.setattr(reports, "_sums", sums)
            receipt(writer, books, 5, "West")
            return result

        monkeypatch.setattr(reports, "_sums", after_january)
        result = reports.profit_loss(conn, *books[:2], "2026-01-01", "2026-02-28", by="month")
        assert result["totals"]["Net Income"] == [3500, 0, 3500]
        assert reports.profit_loss(conn, *books[:2], "2026-01-01", "2026-02-28", by="class")["columns"][0] == "East Side"
        receipt(conn, books, 2, "West")
    assert reports.profit_loss(conn, *books[:2], "2026-01-01", "2026-02-28")["totals"]["Net Income"] == [3500]


def test_unstable_caller_transaction_leaves_no_file(conn, books, sales, tmp_path, monkeypatch):
    readiness = package.readiness
    with db.connect() as writer, conn.transaction():
        def during_read(*args, **kwargs):
            receipt(writer, books, 5)
            return readiness(*args, **kwargs)

        monkeypatch.setattr(package, "readiness", during_read)
        with pytest.raises(CommandError, match="try again"):
            package.build(conn, *books[:2], "2026-01", tmp_path)
        assert not list(tmp_path.iterdir())
        receipt(conn, books, 1)


def test_failed_report_releases_transaction(conn, books, sales):
    with pytest.raises(CommandError, match="ends before"):
        reports.profit_loss(conn, *books[:2], "2026-02-01", "2026-01-01")
    assert conn.info.transaction_status == TransactionStatus.IDLE
    receipt(conn, books, 1)


def test_dashboard_and_home(conn, books, sales, monkeypatch):
    from ledger import queries

    profit_loss = reports.profit_loss
    with db.connect() as writer, web(conn, books) as client:
        def during_summary(*args, **kwargs):
            monkeypatch.setattr(reports, "profit_loss", profit_loss)
            receipt(writer, books, 5)
            return profit_loss(*args, **kwargs)

        monkeypatch.setattr(reports, "profit_loss", during_summary)
        summary = client.get(f"/api/books/{books[1]}/dashboard", params={"month": "2026-01"}).json()
        assert summary["pl"]["month"]["net_cents"] == summary["pl"]["ytd"]["net_cents"] == 3000
        monkeypatch.setattr(reports, "profit_loss", during_summary)
        home = queries.client_home(conn, *books[:2], today="2026-02-01")
        checking = next(a for a in home["money_accounts"] if a["name"] == "Checking")
        assert home["pl"]["net_cents"] == checking["book_balance_cents"] == 3500
        assert profit_loss(conn, *books[:2], "2026-01-01", "2026-01-31")["totals"]["Net Income"] == [4000]


def test_register_keeps_line_details(conn, books, sales, monkeypatch):
    ledger = reports.general_ledger
    with db.connect() as writer, web(conn, books) as client:
        def after_ledger(*args, **kwargs):
            result = ledger(*args, **kwargs)
            monkeypatch.setattr(reports, "general_ledger", ledger)
            cmd.void_entry(writer, *books, sales, "Duplicate")
            return result

        monkeypatch.setattr(reports, "general_ledger", after_ledger)
        route = f"/api/books/{books[1]}/register"
        params = dict(account="Checking", start="2026-01-01", end="2026-01-31")
        first = client.get(route, params=params).json()
        assert first["closing_cents"] == 3000
        assert all(row["line_id"] and row["other_account"] == "Patient Revenue" for row in first["rows"])
        assert client.get(route, params=params).json()["closing_cents"] == 2000
