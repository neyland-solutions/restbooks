"""The monthly statement package: the PDF a client gets each month. Kept to what every client needs:

  cover - balance sheet at month end - profit and loss for the month and the year to date
  (and, when asked, the year to date by class).

Every page carries the legend a CPA firm puts on statements it prepares without a compilation or review
("No assurance is provided."). Letter paper.

Before building, the package checks what would make the numbers wrong: the balance sheet must balance and its
net income must equal the P&L's year to date (both refuse). It also reports, without refusing, what staff should
look at first: bank and card accounts not reconciled through the month end, and bank lines still in the inbox.
"""
import calendar
import pathlib
from datetime import date

from fpdf import FPDF

from . import reports
from .commands import book as _book
from .errors import CommandError

LEGEND = "No assurance is provided."
P_ORDER = [("Income", "Income"), ("Cost of Goods Sold", "Cost of Goods Sold"), ("Gross Profit", None),
           ("Expense", "Expenses"), ("Net Operating Income", None), ("Other Income", "Other Income"),
           ("Other Expense", "Other Expenses"), ("Net Income", None)]


def _month(month: str) -> tuple[date, date]:
    try:
        y, m = (int(x) for x in str(month).split("-")[:2])
        return date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])
    except (ValueError, TypeError):
        raise CommandError("Give the month as YYYY-MM.") from None


def _money(c: int, dollar=False) -> str:
    s = f"{abs(c) / 100:,.2f}"
    if dollar:
        s = "$" + s
    return f"({s})" if c < 0 else s


def _txt(s) -> str:
    """The core fonts are Latin-1: keep what fits, swap the rest."""
    return str(s).replace("–", "-").replace("—", "-").replace("’", "'").encode("latin-1", "replace").decode("latin-1")


class _Doc(FPDF):
    def __init__(self, entity: str, firm: str, legend: str):
        super().__init__(format="letter", unit="mm")
        self.entity, self.firm, self.legend = entity, firm, legend
        self.title_lines = None
        self.set_auto_page_break(True, margin=20)
        self.set_margins(20, 18, 20)

    def header(self):
        if not self.title_lines:
            return
        self.set_font("Helvetica", "B", 13)
        self.cell(0, 7, _txt(self.entity), align="C", new_x="LMARGIN", new_y="NEXT")
        self.set_font("Helvetica", "", 11)
        for t in self.title_lines:
            self.cell(0, 6, _txt(t), align="C", new_x="LMARGIN", new_y="NEXT")
        self.ln(4)
        if getattr(self, "col_heads", None):
            self._heads(self.col_heads)

    def footer(self):
        self.set_y(-14)
        self.set_font("Helvetica", "I", 8)
        self.cell(0, 4, _txt(self.legend), align="L")
        self.cell(0, 4, f"Page {self.page_no()}", align="R")

    def _heads(self, heads):
        w = self._amount_w(len(heads))
        self.set_font("Helvetica", "B", 9)
        self.cell(self.epw - w * len(heads), 6, "")
        for h in heads:
            self.cell(w, 6, _txt(h), align="R")
        self.ln(6)
        self.line(self.l_margin, self.get_y(), self.l_margin + self.epw, self.get_y())
        self.ln(1)

    def _amount_w(self, n):
        return 30 if n <= 3 else max(18, (self.epw - 60) / n)

    def row(self, label, amounts, *, bold=False, indent=0, rule=None, dollar=False, size=9):
        n = len(amounts)
        w = self._amount_w(max(n, 1))
        self.set_font("Helvetica", "B" if bold else "", size if n <= 3 else 7)
        label_w = self.epw - w * n
        x0 = self.get_x()
        if rule:
            y = self.get_y()
            for i in range(n):
                xs = self.l_margin + label_w + w * i + 3
                self.line(xs, y, xs + w - 3, y)
        if indent:
            self.cell(indent * 4, 5, "")        # (a zero-width cell would run to the right margin)
        text, room = _txt(label), label_w - indent * 4 - 1
        while text and self.get_string_width(text) > room:
            text = text[:-2] + "~" if len(text) > 2 else ""
        self.cell(label_w - indent * 4, 5, text)
        for a in amounts:
            self.cell(w, 5, "" if a is None else _money(a, dollar), align="R")
        self.ln(5)
        if rule == "double":
            y = self.get_y()
            for i in range(n):
                xs = self.l_margin + label_w + w * i + 3
                self.line(xs, y, xs + w - 3, y)
                self.line(xs, y + 0.8, xs + w - 3, y + 0.8)
            self.ln(1.5)
        self.set_x(x0)


