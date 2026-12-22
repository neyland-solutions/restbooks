"""Providers (classes): an account's default class, retagging posted lines in place, and the provider summary."""
import psycopg
import pytest

from ledger import audit, commands as cmd, package, reports
from ledger.errors import CommandError

BASE = "http://127.0.0.1:8765"


@pytest.fixture
def web_for(conn):
    """(client, book id, write headers) for the web client on a book's firm."""
    from starlette.testclient import TestClient
    from ledger.web.app import create_app

    def make(books):
        firm_id, b, _ = books
        name = conn.execute("select name from firm where id = %s", (firm_id,)).fetchone()[0]
        client = TestClient(create_app(conn, firm=name, staff="Web Tester"), base_url=BASE)
        token = client.get("/api/session").json()["token"]
        return client, str(b), {"X-Ledger-Token": token, "Origin": BASE}
    return make


@pytest.fixture
def clinic(conn, books):
    """The sample book with two providers and accounts named for them (made-up names)."""
    firm_id, b, actor = books
    for name in ("ADAMS", "BAKER"):
        cmd.add_class(conn, firm_id, b, actor, name)
    cmd.add_account(conn, firm_id, b, actor, "Auto - ADAMS", "Expense", number="6200")
    cmd.add_account(conn, firm_id, b, actor, "Dues (BAKER)", "Expense", number="6210")
    cmd.add_account(conn, firm_id, b, actor, "BAKER", "Expense", parent="Payroll Expenses", number="6520")
    cmd.add_account(conn, firm_id, b, actor, "Rent", "Expense", number="6300")
    return books


def post(conn, books, d, *pairs, **kw):
    firm_id, b, actor = books
    lines = [{"account": a, "debit" if amt > 0 else "credit": f"{abs(amt):.2f}", **(rest[0] if rest else {})}
             for a, amt, *rest in pairs]
    return cmd.post_entry(conn, firm_id, b, actor, d, lines, **kw)


def classes_of(conn, entry_id):
    return [r[0] for r in conn.execute("select k.name from line l left join class k on k.id = l.class_id "
                                       "where l.entry_id = %s order by l.line_no", (entry_id,))]


def test_suggestions_come_from_account_names(conn, clinic):
    firm_id, b, actor = clinic
    got = {s["account"]: s["class"] for s in cmd.default_class_suggestions(conn, b)}
    assert got == {"Auto - ADAMS": "ADAMS", "Dues (BAKER)": "BAKER", "Payroll Expenses:BAKER": "BAKER"}
    done = cmd.accept_default_classes(conn, firm_id, b, actor, ["Auto - ADAMS"])
    assert [d["account"] for d in done] == ["Auto - ADAMS"]
    assert "Auto - ADAMS" not in {s["account"] for s in cmd.default_class_suggestions(conn, b)}
    cmd.accept_default_classes(conn, firm_id, b, actor)
    assert cmd.default_class_suggestions(conn, b) == []
    with pytest.raises(CommandError, match="No account is waiting"):
        cmd.accept_default_classes(conn, firm_id, b, actor)


def test_default_class_fills_only_a_blank(conn, clinic):
    firm_id, b, actor = clinic
    cmd.update_account(conn, firm_id, b, actor, "Rent", default_class="ADAMS")
    r = post(conn, clinic, "2026-03-01", ("Rent", 100), ("Checking", -100))
    assert classes_of(conn, r["entry_id"]) == ["ADAMS", None]
    r = post(conn, clinic, "2026-03-02", ("Rent", 100, {"class": "BAKER"}), ("Checking", -100))
    assert classes_of(conn, r["entry_id"]) == ["BAKER", None]
    cmd.update_account(conn, firm_id, b, actor, "Rent", default_class=None)
    r = post(conn, clinic, "2026-03-03", ("Rent", 100), ("Checking", -100))
    assert classes_of(conn, r["entry_id"]) == [None, None]
    trail = audit.rows(conn, "select before, after from audit_event where table_name = 'account' and book_id = %s and action = 'update' "
                             "order by id", (b,))
    assert trail[-1]["after"] == {"default_class_id": None}


def test_default_class_must_be_in_the_book(conn, clinic, firm):
    firm_id, b, actor = clinic
    other = cmd.create_book(conn, firm_id, actor, "Other Book LLC")
    stranger = cmd.add_class(conn, firm_id, other, actor, "ZED")
    with pytest.raises(CommandError, match="no class"):
        cmd.update_account(conn, firm_id, b, actor, "Rent", default_class=str(stranger))
    with pytest.raises(psycopg.Error, match="not in this book"):
        with conn.transaction():
            conn.execute("update account set default_class_id = %s where book_id = %s and name = 'Rent'", (stranger, b))


