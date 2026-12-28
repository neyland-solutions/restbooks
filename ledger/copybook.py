"""Copy one book, with everything in it, from the local database to another database (the hosted one).

    python -m ledger copy-book --book "<name>" --to-env LEDGER_TARGET_DATABASE_URL
                               [--firm "<target firm>"] [--source-firm "<local firm>"] [--write]

The source is the local database (LEDGER_DEV_HOME, or ~/restbooks-dev), found the way every local command finds
it; the command refuses to run with LEDGER_DATABASE_URL set. The target's address is read from the environment
variable named by --to-env, never from the command line, and never printed. Without --write it is a dry run:
everything is copied and checked inside one transaction on the target, which is then rolled back.

What is copied: every row of the book in every table that belongs to a book (BOOK_TABLES), with its id, so every
reference inside the book stays as it was: accounts, classes, contacts, entries and lines (voided ones too),
the entry counter, bank imports, bank lines and their matches (also_line_ids included), bank rules,
reconciliations with their cleared lines and kept reports, closed_through, and the book's audit trail.

What is mapped: the book goes into the target firm (by name, which must exist). People and agents named on the
book's rows (created_by, voided_by, decided_by, cleared_by, the audit trail's actor) are found in the target firm
by kind and name; one that is not there is added with its local id, turned off, with no email and no sign-in, so
the history keeps its name but nobody can sign in as it. Audit rows get new numbers in the target, in their order.

What is not copied: the firm itself, staff emails and sign-in links, sessions, agent tokens, the rate limit, the
account types (the same in every database at this schema), and anything outside the database (PDFs, statements).
pm_client_id is copied as it is: check it names the client in the hosted practice management.

Refused: either database missing a required migration, a book table whose columns differ between the two, a table
this module does not know (see BOOK_TABLES and OTHER_TABLES), the book's name already used in the target firm, or
any of the book's ids already in the target.

Proof: row counts per table and the trial balance at each month end that has entries, in the source and in the
target before the commit (or the rollback); every row is also compared column by column. Any difference refuses
the copy and nothing is written. Output holds counts and totals only: no account, contact or client names (the
book name given on the command line is shown).

Like migrate, this writes the tables directly rather than through ledger/commands.py: it copies rows that commands
already wrote, ids and all. It leaves one audit row in the target ("book.copied") by the system actor "copy-book",
with the OS user and machine it ran from.
"""
import argparse
import getpass
import json
import os
import socket

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from . import audit, commands as cmd, db, reports
from .errors import CommandError

# Every table that holds a book's rows. A table that reaches book by its foreign keys must be listed here, and every
# other table in OTHER_TABLES: the command refuses to run on a schema with a table in neither (tests/test_copy_book.py
# fails too), so a new table is looked at before a book is copied without it.
BOOK_TABLES = {"book", "account", "class", "contact", "entry_sequence", "entry", "line", "import_batch", "bank_rule",
               "bank_line", "reconciliation", "cleared_line", "audit_event"}
OTHER_TABLES = {"firm", "actor", "account_type", "schema_migration", "staff_session", "signin_rate", "signin_token_used",
                "signin_code", "signin_oidc_pending", "actor_mfa", "mfa_device", "mfa_recovery_code",   # (that one: no longer used)
                "agent_token", "oauth_client", "oauth_grant", "oauth_code", "oauth_token",   # access records: never copied
                "download_link",   # one-time files for a caller, minutes old: never copied
                "firm_logo"}   # the firm's, not a book's
# Tables that hold a book's rows but are never copied: a bank feed connection (and its links) stays with the book it
# was made for, so two books never pull the same bank login. The copy starts with no feeds.
NOT_COPIED = {"bank_feed", "bank_feed_account", "bank_feed_link", "bank_link_request"}
# Tables outside the book that a book row may point at, and what happens to the reference.
OUTSIDE = {"firm": "the target firm", "actor": "the same person in the target firm", "account_type": "kept as it is"}
# Done after the others, one reconciliation at a time: a line is cleared only into an open reconciliation.
LATE = ("reconciliation", "cleared_line")
SCOPE_ORDER = {"reconciliation": "created_at, id"}
COPY_ACTOR = "copy-book"


class _DryRun(Exception):
    pass


# ---- the schema, read from the database

