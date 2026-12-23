# ledger/web: the local web client

A browser client for the ledger. It runs on this PC only and does nothing the agent tools cannot do:
every screen action calls the same `ledger` functions that `ledger/server.py` exposes as tools.

## Run it

    set LEDGER_DEV_HOME=%USERPROFILE%\restbooks-demo
    .venv\Scripts\python.exe -m ledger web            (add --port 8765, --open to open the browser)

- A plain run refuses to start unless `LEDGER_DEV_HOME` is set and `LEDGER_DATABASE_URL` is not. To open
  any other data, add `--real`. The top bar shows a Demo or Live chip so it is clear which one is open.
- Writes are recorded as a `staff` actor. Its name comes from `LEDGER_STAFF` (default "Staff").
- Tests: `.venv\Scripts\python.exe -m pytest -q tests/test_web.py tests/test_web_banking.py tests/test_web_recon.py
  tests/test_web_entries.py tests/test_web_firm.py` (they use the throwaway test database).

## Local only

- The server binds 127.0.0.1. Never 0.0.0.0, never a tunnel.
- A request whose Host is not 127.0.0.1 or localhost is refused (stops DNS rebinding).
- Every POST needs the per-process token in `X-Ledger-Token` (the page gets it from `GET /api/session`).
  An Origin header, when sent, must match the Host. `/api/*` refuses cross-site fetches.
- A bank file upload is the one multipart POST. It needs the same token, must say its size, is refused over
  10 MB before it is read, and its temp copy is deleted as soon as it is parsed.
- Pages build the DOM with `h()`. Nothing sets innerHTML, and the Content-Security-Policy allows only this origin.
- No CDN, no web fonts, no build step, no npm. Everything the page loads comes from `static/`.