def test_reclassify_in_place_with_audit(conn, clinic):
    firm_id, b, actor = clinic
    r1 = post(conn, clinic, "2026-01-10", ("Auto - ADAMS", 50), ("Checking", -50))
    r2 = post(conn, clinic, "2026-02-10", ("Auto - ADAMS", 70), ("Card", -70))
    r3 = post(conn, clinic, "2026-02-11", ("Auto - ADAMS", 30, {"class": "BAKER"}), ("Card", -30))
    before = reports.trial_balance(conn, firm_id, b, "2026-12-31")

    with conn.transaction() as tx:      # a dry run, as the tools do it
        dry = cmd.reclassify_lines(conn, firm_id, b, actor, "ADAMS", account="Auto - ADAMS")
        raise psycopg.Rollback(tx)
    assert dry["lines_changed"] == 2 and dry["by_account"] == [{"account": "Auto - ADAMS", "lines": 2, "amount_cents": 12000}]
    assert classes_of(conn, r1["entry_id"]) == [None, None]

    out = cmd.reclassify_lines(conn, firm_id, b, actor, "ADAMS", account="Auto - ADAMS", end="2026-12-31")
    assert out["lines_changed"] == 2 and out["entries_changed"] == 2
    assert classes_of(conn, r1["entry_id"]) == ["ADAMS", None]
    assert classes_of(conn, r2["entry_id"]) == ["ADAMS", None]
    assert classes_of(conn, r3["entry_id"]) == ["BAKER", None]            # current="none" left it
    assert reports.trial_balance(conn, firm_id, b, "2026-12-31") == before  # amounts untouched
    row = audit.one(conn, "select before, after from audit_event where table_name = 'entry' and row_id = %s and action = 'reclassify'",
                    (r1["entry_id"],))
    assert row["before"] == {"lines": {"1": None}} and row["after"]["lines"] == [1]

    out = cmd.reclassify_lines(conn, firm_id, b, actor, "ADAMS", account="Auto - ADAMS", current="BAKER")
    assert out["lines_changed"] == 1 and classes_of(conn, r3["entry_id"]) == ["ADAMS", None]
    out = cmd.reclassify_lines(conn, firm_id, b, actor, None, line_ids=[str(conn.execute(
        "select id from line where entry_id = %s and line_no = 1", (r3["entry_id"],)).fetchone()[0])], current="any")
    assert out["lines_changed"] == 1 and out["class"] is None and classes_of(conn, r3["entry_id"]) == [None, None]


def test_reclassify_takes_subaccounts_and_dates(conn, clinic):
    firm_id, b, actor = clinic
    post(conn, clinic, "2026-01-05", ("Wages", 100), ("Checking", -100))
    post(conn, clinic, "2026-04-05", ("Wages", 100), ("Checking", -100))
    out = cmd.reclassify_lines(conn, firm_id, b, actor, "BAKER", account="Payroll Expenses", start="2026-04-01")
    assert out["lines_changed"] == 1 and out["by_account"][0]["account"] == "Payroll Expenses:Wages"
    out = cmd.reclassify_lines(conn, firm_id, b, actor, "BAKER", account="Payroll Expenses", subaccounts=False)
    assert out["lines_changed"] == 0


def test_reclassify_skips_void_and_closed(conn, clinic):
    firm_id, b, actor = clinic
    old = post(conn, clinic, "2026-01-05", ("Rent", 100), ("Checking", -100))
    gone = post(conn, clinic, "2026-02-05", ("Rent", 100), ("Checking", -100))
    cmd.void_entry(conn, firm_id, b, actor, gone["entry_id"], "duplicate")
    post(conn, clinic, "2026-03-05", ("Rent", 100), ("Checking", -100))
    cmd.close_books(conn, firm_id, b, actor, "2026-01-31")
    out = cmd.reclassify_lines(conn, firm_id, b, actor, "ADAMS", account="Rent")
    assert (out["lines_changed"], out["skipped_closed_period"], out["skipped_void"]) == (1, 1, 1)
    # the database holds the same line on its own
    with pytest.raises(psycopg.Error, match="closed through"):
        with conn.transaction():
            conn.execute("update line set class_id = null where entry_id = %s", (old["entry_id"],))
    with pytest.raises(psycopg.Error, match="void"):
        with conn.transaction():
            conn.execute("update line set class_id = null where entry_id = %s", (gone["entry_id"],))


