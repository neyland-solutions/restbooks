"""Import a book from another system, and check it against that system's trial balances.

The bundle is source-neutral JSON, written by an extractor that knows the other system
(QuickBooks Desktop, QuickBooks Online). Amounts are signed integer cents, debit positive.

    {"book": {"name": "...", "legal_name": "...", "fiscal_year_start_month": 1, "source": "qbd:<company>"},
     "accounts": [{"ref": "<id in source>", "full_name": "Parent:Child", "type": "<source type>",
                   "number": "6100", "active": true, "retained_earnings": false, "label": "<safe to print>"}],
     "classes":  [{"ref": "...", "full_name": "A:B"}],
     "contacts": [{"ref": "...", "name": "...", "kind": "vendor", "vendor_1099": true}],
     "opening":  {"date": "2025-12-31", "lines": [{"account": "<ref>", "amount_cents": 123}]},
     "entries":  [{"source": "qbd:Check:<txn id>", "date": "2026-01-03", "kind": "check", "doc_number": "1001",
                   "memo": null, "contact": "<ref>",
                   "lines": [{"account": "<ref>", "amount_cents": -5000, "description": "...", "class": "<ref>",
                              "contact": "<ref>"}]}],
     "expected": {"2026-01-31": {"<account ref>": 123, ...}, ...}}

Re-running is safe: accounts, classes and contacts are matched on their source ref, and an entry
whose source has already been imported is skipped, including local corrections and voids.
The opening entry uses source "<book source>:opening".
"""
import json
from collections import Counter
from datetime import date

from . import audit, commands as cmd, reports
from .errors import CommandError

# Source type names -> ours. QuickBooks Desktop and Online spell them differently.
TYPE_MAP = {
    "Bank": "Bank", "AccountsReceivable": "Accounts Receivable", "Accounts Receivable": "Accounts Receivable",
    "OtherCurrentAsset": "Other Current Asset", "Other Current Asset": "Other Current Asset",
    "FixedAsset": "Fixed Asset", "Fixed Asset": "Fixed Asset", "OtherAsset": "Other Asset", "Other Asset": "Other Asset",
    "AccountsPayable": "Accounts Payable", "Accounts Payable": "Accounts Payable",
    "CreditCard": "Credit Card", "Credit Card": "Credit Card",
    "OtherCurrentLiability": "Other Current Liability", "Other Current Liability": "Other Current Liability",
    "LongTermLiability": "Long Term Liability", "Long Term Liability": "Long Term Liability",
    "Equity": "Equity", "Income": "Income", "CostOfGoodsSold": "Cost of Goods Sold", "Cost of Goods Sold": "Cost of Goods Sold",
    "Expense": "Expense", "OtherIncome": "Other Income", "Other Income": "Other Income",
    "OtherExpense": "Other Expense", "Other Expense": "Other Expense",
}


def _upsert_accounts(conn, firm_id, book_id, actor_id, accounts, via) -> dict:
    """Source ref -> our account id. Parents first. The source's retained earnings account becomes ours."""
    ids = {r["source_ref"]: r["id"] for r in audit.rows(conn, "select id, source_ref from account where book_id = %s and source_ref is not null", (book_id,))}
    re_id = conn.execute("select id from account where book_id = %s and retained_earnings", (book_id,)).fetchone()[0]
    by_name = {a["full_name"]: a for a in accounts}
    skipped = []
    for a in sorted(accounts, key=lambda a: a["full_name"].count(":")):
        if a["ref"] in ids:
            continue
        if a.get("retained_earnings"):
            conn.execute("update account set source_ref = %s where id = %s and source_ref is null", (a["ref"], re_id))
            ids[a["ref"]] = re_id
            continue
        typ = TYPE_MAP.get(a["type"])
        if typ is None:
            skipped.append(a)
            continue
        *parents, leaf = a["full_name"].split(":")
        parent = by_name.get(":".join(parents)) if parents else None
        if parents and (parent is None or parent["ref"] not in ids):
            raise CommandError(f"Account {a.get('label') or a['ref']} has a parent that was not imported.")
        ids[a["ref"]] = cmd.add_account(conn, firm_id, book_id, actor_id, leaf, typ, number=a.get("number") or None,
                                        parent=ids[parent["ref"]] if parent else None, source_ref=a["ref"], via=via)
        if a.get("active") is False:
            conn.execute("update account set active = false where id = %s", (ids[a["ref"]],))
    return ids, skipped