def _pl_pages(doc, pl, title_lines, heads):
    doc.title_lines, doc.col_heads = title_lines, heads
    doc.add_page(orientation="L" if len(heads) > 4 else "P")
    t = pl["totals"]
    for key, heading in P_ORDER:
        if heading is None:
            if key == "Gross Profit" and not any(t["Cost of Goods Sold"]):
                continue
            if key == "Net Operating Income" and not any(t["Other Income"]) and not any(t["Other Expense"]):
                continue
            doc.row(key, t[key], bold=True, rule="double" if key == "Net Income" else "single", dollar=key == "Net Income")
            doc.ln(2)
            continue
        rows = pl["sections"][key]
        if not rows:
            continue
        doc.row(heading, [None] * len(heads), bold=True)
        for r in rows:
            doc.row(r["account"], r["cents"], indent=1)
        doc.row(f"Total {heading}", t[key], bold=True, rule="single")
        doc.ln(2)


def _bs_page(doc, bs, title_lines):
    doc.title_lines, doc.col_heads = title_lines, None
    doc.add_page()
    s = bs["sections"]
    doc.row("ASSETS", [None], bold=True)
    for typ in ("Bank", "Accounts Receivable", "Other Current Asset", "Fixed Asset", "Other Asset"):
        rows = [r for r in s["Asset"] if r["type"] == typ]
        if rows:
            doc.row(typ if typ != "Bank" else "Cash and Bank", [None], bold=True, indent=1)
            for r in rows:
                doc.row(r["account"], [r["cents"]], indent=2)
            doc.row(f"Total {typ if typ != 'Bank' else 'Cash and Bank'}", [sum(r["cents"] for r in rows)], indent=1, rule="single")
    doc.row("TOTAL ASSETS", [bs["total_assets_cents"]], bold=True, rule="double", dollar=True)
    doc.ln(4)
    doc.row("LIABILITIES AND EQUITY", [None], bold=True)
    for typ in ("Accounts Payable", "Credit Card", "Other Current Liability", "Long Term Liability"):
        rows = [r for r in s["Liability"] if r["type"] == typ]
        if rows:
            doc.row(typ, [None], bold=True, indent=1)
            for r in rows:
                doc.row(r["account"], [r["cents"]], indent=2)
            doc.row(f"Total {typ}", [sum(r["cents"] for r in rows)], indent=1, rule="single")
    doc.row("Total Liabilities", [bs["total_liabilities_cents"]], bold=True, rule="single")
    doc.ln(2)
    doc.row("Equity", [None], bold=True, indent=1)
    for r in s["Equity"]:
        doc.row(r["account"], [r["cents"]], indent=2)
    doc.row("Net Income", [bs["net_income_cents"]], indent=2)
    doc.row("Total Equity", [bs["total_equity_cents"]], bold=True, indent=1, rule="single")
    doc.row("TOTAL LIABILITIES AND EQUITY", [bs["total_liabilities_cents"] + bs["total_equity_cents"]], bold=True,
            rule="double", dollar=True)


def readiness(conn, book_id, end: date) -> dict:
    """What staff should look at before sending: accounts not reconciled through the month end, bank lines
    still in the inbox. Counts and account names only."""
    accts = conn.execute(
        "select a.name, (select max(r.statement_date) from reconciliation r where r.account_id = a.id and r.status = 'finished') "
        "from account a where a.book_id = %s and a.type in ('Bank', 'Credit Card') and a.active "
        "and exists (select 1 from line l join entry e on e.id = l.entry_id where l.account_id = a.id and e.voided_at is null "
        "and e.txn_date <= %s) order by a.name", (book_id, end)).fetchall()
    behind = [{"account": n, "reconciled_through": d} for n, d in accts if d is None or d < end]
    inbox = conn.execute("select count(*) from bank_line where book_id = %s and status = 'new' and txn_date <= %s",
                         (book_id, end)).fetchone()[0]
    return {"not_reconciled_through_month_end": behind, "bank_lines_in_inbox": inbox, "ready": not behind and not inbox}


