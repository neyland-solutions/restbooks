# RestBooks

A general ledger for accounting firms that keep their clients' books. Its Python package is `ledger`.
Read [README.md](README.md) first.

A firm's own notes (where its copy stands, its hosting, its people) do not belong in this repo. If a
`CLAUDE.local.md` exists beside this file, read it too: it is private to the machine and never committed.

## Accounting rules (do not bend)

- Money is integer cents. A line is signed: positive debit, negative credit.
- Every entry balances and has two lines or more. The database checks it at commit.
- Lines are never updated or deleted. An entry is corrected by voiding it and posting a new one
  (`replace_entry`). Entries are never deleted. One exception: a line's class (a reporting tag) may change in
  place through `reclassify_lines`, with an audit row, outside the closed period and never on a void entry.
- Nothing dated on or before a book's `closed_through` is posted or voided. Reopening needs a reason.
- No closing entries: P&L accounts start each fiscal year at zero and prior years show in Retained
  Earnings, computed in the reports.
- Every write goes through `ledger/commands.py` and leaves an audit row. Nothing else writes tables.
- Every write an agent can call has a dry run.

## Data rules

- No real client data in this repo: no client names, exports, statements or screenshots. Tests use
  made-up data only.
- The local dev database lives outside the repo (`~/restbooks-dev/`) and may hold real books.
- Never print or commit a connection string, password, key or token. Scripts load secrets
  themselves; agents do not read `.env` files.
- Screens follow the accountant's view of common bookkeeping software closely (layout, menus, labels,
  steps) so staff feel at home, but carry no other vendor's logo, product name or artwork.

## Working here

- Branches: `master` is production and a merge into it deploys. `staging` is the staging site. Work
  happens on feature branches merged into `staging`. See README "Branches and deploys".
- Tests: `.venv/Scripts/python.exe -m pytest -q`. They must pass before anything ships.
- Schema changes: add the next numbered file in `schema/`, move `db.SCHEMA_EXPECTED` to it, then
  `python -m ledger migrate`. Only add (tables, columns with defaults): the live code must keep working.
- Separate from any practice management system: a book links to a client there by `pm_client_id`,
  never by a foreign key.
