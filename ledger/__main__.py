"""Command line.

    python -m ledger migrate
    python -m ledger demo          (with LEDGER_DEV_HOME set to an empty demo folder; see ledger/demo.py)
    python -m ledger import <bundle.json> --firm "<firm name>" [--as "<person>"]
    python -m ledger tieout <bundle.json> --firm "<firm name>"
    python -m ledger import-qbd <folder> --firm "<firm name>" --book "<book name>" [--write]
                                       QuickBooks Desktop report exports -> a book; a dry run unless --write
                                       (ledger/qbdexport.py)
    python -m ledger web [--port 8765] [--open] [--real]      (the local web client; see ledger/web/README.md)

For the hosted app (README, "Hosting"); each runs against LEDGER_DATABASE_URL when that is set:

    python -m ledger staff --firm "<firm name>" --name "<person>" --email <address>     add a staff member, or set their sign-in email
    python -m ledger staff --firm "<firm name>" --name "<person>" --off                 turn a staff member off (--on: back on)
    python -m ledger staff --firm "<firm name>" --name "<person>" --reset-link          forget the account linked at their first sign-in
    python -m ledger staff --firm "<firm name>" --name "<person>" --reset-mfa           lost phone: they can set up a new authenticator
    python -m ledger staff --firm "<firm name>" --two-step optional|bank-links|everyone  where a code from an authenticator is needed (ledger/mfa.py)
    python -m ledger staff --firm "<firm name>" --name "<person>" --role admin          make them an admin (--role staff: not)
    python -m ledger staff --firm "<firm name>"                                         list staff and their sign-in emails
    python -m ledger mfa-key                                   print a new LEDGER_MFA_KEY to keep with the other secrets
    python -m ledger agent create --firm "<firm name>" --name <agent> [--token-file <new file>]
                                                              make an agent for /mcp; its token is shown once, or written to the file
    python -m ledger agent list --firm "<firm name>"
    python -m ledger agent revoke --firm "<firm name>" --name <agent>
    python -m ledger upkeep                                    one upkeep pass by hand (the host runs it daily)

    python -m ledger copy-book --book "<name>" --to-env <VARIABLE> [--firm "<target firm>"] [--write]
                                       copy one local book to the database named in VARIABLE (ledger/copybook.py)

import loads a bundle (see ledger/importer.py) and checks any supplied balances. Re-running posts only what is new.
import and tieout return 2 if no dates were compared, even when the import was saved.
Output names accounts only by the bundle's "label", so it is safe to show.
"""
import argparse
import os
import pathlib
import subprocess
import sys

from . import commands as cmd, db, importer
from .errors import CommandError


def _existing_firm(conn, name):
    row = conn.execute("select id from firm where name = %s", (name,)).fetchone()
    if row is None:
        raise CommandError(f"There is no firm called {name!r}.")
    return row[0]


def _private(path) -> bool:
    """Leave the file readable by the current user only, as far as that goes without admin rights. Windows:
    inherited permissions are removed and one entry granted, full control for the current user (by SID).
    Elsewhere: mode 600. True when it worked."""
    try:
        if sys.platform != "win32":
            os.chmod(path, 0o600)
            return True
        quiet = dict(capture_output=True, text=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        who = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], **quiet)
        sid = who.stdout.strip().rsplit(",", 1)[-1].strip('"')
        if who.returncode or not sid.startswith("S-1-"):
            return False
        return subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", f"*{sid}:F"], **quiet).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _token_file(given: str):
    """(open descriptor, path) of a new, empty file for an agent's token: never an existing file, never
    inside a git repository (or this project), and readable by the current user only."""
    path = pathlib.Path(given).expanduser().resolve()
    for place in (path.parent, *path.parent.parents):
        if (place / ".git").exists() or place == db.ROOT:
            raise CommandError(f"{path} is inside {place}, a code repository. Keep the token somewhere that is never committed.")
    if not path.parent.is_dir():
        raise CommandError(f"{path.parent} is not a folder that exists.")
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise CommandError(f"{path} already exists. Give a new file name: nothing is overwritten.") from None
    except OSError as e:
        raise CommandError(f"{path} could not be created ({e.strerror}).") from None
    if not _private(path):
        os.close(fd)
        path.unlink()
        raise CommandError(f"{path} could not be made readable by you only, so no agent was made.")
    return fd, path


