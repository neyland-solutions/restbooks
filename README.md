# RestBooks

**An open source general ledger for accounting firms that keep their clients' books.**

RestBooks handles the bookkeeping firms often do in QuickBooks Online: bring in bank and card activity, code it, post journal entries, reconcile, and produce monthly statements. Your staff can work in the web app or through Claude, on the same books and under the same rules.

## Who it's for

- Firms that do the bookkeeping themselves. Clients do not log in.
- Firms that want to host their own ledger and keep control of the data.
- Firms that want AI to help with the books and leave a record of what it did.

It does not do bill pay, payroll, or 1099 filing. It does report who may need a 1099.

## What it does

- **Moves books over:** imports from QuickBooks Online and Desktop, checked against QuickBooks' own trial balances
- **Brings in bank activity:** statement files or daily bank feeds through Plaid
- **Suggests the coding:** from matches, your rules, and how each payee was coded before
- **Reconciles:** finishes only when the difference is zero
- **Produces statements:** a monthly PDF package for each client
- **Works with Claude:** changes preview by default before they post

## Built so the books can be trusted

The database itself enforces these rules, whoever is making the change:

- Every entry balances.
- Nothing posts to a closed period.
- Entries are voided and replaced, never deleted.
- The audit trail cannot be changed.

## Try it

With Docker installed:

```
scripts/setup.sh --firm "My Bookkeeping" --name "Your Name" --email you@example.com
```

Then open http://localhost:8080. See [Run it with Docker](#run-it-with-docker-any-machine) for how to get your sign-in code, or [Demo database](#demo-database) for a made-up clinic's books.

## Run it with Docker (any machine)

```
scripts/setup.sh --firm "My Bookkeeping" --name "Your Name" --email you@example.com
```

Builds and starts Postgres 16 and the app (`docker-compose.yml`), writes the settings file from `.env.example`
with a random database password and a random `LEDGER_MFA_KEY`, then makes the firm and your sign-in. Open
http://localhost:8080 and ask for a code; for a first try it is written to the log
(`docker compose logs app | grep 'Sign-in code'`). Two-step sign-in is off until you turn it on in the account
menu. An install from before it has no key for it: run `scripts/setup.sh` again and it adds one. For real use
set `LEDGER_SMTP_*` or `LEDGER_OIDC_*`, put a reverse proxy with TLS in front, and set `LEDGER_BASE_URL` to its
https address and `LEDGER_PROXY_HOPS=1`. CI (`.github/workflows/ci.yml`) runs this exact install and signs in
from outside (`scripts/smoke.py`) on every push.

## Setup

```
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe -m ledger migrate
```

## Demo database

`ledger/demo.py` builds a made-up book (Saguaro Family Clinic PLLC, Jan-Nov 2026, closed through 9/30) in its own
database.

```
set LEDGER_DEV_HOME=%USERPROFILE%\restbooks-demo
.venv\Scripts\python.exe -m ledger demo
```

It also loads a made-up December statement for Operating Checking and the Business Card into the bank inbox
(`python -m ledger demo-bank` adds just that to an existing demo). It refuses to run against a database holding any other firm.

## Tool server

```
LEDGER_FIRM="<firm>" LEDGER_AGENT="<agent>" .venv\Scripts\python.exe -m ledger.server
```

- `.mcp.json.example` runs it for Claude Code in this folder: copy it to `.mcp.json` and set your firm. For
  another agent host, add the same command with absolute paths; reads can be Allow, writes should be Ask.
- The agent named in `LEDGER_AGENT` is the actor on every write (`via` = `mcp`).
- No token: local only. A hosted version needs per-agent keys first.
- Reads: whoami, list_books, book_summary, find_accounts, list_classes, find_contacts, find_entries, get_entry,
  trial_balance, profit_loss, provider_summary, balance_sheet, general_ledger, audit_log, report_1099,
  default_class_suggestions, statement_package (writes a PDF file only).