def _catalog(conn) -> dict:
    tables = {r[0] for r in conn.execute(
        "select table_name from information_schema.tables where table_schema = %s and table_type = 'BASE TABLE'", (db.SCHEMA,))}
    cols, serial = {}, {}
    for t, c, default in conn.execute(
            "select table_name, column_name, column_default from information_schema.columns "
            "where table_schema = %s order by table_name, ordinal_position", (db.SCHEMA,)):
        cols.setdefault(t, []).append(c)
        if default and default.startswith("nextval("):
            serial.setdefault(t, set()).add(c)
    keys = """
        select src.relname::text, dst.relname::text, c.contype::text,
          array(select a.attname::text from unnest(c.conkey) with ordinality k(n, o)
                join pg_attribute a on a.attrelid = c.conrelid and a.attnum = k.n order by k.o),
          array(select a.attname::text from unnest(c.confkey) with ordinality k(n, o)
                join pg_attribute a on a.attrelid = c.confrelid and a.attnum = k.n order by k.o)
        from pg_constraint c join pg_class src on src.oid = c.conrelid left join pg_class dst on dst.oid = c.confrelid
        join pg_namespace ns on ns.oid = src.relnamespace
        where c.contype in ('f', 'p') and ns.nspname = %s order by 1, 2, 4"""
    fks, pks = [], {}
    for t, ref, kind, mine, theirs in conn.execute(keys, (db.SCHEMA,)):
        if kind == "p":
            pks[t] = mine
        else:
            fks.append((t, ref, mine, theirs))
    return {"tables": tables, "cols": cols, "serial": serial, "fks": fks, "pks": pks}


def plan(conn) -> dict:
    """How to copy a book in this database's schema: which rows of each table belong to the book, the order to
    insert them in, and which columns point outside the book. Raises CommandError on a schema it does not know."""
    cat = _catalog(conn)
    scope = {"book": "id = %(book)s"}
    fks = [fk for fk in cat["fks"] if fk[0] not in OTHER_TABLES]     # a table never copied stays out even if it points at a book
    for t, ref, mine, theirs in fks:
        if ref == "book" and t != "book" and len(mine) == 1:
            scope.setdefault(t, f"{mine[0]} = %(book)s")
    grew = True
    while grew:
        grew = False
        for t, ref, mine, theirs in fks:
            if t not in scope and ref in scope and ref != t and len(mine) == 1:
                scope[t] = f"{mine[0]} in (select {theirs[0]} from {ref} where {scope[ref]})"
                grew = True
    for t in NOT_COPIED & set(scope):
        del scope[t]
    unknown = sorted((set(scope) - BOOK_TABLES) | (cat["tables"] - set(scope) - OTHER_TABLES - NOT_COPIED))
    missing = sorted(BOOK_TABLES - set(scope))
    if unknown or missing:
        raise CommandError("This database has tables copy-book does not know how to treat"
                           + (f" ({', '.join(unknown)})" if unknown else "")
                           + (f"; and book tables it expects are missing or no longer reach the book ({', '.join(missing)})" if missing else "")
                           + ". Nothing was copied. Update ledger/copybook.py for the schema first.")
    firm_cols, actor_cols, after = {t: [] for t in scope}, {t: [] for t in scope}, {t: set() for t in scope}
    for t, ref, mine, theirs in cat["fks"]:
        if t not in scope:
            continue
        if ref in scope:
            if ref != t:
                after[t].add(ref)
            continue
        if ref not in OUTSIDE or len(mine) != 1:
            raise CommandError(f"Table {t} points at {ref}, which copy-book does not know how to carry over. Nothing was copied.")
        if ref == "firm":
            firm_cols[t].append(mine[0])
        elif ref == "actor":
            actor_cols[t].append(mine[0])
    for t in scope:
        if t not in LATE and after[t] & set(LATE):
            raise CommandError(f"Table {t} points at a reconciliation table; copy-book copies those last. Nothing was copied.")
    order, done = [], set()
    while len(order) < len(scope) - len(LATE):
        ready = sorted(t for t in scope if t not in done and t not in LATE and after[t] <= done)
        if not ready:
            raise CommandError("The book tables point at each other in a circle. Nothing was copied.")
        order += ready
        done |= set(ready)
    return {"scope": scope, "order": order + list(LATE), "cols": {t: cat["cols"][t] for t in scope},
            "serial": {t: cat["serial"].get(t, set()) for t in scope}, "pks": {t: cat["pks"].get(t, []) for t in scope},
            "firm_cols": firm_cols, "actor_cols": actor_cols, "actor_table_cols": cat["cols"].get("actor", [])}


# ---- rows