def _upsert_classes(conn, firm_id, book_id, actor_id, classes, via) -> dict:
    rows = audit.rows(conn, "select id, parent_id, name, source_ref from class "
                            "where book_id = %s and source_ref is not null", (book_id,))
    ids = {r["source_ref"]: r["id"] for r in rows}
    # Follow imported ancestors from the root. Different branches can share a leaf name.
    children = {(r["parent_id"], r["name"]): r["source_ref"] for r in rows}
    declared = {}
    for n, c in sorted(enumerate(classes, 1), key=lambda item: item[1]["full_name"].count(":")):
        path = tuple(part.strip() for part in c["full_name"].split(":"))
        # All declarations for a parent precede its children, even on replay.
        declared.setdefault(path, set()).add(c["ref"])
        if c["ref"] in ids:
            continue
        parent = None
        for depth, name in enumerate(path[:-1], 1):
            ref = children.get((parent, name))
            if ref is None:
                raise CommandError(f"Class {n} has a missing parent. Include its full parent path in the bundle.")
            if path[:depth] in declared and declared[path[:depth]] != {ref}:
                raise CommandError(f"Class {n} has a conflicting parent. Check the parent path and source reference.")
            parent = ids[ref]
        ids[c["ref"]] = cmd.add_class(conn, firm_id, book_id, actor_id, path[-1], parent=parent,
                                      source_ref=c["ref"], via=via)
        children[parent, path[-1]] = c["ref"]
    return ids


def _upsert_contacts(conn, firm_id, book_id, actor_id, contacts, via) -> dict:
    ids = {r["source_ref"]: r["id"] for r in audit.rows(conn, "select id, source_ref from contact where book_id = %s and source_ref is not null", (book_id,))}
    for c in contacts:
        if c["ref"] in ids:
            continue
        kind = c.get("kind") if c.get("kind") in cmd.CONTACT_KINDS else "other"
        ids[c["ref"]] = cmd.add_contact(conn, firm_id, book_id, actor_id, c["name"], kind,
                                        vendor_1099=bool(c.get("vendor_1099")) and kind == "vendor", source_ref=c["ref"], via=via)
    return ids


def _optional_ref(ids, ref, kind, location):
    if ref is None:
        return None
    if not isinstance(ref, str) or not ref.strip() or ref not in ids:
        raise CommandError(f"{location} has an unknown {kind} reference. Check the bundle or import the missing {kind}.")
    return ids[ref]


def _source_history(conn, book_id) -> dict:
    """Active versions per source, including zero for a source deliberately voided.

    A correction can leave the source only on its void original. Follow replacements
    within this book. UNION counts a replacement carrying the same source only once.
    """
    return dict(conn.execute("""
        with recursive versions(source, id, voided) as (
            select source, id, voided_at is not null from entry
            where book_id = %s and source is not null
            union
            select v.source, e.id, e.voided_at is not null
            from versions v join entry e on e.replaces_id = v.id
            where v.voided and e.book_id = %s
        )
        select source, count(*) filter (where not voided) from versions group by source
    """, (book_id, book_id)).fetchall())


