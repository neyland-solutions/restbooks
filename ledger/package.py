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


def _tree(rows):
    """Rows named "Parent:Child" as a tree, in order of first appearance: [(name, cents or None, children)]."""
    root: dict = {}
    for r in rows:
        node = root
        parts = r["account"].split(":")
        for i, part in enumerate(parts):
            entry = node.setdefault(part, {"cents": None, "children": {}})
            if i == len(parts) - 1:
                entry["cents"] = r["cents"]
            node = entry["children"]

    def walk(level):
        return [(name, e["cents"], walk(e["children"])) for name, e in level.items()]
    return walk(root)


def _tree_total(node, n):
    _, cents, children = node
    total = list(cents) if cents is not None else [0] * n
    for child in children:
        total = [a + b for a, b in zip(total, _tree_total(child, n))]
    return total


def _account_rows(doc, rows, indent, n):
    """Accounts as QuickBooks lays them out: a parent is a heading, its sub-accounts sit under it by their own
    names, and a "Total <parent>" line closes it. A parent's own amount shows as "<parent> - Other"."""
    def draw(node, level):
        name, cents, children = node
        if not children:
            doc.row(name, cents, indent=level)
            return
        doc.row(name, [None] * n, indent=level)
        if cents is not None and any(cents):
            doc.row(f"{name} - Other", cents, indent=level + 1)
        for child in children:
            draw(child, level + 1)
        doc.row(f"Total {name}", _tree_total(node, n), indent=level, rule="single")
    for node in _tree(rows):
        draw(node, indent)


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
        _account_rows(doc, rows, 1, len(heads))
        doc.row(f"Total {heading}", t[key], bold=True, rule="single")
        doc.ln(2)



def _provider_page(doc, ps, title_lines):
    """The provider summary: collections, expenses and contribution per provider, the Practice column for what no
    provider carries, and the overhead share when it was asked for."""
    heads = ps["columns"]
    n = len(heads)
    doc.title_lines, doc.col_heads = title_lines, heads
    doc.add_page(orientation="L" if n > 4 else "P")
    t = ps["totals"]
    for key, label, total in (("income", "Collections", "Collections"), ("expenses", "Expenses", "Expenses")):
        doc.row(label, [None] * n, bold=True)
        for r in ps[key]:
            doc.row(r["account"], r["cents"], indent=1)
        doc.row(f"Total {label}", t[total], bold=True, rule="single")
        doc.ln(2)
    doc.row("Contribution", t["Contribution"], bold=True, rule="double", dollar=True)
    w = doc._amount_w(n)
    doc.set_font("Helvetica", "I", 7 if n > 3 else 8)
    doc.cell(doc.epw - w * n, 4, "Share of collections kept")
    for v in ps["contribution_pct"]:
        doc.cell(w, 4, "" if v is None else f"{v:.1f}%", align="R")
    doc.ln(6)
    split = ps.get("overhead_split")
    if split and split.get("applied"):
        doc.row("Practice net shared by share of collections", split["allocated"], bold=True, rule="single")
        doc.row("Contribution after the practice share", split["net_after"], bold=True, rule="double", dollar=True)
    elif split:
        doc.set_font("Helvetica", "I", 8)
        doc.cell(0, 5, _txt(split["reason"]), new_x="LMARGIN", new_y="NEXT")
    if "Practice" in heads:
        doc.ln(3)
        doc.set_font("Helvetica", "I", 8)
        doc.multi_cell(0, 4, _txt("Practice: income and expenses not tagged to a provider (shared overhead)."),
                       new_x="LMARGIN", new_y="NEXT")

