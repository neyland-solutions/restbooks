"""Repeat imports recognize local corrections, including historical replacements without a source."""
import json

import pytest

from ledger import __main__ as cli, commands as cmd, forms, importer, qbdexport, reports
from ledger.errors import CommandError


DAY = "2026-01-02"
END = "2026-01-31"


def expense(source, cents):
    return {"source": source, "kind": "expense", "date": DAY, "lines": [
        {"account": "Cash", "amount_cents": -cents}, {"account": "Supplies", "amount_cents": cents}]}


def bundle():
    return {"book": {"name": "Replay", "source": "qbd-export:Replay"},
            "accounts": [{"ref": name, "full_name": name, "type": kind} for name, kind in
                         [("Cash", "Bank"), ("Supplies", "Expense"), ("Capital", "Equity")]],
            "opening": {"date": "2026-01-01", "lines": [
                {"account": "Cash", "amount_cents": 50000}, {"account": "Capital", "amount_cents": -50000}]},
            "entries": [expense("qbdx:1", 8700)],
            "expected": {END: {"Cash": 41300, "Supplies": 8700, "Capital": -50000}}}


def entry(conn, book, source):
    return conn.execute("select id from entry where book_id=%s and source=%s and voided_at is null",
                        (book, source)).fetchone()[0]


def correct(conn, firm, book, old, amount="87.00"):
    return forms.post_transaction(conn, firm[0], book, firm[1], "expense", DAY, account="Cash",
                                  lines=[{"account": "Supplies", "amount": amount}], memo="Reviewed",
                                  replaces=old, reason="Correction")["entry_id"]


def activity(conn, book):
    return conn.execute("""select count(*), sum(abs(l.amount_cents)), sum(l.amount_cents)
        from line l join entry e on e.id=l.entry_id join account a on a.id=l.account_id
        where e.book_id=%s and e.voided_at is null and a.name='Supplies'""", (book,)).fetchone()


@pytest.mark.parametrize("desktop", [False, True])
def test_offsetting_corrections(conn, firm, desktop):
    data = bundle()
    data["entries"].append(expense("qbdx:2", -8700))
    data["expected"][END].update(Cash=50000, Supplies=0)

    def load():
        if desktop:
            result = qbdexport.load(conn, *firm, data, write=True)
            assert result["saved"] and not result["tie_out"][0]["differences"]
            return result["load"]
        return importer.load(conn, *firm, data)

    book = load()["book_id"]
    for item, amount in zip(data["entries"], ["87.00", "-87.00"]):
        correct(conn, firm, book, entry(conn, book, item["source"]), amount)
    cmd.close_books(conn, firm[0], book, firm[1], END)
    before = conn.execute("select count(*) from audit_event where book_id=%s", (book,)).fetchone()
    result = load()
    assert result["already posted"] == 2 and not result.get("posted")
    assert activity(conn, book) == (2, 17400, 0)
    assert conn.execute("select count(*) from audit_event where book_id=%s", (book,)).fetchone() == before


def test_chain_with_amount_change_and_new_source(conn, firm):
    data = bundle()
    book = importer.load(conn, *firm, data)["book_id"]
    old = entry(conn, book, "qbdx:1")
    mid = correct(conn, firm, book, old)
    last = correct(conn, firm, book, mid, "90.00")
    data["entries"].append(expense("qbdx:3", 1200))
    result = importer.load(conn, *firm, data)
    assert result["posted"] == result["already posted"] == 1
    assert activity(conn, book) == (2, 10200, 10200)
    assert reports.balance_sheet(conn, firm[0], book, END)["total_assets_cents"] == 39800
    assert conn.execute("select replaces_id, memo, voided_at is null from entry where id in (%s,%s) order by number",
                        (mid, last)).fetchall() == [(old, "Reviewed", False), (mid, "Reviewed", True)]
    assert importer.load(conn, *firm, data)["already posted"] == 2


@pytest.mark.parametrize("opening", [True, False])
@pytest.mark.parametrize("corrected", [True, False])
def test_void_is_not_restored(conn, firm, opening, corrected):
    data = bundle()
    book = importer.load(conn, *firm, data)["book_id"]
    old = entry(conn, book, data["book"]["source"] + ":opening" if opening else "qbdx:1")
    if corrected:
        old = cmd.replace_entry(conn, firm[0], book, firm[1], old, DAY,
                                [{"account": "Cash", "debit": "500"}, {"account": "Capital", "credit": "500"}]
                                if opening else data["entries"][0]["lines"], reason="Update", memo="Local")["entry_id"]
        replay = importer.load(conn, *firm, data)
        assert not replay.get("opening") and not replay.get("posted")
    cmd.void_entry(conn, firm[0], book, firm[1], old, "Not required")
    result = importer.load(conn, *firm, data)
    assert result["kept void"] == 1 and not result.get("opening") and not result.get("posted")
    assert conn.execute("select count(*) from entry where book_id=%s and voided_at is null", (book,)).fetchone() == (1,)


def test_existing_duplicate_stops_replay(conn, firm, tmp_path, capsys):
    data = bundle()
    book = importer.load(conn, *firm, data)["book_id"]
    original = entry(conn, book, "qbdx:1")
    # Recreate the old history: a source-less replacement and a second live copy of its original.
    cmd.replace_entry(conn, firm[0], book, firm[1], original, DAY, data["entries"][0]["lines"],
                      reason="Local change", source=None)
    cmd.post_entry(conn, firm[0], book, firm[1], DAY, data["entries"][0]["lines"], source="qbdx:1")
    data["entries"].insert(0, expense("qbdx:3", 1200))
    with pytest.raises(CommandError, match="multiple active"):
        importer.load(conn, *firm, data)
    assert activity(conn, book) == (2, 17400, 17400)
    path = tmp_path / "conflict.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    firm_name = conn.execute("select name from firm where id=%s", (firm[0],)).fetchone()[0]
    assert cli.main(["import", str(path), "--firm", firm_name]) == 1
    message = capsys.readouterr().out
    assert "No book changes saved" in message and "qbdx:1" in message
    assert activity(conn, book) == (2, 17400, 17400)


def test_tieout_failure_explains_persistence(conn, firm, tmp_path, capsys):
    data = bundle()
    book = importer.load(conn, *firm, data)["book_id"]
    correct(conn, firm, book, entry(conn, book, "qbdx:1"), "90.00")
    data["entries"].append(expense("qbdx:3", 1200))
    out = qbdexport.load(conn, *firm, data, write=True)
    assert not out["saved"] and out["load"]["posted"] == 1
    assert activity(conn, book) == (1, 9000, 9000)
    path = tmp_path / "source.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    firm_name = conn.execute("select name from firm where id=%s", (firm[0],)).fetchone()[0]
    assert cli.main(["import", str(path), "--firm", firm_name]) == 1
    assert "saved before" in capsys.readouterr().out
    assert activity(conn, book) == (2, 10200, 10200)


def test_same_source_on_replacement_and_in_another_book(conn, firm):
    data = bundle()
    book = importer.load(conn, *firm, data)["book_id"]
    old = entry(conn, book, "qbdx:1")
    cmd.replace_entry(conn, firm[0], book, firm[1], old, DAY, data["entries"][0]["lines"],
                      source="qbdx:1", reason="Correct memo", memo="Local")
    assert importer.load(conn, *firm, data)["already posted"] == 1
    data["book"] = {"name": "Second book", "source": "qbd-export:Second book"}
    second = importer.load(conn, *firm, data)
    assert second["posted"] == 1
    assert activity(conn, second["book_id"]) == activity(conn, book) == (1, 8700, 8700)