def _rows(conn, p, table, book_id) -> list[dict]:
    order = SCOPE_ORDER.get(table) or ", ".join(p["pks"][table]) or "1"
    q = f"select to_jsonb(t) from {table} t where {p['scope'][table]} order by {order}"
    return [r[0] for r in conn.execute(q, {"book": str(book_id)})]


def _insert(conn, table, cols, rows) -> None:
    if not rows:
        return
    ids = sql.SQL(", ").join(map(sql.Identifier, cols))
    picked = sql.SQL(", ").join(sql.Identifier("r", c) for c in cols)
    conn.execute(sql.SQL("insert into {t} ({c}) select {p} from jsonb_array_elements(%s) with ordinality as x(j, n) "
                         "cross join lateral jsonb_populate_record(null::{t}, x.j) r order by x.n")   # qualified: line is also a built-in type
                 .format(t=sql.Identifier(db.SCHEMA, table), c=ids, p=picked), (Jsonb(rows),))


def _copy_cols(p, table):
    return [c for c in p["cols"][table] if c not in p["serial"][table]]


def _mapped(p, table, row, firm_id, actors) -> dict:
    out = {k: v for k, v in row.items() if k not in p["serial"][table]}
    for c in p["firm_cols"][table]:
        if out.get(c) is not None:
            out[c] = str(firm_id)
    for c in p["actor_cols"][table]:
        if out.get(c) is not None:
            out[c] = actors[out[c]]
    return out


def _canon(rows) -> list[str]:
    return sorted(json.dumps(r, sort_keys=True) for r in rows)


def _trial_balance(conn, firm_id, book_id, as_of) -> dict:
    return reports.trial_balance(conn, firm_id, book_id, as_of)


def _tb_key(t) -> list:
    return [(str(r["account_id"]), r["debit_cents"], r["credit_cents"]) for r in t["rows"]]


def _month_ends(conn, book_id) -> list:
    return [r[0] for r in conn.execute(
        "select distinct (date_trunc('month', txn_date) + interval '1 month - 1 day')::date from entry "
        "where book_id = %s order by 1", (book_id,))]


# ---- the copy

def _connect_target(env_name: str):
    value = os.environ.get(env_name or "")
    if not value:
        raise CommandError(f"{env_name} is not set. Put the target database's address in it (it is never printed).")
    try:
        db.check_url(value)
    except ValueError:
        raise CommandError(f"{env_name} is not a database address (its text is not shown).") from None
    try:
        conn = psycopg.connect(value, autocommit=True, **db._connect_args(value))
    except psycopg.Error as e:
        raise CommandError(f"Could not connect to the database in {env_name} (sqlstate {e.sqlstate or 'none'}; "
                           "the rest of the error is not shown, as it can hold the address).") from None
    conn.execute(f"set search_path = {db.SCHEMA}, public")
    return conn


def _find_book(src, name, source_firm):
    q = "select b.id, b.firm_id, f.name from book b join firm f on f.id = b.firm_id where b.name = %s"
    found = src.execute(q + (" and f.name = %s" if source_firm else ""), (name, source_firm) if source_firm else (name,)).fetchall()
    if not found:
        raise CommandError(f"There is no book called {name!r} in the local database" + (" in that firm." if source_firm else "."))
    if len(found) > 1:
        raise CommandError(f"{len(found)} local firms have a book called {name!r}. Say which with --source-firm.")
    return found[0]


