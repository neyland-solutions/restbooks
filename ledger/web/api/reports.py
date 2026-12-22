"""Reports: trial balance, profit and loss, balance sheet, general ledger, 1099, the statement package PDF."""
import json
import pathlib
import tempfile
from datetime import date

from starlette.responses import Response

from ..core import get, plain
from ... import commands as cmd, package, reports

routes = []


@get(routes, "/api/books/{book}/reports/trial-balance")
def trial_balance(c):
    return reports.trial_balance(c.conn, c.firm_id, c.book_id, c.text("as_of") or date.today())


@get(routes, "/api/books/{book}/reports/profit-loss")
def profit_loss(c):
    """start, end; by: total, month or class; class_name limits it to one class."""
    name = c.text("class_name")
    class_id = cmd._resolve_named(c.conn, c.book_id, "class", name, "class") if name else None
    return reports.profit_loss(c.conn, c.firm_id, c.book_id, c.need("start"), c.need("end"), by=c.text("by", "total"),
                               class_id=class_id)


@get(routes, "/api/books/{book}/reports/provider-summary")
def provider_summary(c):
    """start, end; split_overhead shares what no provider carries by share of collections."""
    return reports.provider_summary(c.conn, c.firm_id, c.book_id, c.need("start"), c.need("end"),
                                    split_overhead=c.flag("split_overhead"))


@get(routes, "/api/books/{book}/reports/balance-sheet")
def balance_sheet(c):
    return reports.balance_sheet(c.conn, c.firm_id, c.book_id, c.text("as_of") or date.today())


@get(routes, "/api/books/{book}/reports/general-ledger")
def general_ledger(c):
    """start, end; account (id, number or full name) for one account."""
    return reports.general_ledger(c.conn, c.firm_id, c.book_id, c.need("start"), c.need("end"), account=c.text("account"))


@get(routes, "/api/books/{book}/reports/1099")
def report_1099(c):
    return reports.report_1099(c.conn, c.firm_id, c.book_id, c.number("year", date.today().year), threshold=c.text("threshold"))


@get(routes, "/api/books/{book}/reports/statement-package.pdf")
def statement_package(c):
    """The month's statement package (month=YYYY-MM, by_class, by_provider, split_overhead) as a PDF download. Nothing is written to the ledger
    and no file is kept. X-Package-Info holds what package.build reports: pages, and what is not yet reconciled."""
    with tempfile.TemporaryDirectory() as folder:
        info = package.build(c.conn, c.firm_id, c.book_id, c.need("month"), folder, by_class=c.flag("by_class"),
                             by_provider=c.flag("by_provider"), split_overhead=c.flag("split_overhead"))
        path = pathlib.Path(info.pop("path"))
        data = path.read_bytes()
    filename = path.name.encode("ascii", "replace").decode().replace('"', "")
    return Response(data, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"',
                             "X-Package-Info": json.dumps(plain(info))})