def _hosting(a, conn) -> int:
    """staff, agent and upkeep. Prints names, emails of staff and counts; a token only when it is made, once,
    and not at all with --token-file."""
    from . import agents, mfa, signin, upkeep
    if a.cmd == "upkeep":
        done = upkeep.run(conn)
        print("Another pass is running." if done is None else ", ".join(f"{v} {k.replace('_', ' ')}" for k, v in done.items()))
        return 0
    firm_id = _existing_firm(conn, a.firm)
    cli = cmd.add_actor(conn, firm_id, "system", "cli")
    if a.cmd == "staff":
        if a.two_step:
            if a.name:
                raise CommandError("--two-step is for the whole firm: give it without --name.")
            done = mfa.set_policy(conn, firm_id, cli, a.two_step, via="cli")
            print({"optional": "Two-step sign-in is each person's choice, and nothing needs a code.",
                   "bank_links": "Two-step sign-in is each person's choice; connecting a bank needs a code.",
                   "everyone": "Everyone needs a code at every sign-in."}[done["policy"]]
                  + (f" {done['people_without']} of the people who sign in have no authenticator yet." if done["policy"] != "optional" else "")
                  + (" The site must have LEDGER_MFA_KEY set." if done["policy"] == "everyone" else ""))
            return 0
        if a.name:
            if not (a.email or a.off or a.on or a.reset_link or a.role or a.reset_mfa):
                raise CommandError("Give --email, --off, --on, --reset-link, --reset-mfa or --role.")
            if a.reset_mfa:
                if a.email or a.off or a.on or a.reset_link or a.role:
                    raise CommandError("Give --reset-mfa on its own.")
                done = mfa.reset(conn, firm_id, cli, a.name, via="cli")
                print(f"{done['name']}: authenticator reset. Two-step sign-in is off for them until they set up a new one. "
                      f"{done['sessions_ended']} session(s) and {done['connectors_ended']} connector(s) ended.")
                return 0
            row = cmd.set_staff_signin(conn, firm_id, cli, a.name, email=a.email, active=False if a.off else True if a.on else None,
                                       reset_link=a.reset_link, role=a.role, via="cli")
            print(f"{row['name']}: signs in as {row['email'] or '(no email)'}, {row['role']}, {'active' if row['active'] else 'turned off'}."
                  + (f" {row['sessions_ended']} session(s) ended." if row["sessions_ended"] else ""))
            return 0
        for s in signin.staff_list(conn, firm_id):
            print(f"{s['name']}: {s['email'] or '(no sign-in email)'}, {s['role']}{'' if s['active'] else ', turned off'}"
                  f"{', account linked' if s['linked'] else ''}, {'two-step sign-in on' if s['mfa'] else 'two-step sign-in off'}, {s['sessions']} open session(s)")
        return 0
    if a.action == "create":
        held = _token_file(a.token_file) if a.token_file else None
        try:
            agent, token = agents.create(conn, firm_id, a.name)
        except BaseException:
            if held:
                os.close(held[0])
                held[1].unlink()
            raise
        if held:
            with os.fdopen(held[0], "w", encoding="ascii") as f:
                f.write(token)
            print(f"Agent {agent['name']} made. Its token is in {held[1]} and nowhere else: it cannot be read back.")
        else:
            print(f"Agent {agent['name']} made. Its token, shown this once (it cannot be read back):")
            print(token)
        return 0
    if a.action == "revoke":
        agent = agents.revoke(conn, firm_id, a.name)
        print(f"Agent {agent['name']} revoked. Its token stopped working.")
        return 0
    for g in agents.agents(conn, firm_id):
        print(f"{g['name']}: {'revoked ' + str(g['revoked_at'])[:10] if g['revoked_at'] else 'live'}, "
              f"last call {str(g['last_seen_at'] or 'never')[:16]}, last write {str(g['last_write'] or 'never')[:16]}")
    return 0


def _setup(a, conn) -> int:
    """First run on a new database: apply the schema, make the firm (if it is not there yet) and the first
    staff member who may sign in. Safe to run again: nothing is made twice."""
    applied = db.migrate(conn)
    print("Schema: " + ("applied " + ", ".join(applied) if applied else "up to date") + ".")
    existed = conn.execute("select 1 from firm where name = %s", (a.firm,)).fetchone() is not None
    firm_id = _firm(conn, a.firm)
    print(f"Firm {a.firm}: {'already there' if existed else 'made'}.")
    cli = cmd.add_actor(conn, firm_id, "system", "cli")
    row = cmd.set_staff_signin(conn, firm_id, cli, a.name, email=a.email, role="admin", via="cli")
    print(f"{row['name']} may sign in as {row['email']}, as an admin. Add others with: python -m ledger staff --firm \"{a.firm}\" --name ... --email ...")
    return 0