## Layout

    app.py            create_app(conn, firm, staff), the LocalOnly guard, serve()
    core.py           Site, Call (write for a book's writes, firm_write for firm-level ones), the get/post
                      decorators, JSON and error handling
    api/__init__.py   MODULES: the list of API modules
    api/books.py      session, books, add a client (POST /api/books), the firm client list (GET /api/firm/clients),
                      client home (GET /api/books/{book}/home), dashboard, classes, contacts, audit log, close the books
    api/accounts.py   chart of accounts: list, one, add, update
    api/entries.py    find entries, one entry (with the bank lines decided into it), register, post, void, replace
    api/lists.py      payees and classes: add, update
    api/reports.py    trial balance, P&L, balance sheet, general ledger, 1099, statement package PDF
    api/banking.py    account cards, lines by tab, match candidates, records for Find other matches, upload, post,
                      match (one entry, a group of bank lines, several entries, an adjustment), exclude, undo,
                      recategorize, post all suggested
    api/recon.py      accounts, status, starting point, start, edit statement info, clear and unclear, finish, undo, the kept report
    static/index.html the shell (#rail, #topbar, #body > #page); it links every stylesheet
    static/app.js     router, the dark rail, the ACCOUNTING / REPORTS panel, top bar, client switcher,
                      Create flyout, search. Exports PRODUCT, openClient(), openCreate(), refreshBooks()
    static/api.js     fetch wrapper (token, errors, current book)
    static/ui.js      every shared helper; signatures are listed at the top of the file
    static/entry.js   showEntry(ref): the entry drawer, with Void and Edit, and the warnings for entries that
                      came from Banking or have a bank line matched to them
    static/app.css    the palette (CSS variables, listed at the top of the file), the shell and shared styles,
                      including print
    static/banking.css, reconcile.css, journal.css
                      styles for Banking, Reconcile, and the entry screens (journal, register, transactions)
    static/pages/     one file per screen. Firm level: firm (firm home), clients (client list, Add client),
                      firmsettings (Firm settings: the firm's logo).
                      Client level: home, dashboard (Client overview), banking, reconcile, rules, accounts,
                      register, journal, moneyform, transactions, contacts (payees and classes), reports,
                      report, settings

## Add an API route

1. Write (or open) a module in `api/`. It needs a module-level `routes = []`.
2. Add endpoints with the decorators. Each takes one `Call` and returns plain data:

        from ... import bank
        from ..core import get, post

        routes = []

        @get(routes, "/api/books/{book}/bank/inbox")
        def inbox(c):
            return bank.inbox_summary(c.conn, c.firm_id, c.book_id)

        @post(routes, "/api/books/{book}/bank/lines/{line}/exclude")
        def exclude(c):
            return c.write(bank.exclude_line, c.path["line"], reason=c.need("reason"))

3. A new module also needs one line in `api/__init__.py`: add it to `MODULES`.

The `Call` gives you: `c.conn`, `c.firm_id`, `c.actor_id`, `c.book` (dict), `c.book_id`, `c.path` (path
parts), `c.q` (query string), `c.body` (JSON body), and the readers `c.text(name, default)`,
`c.need(name)`, `c.flag(name, default)`, `c.number(name, default, kind)`, which look in the body first
and then the query string.

Rules:

- No SQL in the web layer. Call `queries`, `reports`, `commands`, `bank`, `recon`, `package`.
- No write the agent tools lack. If the screen needs a new write, add it to `ledger/commands.py` (or
  bank/recon) and to `ledger/server.py` first.
- A firm-level write (Add client) goes through `c.firm_write(fn, *args, **kwargs)`: the same dry run and answer,
  for a command that takes `(conn, firm_id, actor_id, ...)`.
- Every other write goes through `c.write(fn, *args, **kwargs)`. It calls
  `fn(conn, firm_id, book_id, actor_id, *args, via="web", **kwargs)`. `dry_run` is true unless the body
  says false: a dry run does the whole write and rolls it back.
  It returns `{"dry_run": true, "saved": false, "would_return": ...}` or `{"saved": true, "result": ...}`.
- A refused write comes back as 400 `{"error": "..."}`. Raise `CommandError` for a bad request.
- Money is integer cents in every response.

## Add a page

1. Write `static/pages/<name>.js`:

        import { api } from '/static/api.js';
        import { h, pageHeader, load, table, money } from '/static/ui.js';

        export const title = 'Banking';

        export async function render(el, ctx) {      // ctx: {book, session, params, query, path, books}
          el.append(pageHeader({ title: 'Banking' }));
          const body = h('div');
          el.append(body);
          await load(body, () => api.bget('/bank/inbox'), (data) => { /* draw into body */ });
          return () => { /* optional: clean up timers and listeners when the page is left */ };
        }

2. Register it in `static/app.js`: one line in `ROUTES` (`{ path: 'banking/:tab', page: 'banking.js', nav: 'banking' }`),
   and a line in `PANEL_ACCOUNTING` or `PANEL_REPORTS` if it gets a left nav entry. `CREATE_ITEMS` holds the
   Create flyout. A firm-level page (no client open) has `level: 'firm'` on its route; `export const gray = true` in the page gives the
   page the gray background the home pages use.
3. Links are hashes: `href('reports/general-ledger', {account: id})` or `go(path, query)`. `setQuery({...})`
   keeps filters in the address so a page can be reloaded or shared.
4. The open client is browser state (`api.book()`), not part of the address. A link that must open a client
   names it: `href('home', { client: book.id })` works on any client-level route, and `openClient(book, path)`
   does it from code. The router opens that client, remembers it under Recently viewed and drops the parameter.

A page that needs its own stylesheet adds one `<link>` to `static/index.html`. Do not load CSS from a page.
Helpers more than one page needs go in `ui.js` (for example `dollars`, `plural`, `leafName`), not in the page.

## Calling the API from a page

- `api.get(path, query)`, `api.post(path, body)`: any path.
- `api.bget(path, query)`, `api.bpost(path, body)`: under the current book, so `api.bget('/accounts')`.
- `api.accounts({force})`: the chart of accounts, cached. Call `api.changed('accounts')` after a write.
- A failed call throws `ApiError` (`.message`, `.status`). `load()` and `formDrawer()` show it for you.

## Writes on a screen

Use `formDrawer` so every write gets the same two steps, Review (dry run) then Save:

    formDrawer({
      title: 'New account',
      body: form,
      collect: () => ({ name: name.value, type: type.value }),          // throw Error('...') to refuse
      submit: (payload, dryRun) => api.bpost('/accounts', { ...payload, dry_run: dryRun }),
      preview: (answer) => h('div', null, 'Will add ', answer.would_return.name),
      onSaved: (answer) => { api.changed('accounts'); toast('Account added'); redraw(); },
    });

For a one-click write (void, exclude, undo) use `confirmDialog` or `askText` and then post with
`dry_run: false`.

## Bank transactions

- `#/banking?account=<id>&tab=review|done|excluded` (`pages/banking.js`); `&line=<bank line id>` opens one line and
  `&mode=match|cat` says which way. Each row has a Match | Categorize switch; the open row shows the same switch over
  its panel. Rules are not edited here: the screen links to `#/rules` and `#/rules?new=1&account=<id>&line=<id>`.
- `#/banking/match?account=<id>&line=<id>` (`pages/bankmatch.js`, full screen): Find other matches. It lists
  `GET /bank/lines/{line}/records` (`bank.match_records`, the `bank_match_records` tool) and saves with
  `POST /bank/lines/{line}/match` and `ledger_line_ids` (all the ticked records) plus, for a difference,
  `adjustment: {account, amount}`. That is `bank.match_line(also_lines=, adjustment=)`, the `match_bank_line` tool.
  The adjustment posts its own entry (source `bank:<bank line id>:adjust`); undoing the line voids it.
- One bank line matched to several entries keeps the first in `bank_line.line_id` and the rest in
  `bank_line.also_line_ids` (schema 007). `list_lines` returns them as `also_entries`.
- The bank's own balance is one figure everywhere: `bank.bank_balances()` (the newer of the newest bank file's
  closing balance and the last finished reconciliation). Home and the account cards both read it. A card's balances
  are owed-positive in the API and shown negative on screen.
- There is no attachment column: the ledger keeps no attachments yet.

## Entries that Banking made or matched

`GET /entries/{entry}` returns `bank_lines`: the bank lines posted as the entry or matched to it.

- Posted from Banking: the drawer and the journal screen offer Edit and "Undo in Banking" instead of the
  usual Void and Edit. Edit goes to `#/banking?account=<id>&tab=done&line=<bank line id>`, which opens
  that line under Categorized in the Categorize editor, filled in from the entry
  (`GET /bank/lines/{line}/coding`). Review, then Save changes (a reason is needed) calls
  `POST /bank/lines/{line}/recategorize` (`bank.recategorize_line`, the `recategorize_bank_line` tool):
  the entry is voided, the corrected one posted in its place and the bank line pointed at it, in one
  transaction. The screen sends the whole coding, so a payee, class or memo it leaves empty is cleared; the tool
  keeps whatever it is not given. Refused in a closed period, when the entry is cleared in a reconciliation, when
  another bank line is matched to the entry, and for a matched line; the editor then says why and offers Undo.
- Voiding such an entry anywhere else leaves its bank line pointing at a void entry. Banking's Undo
  then releases the line without voiding again.
- Matched in Banking: Void and Edit stay, with a warning to undo the match first.
- The Banking lists mark a decided line whose entry is void.

## Full-screen entry forms

The journal entry screen (`static/pages/journal.js`, `#/journal`) and the money forms (`static/pages/moneyform.js`, at
`#/expense`, `#/check`, `#/deposit`, `#/transfer`, `#/cc-credit` and `#/cc-payment`) share one frame.

- A page that exports `export const fullScreen = true` gets the whole window: `app.js` puts `full-screen` on the
  shell and `journal.css` hides the rail, the menu and the top bar while it is open.
- `static/txnform.js` holds the shared pieces: `frame()` (title bar with the X, scrolling body, footer), `footer()`
  (Cancel, the message, Save, and the split "Save and new" with "Save and close" under its arrow), `saveForm()`,
  and the line grid tools (`grip`, `lineTools`, `dragRows`). Styles: the `.full*`, `.tf-*`, `.btn-out` and
  `.split-btn` rules in `journal.css`.
- Saving: `saveForm()` sends the dry run first; if it passes it saves straight away (no second Review step). A
  correction (`?edit=<id>`, which voids and reposts) asks once before saving. Save stays on the saved entry, Save
  and new clears the form, Save and close goes back.
- X, Cancel and Save and close return to `?back=<hash>` when given, else to the last page that was not a form
  (`cameFrom()` in `entry.js`), else to All transactions.
- The journal entry screen fills Journal no. with the book's next entry number
  (`GET /api/books/{book}/next-entry-number`, `queries.next_entry_number`), and keeps Save off until the lines
  balance ("Out of balance by $x").
- Not there because the backend has nothing behind them: attachments, recurring entries, payment method, print later.

## Expense, Check, Deposit, Transfer and card forms

They are in the Create flyout and in a register's Add menu (`?account=<id>` fills that account in). Tests: `tests/test_forms.py` (the
lines each form builds) and `tests/test_web_forms.py` (the route and the pickers' calls).

- What is typed is not debits and credits. `POST /api/books/{book}/forms/{kind}` (in `api/entries.py`) calls
  `forms.post_transaction` (`ledger/forms.py`), the call the `post_transaction` tool makes: it turns the form into signed
  lines, the bank or card side first, and posts them with `post_entry`. With `replaces` (an entry id or number) and
  `reason` it calls `replace_entry` instead. Dry run first, as every write.
  - expense, check: `account` (paid from: a bank or card account; a check only a bank account), `contact`
    (payee), `lines: [{account, amount, description, class}]`. The account is credited the total and each line
    debited. A negative amount turns that line round.
  - deposit: `account` (a bank account), `lines` as above plus `contact` (received from) on each. The account is
    debited the total and each line credited. One name on every line becomes the entry's name.
  - transfer: `from_account`, `to_account` (two different balance sheet accounts), `amount` above zero.
  - card_credit (Credit card credit, `#/cc-credit`): `account` (a credit card), `contact`, `lines` as an expense.
    The card is debited the total and each line credited. It is stored as an expense on the card with the lines
    turned round (the same thing Banking posts for a refund), so there is no new entry kind; the screen opens an
    expense on a card with a negative total in this form.
  - card_payment (Pay down credit card, `#/cc-payment`): `from_account` (a bank account), `to_account` (a credit
    card), `amount` above zero, optional `contact`. Posted as entry kind `card_payment`.
  - all: `date`, and optionally `doc_number` and `memo`.
- `GET /entries/{entry}` returns `form` (`forms.shape`, also on the `get_entry` tool): the entry in that shape
  (`{kind, account_id, contact, lines}` or `{kind, from_account_id, to_account_id, amount_cents}`, the second also for a card payment), or null when it is
  another kind or does not fit (an expense with a line under another name than its payee, for one).
  `editEntry()` in `entry.js` opens the form named by `form.kind` (`formRoute()`), else the journal entry screen. An entry Banking
  added still goes to Banking.
- A new check takes the next number after the highest check number on the chosen account.

### Adding an account or a payee from a picker

`accountPicker` and the new `contactPicker` (both in `ui.js`, on one shared type-ahead) take `allowAdd`:

    accountPicker({ accounts, allowAdd: true })                       // "+ Add new account" at the top of the list
    accountPicker({ accounts, allowAdd: { types: ['Bank'] } })        // only these types can be added
    accountPicker({ accounts, allowAdd: { type: 'Expense' } })        // any type, this one chosen first
    contactPicker({ contacts, allowAdd: { kind: 'vendor' } })         // "+ Add new payee", Vendor chosen first

- The row opens a small drawer (review, then save) that calls the same `POST /accounts` or `POST /contacts` the
  Chart of accounts and Payees screens call, then chooses the new row. `allowAdd.onAdded(row, list)` is called after.
- Typing a name that is not in the list and pressing Enter or Tab opens the drawer with the name filled in.
- The list handed to the picker is updated in place, so every picker on the page given the same array offers the
  new row. `contactPicker` takes a contact id or a name as its value.
- On: the journal entry screen, the money forms, and Banking (the Categorize editor and its split lines).

## Shell, palette and shared pieces

- Colors are CSS variables in `app.css` (`--rail`, `--green`, `--green-d`, `--link`, `--text`, `--text-2`, `--muted`,
  `--line`, `--line-strong`, `--card`, `--bg`, `--head`, `--hover`, `--sel`, `--ok`, `--warn`, `--danger` and their
  `-soft` forms, `--shadow`, `--radius`). Use them; do not write a hex color in a page's stylesheet. The older names
  (`--brand`, `--accent`, `--row-hover`, `--nav-*`) are kept as aliases of the new ones.
- Page frames: `.page-pad` (the usual padding), `.page-narrow` (a centered 1500px block, as on the home pages),
  `.hcard` (a home card), `.pill`, `.fchip` (filter chip), `.tiles` and `.tile`.
- `popover(anchor, content, {place, class, label})` in `ui.js` is the anchored menu the Create flyout, the client
  switcher and the avatar menu use: it closes on Escape, on a click outside and on leaving the page.
- `svg()`, `greeting()`, `monthLabel()` and `closedLabel()` are in `ui.js` too.
- Firm level (`#/firm`, `#/clients`) reads `GET /api/firm/clients` (`queries.firm_clients`, the `firm_clients` tool).
  Client home reads `GET /api/books/{book}/home` (`queries.client_home`, the `client_home` tool). Add client posts
  `POST /api/books` (`commands.create_book`, the `add_book` tool).
- The corner mark at the top of the rail is the firm's logo, or the firm's first letter when it has none.
  `GET /api/session` gives `logo` (a version, or null); the image is `GET /api/firm/logo?v=<version>`. Firm settings
  (`#/firm-settings`, in the avatar menu) sets it with `POST /api/firm/logo` (`{data}`: base64 or a data: URL) and
  takes it away with `POST /api/firm/logo/remove` (`commands.set_firm_logo` and `remove_firm_logo`, the tools of the
  same names; `firm_logo` reads it). PNG, JPEG, GIF or WebP, 512 KB at most, the type read from the bytes. No SVG.

## Look and wording

- Match QuickBooks Online (accountant view) closely where the firm uses it: layout, menus, labels and steps, so
  staff feel at home. Only the features the firm uses. Reference screenshots of real books never come into the repo.
- No Intuit logo, product name or artwork, in the page or in the code. The name on screen is RestBooks (`PRODUCT` in
  `app.js`).
- Short, plain text. No em dashes.
- Money: `money(cents)` gives `$1,234.56` and `-$1,234.56`.