def copy_book(src, tgt, book_name: str, *, firm: str | None = None, source_firm: str | None = None,
              write: bool = False, out=print) -> dict:
    """Copy the book from src to tgt (both connections, autocommit, search_path on the ledger schema). Prints the
    proof with out. Returns {"written", "counts", "months", "actors_matched", "actors_added"}. Raises CommandError
    on a refusal or a difference; then nothing is written."""
    for label, database in (("local", src), ("target", tgt)):
        missing = db.missing_migrations(database)
        if missing:
            raise CommandError(f"The {label} database is missing {', '.join(missing)}. "
                               f"Run python -m ledger migrate on the {label} database first. Nothing was copied.")
    p = plan(src)
    pt = plan(tgt)
    differ = sorted(t for t in BOOK_TABLES if p["cols"][t] != pt["cols"][t])
    if differ:
        raise CommandError(f"The two databases' columns differ in {', '.join(differ)}. Nothing was copied.")

    # ---- read the source, all from one snapshot
    with src.transaction():
        src.execute("set transaction isolation level repeatable read, read only")
        src.execute("set local time zone 0")
        book_id, src_firm, src_firm_name = _find_book(src, book_name, source_firm)
        rows = {t: _rows(src, p, t, book_id) for t in p["order"]}
        used = {r[c] for t in p["order"] for c in p["actor_cols"][t] for r in rows[t] if r.get(c) is not None}
        people = [r[0] for r in src.execute("select to_jsonb(a) from actor a where id = any(%s::uuid[]) order by kind, name",
                                            (sorted(used),))]
        months = [(d, _tb_key(t), t["total_debit_cents"], t["total_credit_cents"])
                  for d in _month_ends(src, book_id) for t in [_trial_balance(src, src_firm, book_id, d)]]
    if len(people) != len(used):
        raise CommandError("Some rows of the book name a person or agent that is not in the local database. Nothing was copied.")
    target_firm_name = firm or src_firm_name
    book_row = rows["book"][0]

    out(f"copy-book {book_name!r}: {'WRITE' if write else 'dry run (nothing is kept; add --write to copy)'}")
    out(f"  into target firm {target_firm_name!r}; link to practice management: "
        + ("set, copied as it is (check it is the hosted client's id)" if book_row.get("pm_client_id") else "none"))

    try:
        with tgt.transaction():
            tgt.execute("set local time zone 0")
            hit = tgt.execute("select id from firm where name = %s", (target_firm_name,)).fetchone()
            if hit is None:
                raise CommandError(f"The target has no firm called {target_firm_name!r}. Nothing was copied.")
            firm_id = hit[0]
            if tgt.execute("select 1 from book where firm_id = %s and name = %s", (firm_id, book_row["name"])).fetchone():
                raise CommandError(f"The target firm already has a book called {book_name!r}. Nothing was copied.")

            # people and agents: the same kind and name in the target firm, or added turned off
            actors, added, matched = {}, [], 0
            for a in people:
                there = tgt.execute("select id from actor where firm_id = %s and kind = %s and name = %s",
                                    (firm_id, a["kind"], a["name"])).fetchone()
                if there:
                    actors[a["id"]] = str(there[0])
                    matched += 1
                else:
                    actors[a["id"]] = a["id"]
                    added.append({"id": a["id"], "firm_id": str(firm_id), "kind": a["kind"], "name": a["name"],
                                  "active": False, "created_at": a["created_at"]})

            # no id of the book may be in the target already
            taken = []
            for t in p["order"]:
                pk = p["pks"][t]
                if len(pk) != 1 or pk[0] in p["serial"][t] or not rows[t]:
                    continue
                n = tgt.execute(sql.SQL("select count(*) from {t} where {c} = any(%s::uuid[])").format(
                    t=sql.Identifier(t), c=sql.Identifier(pk[0])), ([r[pk[0]] for r in rows[t]],)).fetchone()[0]
                if n:
                    taken.append(f"{t} {n}")
            if added:
                n = tgt.execute("select count(*) from actor where id = any(%s::uuid[])", ([a["id"] for a in added],)).fetchone()[0]
                if n:
                    taken.append(f"actor {n}")
            if taken:
                raise CommandError(f"Ids of this book are already in the target ({', '.join(taken)}). Nothing was copied.")

            # ---- write
            _insert(tgt, "actor", ["id", "firm_id", "kind", "name", "active", "created_at"], added)
            want = {t: [_mapped(p, t, r, firm_id, actors) for r in rows[t]] for t in p["order"]}
            first = {t: list(want[t]) for t in p["order"]}
            first["book"] = [{**want["book"][0], "closed_through": None}]   # entries dated in the closed period go in first
            for t in p["order"]:
                if t not in LATE:
                    _insert(tgt, t, _copy_cols(p, t), first[t])
            cleared = {}
            for c in want["cleared_line"]:
                cleared.setdefault(c["reconciliation_id"], []).append(c)
            rcols = _copy_cols(p, "reconciliation")
            for r in want["reconciliation"]:
                opened = {**r, "status": "open", "report": None, "finished_by": None, "finished_at": None,
                          "undone_by": None, "undone_at": None, "undo_reason": None}
                _insert(tgt, "reconciliation", rcols, [opened])
                _insert(tgt, "cleared_line", _copy_cols(p, "cleared_line"), cleared.get(r["id"], []))
                rest = [c for c in rcols if c != "id"]
                tgt.execute(sql.SQL("update reconciliation t set ({c}) = (select {p} from jsonb_populate_record(null::{s}.reconciliation, %s) r) "
                                    "where t.id = %s::uuid").format(s=sql.Identifier(db.SCHEMA), c=sql.SQL(", ").join(map(sql.Identifier, rest)),
                                                              p=sql.SQL(", ").join(sql.Identifier("r", c) for c in rest)),
                            (Jsonb(r), r["id"]))
            tgt.execute("update book set closed_through = %s::date where id = %s::uuid", (book_row["closed_through"], book_row["id"]))
            tgt.execute("set constraints all immediate")     # every entry balances, now rather than at commit

            # ---- prove it
            counts, bad = {}, []
            for t in p["order"]:
                got = _rows(tgt, p, t, book_id)
                got = [{k: v for k, v in r.items() if k not in p["serial"][t]} for r in got]
                counts[t] = (len(rows[t]), len(got))
                if _canon(got) != _canon(want[t]):
                    bad.append(t)
            out("  rows             source   target")
            for t in p["order"]:
                s, g = counts[t]
                out(f"  {t:<15}{s:>8} {g:>8}{'' if (s == g and t not in bad) else '   DIFFERENT'}")
            out(f"  people and agents on the book's rows: {matched} found in the target firm, {len(added)} added there "
                "(turned off, no email, no sign-in)" + ("".join(f"\n    added: {a['kind']} {a['name']!r}" for a in added)))
            out("  trial balance at each month end with entries:")
            tb_bad = []
            for d, key, debit, credit in months:
                t = _trial_balance(tgt, firm_id, book_id, d)
                same = _tb_key(t) == key and t["total_debit_cents"] == debit and t["total_credit_cents"] == credit
                if not same:
                    tb_bad.append(d)
                out(f"    {d}  {len(key):>4} accounts  debits {cmd.money(debit):>16}  credits {cmd.money(credit):>16}  "
                    + ("same in target" if same else f"TARGET DIFFERS (debits {cmd.money(t['total_debit_cents'])})"))
            if not months:
                out("    (the book has no entries)")
            if bad or tb_bad:
                raise CommandError("The target does not match the source"
                                   + (f" in {', '.join(bad)}" if bad else "")
                                   + (f"; trial balance differs at {', '.join(map(str, tb_bad))}" if tb_bad else "")
                                   + ". Rolled back: nothing was copied.")

            who = cmd.add_actor(tgt, firm_id, "system", COPY_ACTOR)
            audit.record(tgt, firm_id, book_row["id"], who, "book.copied", "book", book_row["id"],
                         after={"from": "local dev database", "os_user": getpass.getuser(), "machine": socket.gethostname(),
                                "source_firm_id": str(src_firm), "rows": {t: counts[t][1] for t in p["order"]},
                                "actors_added": len(added), "schema": db.SCHEMA_EXPECTED}, via="cli")
            if not write:
                raise _DryRun
    except _DryRun:
        out("Dry run: every check passed, then rolled back. Nothing was written. Add --write to copy.")
        return {"written": False, "counts": counts, "months": len(months), "actors_matched": matched, "actors_added": len(added)}
    except psycopg.Error as e:
        raise CommandError(f"The target refused the copy ({e.sqlstate}: {e.diag.message_primary}). Nothing was copied.") from None
    out("Copied. The target's audit trail has a book.copied row.")
    return {"written": True, "counts": counts, "months": len(months), "actors_matched": matched, "actors_added": len(added)}


def main(argv) -> int:
    ap = argparse.ArgumentParser(prog="python -m ledger copy-book",
                                 description="Copy one book from the local database to another database (dry run unless --write).")
    ap.add_argument("--book", required=True, help="the book's name in the local database")
    ap.add_argument("--to-env", required=True, metavar="VARIABLE",
                    help="the environment variable that holds the target database's address (never printed)")
    ap.add_argument("--firm", help="the firm in the target to put the book in (must exist; default: the local firm's name)")
    ap.add_argument("--source-firm", help="the local firm, when more than one has a book of that name")
    ap.add_argument("--write", action="store_true", help="copy for real; without it nothing is kept")
    a = ap.parse_args(argv)
    if db.hosted():
        print("copy-book reads the local database: unset LEDGER_DATABASE_URL and name the target with --to-env.")
        return 1
    try:
        tgt = _connect_target(a.to_env)
    except CommandError as e:
        print(e)
        return 1
    try:
        copy_book(db.connect(), tgt, a.book, firm=a.firm, source_firm=a.source_firm, write=a.write)
    except CommandError as e:
        print(e)
        return 1
    finally:
        tgt.close()
    return 0