def test_only_the_class_of_a_line_changes(conn, clinic):
    r = post(conn, clinic, "2026-05-01", ("Rent", 10), ("Checking", -10))
    for sql in ("update line set amount_cents = amount_cents * 2 where entry_id = %s",
                "update line set description = 'x' where entry_id = %s", "delete from line where entry_id = %s"):
        with pytest.raises(psycopg.Error, match="cannot be changed"):
            with conn.transaction():
                conn.execute(sql, (r["entry_id"],))


def test_reclassify_needs_lines(conn, clinic):
    firm_id, b, actor = clinic
    with pytest.raises(CommandError, match="Say which lines"):
        cmd.reclassify_lines(conn, firm_id, b, actor, "ADAMS")


def test_provider_summary(conn, clinic):
    firm_id, b, actor = clinic
    post(conn, clinic, "2026-06-01", ("Checking", 1000), ("Patient Revenue", -1000, {"class": "ADAMS"}))
    post(conn, clinic, "2026-06-01", ("Checking", 3000), ("Patient Revenue", -3000, {"class": "BAKER"}))
    post(conn, clinic, "2026-06-02", ("Checking", 200), ("Interest Income", -200))
    post(conn, clinic, "2026-06-03", ("Wages", 400, {"class": "ADAMS"}), ("Wages", 900, {"class": "BAKER"}), ("Checking", -1300))
    post(conn, clinic, "2026-06-04", ("Rent", 1200), ("Checking", -1200))
    ps = reports.provider_summary(conn, firm_id, b, "2026-06-01", "2026-06-30", split_overhead=True)
    assert ps["columns"] == ["ADAMS", "BAKER", "Practice", "Total"]
    rows = {r["account"]: r["cents"] for r in ps["expenses"]}
    assert rows["6500 Payroll Expenses"] == [40000, 90000, 0, 130000]          # Wages rolled into its parent
    assert rows["6300 Rent"] == [0, 0, 120000, 120000]
    t = ps["totals"]
    assert t["Collections"] == [100000, 300000, 20000, 420000]
    assert t["Contribution"] == [60000, 210000, -100000, 170000]
    split = ps["overhead_split"]
    assert split["applied"] and split["share_pct"][:2] == [25.0, 75.0]
    assert split["allocated"] == [-25000, -75000, 100000, 0]
    assert split["net_after"] == [35000, 135000, 0, 170000]
    assert ps["contribution_pct"][0] == 60.0
    pl = reports.profit_loss(conn, firm_id, b, "2026-06-01", "2026-06-30")
    assert t["Contribution"][-1] == pl["totals"]["Net Income"][-1]


def test_overhead_split_rounds_to_whole_cents(conn, clinic):
    firm_id, b, actor = clinic
    for cls in ("ADAMS", "BAKER"):
        post(conn, clinic, "2026-07-01", ("Checking", 100), ("Patient Revenue", -100, {"class": cls}))
    cmd.add_class(conn, firm_id, b, actor, "CARR")
    post(conn, clinic, "2026-07-01", ("Checking", 100), ("Patient Revenue", -100, {"class": "CARR"}))
    post(conn, clinic, "2026-07-02", ("Rent", 100), ("Checking", -100))
    split = reports.provider_summary(conn, firm_id, b, "2026-07-01", "2026-07-31", split_overhead=True)["overhead_split"]
    assert sum(split["allocated"][:3]) == -10000 and sorted(split["allocated"][:3]) == [-3334, -3333, -3333]


def test_package_has_provider_pages(conn, clinic, tmp_path):
    firm_id, b, actor = clinic
    post(conn, clinic, "2026-06-01", ("Checking", 1000), ("Patient Revenue", -1000, {"class": "ADAMS"}))
    post(conn, clinic, "2026-06-04", ("Rent", 100), ("Checking", -100))
    out = package.build(conn, firm_id, b, "2026-06", tmp_path, by_provider=True, split_overhead=True)
    assert "Provider Summary (month)" in out["sections"] and "Provider Summary (year to date)" in out["sections"]