def _bs_page(doc, bs, title_lines):
    doc.title_lines, doc.col_heads = title_lines, None
    doc.add_page()
    s = bs["sections"]
    doc.row("ASSETS", [None], bold=True)
    for typ in ("Bank", "Accounts Receivable", "Other Current Asset", "Fixed Asset", "Other Asset"):
        rows = [r for r in s["Asset"] if r["type"] == typ]
        if rows:
            doc.row(typ if typ != "Bank" else "Cash and Bank", [None], bold=True, indent=1)
            _account_rows(doc, [{"account": r["account"], "cents": [r["cents"]]} for r in rows], 2, 1)
            doc.row(f"Total {typ if typ != 'Bank' else 'Cash and Bank'}", [sum(r["cents"] for r in rows)], indent=1, rule="single")
    doc.row("TOTAL ASSETS", [bs["total_assets_cents"]], bold=True, rule="double", dollar=True)
    doc.ln(4)
    doc.row("LIABILITIES AND EQUITY", [None], bold=True)
    for typ in ("Accounts Payable", "Credit Card", "Other Current Liability", "Long Term Liability"):
        rows = [r for r in s["Liability"] if r["type"] == typ]
        if rows:
            doc.row(typ, [None], bold=True, indent=1)
            _account_rows(doc, [{"account": r["account"], "cents": [r["cents"]]} for r in rows], 2, 1)
            doc.row(f"Total {typ}", [sum(r["cents"] for r in rows)], indent=1, rule="single")
    doc.row("Total Liabilities", [bs["total_liabilities_cents"]], bold=True, rule="single")
    doc.ln(2)
    doc.row("Equity", [None], bold=True, indent=1)
    _account_rows(doc, [{"account": r["account"], "cents": [r["cents"]]} for r in s["Equity"]], 2, 1)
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


@reports.consistent_read
def _statement(conn, firm_id, book_id, month, by_class, by_provider, split_overhead):
    """Collect every section and the accompanying checks before rendering or writing a file."""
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
    cls = reports.profit_loss(conn, firm_id, b["id"], ystart, end, by="class") if by_class else None
    providers = []
    if by_provider:
        for since in (start, ystart):
            providers.append(reports.provider_summary(conn, firm_id, b["id"], since, end, split_overhead=split_overhead))
    return b, firm, start, end, ystart, bs, pl, cls, providers, readiness(conn, b["id"], end)


def build(conn, firm_id, book_id, month: str, out_dir, *, by_class: bool = False, by_provider: bool = False,
          split_overhead: bool = False, legend: str = LEGEND) -> dict:
    """Write the month's statement package to out_dir as <book> <yyyy-mm> statements.pdf. Refuses if the balance
    sheet does not balance or does not agree with the P&L; reports, without refusing, what is not yet reconciled.
    by_class adds the P&L by class for the year to date; by_provider adds the provider summary for the month and for
    the year to date (split_overhead shares the practice's net among the providers there)."""
    b, firm, start, end, ystart, bs, pl, cls, providers, checks = _statement(
        conn, firm_id, book_id, month, by_class, by_provider, split_overhead)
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
    if cls and len(cls["columns"]) > 2:
        cp = {"sections": {k: [{"account": r["account"], "cents": r["cents"]} for r in v] for k, v in cls["sections"].items()},
              "totals": cls["totals"]}
        _pl_pages(doc, cp, ["Profit and Loss by Class", f"{ystart:%B} {ystart.day}, {ystart.year} through {mname}"], cls["columns"])
        pages.append("Profit and Loss by Class")
    labels = (f"For the month ended {mname}", f"{ystart:%B} {ystart.day}, {ystart.year} through {mname}")
    for ps, label, period in zip(providers, labels, ("month", "year to date")):
        if ps["providers"]:
            _provider_page(doc, ps, ["Provider Summary", label])
            pages.append(f"Provider Summary ({period})")
    out = pathlib.Path(out_dir).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    safe = "".join(ch for ch in b["name"] if ch.isalnum() or ch in " -_").strip() or "book"
    path = out / f"{safe} {start:%Y-%m} statements.pdf"
    doc.output(str(path))
    return {"path": str(path), "pages": doc.page_no(), "sections": pages, "month": f"{start:%Y-%m}",
            "net_income_month_cents": pl["totals"]["Net Income"][0], "net_income_ytd_cents": pl["totals"]["Net Income"][1],
            "total_assets_cents": bs["total_assets_cents"], **checks}