def build(conn, firm_id, book_id, month: str, out_dir, *, by_class: bool = False, legend: str = LEGEND) -> dict:
    """Write the month's statement package to out_dir as <book> <yyyy-mm> statements.pdf. Refuses if the balance
    sheet does not balance or does not agree with the P&L; reports, without refusing, what is not yet reconciled."""
    b = _book(conn, firm_id, book_id)
    start, end = _month(month)
    ystart = reports.fy_start(b["fiscal_year_start_month"], end)
    bs = reports.balance_sheet(conn, firm_id, b["id"], end)
    month_pl = reports.profit_loss(conn, firm_id, b["id"], start, end)
    ytd = reports.profit_loss(conn, firm_id, b["id"], ystart, end)
    if not bs["balanced"]:
        raise CommandError(f"The balance sheet at {end} does not balance; nothing was built.")
    if bs["net_income_cents"] != ytd["totals"]["Net Income"][-1]:
        raise CommandError(f"The balance sheet's net income ({_money(bs['net_income_cents'])}) is not the P&L's year to date "
                           f"({_money(ytd['totals']['Net Income'][-1])}); nothing was built.")
    # month and year to date side by side, accounts from either
    pl = {"sections": {}, "totals": {}}
    for sec, rows in ytd["sections"].items():
        m = {r["account_id"]: r["cents"][-1] for r in month_pl["sections"][sec]}
        pl["sections"][sec] = [{"account": r["account"], "cents": [m.get(r["account_id"], 0), r["cents"][-1]]} for r in rows]
    for k in ytd["totals"]:
        pl["totals"][k] = [month_pl["totals"][k][-1], ytd["totals"][k][-1]]
    firm = conn.execute("select name from firm where id = %s", (firm_id,)).fetchone()[0]
    entity = b["legal_name"] or b["name"]
    doc = _Doc(entity, firm, legend)
    mname = f"{end:%B} {end.day}, {end.year}"
    # cover
    doc.add_page()
    doc.set_y(90)
    doc.set_font("Helvetica", "B", 18)
    doc.multi_cell(0, 9, _txt(entity), align="C", new_x="LMARGIN", new_y="NEXT")
    doc.ln(4)
    doc.set_font("Helvetica", "", 13)
    doc.cell(0, 7, "Financial Statements", align="C", new_x="LMARGIN", new_y="NEXT")
    doc.cell(0, 7, _txt(f"For the month ended {mname}"), align="C", new_x="LMARGIN", new_y="NEXT")
    doc.ln(30)
    doc.set_font("Helvetica", "", 10)
    doc.cell(0, 6, _txt(f"Prepared by {firm}"), align="C", new_x="LMARGIN", new_y="NEXT")
    pages = ["Cover"]
    _bs_page(doc, bs, ["Balance Sheet", f"As of {mname}"])
    pages.append("Balance Sheet")
    ylabel = "Year to Date" if ystart.month == 1 else "Fiscal Year to Date"
    _pl_pages(doc, pl, ["Profit and Loss", f"For the month ended {mname} and the year to date"], [f"{end:%b %Y}", ylabel])
    pages.append("Profit and Loss")
    if by_class:
        cls = reports.profit_loss(conn, firm_id, b["id"], ystart, end, by="class")
        if len(cls["columns"]) > 2:
            cp = {"sections": {k: [{"account": r["account"], "cents": r["cents"]} for r in v] for k, v in cls["sections"].items()},
                  "totals": cls["totals"]}
            _pl_pages(doc, cp, ["Profit and Loss by Class", f"{ystart:%B} {ystart.day}, {ystart.year} through {mname}"], cls["columns"])
            pages.append("Profit and Loss by Class")
    out = pathlib.Path(out_dir).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    safe = "".join(ch for ch in b["name"] if ch.isalnum() or ch in " -_").strip() or "book"
    path = out / f"{safe} {start:%Y-%m} statements.pdf"
    doc.output(str(path))
    return {"path": str(path), "pages": doc.page_no(), "sections": pages, "month": f"{start:%Y-%m}",
            "net_income_month_cents": pl["totals"]["Net Income"][0], "net_income_ytd_cents": pl["totals"]["Net Income"][1],
            "total_assets_cents": bs["total_assets_cents"], **readiness(conn, b["id"], end)}