def _firm(conn, name):
    row = conn.execute("select id from firm where name = %s", (name,)).fetchone()
    return row[0] if row else cmd.create_firm(conn, name)


def _print_tieout(rows):
    bad = 0
    for r in rows:
        if r["differences"]:
            bad += 1
            print(f"{r['date']}: {len(r['differences'])} account(s) differ")
            for d in r["differences"][:15]:
                print(f"    {d['account']}: ours {cmd.money(d['ours_cents'])}, theirs {cmd.money(d['theirs_cents'])}, "
                      f"diff {cmd.money(d['diff_cents'])}")
        else:
            print(f"{r['date']}: ties ({r['accounts']} accounts)")
    return bad


def _qbo(a):
    """QuickBooks Online: store a refresh token, or write a bundle. Prints counts only, never names or tokens."""
    import json
    from datetime import date
    from pathlib import Path

    from . import qbo
    try:
        if a.cmd == "qbo-connect":
            print(f"Saved to {qbo.connect(a.realm)}")
            return 0
        out = Path(a.out).resolve()
        if Path(__file__).resolve().parent.parent in out.parents:
            print("Write the bundle outside the repo: it holds real client data.")
            return 1
        src = qbo.Source(a.realm, raw_dir=a.raw, offline=a.offline)
        bundle, checks = qbo.extract(src, a.year, date.fromisoformat(a.through) if a.through else None)
    except qbo.QBOError as e:
        print(e)
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(bundle, indent=1), encoding="utf-8")
    for k, v in checks.items():
        print(f"{k}: {v}")
    print(f"wrote {out}")
    return 0 if checks["ok"] else 2


def _import_qbd(a) -> int:
    """Read the exports, say what they hold and what stops them, then load and tie out. Without --write the
    load is undone. Prints counts, account names and dates; never contact names."""
    import json

    from . import qbdexport
    types = {}
    for given in a.account_type:
        name, sep, typ = given.rpartition("=")
        if not sep or not name.strip() or not typ.strip():
            print(f'--account-type takes "NAME=TYPE", not {given!r}.')
            return 1
        types[name.strip()] = typ.strip()
    try:
        bundle, rep = qbdexport.read(a.folder, a.book, types)
    except CommandError as e:
        print(e)
        return 1
    c = rep["counts"]
    print(f"Read: {c['accounts']} accounts ({c['account numbers']} with numbers), {c['transactions']} transactions "
          f"({c['lines']} lines) from {rep['first'] or '-'} to {rep['last'] or '-'}, {c['contacts']} names, "
          f"{c['classes']} classes, {c['trial balances']} trial balance(s).")
    if rep["types"]:
        print("Types: " + ", ".join(f"{k or '(none)'} {v}" for k, v in sorted(rep["types"].items(), key=lambda kv: -kv[1])))
    print(f"Opening balances: {rep['opening']} trial balance." if rep["opening"] else "Opening balances: none, built from zero.")
    if c.get("short_name_lines"):
        print(f"{c['short_name_lines']} line(s) matched by a sub-account's own name.")
    for n in rep["notes"]:
        print(f"Note: {n}")
    if rep["problems"]:
        print(f"{len(rep['problems'])} problem(s); nothing was loaded:")
        for p in rep["problems"][:30]:
            print(f"  - {p}")
        return 2
    if a.bundle_out:
        path = pathlib.Path(a.bundle_out).resolve()
        if db.ROOT in path.parents:
            print("Write the bundle outside the repository: it holds client data.")
            return 1
        path.write_text(json.dumps(bundle, indent=1), encoding="utf-8")
        print(f"Bundle written to {path}.")
    conn = db.connect()
    print("Database: " + ("hosted (LEDGER_DATABASE_URL)." if db.hosted() else f"local, {db.dev_home()}."))
    try:
        firm_id = _existing_firm(conn, a.firm)
        actor = cmd.add_actor(conn, firm_id, "system" if a.person == "import" else "staff", a.person)
        out = qbdexport.load(conn, firm_id, actor, bundle, write=a.write, allow_differences=a.allow_differences,
                             allow_unverified=a.allow_unverified, opening_only=a.opening_only)
    except CommandError as e:
        print(e)
        return 1
    print("Load: " + ", ".join(f"{k} {v}" for k, v in out["load"].items() if k not in ("book_id", "accounts_skipped")))
    bad = _print_tieout(out["tie_out"])
    coverage = out["coverage"]
    if coverage["transactions"]:
        status = "Verified" if coverage["verified"] else "Unverified"
        cutoff = f"Last comparison on {coverage['through']}." if coverage["through"] else "No comparisons."
        print(f"{status}. {cutoff} Balances compared for {coverage['covered']} of "
              f"{coverage['transactions']} nonzero Journal transactions ({coverage['first']} to {coverage['last']}).")
    elif rep["opening"]:
        print("Opening balances only. No Journal activity was verified.")
    for reason in out["refusals"]:
        print(reason)
    if out["saved"]:
        print(f"Saved: book {a.book!r}." + (" It does NOT tie out (--allow-differences)." if bad else ""))
    elif a.write:
        print("Not saved. No book changes were made.")
    else:
        print("Dry run: nothing was saved." + ("" if out["refusals"] else " Add --write to save."))
    return 1 if bad or out["refusals"] else 0