- Writes (dry_run defaults to true): post_entry, post_transaction (an expense, check, deposit or transfer as its form
  takes it), void_entry, replace_entry, add_account, update_account (also an account's default class), add_class,
  add_contact, update_contact, close_books, accept_default_classes, reclassify_lines (a posted line's class, in place).
- Bank reads: bank_inbox, list_bank_lines (needs_review = below 0.95 confidence), list_bank_rules, propose_bank_rules.
- Bank writes: import_bank_file, import_bank_rows, suggest_bank_lines, set_bank_suggestion, post_bank_lines,
  post_suggested_bank_lines, match_bank_line, exclude_bank_line, undo_bank_line, recategorize_bank_line, add_bank_rule,
  set_bank_rule_active.
- Reconciliation reads: list_reconciliations, reconciliation_status, reconciliation_report.
- Reconciliation writes: set_reconciliation_baseline, start_reconciliation, edit_reconciliation, clear_reconciliation_lines,
  finish_reconciliation, undo_reconciliation.

## Bank and card flow

1. Import a statement (CSV, OFX or rows from a PDF reader) with its opening and closing balance. Lines are signed
   from the account's side (+ money in, - money out; card charges are -). An import that does not tie is refused;
   re-importing the same statement adds nothing.
2. Each line gets a suggestion: a match to an entry already in the books (check number, amount, date), a rule, or
   history (how this payee was coded before). Several bank lines can match one ledger line as a group (a month's
   deposits that QuickBooks booked as one deposit line); matching or undoing one line does the whole group. An agent can record its own coding with a reason; neither is
   overwritten by later suggestions.
3. A person posts what is ready (`post_suggested_bank_lines` takes 0.95 and up) and reviews the rest. Posting
   makes an entry with source `bank:<line id>`; undo voids it and puts the line back in the inbox.
4. A posted line's category, payee, class, memo or split is changed in place with `recategorize_bank_line`: the entry
   is voided, the corrected one posted linked to it, and the line points at the new entry. What is not given stays as
   it was. Refused in a closed period, when the entry is cleared in a reconciliation, or another bank line is matched to it.

## Bank feeds (Plaid)

A book's bank and card accounts can be connected through [Plaid](https://plaid.com) so their activity arrives in the
bank inbox by itself, every day. Lines from a feed go through the same import as a file, so rules, suggestions,
matching and review are unchanged.

Each firm that runs RestBooks brings its own Plaid account: sign up at Plaid, start in Sandbox (free, made-up
banks), and apply for Production when ready. Set `PLAID_CLIENT_ID`, `PLAID_SECRET`, `PLAID_ENV` and
`LEDGER_FEED_KEY` (see Settings). Make the key with `python -m ledger feeds new-key` and keep it with the other
secrets: it encrypts the stored bank connections, and losing it means every bank must be linked again.

1. **Connect a bank** (Bank connections in the left menu, or `start_bank_link`) makes a link that a
   staff member opens within seven days. An agent that makes one gets a RestBooks address
   (`<site>/bank-link/...`), never Plaid's: opening it takes a sign-in and an authenticator code (see Two-step sign-in), and only then is a
   Plaid page made, for that person, good for 30 minutes. The bank login happens there, never in RestBooks.
   Links are not for sending to clients: a client has no sign-in. Anyone who is passed the Plaid address itself can
   use it until its 30 minutes are up, so do not pass it on. A local copy has no sign-in; there the Plaid page opens
   straight away.
2. When the person finishes, the connection is saved and the bank's accounts are listed. A hosted site (an https
   `LEDGER_BASE_URL`) does this by itself: Plaid calls `POST /plaid/webhook` and the site then asks Plaid what was
   linked. **Check for finished links** (`check_bank_links`) does it by hand. Plaid keeps a finished link for six
   hours only, so an install Plaid cannot reach should run `python -m ledger feeds links` every hour.
3. **Link** each bank account to its ledger Bank or Credit Card account from a start date
   (`link_bank_feed_account`). Choose the date so lines already imported from statements are not brought in twice;
   left blank it is the day after the newest line already in that account, or the day after the closed period.
4. **Sync** (`sync_bank_feeds`, or the daily upkeep call) pulls settled transactions; pending ones arrive once they
   post. A line the bank withdraws is excluded while still open; one the bank changes or withdraws after it was
   decided is listed under `look_at` for a person. A bank that wants a new login shows
   **Needs attention**.
5. **Reconnect** (`reconnect_bank_feed`) makes the same kind of link to log that bank in again; many banks ask
   for this about once a year. The accounts keep feeding the same ledger accounts, and nothing comes in twice. The
   person ticks again which accounts to share: one they leave out is marked as not shared. A finished reconnect is
   seen the same way as a new link, and the daily pass also tries every bank that needs attention.
   Where a bank gives its permission for a limited time, the sync reads when it runs out, and for the last seven days
   the bank shows **Reconnect soon**. The client list (**Banks to reconnect**) and the client overview name it too.
6. **Remove** (`remove_bank_feed`) ends the connection at Plaid, which also stops Plaid's billing for it.

In Plaid's dashboard, set **Customize > Link > Account Select** to **Multi select** so the person chooses which
accounts to share. With **Require all** they must share every account at that bank.

`python scripts/plaid_sandbox.py api` tries the feeds against Plaid's Sandbox with a throwaway database.

Copying a book (`copy-book`) never copies its bank connections.

## Repeating a book import

Both `import` and `import-qbd` match transactions by source ID within the book. They follow local
corrections back to the imported entry, including opening balances. New IDs can still be added.

- An active correction stays in place. Importing the original again leaves the local amount and memo alone.
- A void without an active replacement stays void and is counted under `kept void`.
- If one incoming ID already has multiple active versions, the import stops and rolls back its book
  changes. Review those entries and their correction history before retrying. No automatic repair is made.

A matching trial balance alone cannot detect offsetting duplicates. Check the entry counts too.
Neither command merges edits from the source into a known transaction. Desktop `import-qbd --write`
rolls back on a mismatch unless `--allow-differences` is supplied.

### Class and payee references

For new postings, a line's `class` and the entry or line payee (`contact`) may be omitted or
`null`. An omitted class still allows the account default. Otherwise supply a nonempty source
reference string from this bundle or an earlier import into the same book. Include the full
parent path for each new class, such as `North:Lab` for `North:Lab:Bench`.

A parent supplied in the bundle must agree with the imported class at that path. A missing
or conflicting parent or an unknown reference stops the load before any book changes are saved.
The message identifies the class or entry and line by position in the bundle, starting at 1.
Correct the reference or include the missing records and retry. Previously posted sources and
zero-amount lines are skipped as before. Replaying a bundle cannot repair a missing link on a
previously posted entry.

### Checking a generic bundle

`python -m ledger import <bundle> --firm "<firm>"` saves the load before comparing balances.
To check an existing book, run `python -m ledger tieout <bundle> --firm "<firm>"`. Both commands
report how many dates they compared and how many matched.

- Exit 0 means at least one date was checked and all matched.
- A mismatch returns 1 with account differences. Any import changes remain saved.
- Missing `expected` or `"expected": {}` means zero dates. Both commands return 2 and report
  unverified balances. A successful load is still saved. Supply dated balances and run `tieout`.
- `"expected": {"2026-01-31": {}}` checks one date and matches only if every balance is zero.
  The outer map and each date's balances must be JSON objects. Invalid map types return 2 before saving.

## QuickBooks Online import

```
python -m ledger qbo-connect --realm <company id>      # once per company, token typed hidden
python -m ledger extract-qbo --realm <company id> --year 2026 --out <outside the repo>/bundle.local.json --raw <folder>
python -m ledger import <bundle> --firm "<firm>"
```

- Needs an Intuit developer app: `QBO_CLIENT_ID` and `QBO_CLIENT_SECRET` in the environment, one refresh
  token per company in `~/.qb-clone/qbo/` (rotated tokens are saved back). `QBO_ENV=sandbox` for Intuit's sandbox.
- Transactions come from the Journal report, a month at a time, so every type posts exactly as QuickBooks
  posted it; source `qbo:<Entity>:<Id>`. Tie-out: QuickBooks' trial balance at every month end.
- `--raw` keeps every API response; `--offline` rebuilds the bundle from them without calling Intuit.
- Prints counts and checks only. Exit 2 when something does not add up (unbalanced, unmatched accounts,
  or a book that tracks classes when the Journal report gives no class column).

## QuickBooks Desktop import (from report exports)

No add-on or SDK: three reports any QuickBooks Desktop user can export. In QuickBooks, export each to Excel
(Export > Create new worksheet > in a new workbook) or CSV, all into one folder. File names do not matter.

| Report | Where | Settings |
|---|---|---|
| Account Listing | Reports > List > Account Listing | as it is |
| Journal | Reports > Accountant & Taxes > Journal | Dates: From empty (all years) or the first day you want, To the last trial balance date |
| Trial Balance | Reports > Accountant & Taxes > Trial Balance | one per date to check against, e.g. the last year end and the To date |

```
python -m ledger import-qbd <folder> --firm "<firm>" --book "<client>"            # dry run: loads, ties out, undoes it
python -m ledger import-qbd <folder> --firm "<firm>" --book "<client>" --write    # saves a verified Journal
```

- A Journal from the first transaction builds the book from zero. A Journal that starts later takes the latest
  trial balance before its first nonzero transaction as opening balances. Every trial balance is compared.
- Each Trial Balance needs one TOTAL row. The Debit and Credit columns must each add up to their
  printed total. If either differs, export the whole report again. The command stops before writing
  a bundle or loading the book, even with `--allow-differences`.
- A verified Journal needs all balances to match and a comparison on or after the last nonzero transaction.
  The command prints each comparison date and the number of transactions covered through the latest date.
  This checks account balances. Offsetting errors can still cancel out.
- With no trial balance, or only dates before the final transaction, supply a closing trial balance or
  choose `--allow-unverified` to accept the unchecked activity. For starting balances with no Journal
  activity, choose `--opening-only`. Neither option permits a mismatch. Only `--allow-differences` does.
- Leave off `--write` to preview the same checks. A missing choice or a mismatch returns exit 1, even in
  preview and even if you explicitly save differences. An accepted preview or write with no differences
  returns 0. Report validation problems return 2.
- Running again with the same `--book` posts only transactions not yet posted (QuickBooks' Trans #).
- The Account Listing leaves out inactive accounts. When the Journal uses one, the dry run says so; give its type
  with `--account-type "Name=Bank"` (a sub-account takes its parent's type). It comes across inactive.
- Account numbers come across when QuickBooks shows them (Edit > Preferences > Accounting > Use account numbers).
  Classes come across when the Journal has a Class column (Customize Report > Columns).
- Not in these reports, so not imported: which payment paid which invoice, cleared and reconciled marks
  (set a reconciliation baseline per bank account before the first reconciliation), attachments, items.
- Excel files need `openpyxl` (in `requirements-dev.txt`); CSV needs nothing. Transactions of zero are left out.

## Monthly statement package

`statement_package` (book, month) writes the PDF a client gets: a cover, the balance sheet at month end, and the
P&L for the month and the year to date; `by_class` adds the year to date by class (landscape when wide);
`by_provider` adds the provider summary for the month and the year to date (`split_overhead` shares the practice's net
among the providers by collections). Letter
paper, "No assurance is provided." on every page. It refuses if the balance sheet does not balance or its net income
is not the P&L's, and says, without refusing, which bank and card accounts are not reconciled through the month end
and how many bank lines are still in the inbox. Files go to `out_dir`, `LEDGER_OUTPUT_DIR`, or `~/restbooks-out/<book>` (or an existing `~/qb-clone-out/`).

## 1099

`report_1099` (book, year) is all there is: no forms, no tax ids, no e-filing. Those stay with the filing service,
which holds the W-9s. Bill pay and payroll run elsewhere, so it reads only the ledger:

- Cash basis, payments from a bank account (checks, ACH, bill payments). Card payments are left out (the card
  company reports them), and so are payroll entries and lines on payroll or wage accounts.
- Only the expense or bill-paid part of a payment counts, so loan principal, tax deposits and transfers drop out.
- **file**: vendors marked 1099 at or over the threshold, with a box hint (MISC 1 when they were paid for rent,
  otherwise NEC 1). **review**: unmarked vendors over it, except those paid only for what never gets a 1099
  (insurance, interest, bank charges, utilities, phone, postage, taxes, licenses). **unnamed**: bank payments with
  no vendor on them.
- Threshold $600 through 2025, $2,000 from 2026 (indexed after 2026: confirm each year, or pass one).
- A bill-pay service's lump payments only show the real vendors if the bills are in the books under their names.

## Reconciliation

1. A converted account starts with a baseline: everything up to a date counts as cleared except what was still
   outstanding then (items the bank feed shows clearing later are found on their own), and that must tie to the
   statement's balance on the date.
2. Start a statement (date, ending balance). Ledger lines that the bank lines matched or posted to them prove by
   the statement date clear at once; a lumped deposit clears once all its parts are matched. A mistyped date or ending
   balance is corrected with `edit_reconciliation`, which keeps what is cleared: an earlier date unclears the lines that
   no longer fall on the statement, a later one clears what the bank feed proves in the added days.
3. Status shows the difference, what is still uncleared, bank lines still in the inbox, and any single line whose
   clearing would balance it. Clear or unclear by hand; finish only at a zero difference. The finished
   reconciliation and its report are frozen; undo the latest to go back.

## Layout

| Path | What |
|---|---|
| `schema/` | Numbered SQL migrations (schema `gl`) |
| `ledger/db.py` | Connection (autocommit) and migrations. Local pgserver database in `~/restbooks-dev/` (or an existing `~/qb-clone-dev/`) unless `LEDGER_DATABASE_URL` is set |
| `ledger/commands.py` | Every write: firms, actors, books, accounts, classes, contacts, entries, void, replace, close |
| `ledger/reports.py` | Trial balance, P&L (total, by month, by class), provider summary, balance sheet, general ledger, 1099 |
| `ledger/audit.py` | Row helpers and the audit trail |
| `ledger/queries.py` | Reads that are not reports: books, accounts, classes, contacts, entries, audit log |
| `ledger/importer.py` | Import a book from a source-neutral bundle and tie it out to the source's trial balances |
| `ledger/qbdexport.py` | QuickBooks Desktop report exports (Account Listing, Journal, Trial Balance; Excel or CSV) -> import bundle; no SDK |
| `ledger/qbo.py` | QuickBooks Online extractor: API -> import bundle (chart, classes, names, opening, Journal report, month-end trial balances), read-only |
| `ledger/forms.py` | Expense, check, deposit and transfer as their forms give them: works out the signed lines and posts (or corrects) the entry; reads an entry back in that shape |
| `ledger/bank.py` | Bank and card lines: CSV/OFX/rows import with statement tie-out and dedupe, suggestions (match, rule, history), post, match, exclude, undo, recategorize in place, rules |
| `ledger/signin.py`, `ledger/mfa.py` | Hosted sign-in: who somebody is, sessions, rate limits; two-step sign-in, which each person can turn on |
| `ledger/feeds.py` | Bank feeds through Plaid: a link only signed-in staff can open, saved connection (token encrypted), link a bank account to a ledger account from a date, sync settled transactions into the bank inbox, daily pass |
| `ledger/recon.py` | Reconciliation: baseline for converted accounts, start (auto-clears what the bank feed proves), edit the statement date or balance, clear, status with hints, finish at zero difference, undo, kept reports |
| `ledger/package.py` | Monthly statement package PDF: cover, balance sheet, P&L month and year to date, optional P&L by class and provider summary |
| `ledger/server.py` | Agent tool server (MCP, stdio): 22 reads, 28 writes, every write with dry run (default on) |
| `tests/` | pytest against a throwaway Postgres, made-up data |

## Model

- **Firm** holds **books**; each book is one legal entity with its own chart of accounts, classes
  and contacts, a fiscal year start month and a closed-through date.
- **Account types** are QuickBooks Online's fifteen (Bank ... Other Expense), each with a
  classification, statement (BS or PL) and normal sign. Sub-accounts share the parent's type. One
  Retained Earnings account per book, made with the book.
- **General ledger and register** open before the first day's transactions. On the first day
  of a fiscal year, income and expense balances start at zero and prior results are included
  in Retained Earnings. No closing entry is posted. A range spanning fiscal years accumulates
  posted activity from its opening balance. To compare closing balances with a trial balance,
  start the range in the same fiscal year as the end date.
- **Entry** = one transaction with a kind (journal, expense, check, deposit, transfer, card_payment,
  payroll, opening, import), memo, doc number, contact and a `source` (e.g. `qbo:Purchase:123`).
  The importer checks the original source and its correction history before adding another entry.
- **Line** = account, signed cents, description, contact, class.

## Guarantees the database itself enforces

- Entries balance and have two lines or more (deferred constraint triggers).
- Lines cannot be changed or deleted, except a line's class outside the closed period on an entry that is not void;
  entries cannot be deleted; an entry changes only by being voided once.
- Nothing posts or voids inside the closed period.
- Lines only use accounts, classes and contacts from their own book.
- The audit trail cannot be changed.
- Bank lines matched to a ledger line add up to it exactly, all from one bank or card account.
- A reconciliation finishes only at a zero difference and is then frozen; its lines stay cleared, and an entry
  with a cleared line cannot be voided, until it is undone.

## Hosting

RestBooks runs in production on Vercel and Neon. Vercel runs the web app as one Python function, Neon
holds the database, and Neon Auth signs people in. Agents connect over HTTP, each with its own token.

### Two modes

The mode comes from the environment. Nothing else switches it.

| | Local (as before) | Hosted |
|---|---|---|
| When | no `LEDGER_DATABASE_URL`, no sign-in settings | `LEDGER_NEON_AUTH_URL` and `LEDGER_BASE_URL` set (and `LEDGER_DATABASE_URL` on a host) |
| Database | the local one under `LEDGER_DEV_HOME`, one connection | a pool, one connection per request, given back clean |
| Who you are | `LEDGER_STAFF`, firm from `LEDGER_FIRM` | the signed-in staff member and their firm, from the session |
| Two-step sign-in | none: there is no sign-in | each person's choice, and needed to connect a bank; a setting changes that |
| Guard on writes | the per-process token, origin and host checks | session cookie, a write token tied to that session, same-origin check |
| Host names answered | 127.0.0.1 and localhost | only the host in `LEDGER_BASE_URL` |
| Agents | `python -m ledger.server` over stdio | the same, plus `/mcp` over HTTP when `LEDGER_MCP_HTTP=1` |

It refuses to start, naming what is missing and printing no values, when:

- `LEDGER_DATABASE_URL` is set and sign-in is not configured. A hosted database is never served without sign-in.
- Only one of `LEDGER_NEON_AUTH_URL` and `LEDGER_BASE_URL` is set.
- `LEDGER_MFA_KEY` is set and is not 32 bytes in base64. Without it the site runs and two-step sign-in is not offered.
- Either address is not `https://` (http is accepted only for `localhost`, for a trial on this machine,
  and never on Vercel), or `LEDGER_BASE_URL` has a path or query.
- On Vercel (`VERCEL` set) with no `LEDGER_DATABASE_URL`.
- `LEDGER_MCP_HTTP=1` without sign-in, or `LEDGER_MCP_HTTP` is anything but `1` or `0`.
- `CRON_SECRET` is shorter than 16 characters, or a number setting is not a number in range.

`python -m ledger web` keeps its meaning: a plain run that would open the real books still needs `--real`,
and `--real` does not turn sign-in off. `import ledger.web.app` on a development machine builds no app and
opens no database.

### Settings

| Name | Needed | Sensitive | Meaning |
|---|---|---|---|
| `LEDGER_DATABASE_URL` | hosted | yes | Neon's direct address (no `-pooler` in the host name), with `sslmode=require`. |
| `LEDGER_NEON_AUTH_URL` | hosted | no | The Neon Auth address of the same Neon project (ends in `/neondb/auth`). Public. |
| `LEDGER_BASE_URL` | hosted | no | The site's public address, `https://...`, no path, no trailing slash. The only host name answered. |
| `LEDGER_MFA_KEY` | for two-step sign-in | yes | 32 random bytes, base64 (`python -m ledger mfa-key`). Encrypts authenticator secrets in the database. Unset: nobody can turn it on, so a bank cannot be connected either unless the setting is `optional`. Lost: whoever had it on must be reset (`staff --reset-mfa`). |
| `CRON_SECRET` | for upkeep | yes | Long random string, 16 characters or more. Vercel sends it with the daily upkeep call. Without it `/internal/upkeep` does not exist. |
| `LEDGER_MCP_HTTP` | optional | no | `1`: agents may use `/mcp`. Unset or `0`: no such path and the MCP package is never loaded. |
| `LEDGER_SESSION_HOURS` | optional | no | Longest a session lasts. Default 12. |
| `LEDGER_SESSION_IDLE_MINUTES` | optional | no | A session unused this long ends. Default 60. |
| `LEDGER_PROXY_HOPS` | optional | no | Proxies in front of the app, for the rate limit's client address. Default 1 on Vercel, 0 elsewhere. Leave unset. |
| `LEDGER_DB_POOL_MAX` / `_MIN` / `_IDLE_SECONDS` | optional | no | Pool size and idle time per copy of the app. Defaults 5, 0 and 60 hosted. |
| `PLAID_CLIENT_ID` / `PLAID_SECRET` | for bank feeds | secret: yes | The firm's own Plaid keys. Without them Bank connections says feeds are not set up. |
| `PLAID_ENV` | for bank feeds | no | `sandbox` (default) or `production`. |
| `PLAID_CLIENT_NAME` | optional | no | The name Plaid's page shows the person linking. Default RestBooks. |
| `LEDGER_FEED_KEY` | for bank feeds | yes | 32 random bytes, base64 (`python -m ledger feeds new-key`). Encrypts bank connections in the database. |
| `VERCEL` | set by Vercel | no | Never set it by hand. |

Local settings are unchanged: `LEDGER_DEV_HOME`, `LEDGER_FIRM`, `LEDGER_STAFF`, `LEDGER_AGENT`, `LEDGER_OUTPUT_DIR`.

### Sign-in

- The sign-in page offers Google and a code by email, through Neon Auth. No passwords, no sign-up.
- Neon's browser client is served from this site (`ledger/web/static/neon-auth.bundle.js`, a copy of practice
  management's; `neon-auth.bundle.txt` says what it is). No script is loaded from anywhere else.
- After Google or a right code, the page hands Neon Auth's token to `POST /auth/neon`. The server checks the
  signature (EdDSA, keys fetched from `<auth address>/.well-known/jwks.json` and cached), issuer, audience and
  expiry, takes each token once, then reads Neon Auth's own `neon_auth` tables: the address must be verified
  there and the only linked account may be Google (or none, which is how an emailed code looks).
- The address must match a staff member who has been given that sign-in email (below) and is active. Nobody
  is created by signing in. The first sign-in links that Neon Auth account to the staff member; a second
  account with the same address is refused.
- A session is a random value in a `__Host-ledger_session` cookie (HttpOnly, Secure, SameSite=Lax); only its
  hash is stored. Sign out deletes it. Changing someone's email or turning them off ends their sessions.
- Refusals say one of two sentences and nothing more. Too many from one address get 429 for five minutes.
- For someone with two-step sign-in that is the first step: the session reaches nothing until the second (next section).
- Sign-ins, sign-outs, first links and refusals are audit rows. Repeated refusals are thinned (1st, 10th, 100th).

Who may sign in, from the command line (run where `LEDGER_DATABASE_URL` points at the database meant):

    python -m ledger staff --firm "<firm>"                                    list: name, email, role, linked, two-step sign-in, open sessions
    python -m ledger staff --firm "<firm>" --name "<name>" --email <address>  add the person, or change their address
    python -m ledger staff --firm "<firm>" --name "<name>" --off              turn off (ends their sessions); --on turns back on
    python -m ledger staff --firm "<firm>" --name "<name>" --reset-link       forget the linked account, keep the address
    python -m ledger staff --firm "<firm>" --name "<name>" --reset-mfa        lost phone: they can set up a new authenticator
    python -m ledger staff --firm "<firm>" --name "<name>" --role admin       make them an admin; --role staff: not
    python -m ledger staff --firm "<firm>" --two-step bank-links              who needs an authenticator code: optional, bank-links or everyone

Roles: a staff member is an admin or staff. Both work on every client's books. Only admins see the firm's
users and change them: the Manage users screen (`/api/firm/staff`) and the `staff_members` and `set_staff_signin`
tools refuse everyone else, including agents with their own token (an admin's connector works). The role is read
on every request, so a change takes effect at once. The firm always keeps one active admin: turning off or
demoting the last one is refused. `setup` makes its person an admin; someone added to a firm with no admin
becomes one; the local web client and the stdio tool server run on the owner's machine and count as admin.

Two views: the screens come in Familiar (everyone's) and Better (cards and charts, `ledger/web/static/better/`) over the
same addresses, API and books. An admin offers Better to a person on Manage users (Action menu, or `set_staff_view`);
only then do they see the Switch view button at the bottom left. The choice is kept per person (`actor.screen_view`).
A page Better does not have yet opens unchanged inside its menu.

`--reset-link` is for a person who is refused although their address is right: the account linked at their
first sign-in is gone (it was deleted and made again at Neon Auth), or the app now points at another Neon
Auth (a new branch or project, so a staging copy of the database needs it for everyone who signed in on
production). Their sessions end and their next sign-in links afresh.

### Two-step sign-in

A six-digit code from an authenticator app (TOTP) after signing in, whichever way that began: Google, an emailed code or
OpenID Connect. RestBooks does not take a provider's word for a second factor, because none of them reliably says
whether one was used (`ledger/mfa.py`, `ledger/web/mfa_http.py`). Each person turns it on or off in the account menu.
Once on, every sign-in of theirs asks for a code, except on a computer they chose to have remembered.

Who needs one beyond that is a setting of the firm, on **Firm settings** (an admin who has two-step sign-in on) or
with `staff --two-step`:

| Setting | A code is needed |
|---|---|
| `optional` | only by people who turned it on |
| `bank-links` (the default) | also to connect or reconnect a bank or open a bank link: whoever does that sets it up first |
| `everyone` | at every sign-in, by everyone; nobody can turn it off |

A change takes effect at once, for sessions already open too. No agent or connector tool changes it.

- Until someone who owes a code has entered it, their session reaches the code page and sign-out and nothing else: not a page, not `/api`, not the
  consent page of a connector, not a bank link. One guard decides that for every path (`auth.Hosted`). It waits 30
  minutes at most, and a right code gives the session a new token.
- Turning it on shows a QR code to scan and asks for the first code. Turning it off takes one more code.
- Whoever gets into a person's mailbox, Google account or open session before that person has set up an authenticator
  could set up their own. Manage users shows who has one; have people who connect banks set theirs up early.
- **Remember this computer** on the code page: that browser is not asked again for 90 days (`mfa.REMEMBER_DAYS`), counted
  from the code; signing in there still takes Google, the emailed code or OpenID Connect. Connecting a bank (unless the setting is
  `optional`), allowing a connector and changing the setting above ask for a new code even so. Turning two-step sign-in off, a reset, a
  changed sign-in email or turning the person off forgets all of that person's computers. Lost a computer: reset the authenticator.
- A code works once. Five wrong ones end the sign-in; ten in an hour lock that person out until the hour is over.
- Lost phone: another admin uses **Reset authenticator** on Manage users, or
  `staff --reset-mfa` on the command line. That ends the person's sessions and connectors, and it is off for
  them until they set it up again. No agent or connector tool can do it.
- Secrets are encrypted with `LEDGER_MFA_KEY`. Turning on and off, resets, lockouts,
  wrong codes and a changed setting are audit rows, without the codes.
- Agent tokens and the command line are not sign-ins by a person and are not asked for a code.

### Agents over HTTP

With `LEDGER_MCP_HTTP=1` the tool server's tools are at `POST <site>/mcp` (MCP streamable HTTP, stateless, JSON
answers). Stdio (`python -m ledger.server`) works exactly as before.

    python -m ledger agent create --firm "<firm>" --name <agent> --token-file <new file outside any repo>
    python -m ledger agent list --firm "<firm>"
    python -m ledger agent revoke --firm "<firm>" --name <agent>

- One token per agent, bound to one firm and that agent's own actor, so every write shows which agent made it
  (`via` is `mcp`). Only a hash is stored. The token is shown once, or with `--token-file` written to a new file
  readable by you only and not printed at all. A file inside a code repository is refused.
- The token is looked up on every request, so a revoke takes effect at once. No token, a wrong one and a
  revoked one all get the same bare 401. A staff session cookie is never read on `/mcp`.
- Refused before any tool runs: a request with another site's `Origin` (403), a body over 1 MB (413), an address
  that sent 20 bad tokens in five minutes (429), anything but POST (405).
- `import_bank_file` and `statement_package` work with files on the server's own machine and are refused over
  HTTP. Use `import_bank_rows`; the statement PDF is on the Reports page.
- A crash inside a tool answers "The server could not do that. Nothing was saved." The details go to the log only.

In `.mcp.json`, with the token in an environment variable of the machine that runs the agent (never in the file):

    "restbooks-hosted": {
      "type": "http",
      "url": "https://<site>/mcp",
      "headers": { "Authorization": "Bearer ${RESTBOOKS_AGENT_TOKEN}" }
    }

### Connectors (Claude as a staff member)

With `LEDGER_MCP_HTTP=1`, a staff member can also connect an app such as Claude to `/mcp` as themselves, with no
token to copy: in Claude, Settings > Connectors > Add custom connector, address `https://<site>/mcp`. Claude finds
out how to sign in from the 401, registers itself, and sends the person to RestBooks' own sign-in (with the authenticator code, if they have one) and then
a consent page ("Claude wants to use RestBooks as you"). After Allow, Claude acts as that person
(`ledger/oauth.py`, `ledger/web/oauth_http.py`; OAuth 2.1 as the MCP authorization spec has it).

- Every write is recorded under the person's own actor, `via` = `connector: <app>`; `whoami` names them.
- It stops when the person's sign-in is turned off or their email changes (`set_staff_signin`), when the app
  gives its token up, or when a refresh token is used twice (taken as copied).
- For someone with two-step sign-in it must be allowed again every 90 days, with a code; one they allowed before turning
  it on stops until it is allowed again.
- Registering grants nothing. PKCE (S256) is required. An app may only send the person back to `claude.ai`,
  `claude.com` (change with `LEDGER_CONNECTOR_HOSTS`, comma separated) or this machine.
- Access tokens last an hour, refresh tokens 30 days and once each. Only hashes are stored; the upkeep pass
  clears what has run out.
- Agent tokens (above) stay for unattended agents that act as themselves.

### Upkeep

`vercel.json` asks Vercel to call `GET /internal/upkeep` once a day (09:20 UTC) with
`Authorization: Bearer <CRON_SECRET>`. One pass deletes sessions that ran out, used sign-in tokens past their
expiry and old rate limit counters, under an advisory lock so two passes never overlap. Nothing it clears
matters for correctness (an expired session is refused whether or not its row is still there); it is tidying.
The same call then saves finished bank links nobody collected and syncs every active bank feed (each book in its own transaction; does nothing without Plaid keys).
By hand: `python -m ledger upkeep`; bank feeds alone: `python -m ledger feeds sync`.

### What is uploaded

`pyproject.toml` names the entry point (`ledger.web.app:app`) and the packages a host installs.
`requirements-dev.txt` is that list plus the local-only ones (pgserver, pytest, uvicorn).
`.vercelignore` and `vercel.json` keep out the tests, docs, schema files, the command line, the demo builder
and the QuickBooks importer. `tests/test_deploy.py` fails if the lists drift, or if the hosted app starts
importing something that is not shipped.

### Hosting on Vercel and Neon

1. Make a Neon project, turn on Neon Auth, and copy the direct connection string and the Neon Auth URL.
2. From a machine with the repo, with `LEDGER_DATABASE_URL` set in that window only (never in a file):
   `python -m ledger migrate`, then `python -m ledger staff --firm "<firm>" --name "<name>" --email <address>`.
3. Make a Vercel project from the GitHub repo. Set `LEDGER_DATABASE_URL` (sensitive), `LEDGER_NEON_AUTH_URL`,
   `LEDGER_BASE_URL` (the site's https address), `LEDGER_MFA_KEY` (sensitive), `CRON_SECRET` (sensitive, long and random) and, for agents,
   `LEDGER_MCP_HTTP=1`.
4. Add the site's address to Neon Auth's trusted domains, then sign in.

Upgrading a site from before two-step sign-in: run the schema changes, then deploy. People and connectors go on as
before. Set `LEDGER_MFA_KEY` too if anyone connects banks: that needs a code unless the setting is `optional`.
Plaid addresses handed out before the upgrade keep working until they run out, up to seven days.

### Branches and deploys

- GitHub holds the code; Vercel deploys from it. Nobody deploys from a laptop.
- `master` is production. A merge into `master` is the deploy, and needs the maintainer's go-ahead.
- `staging` is the staging site: its own fixed address, its own Neon branch, its own settings (Vercel's
  Preview settings scoped to the `staging` branch), its own Neon Auth trusted domain. Changes are checked there
  before they are merged into `master`.
- Work happens on feature branches merged into `staging`. No per-pull-request previews for now:
  `LEDGER_BASE_URL` is one exact host, so a preview at another address would refuse to start, which is right
  (it must never use production's database).
- Anyone who signed in on production before the staging Neon branch was made needs `staff --reset-link` on
  staging (the branch copies production's links to production's Neon Auth). It copies authenticators too: staging
  has its own `LEDGER_MFA_KEY`, which cannot read them, so whoever has one also needs `staff --reset-mfa` there.

### Schema changes

The deployed app never migrates. Before serving a database request it checks that every filename in
`db.SCHEMA_REQUIRED` appears in `gl.schema_migration`. A later migration can ship before an earlier one.
Extra rows are allowed. The app caches a successful check until the pool closes.

If any required migration is missing, database requests return HTTP 503. From the matching release checkout,
point `LEDGER_DATABASE_URL` at the affected database, run `python -m ledger migrate` and retry. The command
applies only missing files, including earlier ones. A failed readiness check is retried on the next request.

When adding or merging a migration, include its filename in `db.SCHEMA_REQUIRED` in sorted order.
The hosted bundle excludes `schema/`, so `tests/test_deploy.py` compares the full list with the SQL files.

Migrations do not run on deploy: run `python -m ledger migrate` against staging's Neon branch before merging into `staging`, and
against production's before merging into `master`. Schema changes only add (new tables, new columns with
defaults), so the code already live keeps working on the changed database.

## License

Copyright (C) 2026 Neyland Solutions.

RestBooks is free software under the GNU Affero General Public License, version 3 only (see `LICENSE`).
You may use, change and share it. If you change it and let people use it over a network, you must offer
them the source of your changed version under the same license.