def load(conn, firm_id, actor_id, bundle: dict, *, via="import") -> dict:
    """Create or top up the book from a bundle. Returns counts. One transaction: all or nothing."""
    b = bundle["book"]
    with conn.transaction():
        row = conn.execute("select id from book where firm_id = %s and source = %s", (firm_id, b["source"])).fetchone()
        book_id = row[0] if row else cmd.create_book(conn, firm_id, actor_id, b["name"], legal_name=b.get("legal_name"),
                                                     fiscal_year_start_month=b.get("fiscal_year_start_month", 1),
                                                     source=b["source"], via=via)
        accts, skipped_accts = _upsert_accounts(conn, firm_id, book_id, actor_id, bundle.get("accounts", []), via)
        classes = _upsert_classes(conn, firm_id, book_id, actor_id, bundle.get("classes", []), via)
        contacts = _upsert_contacts(conn, firm_id, book_id, actor_id, bundle.get("contacts", []), via)
        # Inactive accounts in the source may still carry history; open them while posting.
        conn.execute("create temp table if not exists _reopened (id uuid) on commit drop")
        conn.execute("insert into _reopened select id from account where book_id = %s and not active", (book_id,))
        conn.execute("update account set active = true where id in (select id from _reopened)")

        def lines_of(lines, location):
            out = []
            for n, ln in enumerate(lines, 1):
                if not ln["amount_cents"]:
                    continue
                if ln["account"] not in accts:
                    raise CommandError(f"A line uses account {ln['account']!r}, which is not in the bundle's chart.")
                where = f"{location}, line {n}"
                out.append({"account": accts[ln["account"]], "amount_cents": ln["amount_cents"],
                            "description": ln.get("description"),
                            "class": _optional_ref(classes, ln.get("class"), "class", where),
                            "contact": _optional_ref(contacts, ln.get("contact"), "contact", where)})
            return out

        counts = Counter()
        history = _source_history(conn, book_id)

        def imported(source, *, opening=False):
            if source not in history:
                return False
            active = history[source]
            if active > 1:
                raise CommandError(f"Source {source!r} has multiple active entries. Review them before importing again.")
            if not active:
                counts["kept void"] += 1
            elif not opening:
                counts["already posted"] += 1
            return True

        op = bundle.get("opening")
        if op and op.get("lines"):
            src = f"{b['source']}:opening"
            if not imported(src, opening=True):
                cmd.post_entry(conn, firm_id, book_id, actor_id, op["date"], lines_of(op["lines"], "Opening"), kind="opening",
                               memo="Opening balances", source=src, via=via)
                counts["opening"] += 1
                history[src] = 1
        for n, e in enumerate(bundle.get("entries", []), 1):
            if imported(e["source"]):
                continue
            lines = lines_of(e["lines"], f"Entry {n}")
            if len(lines) < 2:
                counts["skipped: under two non-zero lines"] += 1
                continue
            cmd.post_entry(conn, firm_id, book_id, actor_id, e["date"], lines, kind=e.get("kind") if e.get("kind") in cmd.KINDS else "import",
                           memo=e.get("memo"), doc_number=e.get("doc_number"),
                           contact=_optional_ref(contacts, e.get("contact"), "contact", f"Entry {n}"),
                           source=e["source"], via=via)
            counts["posted"] += 1
        conn.execute("update account set active = false where id in (select id from _reopened)")
    return {"book_id": book_id, "accounts": len(accts), "accounts_skipped": [a.get("label") or a["ref"] for a in skipped_accts],
            "classes": len(classes), "contacts": len(contacts), **counts}


def tie_out(conn, firm_id, book_id, expected: dict, labels: dict | None = None) -> list[dict]:
    """Compare our trial balance with the source's at each date. expected: {date: {account ref: signed cents}}.
    Returns one row per date with the differences (empty list of differences = ties to the cent)."""
    refs = dict(conn.execute("select id, source_ref from account where book_id = %s", (book_id,)).fetchall())
    labels = labels or {}
    out = []
    for d in sorted(expected):
        ours = Counter()
        for acct_id, v in reports.balances(conn, book_id, date.fromisoformat(d)).items():
            if v:
                ours[refs.get(acct_id) or f"ours:{acct_id}"] += v
        theirs = Counter({k: v for k, v in expected[d].items() if v})
        diffs = [{"account": labels.get(k, k), "ours_cents": ours.get(k, 0), "theirs_cents": theirs.get(k, 0),
                  "diff_cents": ours.get(k, 0) - theirs.get(k, 0)}
                 for k in sorted(set(ours) | set(theirs)) if ours.get(k, 0) != theirs.get(k, 0)]
        out.append({"date": d, "accounts": len(theirs), "differences": diffs})
    return out


def load_file(path) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)