def test_web_screens_for_providers(conn, clinic, web_for):
    client, b, ok = web_for(clinic)
    firm_id, book_id, actor = clinic
    post(conn, clinic, "2026-06-01", ("Checking", 1000), ("Patient Revenue", -1000, {"class": "ADAMS"}))
    post(conn, clinic, "2026-06-02", ("Auto - ADAMS", 40), ("Checking", -40))
    sug = client.get(f"/api/books/{b}/accounts-default-classes").json()
    assert {s["account"] for s in sug} == {"Auto - ADAMS", "Dues (BAKER)", "Payroll Expenses:BAKER"}
    auto = next(s for s in sug if s["account"] == "Auto - ADAMS")
    r = client.post(f"/api/books/{b}/accounts-default-classes", json={"accounts": [auto["account_id"]], "dry_run": False}, headers=ok)
    assert r.status_code == 200 and len(r.json()["result"]) == 1
    acct = client.get(f"/api/books/{b}/accounts/{auto['account_id']}").json()
    assert acct["default_class"] == "ADAMS"
    assert next(a for a in client.get(f"/api/books/{b}/accounts").json() if a["name"] == "Auto - ADAMS")["default_class"] == "ADAMS"
    body = {"class": "ADAMS", "account": auto["account_id"], "current": "none"}
    dry = client.post(f"/api/books/{b}/reclassify-lines", json=body, headers=ok).json()
    assert dry["dry_run"] and dry["would_return"]["lines_changed"] == 1
    r = client.post(f"/api/books/{b}/reclassify-lines", json={**body, "dry_run": False}, headers=ok).json()
    assert r["result"]["lines_changed"] == 1
    r = client.post(f"/api/books/{b}/accounts/{auto['account_id']}", json={"default_class": "", "dry_run": False}, headers=ok)
    assert r.status_code == 200
    assert client.get(f"/api/books/{b}/accounts/{auto['account_id']}").json()["default_class"] is None
    ps = client.get(f"/api/books/{b}/reports/provider-summary", params={"start": "2026-06-01", "end": "2026-06-30", "split_overhead": 1}).json()
    assert ps["columns"] == ["ADAMS", "Total"] and ps["totals"]["Contribution"] == [96000, 96000]
    assert ps["overhead_split"]["applied"] is False
    pdf = client.get(f"/api/books/{b}/reports/statement-package.pdf", params={"month": "2026-06", "by_provider": 1})
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"


def test_provider_tools_over_stdio(conn):
    import os
    from ledger import db
    from tests.test_server import _session
    firm_id = cmd.create_firm(conn, "Provider Tools Firm")
    staff = cmd.add_actor(conn, firm_id, "staff", "Preparer")
    b = cmd.create_book(conn, firm_id, staff, "Made Up Clinic PLLC")
    for n, t, num in [("Checking", "Bank", "1000"), ("Fees", "Income", "4000"), ("CME - ADAMS", "Expense", "6200")]:
        cmd.add_account(conn, firm_id, b, staff, n, t, number=num)
    cmd.add_class(conn, firm_id, b, staff, "ADAMS")
    cmd.post_entry(conn, firm_id, b, staff, "2026-03-01", [{"account": "6200", "debit": "90.00"}, {"account": "1000", "credit": "90.00"}])
    env = {**os.environ, "LEDGER_DATABASE_URL": db.url(), "LEDGER_FIRM": "Provider Tools Firm", "LEDGER_AGENT": "Test Agent"}
    names, out = _session(env, [
        ("default_class_suggestions", {"book": "Made Up Clinic"}),
        ("accept_default_classes", {"book": "Made Up Clinic", "dry_run": False}),
        ("reclassify_lines", {"book": "Made Up Clinic", "class_name": "ADAMS", "account": "6200"}),
        ("reclassify_lines", {"book": "Made Up Clinic", "class_name": "ADAMS", "account": "6200", "dry_run": False}),
        ("provider_summary", {"book": "Made Up Clinic", "start": "2026-01-01", "end": "2026-12-31"}),
        ("update_account", {"book": "Made Up Clinic", "account": "6200", "clear_default_class": True, "dry_run": False}),
    ])
    assert {"default_class_suggestions", "accept_default_classes", "reclassify_lines", "provider_summary"} <= set(names)
    assert [e for e, _ in out] == [False] * 6, out
    assert out[0][1][0]["class"] == "ADAMS"
    assert out[2][1]["dry_run"] and out[2][1]["would_return"]["lines_changed"] == 1
    assert out[3][1]["result"]["lines_changed"] == 1
    assert out[4][1]["columns"] == ["ADAMS", "Total"]