def main(argv):
    if argv[:1] == ["copy-book"]:
        from . import copybook
        return copybook.main(argv[1:])
    ap = argparse.ArgumentParser(prog="python -m ledger")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate")
    sub.add_parser("demo")
    sub.add_parser("demo-bank")
    for name in ("import", "tieout"):
        p = sub.add_parser(name)
        p.add_argument("bundle")
        p.add_argument("--firm", required=True)
        p.add_argument("--as", dest="person", default="import")
    p = sub.add_parser("import-qbd", help="QuickBooks Desktop report exports -> a book (a dry run unless --write)")
    p.add_argument("folder", help="the folder with the Account Listing, Journal and Trial Balance exports (.xlsx or .csv)")
    p.add_argument("--firm", required=True)
    p.add_argument("--book", required=True, help="the book's name here; running again with the same name tops it up")
    p.add_argument("--account-type", action="append", default=[], metavar="NAME=TYPE",
                   help="the type of an account the Account Listing leaves out (repeat for each)")
    p.add_argument("--write", action="store_true", help="save it; without this nothing is saved")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--allow-unverified", action="store_true",
                      help="accept a Journal without a trial balance covering its last transaction")
    mode.add_argument("--opening-only", action="store_true",
                      help="accept starting balances alone when there is no Journal activity")
    p.add_argument("--allow-differences", action="store_true", help="with --write, save even when it does not tie out")
    p.add_argument("--bundle-out", help="also write the import bundle here (outside the repository)")
    p.add_argument("--as", dest="person", default="import")
    p = sub.add_parser("qbo-connect")
    p.add_argument("--realm", required=True)
    p = sub.add_parser("extract-qbo")
    p.add_argument("--realm", required=True)
    p.add_argument("--year", type=int, required=True)
    p.add_argument("--through", help="last month end to tie out (default: last full month)")
    p.add_argument("--out", required=True, help="bundle path, outside the repo (real client data)")
    p.add_argument("--raw", help="folder to save every API response in (or replay from, with --offline)")
    p.add_argument("--offline", action="store_true")
    p = sub.add_parser("web", help="the local web client, on 127.0.0.1 only")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--open", action="store_true", help="open the browser")
    p.add_argument("--real", action="store_true", help="allow the default (real) books when LEDGER_DEV_HOME is not set")
    p = sub.add_parser("staff", help="who may sign in to the hosted app")
    p.add_argument("--firm", required=True)
    p.add_argument("--name", help="the staff member; leave out to list everyone")
    p.add_argument("--email", help="the address they sign in with (their Google account, or the mailbox their codes go to)")
    turn = p.add_mutually_exclusive_group()
    turn.add_argument("--off", action="store_true", help="turn the staff member off: their sessions end and they cannot sign in")
    turn.add_argument("--on", action="store_true", help="turn them back on")
    p.add_argument("--reset-link", action="store_true", help="forget the account linked at their first sign-in (their sessions end; the next sign-in links afresh)")
    p.add_argument("--reset-mfa", action="store_true", help="forget their authenticator: sessions and connectors end, and they can set up a new one")
    p.add_argument("--two-step", choices=("optional", "bank-links", "everyone"), help="for the whole firm: who needs an authenticator code. "
                   "optional: only people who turned it on; bank-links: also anyone connecting a bank; everyone: at every sign-in")
    p.add_argument("--role", choices=("admin", "staff"), help="admin: may see and change the firm's users; staff: may not")
    p = sub.add_parser("agent", help="agents that may use /mcp on the hosted app")
    p.add_argument("action", choices=("create", "list", "revoke"))
    p.add_argument("--firm", required=True)
    p.add_argument("--name", help="the agent's name (create, revoke)")
    p.add_argument("--token-file", metavar="PATH", help="create: write the token to this new file, readable by you only, and print the path, not the token")
    sub.add_parser("mfa-key", help="print a new LEDGER_MFA_KEY (encrypts authenticator secrets) to keep with the other secrets")
    sub.add_parser("upkeep")
    p = sub.add_parser("feeds", help="bank feeds (Plaid)")
    p.add_argument("action", choices=("new-key", "links", "sync"),
                   help="new-key: print a new LEDGER_FEED_KEY to keep with the other secrets; links: save the bank links people "
                        "have finished; sync: that, then pull every active bank feed")
    p = sub.add_parser("setup", help="first run on a new database: schema, the firm and its first staff member")
    p.add_argument("--firm", required=True, help="the firm's name, as the screens show it")
    p.add_argument("--name", required=True, help="the first staff member's name")
    p.add_argument("--email", required=True, help="the address they sign in with")
    a = ap.parse_args(argv)
    if a.cmd == "web":
        from .web import auth
        try:
            from .web.app import serve       # with a hosted database address this builds the hosted app, which checks its settings
        except auth.ConfigError as e:
            print(f"Not started: {e}")
            return 1
        return serve(a.port, a.open, a.real)
    if a.cmd == "import-qbd":
        return _import_qbd(a)
    if a.cmd in ("qbo-connect", "extract-qbo"):
        return _qbo(a)
    if a.cmd == "agent" and a.action != "list" and not a.name:
        ap.error("agent create and agent revoke need --name")
    if a.cmd == "feeds" and a.action == "new-key":
        from . import feeds
        print(feeds.new_key())
        return 0
    if a.cmd == "mfa-key":
        from . import mfa
        print(mfa.new_key())
        return 0
    conn = db.connect()
    if a.cmd in ("staff", "agent", "upkeep"):
        try:
            return _hosting(a, conn)
        except CommandError as e:
            print(e)
            return 1
    if a.cmd == "feeds":
        from . import feeds
        out = feeds.collect_all(conn) if a.action == "links" else feeds.sync_all(conn)
        print(f"Bank feeds: {out['why']}." if not out["ran"] else
              f"Bank feeds: {out['linked']} bank(s) newly linked, {out['errors']} error(s)." if a.action == "links" else
              f"Bank feeds: {out['linked']} bank(s) newly linked, {out['books']} book(s) synced, {out['added']} new line(s), {out['errors']} error(s).")
        return 0
    if a.cmd == "setup":
        try:
            return _setup(a, conn)
        except CommandError as e:
            print(e)
            return 1
    if a.cmd == "migrate":
        applied = db.migrate(conn)
        print("Applied: " + ", ".join(applied) if applied else "Up to date.")
        return 0
    if a.cmd == "demo":
        from . import demo
        db.migrate(conn)
        print(demo.seed(conn))
        return 0
    if a.cmd == "demo-bank":
        from . import demo
        db.migrate(conn)
        print(demo.seed_bank(conn))
        return 0
    bundle = importer.load_file(a.bundle)
    expected = bundle.get("expected", {})
    if not isinstance(expected, dict) or any(not isinstance(row, dict) for row in expected.values()):
        print("Invalid expected balances. Map each date to an object of account balances. Nothing saved.")
        return 2
    if a.cmd == "tieout" and not expected:
        print("Unverified. 0 dates compared. Supply at least one date in expected.")
        return 2
    firm_id = _firm(conn, a.firm)
    actor = cmd.add_actor(conn, firm_id, "system" if a.person == "import" else "staff", a.person)
    if a.cmd == "import":
        try:
            result = importer.load(conn, firm_id, actor, bundle)
        except CommandError as e:
            print(f"No book changes saved. {e}")
            return 1
        print({k: v for k, v in result.items() if k != "book_id"})
        if not expected:
            print("Import saved. Unverified. 0 dates compared. Supply dates in expected and run tieout.")
            return 2
        book_id = result["book_id"]
    else:
        row = conn.execute("select id from book where firm_id = %s and source = %s", (firm_id, bundle["book"]["source"])).fetchone()
        if not row:
            print("That book has not been imported.")
            return 1
        book_id = row[0]
    labels = {x["ref"]: x.get("label") or x["ref"] for x in bundle.get("accounts", [])}
    rows = importer.tie_out(conn, firm_id, book_id, expected, labels)
    bad = _print_tieout(rows)
    print(f"Dates compared: {len(rows)}. Matched: {len(rows) - bad}.")
    if bad and a.cmd == "import":
        print("Book changes were saved before the balance check. Review the differences before importing again.")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
