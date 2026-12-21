// Reconcile: agree a bank or card account to its statement.
//
//   #/reconcile                 choose an account, give the statement's figures, start (or resume)
//   #/reconcile/<account id>    the reconciliation in progress: tick what the statement shows, finish at zero
//   #/reconcile/done?id=<id>    the reconciliation just finished
//   #/reconcile/history         History by account: every reconciliation of one account (?account=, ?period=)
//   #/reconcile/summary         every bank and card account of this client: reconciled through, in progress
//   #/reconcile/report/<id>     a finished reconciliation's kept report (print it, or undo the latest)
//
// Every action calls /api/books/<book>/recon/..., which calls ledger/recon.py as the agent tools do.
// Amounts are signed as the statement shows them: + money in, - money out. Balances are the account's own way
// round (a card's balance is what is owed).

import { api } from '/static/api.js';
import { h, add, fill, button, link, badge, field, input, select, dateInput, pageHeader, money, parseMoney, dollars, plural, leafName, moneyCell, fmtDate, fmtDateTime,
  today, monthEnd, addDays, parseISO, href, go, route, setQuery, table, formDrawer, confirmDialog, askText, toast, menu, menuButton, icon, spinner,
  errorBox, emptyState, load, debounce, accountPicker } from '/static/ui.js';
import { showEntry, kindLabel } from '/static/entry.js';

export const title = 'Reconcile';

const MONEY_TYPES = ['Bank', 'Credit Card'];
const EXPENSE_TYPES = ['Expense', 'Other Expense', 'Cost of Goods Sold'];
const INCOME_TYPES = ['Income', 'Other Income'];
const isCard = (account) => !!account && account.type === 'Credit Card';
const longDate = (iso) => parseISO(iso).toLocaleDateString('en-US', { month: 'long', day: 'numeric', year: 'numeric' });
const accountLabel = (a) => `${a.number ? `${a.number} ` : ''}${a.name}`;
const refOf = (x) => x.doc_number || `#${x.entry_number}`;
const newestFirst = (x, y) => (x.statement_date < y.statement_date ? 1 : x.statement_date > y.statement_date ? -1 : 0);

// What money out and money in are called on each kind of account.
function words(account) {
  return isCard(account)
    ? { out: 'Charges', in: 'Payments', outOne: 'charge', outMany: 'charges', inOne: 'payment', inMany: 'payments', balance: 'Balance owed' }
    : { out: 'Payments', in: 'Deposits', outOne: 'payment', outMany: 'payments', inOne: 'deposit', inMany: 'deposits', balance: 'Balance' };
}

async function moneyAccounts() {
  return (await api.accounts()).filter((a) => MONEY_TYPES.includes(a.type));
}

export async function render(el, ctx) {
  if (ctx.params.id) return reportPage(el, ctx);
  if (ctx.params.account === 'history') return historyPage(el, ctx);
  if (ctx.params.account === 'summary') return summaryPage(el, ctx);
  if (ctx.params.account === 'done') return donePage(el, ctx);
  if (ctx.params.account) return workPage(el, ctx);
  return startPage(el, ctx);
}

// ---------------------------------------------------------------- what the pages share

const STATUS_BADGE = { open: ['In progress', 'warn'], finished: ['Finished', 'ok'], undone: ['Undone', 'neutral'] };
const statusBadge = (s) => badge(...(STATUS_BADGE[s] || [s, 'neutral']));

function crumb(ctx, ...parts) {
  return h('nav', { class: 'rc-crumb', 'aria-label': 'Where this page is' }, link(ctx.book.name, href('home')),
    parts.map((p) => [h('span', { class: 'rc-crumb-sep', 'aria-hidden': 'true' }, '›'), typeof p === 'string' ? h('span', null, p) : p]));
}

// The links every Reconcile page carries on the right of its heading. `last` is the page's own button.
function headLinks(account, last) {
  return h('div', { class: 'page-actions' },
    h('a', { class: 'rc-tlink', href: href('accounts') }, 'Chart of accounts'),
    account ? h('a', { class: 'rc-tlink', href: href('register', { account: account.id }) }, 'Register') : null,
    h('a', { class: 'btn btn-default rc-out', href: href('reconcile/summary') }, 'Summary'), last);
}

function accountSelect(accounts, value, onChange) {
  const groups = [['Bank', 'Bank accounts'], ['Credit Card', 'Credit cards']]
    .map(([type, group]) => ({ group, options: accounts.filter((a) => a.type === type).map((a) => [a.id, accountLabel(a)]) }))
    .filter((g) => g.options.length);
  const pick = select(groups, value, { 'aria-label': 'Account', class: 'input' });
  pick.addEventListener('change', () => onChange(pick.value));
  return pick;
}

function noAccounts(el, ctx) {
  add(el, crumb(ctx, 'Reconcile'), pageHeader({ title: 'Reconcile' }),
    h('div', { class: 'card' }, emptyState('This book has no bank or card accounts.', 'Add one in the chart of accounts, then come back.',
      button('Open the chart of accounts', { kind: 'primary', onClick: () => go('accounts') }))));
}

// ---------------------------------------------------------------- start: choose an account, the statement's figures

async function startPage(el, ctx) {
  const chart = await api.accounts();
  const accounts = chart.filter((a) => MONEY_TYPES.includes(a.type));
  if (!accounts.length) return noAccounts(el, ctx);
  let picked = accounts.find((a) => a.id === ctx.query.account) || accounts[0];
  let all = [];
  const links = h('div');
  const lastNote = h('div', { class: 'field-hint' });
  const form = h('div');
  const pick = accountSelect(accounts, picked.id, (id) => { picked = accounts.find((a) => a.id === id); draw(); });
  const rowsFor = (a) => all.filter((r) => r.account_id === a.id);
  const guess = (types, pattern) => { const a = chart.find((x) => types.includes(x.type) && pattern.test(x.name)); return a ? a.id : null; };

  function drawForm() {
    const a = picked;
    const w = words(a);
    const rows = rowsFor(a);
    const open = rows.find((r) => r.status === 'open');
    const last = rows.filter((r) => r.status === 'finished').sort(newestFirst)[0] || null;
    fill(links, headLinks(a, h('a', { class: 'btn btn-default rc-out', href: href('reconcile/history', { account: a.id }) }, 'History by account')));
    fill(lastNote, last ? ['Last reconciled through ', h('b', null, fmtDate(last.statement_date)), ', ending balance ', money(last.ending_cents), '. ',
      link('View report', href(`reconcile/report/${last.id}`))] : 'Never reconciled',
    open ? ' · A reconciliation is in progress for this account' : null);
    const ro = (label, value) => h('div', { class: 'field rc-w-amt' }, h('div', { class: 'field-label' }, label), h('div', { class: 'rc-ro' }, value));

    if (open) {
      fill(form,
        h('h2', { class: 'rc-h2' }, 'A reconciliation is in progress'),
        h('div', { class: 'rc-row' }, ro('Beginning balance', money(open.opening_cents)),
          ro(isCard(a) ? 'Statement ending balance owed' : 'Statement ending balance', money(open.ending_cents)),
          ro('Statement ending date', fmtDate(open.statement_date)), ro('Lines cleared so far', String(open.cleared_lines))),
        h('p', { class: 'muted' }, 'Change the statement date or balance with Edit info on the next screen.'),
        h('div', { class: 'rc-go' }, button('Resume reconciling', { kind: 'primary', onClick: () => go(`reconcile/${a.id}`) })));
      return;
    }

    const firstOfMonth = `${today().slice(0, 8)}01`;
    const date = dateInput(last ? monthEnd(addDays(last.statement_date, 1)) : addDays(firstOfMonth, -1), { 'aria-label': 'Statement ending date' });
    const ending = input({ class: 'input al-right', placeholder: '0.00', inputmode: 'decimal' });
    const opening = last ? null : input({ class: 'input al-right', value: '0.00', inputmode: 'decimal' });
    const svcDate = dateInput('');
    const svc = input({ class: 'input al-right', placeholder: '0.00', inputmode: 'decimal' });
    const svcAcct = accountPicker({ accounts: chart, value: guess(EXPENSE_TYPES, /bank (charges|fees|service)|service charge/i), placeholder: 'Account',
      filter: (x) => EXPENSE_TYPES.includes(x.type) });
    const intDate = dateInput('');
    const int = input({ class: 'input al-right', placeholder: '0.00', inputmode: 'decimal' });
    const intAcct = accountPicker({ accounts: chart, value: guess(INCOME_TYPES, /interest (earned|income)/i), placeholder: 'Account',
      filter: (x) => INCOME_TYPES.includes(x.type) });
    const note = h('div', { class: 'field-error rc-err', role: 'alert' });
    const startBtn = button('Start reconciling', { kind: 'primary', onClick: () => start() });

    // One optional amount with its account and date: null when left empty.
    function extra(name, amountBox, picker, dateBox, label) {
      if (!amountBox.value.trim()) return null;
      const cents = parseMoney(amountBox.value);
      if (cents === null || cents <= 0) { amountBox.focus(); throw new Error(`${label}: give an amount above zero, or leave it empty.`); }
      if (!picker.value) { picker.focus(); throw new Error(`${label}: choose the account it posts to.`); }
      return { [name]: dollars(cents), [`${name === 'interest_earned' ? 'interest' : name}_account`]: picker.value,
        [`${name === 'interest_earned' ? 'interest' : name}_date`]: dateBox.value || '' };
    }

    async function start() {
      note.textContent = '';
      let body;
      try {
        const end = parseMoney(ending.value);
        const op = last ? null : parseMoney(opening.value);
        if (end === null) { ending.focus(); throw new Error('Give the ending balance from the statement.'); }
        if (!date.value) { date.focus(); throw new Error('Give the statement ending date.'); }
        if (!last && op === null) { opening.focus(); throw new Error('Give the beginning balance from the statement (0.00 for a new account).'); }
        body = { account: a.id, statement_date: date.value, ending_balance: dollars(end), opening_balance: last ? '' : dollars(op),
          ...(extra('service_charge', svc, svcAcct, svcDate, isCard(a) ? 'Finance charge' : 'Service charge') || {}),
          ...(extra('interest_earned', int, intAcct, intDate, 'Interest earned') || {}) };
      } catch (e) {
        note.textContent = e.message;
        return;
      }
      startBtn.disabled = true;
      try {
        if (body.service_charge || body.interest_earned) {
          // these post entries: show what will post before anything is saved
          const would = (await api.bpost('/recon/start', { ...body, dry_run: true })).would_return;
          const lines = would.posted.map((p) => `${p.what === 'interest' ? 'Interest earned' : isCard(a) ? 'Finance charge' : 'Service charge'} ${money(p.amount_cents)} on ${fmtDate(p.date)} to ${p.account}`);
          const yes = await confirmDialog({ title: `Post ${plural(lines.length, 'entry', 'entries')} and start?`, confirmLabel: 'Post and start',
            message: `${lines.join('; ')}. ${lines.length === 1 ? 'It is' : 'They are'} posted to ${leafName(a)} and cleared in this reconciliation.` });
          if (!yes) return;
        }
        await api.bpost('/recon/start', { ...body, dry_run: false });
        go(`reconcile/${a.id}`);
      } catch (e) {
        note.textContent = e.message;
      } finally {
        startBtn.disabled = false;
      }
    }
    const onEnter = (e) => { if (e.key === 'Enter') { e.preventDefault(); start(); } };
    [date, ending, opening, svc, int].filter(Boolean).forEach((x) => x.addEventListener('keydown', onEnter));
    const w$ = (cls, node) => { node.classList.add(cls); return node; };

    fill(form,
      h('h2', { class: 'rc-h2' }, 'Add the following information', h('span', { class: 'req' }, '*')),
      h('div', { class: 'rc-row' },
        last ? ro('Beginning balance', money(last.ending_cents))
          : w$('rc-w-amt', field('Beginning balance', opening, { hint: 'From the first statement. 0.00 for a new account.' })),
        w$('rc-w-amt', field(isCard(a) ? 'Statement ending balance owed' : 'Statement ending balance', ending)),
        w$('rc-w-date', field('Statement ending date', date))),
      h('h2', { class: 'rc-h2' }, isCard(a) ? 'Enter the finance charge or interest earned, if necessary' : 'Enter the service charge or interest earned, if necessary'),
      h('div', { class: 'rc-row' }, w$('rc-w-date', field('Date', svcDate)), w$('rc-w-amt', field(isCard(a) ? 'Finance charge' : 'Service charge', svc)),
        w$('rc-w-acct', field('Expense account', svcAcct.el))),
      h('div', { class: 'rc-row' }, w$('rc-w-date', field('Date', intDate)), w$('rc-w-amt', field('Interest earned', int)),
        w$('rc-w-acct', field('Income account', intAcct.el))),
      h('div', { class: 'field-hint' }, 'Each amount entered posts one entry when reconciling starts, dated the statement ending date unless a date is given, and is cleared in this reconciliation.'),
      note,
      h('div', { class: 'rc-go' }, startBtn),
      last ? null : h('div', { class: 'rec-baseline' },
        h('div', null, h('strong', null, 'History brought in from another system? '),
          `Set a starting point instead: everything on ${leafName(a)} up to a date counts as already reconciled, except what was still outstanding then.`),
        button('Set starting point', { onClick: () => baselineDrawer(a, w, () => reload()) })));
  }

  function draw() {
    setQuery({ account: picked.id });
    drawForm();
  }
  async function reload() {
    fill(form, spinner());
    try {
      all = await api.bget('/recon');
      draw();
    } catch (e) {
      fill(form, errorBox(e, reload));
    }
  }

  add(el, crumb(ctx, 'Reconcile'),
    h('div', { class: 'page-header' }, h('h1', null, 'Reconcile'), links),
    h('h2', { class: 'rc-h2 rc-h2-first' }, 'Which account do you want to reconcile?'),
    h('div', { class: 'field rc-w-sel' }, h('div', { class: 'field-label' }, 'Account'), pick, lastNote),
    form);
  await reload();
  return undefined;
}

// ---------------------------------------------------------------- the reconciliation just finished

async function donePage(el, ctx) {
  const holder = h('div');
  add(el, holder);
  await load(holder, () => api.bget(`/recon/report/${encodeURIComponent(ctx.query.id || '')}`), (rep) => {
    const name = leafName({ name: rep.account || '' }) || 'the account';
    add(holder, crumb(ctx, link('Reconcile', href('reconcile', { account: rep.account_id })), name),
      h('div', { class: 'rc-success' },
        h('div', { class: 'rc-success-big' }, icon('check', 34)),
        h('h1', null, 'Success!'),
        h('p', null, 'You reconciled ', h('b', null, name), ' through ', h('b', null, fmtDate(rep.statement_date)), '.', h('br'),
          `Ending balance ${money(rep.ending_cents)}, ${plural((rep.cleared || []).length, 'transaction')} cleared, difference ${money(0)}.`),
        h('div', { class: 'rc-success-go' },
          h('a', { class: 'btn btn-primary', href: href(`reconcile/report/${rep.reconciliation_id}`) }, 'View report'),
          h('a', { class: 'btn btn-default rc-out', href: href('reconcile', { account: rep.account_id }) }, 'Done')),
        h('p', null, link('History by account', href('reconcile/history', { account: rep.account_id })))));
  });
}

// ---------------------------------------------------------------- History by account

const PERIODS = [
  ['365', 'Since 365 days ago', () => [addDays(today(), -365), '9999']],
  ['90', 'Since 90 days ago', () => [addDays(today(), -90), '9999']],
  ['year', 'This year', () => [`${today().slice(0, 4)}-01-01`, `${today().slice(0, 4)}-12-31`]],
  ['last', 'Last year', () => [`${Number(today().slice(0, 4)) - 1}-01-01`, `${Number(today().slice(0, 4)) - 1}-12-31`]],
  ['all', 'All dates', () => ['0000', '9999']],
];

async function historyPage(el, ctx) {
  const accounts = await moneyAccounts();
  if (!accounts.length) return noAccounts(el, ctx);
  let picked = accounts.find((a) => a.id === ctx.query.account) || accounts[0];
  let period = PERIODS.some((p) => p[0] === ctx.query.period) ? ctx.query.period : '365';
  let all = [];
  const links = h('div');
  const tbody = h('tbody');
  const note = h('div', { class: 'muted small rc-hist-note' });
  const pick = accountSelect(accounts, picked.id, (id) => { picked = accounts.find((a) => a.id === id); draw(); });
  const periodPick = select(PERIODS.map(([k, label]) => [k, label]), period, { 'aria-label': 'Report period' });
  periodPick.addEventListener('change', () => { period = periodPick.value; draw(); });

  function draw() {
    setQuery({ account: picked.id, period: period === '365' ? null : period });
    fill(links, headLinks(picked, h('a', { class: 'btn btn-default rc-out', href: href('reconcile', { account: picked.id }) }, 'Reconcile')));
    const mine = all.filter((r) => r.account_id === picked.id).sort(newestFirst);
    const [from, to] = PERIODS.find((p) => p[0] === period)[2]();
    const rows = mine.filter((r) => r.status === 'open' || (r.statement_date >= from && r.statement_date <= to));
    const latest = mine.find((r) => r.status === 'finished');
    const hasOpen = mine.some((r) => r.status === 'open');
    let year = '';
    tbody.replaceChildren(...rows.flatMap((r) => {
      const y = r.statement_date.slice(0, 4);
      const head = y === year ? [] : [h('tr', { class: 'rc-yr' }, h('td', { colspan: 5 }, y))];
      year = y;
      const report = href(`reconcile/report/${r.id}`);
      const more = h('button', { type: 'button', 'aria-haspopup': 'menu', 'aria-label': `More for ${fmtDate(r.statement_date)}` }, icon('down', 16));
      more.addEventListener('click', () => menu(more, [
        { label: 'View report', href: report },
        { label: 'Print', href: href(`reconcile/report/${r.id}`, { print: 1 }) },
        { label: 'Undo', disabled: !(latest && latest.id === r.id) || hasOpen, href: href(`reconcile/report/${r.id}`, { undo: 1 }),
          hint: latest && latest.id === r.id ? (hasOpen ? 'finish or close the one in progress first' : null) : 'only the latest' },
      ], { align: 'right' }));
      return [...head, h('tr', null,
        h('td', null, fmtDate(r.statement_date), r.kind === 'baseline' ? h('span', { class: 'muted small' }, '  starting point') : null),
        h('td', null, r.finished_at ? fmtDate(String(r.finished_at).slice(0, 10)) : ''),
        h('td', { class: 'al-right' }, moneyCell(r.ending_cents)),
        h('td', null, statusBadge(r.status), r.status === 'undone' && r.undo_reason ? h('span', { class: 'muted rec-reason' }, ` ${r.undo_reason}`) : null),
        h('td', { class: 'al-right' }, r.status === 'open' ? h('span', { class: 'split-link' }, link('Resume', href(`reconcile/${picked.id}`)))
          : h('span', { class: 'split-link' }, link('View report', report), more)))];
    }));
    if (!rows.length) {
      tbody.append(h('tr', { class: 'empty-row' }, h('td', { colspan: 5 }, mine.length ? 'No reconciliations in this period.' : 'This account has not been reconciled yet.')));
    }
    note.textContent = mine.length > rows.length ? `${plural(mine.length - rows.length, 'older reconciliation')} not shown: choose All dates to see every one.` : '';
  }

  add(el, crumb(ctx, link('Reconcile', href('reconcile')), 'History by account'),
    h('div', { class: 'page-header' },
      h('div', { class: 'rc-title' }, h('h1', null, 'Reconcile'), h('span', { class: 'rc-vbar', 'aria-hidden': 'true' }), h('span', { class: 'rc-title-sub' }, 'History by account')), links),
    h('div', { class: 'rc-row rc-hist-filters' },
      h('div', { class: 'field rc-w-hacct' }, h('div', { class: 'field-label' }, 'Account'), pick),
      h('div', { class: 'field rc-w-period' }, h('div', { class: 'field-label' }, 'Report period'), periodPick)),
    h('div', { class: 'table-wrap rc-hist-wrap' }, h('table', { class: 'tbl rc-hist' },
      h('thead', null, h('tr', null, h('th', { scope: 'col' }, 'Statement ending date'), h('th', { scope: 'col' }, 'Reconciled on'),
        h('th', { scope: 'col', class: 'al-right' }, 'Ending balance'), h('th', { scope: 'col' }, 'Status'), h('th', { scope: 'col', class: 'al-right rc-act' }, 'Action'))),
      tbody)),
    note);
  fill(tbody, h('tr', null, h('td', { colspan: 5 }, spinner())));
  try {
    all = await api.bget('/recon');
    draw();
  } catch (e) {
    fill(tbody, h('tr', null, h('td', { colspan: 5 }, errorBox(e))));
  }
  return undefined;
}

// ---------------------------------------------------------------- Summary: every bank and card account of this client

async function summaryPage(el, ctx) {
  const holder = h('div');
  add(el, crumb(ctx, link('Reconcile', href('reconcile')), 'Summary'),
    h('div', { class: 'page-header' },
      h('div', { class: 'rc-title' }, h('h1', null, 'Reconcile'), h('span', { class: 'rc-vbar', 'aria-hidden': 'true' }), h('span', { class: 'rc-title-sub' }, 'Summary')),
      h('div', { class: 'page-actions' }, h('a', { class: 'rc-tlink', href: href('accounts') }, 'Chart of accounts'),
        h('a', { class: 'btn btn-default rc-out', href: href('reconcile') }, 'Reconcile'))),
    holder);
  await load(holder, async () => ({ accounts: await moneyAccounts(), all: await api.bget('/recon') }), ({ accounts, all }) => {
    const rows = accounts.map((a) => {
      const mine = all.filter((r) => r.account_id === a.id).sort(newestFirst);
      return { ...a, last: mine.find((r) => r.status === 'finished') || null, open: mine.find((r) => r.status === 'open') || null,
        books_cents: isCard(a) ? -a.balance_cents : a.balance_cents };
    });
    add(holder, table({
      rows, rowKey: 'id', empty: 'This book has no bank or card accounts.', maxHeight: 'none',
      columns: [
        { key: 'name', label: 'Account', value: (a) => accountLabel(a), render: (a) => [a.number ? h('span', { class: 'acct-no' }, a.number) : null, a.name] },
        { key: 'type', label: 'Type' },
        { key: 'through', label: 'Reconciled through', value: (a) => (a.last ? a.last.statement_date : ''),
          render: (a) => (a.last ? link(fmtDate(a.last.statement_date), href(`reconcile/report/${a.last.id}`), { title: 'Open the kept report' }) : h('span', { class: 'muted' }, 'Never reconciled')) },
        { key: 'ending', label: 'Statement ending balance', type: 'money', value: (a) => (a.last ? a.last.ending_cents : null) },
        { key: 'books_cents', label: 'Books balance', type: 'money', title: 'In the books as of today' },
        { key: 'open', label: 'In progress', value: (a) => (a.open ? a.open.statement_date : ''),
          render: (a) => (a.open ? [badge('In progress', 'warn'), ` statement ending ${fmtDate(a.open.statement_date)}`] : '') },
        { key: 'do', label: 'Action', sortable: false, align: 'right', render: (a) => h('span', { class: 'rc-acts' },
          link(a.open ? 'Resume' : 'Reconcile', a.open ? href(`reconcile/${a.id}`) : href('reconcile', { account: a.id })),
          link('History', href('reconcile/history', { account: a.id }))) },
      ],
    }).el);
  });
}

// The first reconciliation of an account whose history was imported: a date, the statement balance on it, and what
// was still outstanding then.
function baselineDrawer(account, w, onSaved) {
  const firstOfMonth = `${today().slice(0, 8)}01`;
  const asOf = dateInput(addDays(firstOfMonth, -1));
  const balance = input({ class: 'input al-right', placeholder: '0.00', inputmode: 'decimal' });
  const filter = input({ type: 'search', placeholder: 'Filter by date, ref no., name or amount', 'aria-label': 'Filter the lines' });
  const list = h('div', { class: 'rec-pick' });
  const tally = h('div', { class: 'muted rec-pick-tally' });
  const picked = new Map();   // line id -> amount
  let lines = [];
  let seq = 0;

  function drawTally() {
    const total = [...picked.values()].reduce((s, v) => s + v, 0);
    tally.textContent = picked.size ? `${plural(picked.size, 'item')} marked outstanding, ${money(total)} in all.` : 'Nothing marked outstanding.';
  }
  function drawList() {
    const text = filter.value.trim().toLowerCase();
    const shown = lines.filter((l) => !text || text.split(/\s+/).every((word) => l.hay.includes(word)));
    if (!lines.length) { fill(list, h('div', { class: 'rec-pick-empty muted' }, `No lines on ${leafName(account)} on or before that date.`)); return; }
    fill(list, shown.length ? shown.map((l) => {
      const box = h('input', { type: 'checkbox', checked: picked.has(l.line_id), onChange: () => {
        if (box.checked) picked.set(l.line_id, l.amount_cents); else picked.delete(l.line_id);
        drawTally();
      } });
      return h('label', { class: 'rec-pick-row' }, box, h('span', { class: 'rec-pick-date' }, fmtDate(l.date)), h('span', { class: 'rec-pick-ref muted' }, l.ref),
        h('span', { class: 'rec-pick-what' }, l.what), moneyCell(l.amount_cents));
    }) : h('div', { class: 'rec-pick-empty muted' }, 'Nothing matches the filter.'));
  }
  async function loadLines() {
    const mine = ++seq;
    if (!asOf.value) return;
    fill(list, spinner());
    try {
      const entries = await api.bget('/entries', { account: account.id, end: asOf.value, limit: 500 });
      if (mine !== seq) return;
      lines = entries.flatMap((e) => e.lines.filter((l) => l.account_id === account.id).map((l) => {
        const what = [l.contact || e.contact, l.description || e.memo].filter(Boolean).join(', ') || kindLabel(e.kind);
        const ref = e.doc_number || `#${e.number}`;
        return { line_id: l.line_id, date: e.txn_date, ref, what, amount_cents: l.amount_cents,
          hay: `${e.txn_date} ${fmtDate(e.txn_date)} ${ref} ${what} ${money(l.amount_cents)} ${dollars(l.amount_cents)}`.toLowerCase() };
      }));
      const known = new Set(lines.map((l) => l.line_id));
      for (const id of [...picked.keys()]) if (!known.has(id)) picked.delete(id);
      drawList();
      drawTally();
    } catch (e) {
      if (mine === seq) fill(list, errorBox(e, loadLines));
    }
  }
  asOf.addEventListener('change', loadLines);
  filter.addEventListener('input', debounce(drawList, 120));
  filter.addEventListener('keydown', (e) => { if (e.key === 'Enter') e.preventDefault(); });   // Enter here is not Review

  formDrawer({
    title: 'Set starting point',
    subtitle: accountLabel(account),
    width: 680,
    body: [
      h('p', { class: 'muted rec-lead' }, 'Use the last statement that was reconciled before this book came here. Everything on the account up to its date counts as reconciled, except what you mark as still outstanding.'),
      h('div', { class: 'field-row' },
        field('As of (statement date)', asOf, { required: true }),
        field(isCard(account) ? 'Balance owed on that date' : 'Statement balance on that date', balance, { required: true })),
      h('div', { class: 'field' },
        h('div', { class: 'field-label' }, 'Still outstanding on that date'),
        h('div', { class: 'field-hint' }, `Tick what the bank had not yet paid or received. ${w.out} and ${w.in.toLowerCase()} the bank feed shows clearing later are found on their own.`),
        filter, list, tally),
    ],
    saveLabel: 'Save starting point',
    collect() {
      const bal = parseMoney(balance.value);
      if (!asOf.value) throw new Error('Give the statement date.');
      if (bal === null) throw new Error('Give the statement balance on that date.');
      return { account: account.id, as_of: asOf.value, balance: dollars(bal), outstanding_line_ids: [...picked.keys()] };
    },
    submit: (payload, dryRun) => api.bpost('/recon/baseline', { ...payload, dry_run: dryRun }),
    preview: (answer) => {
      const r = answer.would_return;
      return h('div', null,
        h('div', null, `${plural(r.cleared_lines, 'line')} through ${fmtDate(r.as_of)} will count as reconciled, at a balance of ${money(r.balance_cents)}.`),
        r.outstanding.length ? [h('div', { class: 'rec-preview-head' }, `${plural(r.outstanding.length, 'item')} stay outstanding:`),
          h('ul', { class: 'change-list' }, r.outstanding.map((o) => h('li', null, `${fmtDate(o.date)} ${refOf(o)} ${o.contact || o.description || ''} ${money(o.amount_cents)}`)))]
          : h('div', null, 'Nothing stays outstanding.'));
    },
    onSaved: () => { toast('Starting point saved.'); onSaved(); },
  });
  loadLines();
  drawTally();
}

// ---------------------------------------------------------------- the reconciliation in progress

async function workPage(el, ctx) {
  const accounts = await moneyAccounts();
  const account = accounts.find((a) => a.id === ctx.params.account);
  const back = () => go('reconcile', { account: ctx.params.account });
  if (!account) {
    add(el, pageHeader({ title: 'Reconcile' }), h('div', { class: 'card' }, emptyState('That is not a bank or card account in this book.', null,
      button('Back to Reconcile', { kind: 'primary', onClick: () => go('reconcile') }))));
    return null;
  }
  const w = words(account);
  const f = isCard(account) ? -1 : 1;
  const holder = h('div');
  add(el, holder);

  let st = null;              // the server's status, as last read
  let rows = [];              // every line that can be ticked: {..item, cleared}
  let byId = new Map();
  let tab = ['out', 'in', 'all'].includes(ctx.query.tab) ? ctx.query.tab : 'all';
  let show = 'all';           // all | uncleared | cleared
  let text = '';
  let order = { key: 'date', dir: 1 };
  let shown = [];
  let pending = 0;            // clears sent and not yet answered
  let queue = Promise.resolve();
  let busy = false;           // finishing or discarding
  let alive = true;

  // ---- the pieces that are repainted in place
  const tiles = { ending: h('strong'), cleared: h('strong'), diff: h('strong'), opening: h('strong'), out: h('strong'), in: h('strong'),
    outCount: h('span'), inCount: h('span') };
  const diffBox = h('div', { class: 'rb-diff', role: 'status', 'aria-live': 'polite' }, tiles.diff, h('span', null, 'Difference'));
  const dateEl = h('b');
  const saving = h('span', { class: 'rec-saving muted', 'aria-live': 'polite' });
  const finishBtn = button('Finish now', { kind: 'primary', onClick: () => finish() });
  const hintsEl = h('div', { class: 'rec-hints' });
  const tabsEl = h('div', { class: 'rc-seg', role: 'tablist', 'aria-label': 'Lines' });
  const countEl = h('span', { class: 'muted small' });
  const tickBtn = (label) => h('button', { type: 'button', class: 'rc-tick', role: 'checkbox', 'aria-checked': 'false', tabindex: -1, 'aria-label': label, title: label }, icon('check', 14));
  const allTick = tickBtn('Clear or unclear every line shown');
  allTick.tabIndex = 0;
  const tbody = h('tbody');
  const search = input({ type: 'search', placeholder: 'Find by date, ref no., payee, memo or amount', 'aria-label': 'Find lines' });
  const showPick = select([['all', 'Cleared and not cleared'], ['uncleared', 'Not cleared only'], ['cleared', 'Cleared only']], show, { 'aria-label': 'Show', class: 'input rc-show' });

  const COLUMNS = [
    { key: 'date', label: 'Date', width: '100px', value: (r) => r.date },
    { key: 'kind', label: 'Type', width: '10%', value: (r) => kindLabel(r.kind) },
    { key: 'ref', label: 'Ref no.', width: '80px', value: (r) => refOf(r) },
    { key: 'account', label: 'Account', width: '15%', value: (r) => r.account || '' },
    { key: 'contact', label: 'Payee', width: '16%', value: (r) => r.contact || '' },
    { key: 'description', label: 'Memo', value: (r) => r.description || '' },
    { key: 'out', label: isCard(account) ? 'Charge' : 'Payment', width: '116px', right: true, value: (r) => (r.amount_cents < 0 ? -r.amount_cents : null) },
    { key: 'in', label: isCard(account) ? 'Payment' : 'Deposit', width: '116px', right: true, value: (r) => (r.amount_cents > 0 ? r.amount_cents : null) },
  ];
  const heads = COLUMNS.map((c) => {
    const th = h('th', { class: `sortable${c.right ? ' al-right' : ''}`, scope: 'col', tabindex: 0, style: c.width ? { width: c.width } : null }, h('span', null, c.label));
    const flip = () => { order = { key: c.key, dir: order.key === c.key ? -order.dir : 1 }; drawRows(); };
    th.addEventListener('click', flip);
    th.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); flip(); } });
    return th;
  });
  const grid = h('table', { class: 'tbl rec-tbl' },
    h('thead', null, h('tr', null, heads, h('th', { class: 'rec-check', scope: 'col' }, allTick))), tbody);

  // ---- numbers
  function totals() {
    let inC = 0; let outC = 0; let inN = 0; let outN = 0;
    for (const r of rows) {
      if (!r.cleared) continue;
      if (r.amount_cents > 0) { inC += r.amount_cents; inN += 1; } else { outC += r.amount_cents; outN += 1; }
    }
    const cleared = st.opening_cents + f * (inC + outC);
    return { inC, outC, inN, outN, cleared, diff: st.ending_cents - cleared };
  }

  function paintSummary() {
    const t = totals();
    dateEl.textContent = fmtDate(st.statement_date);
    tiles.ending.textContent = money(st.ending_cents);
    tiles.cleared.textContent = money(t.cleared);
    tiles.opening.textContent = money(st.opening_cents);
    tiles.out.textContent = money(-t.outC);
    tiles.in.textContent = money(t.inC);
    tiles.outCount.textContent = plural(t.outN, w.outOne, w.outMany);
    tiles.inCount.textContent = plural(t.inN, w.inOne, w.inMany);
    tiles.diff.textContent = `${t.diff === 0 ? '✓ ' : ''}${money(t.diff)}`;
    diffBox.classList.toggle('zero', t.diff === 0);
    diffBox.title = t.diff === 0 ? 'Balanced. Ready to finish.' : `The statement is ${money(Math.abs(t.diff))} ${t.diff > 0 ? 'more' : 'less'} than what is cleared.`;
    finishBtn.disabled = busy || pending > 0 || t.diff !== 0;
    finishBtn.title = t.diff === 0 ? 'Freeze this reconciliation and keep its report' : 'The difference must be $0.00 first';
    saving.textContent = pending ? 'Saving' : 'All changes saved';
    countEl.textContent = `${plural(rows.filter((r) => !r.cleared).length, 'line')} not cleared`;
    fill(tabsEl, [['out', w.out], ['in', w.in], ['all', 'All']].map(([key, label]) => h('button', { type: 'button', role: 'tab',
      'aria-selected': String(tab === key), onClick: () => { tab = key; setQuery({ ...route().query, tab: tab === 'all' ? null : tab }); paintSummary(); drawRows(); } }, label)));
  }

  function paintHints() {
    const list = (st.hints || []).map((text_) => h('li', null, text_, /inbox/i.test(text_) && st.bank_lines_in_inbox ? [' ', link('Open Banking', href('banking'))] : null));
    const more = st.uncleared_count + (st.cleared_in.count + st.cleared_out.count) > rows.length
      ? h('li', null, `Only the first ${rows.length} lines are listed here.`) : null;
    fill(hintsEl, list.length || more ? h('div', { class: 'banner rec-hint-box' }, icon('alert', 18), h('ul', null, list, more)) : null);
  }

  // ---- rows
  function matches(r) {
    if (tab === 'out' && r.amount_cents >= 0) return false;
    if (tab === 'in' && r.amount_cents <= 0) return false;
    if (show === 'cleared' && !r.cleared) return false;
    if (show === 'uncleared' && r.cleared) return false;
    return !text || text.split(/\s+/).every((word) => r.hay.includes(word));
  }

  function paintRow(tr, r) {
    tr.classList.toggle('is-cleared', r.cleared);
    tr.setAttribute('aria-selected', String(r.cleared));
    const tick = tr.querySelector('.rc-tick');
    tick.classList.toggle('on', r.cleared);
    tick.setAttribute('aria-checked', String(r.cleared));
    tick.title = r.cleared ? 'Cleared. Click to unclear.' : 'Not cleared. Click to clear.';
  }

  function paintAllTick() {
    const on = shown.filter((r) => r.cleared).length;
    const every = shown.length > 0 && on === shown.length;
    allTick.classList.toggle('on', every);
    allTick.classList.toggle('some', on > 0 && !every);
    allTick.setAttribute('aria-checked', every ? 'true' : on > 0 ? 'mixed' : 'false');
    allTick.disabled = !shown.length;
  }

  function drawRows(focusId) {
    const col = COLUMNS.find((c) => c.key === order.key) || COLUMNS[0];
    shown = rows.filter(matches).map((r, i) => [r, i]).sort(([a, i], [b, j]) => {
      const x = col.value(a); const y = col.value(b);
      const blankX = x === null || x === ''; const blankY = y === null || y === '';
      if (blankX || blankY) return blankX === blankY ? i - j : blankX ? 1 : -1;
      const c = typeof x === 'number' ? x - y : String(x).localeCompare(String(y), 'en', { numeric: true, sensitivity: 'base' });
      return c ? c * order.dir : i - j;
    }).map(([r]) => r);
    heads.forEach((th, i) => {
      const on = COLUMNS[i].key === order.key;
      th.classList.toggle('sorted-asc', on && order.dir > 0);
      th.classList.toggle('sorted-desc', on && order.dir < 0);
      th.setAttribute('aria-sort', on ? (order.dir > 0 ? 'ascending' : 'descending') : 'none');
    });
    const keep = focusId || (tbody.contains(document.activeElement) ? document.activeElement.closest('tr').dataset.id : null);
    tbody.replaceChildren(...shown.map((r, i) => {
      const tr = h('tr', { dataset: { id: r.line_id }, tabindex: i === 0 ? 0 : -1 },
        h('td', null, fmtDate(r.date)),
        h('td', { title: kindLabel(r.kind) }, kindLabel(r.kind)),
        h('td', null, h('button', { type: 'button', class: 'btn btn-link', tabindex: -1, title: 'Open this transaction', onClick: () => showEntry(r.entry_number) }, refOf(r))),
        h('td', { title: r.account || '' }, r.account ? leafName({ name: r.account }) : ''),
        h('td', { title: r.contact || '' }, r.contact || ''),
        h('td', { title: r.description || '' }, r.description || ''),
        h('td', { class: 'al-right' }, r.amount_cents < 0 ? h('span', { class: 'money' }, money(-r.amount_cents, { dollar: false })) : null),
        h('td', { class: 'al-right' }, r.amount_cents > 0 ? h('span', { class: 'money' }, money(r.amount_cents, { dollar: false })) : null),
        h('td', { class: 'rec-check' }, r.bank_cleared ? h('span', { class: 'rc-feed', title: 'Cleared by the bank feed' }, icon('bank', 15)) : null,
          tickBtn(`Cleared: ${fmtDate(r.date)} ${refOf(r)} ${money(r.amount_cents)}`)));
      paintRow(tr, r);
      return tr;
    }));
    if (!shown.length) {
      tbody.append(h('tr', { class: 'empty-row' }, h('td', { colspan: COLUMNS.length + 1 },
        rows.length ? 'No lines match.' : `Nothing on ${leafName(account)} is waiting to be cleared by ${fmtDate(st.statement_date)}.`)));
    }
    paintAllTick();
    if (keep) focusRow(tbody.querySelector(`tr[data-id="${keep}"]`), false);
  }

  function focusRow(tr, scroll = true) {
    if (!tr || !tr.dataset.id) return;
    for (const other of tbody.querySelectorAll('tr[tabindex="0"]')) other.tabIndex = -1;
    tr.tabIndex = 0;
    tr.focus({ preventScroll: !scroll });
    if (scroll) tr.scrollIntoView({ block: 'nearest' });
  }

  // ---- clearing
  function setCleared(ids, cleared) {
    const changed = ids.filter((id) => byId.has(id) && byId.get(id).cleared !== cleared);
    if (!changed.length || busy) return;
    for (const id of changed) {
      byId.get(id).cleared = cleared;
      const tr = tbody.querySelector(`tr[data-id="${id}"]`);
      if (tr) paintRow(tr, byId.get(id));
    }
    pending += 1;
    paintSummary();
    paintAllTick();
    queue = queue.then(() => api.bpost('/recon/clear', { account: account.id, line_ids: changed, cleared, dry_run: false })).then((answer) => {
      pending -= 1;
      if (!alive) return null;
      paintSummary();
      if (pending === 0 && answer.result.difference_cents !== totals().diff) return refresh(true);   // someone else changed it: take the server's word
      if (pending === 0) refreshSoon();
      return null;
    }).catch((e) => {
      pending -= 1;
      if (!alive) return null;
      toast(e.message, { kind: 'error' });
      return refresh(true);
    });
  }
  const toggle = (id) => { const r = byId.get(id); if (r) setCleared([id], !r.cleared); };

  tbody.addEventListener('click', (e) => {
    const tr = e.target.closest('tr[data-id]');
    if (!tr || e.target.closest('a, button:not(.rc-tick)')) return;
    focusRow(tr, false);
    toggle(tr.dataset.id);
  });
  tbody.addEventListener('keydown', (e) => {
    const tr = e.target.closest('tr[data-id]');
    if (!tr || e.target.closest('button:not(.rc-tick), a')) return;
    const list = [...tbody.querySelectorAll('tr[data-id]')];
    const at = list.indexOf(tr);
    const move = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: list.length - 1, PageDown: at + 10, PageUp: at - 10 }[e.key];
    if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); toggle(tr.dataset.id); }
    else if (move !== undefined) { e.preventDefault(); focusRow(list[Math.max(0, Math.min(list.length - 1, move))]); }
  });
  allTick.addEventListener('click', () => {
    const on = !(shown.length > 0 && shown.every((r) => r.cleared));
    setCleared(shown.filter((r) => r.cleared !== on).map((r) => r.line_id), on);
  });
  search.addEventListener('input', debounce(() => { text = search.value.trim().toLowerCase(); drawRows(); }, 120));
  showPick.addEventListener('change', () => { show = showPick.value; drawRows(); });

  // ---- reading the server's status
  function take(status) {
    st = status;
    const item = (x, cleared) => ({ ...x, cleared,
      hay: `${x.date} ${fmtDate(x.date)} ${refOf(x)} #${x.entry_number} ${kindLabel(x.kind)} ${x.account || ''} ${x.contact || ''} ${x.description || ''} ${money(x.amount_cents)} ${dollars(Math.abs(x.amount_cents))}`.toLowerCase() });
    rows = [...status.cleared.map((x) => item(x, true)), ...status.uncleared.map((x) => item(x, false))]
      .sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : a.entry_number - b.entry_number));
    byId = new Map(rows.map((r) => [r.line_id, r]));
  }
  async function refresh(redraw) {
    const status = await api.bget('/recon/status', { account: account.id });
    if (!alive || pending) return;
    const same = !redraw && status.cleared.length + status.uncleared.length === rows.length
      && status.cleared.every((x) => byId.has(x.line_id) && byId.get(x.line_id).cleared)
      && status.uncleared.every((x) => byId.has(x.line_id) && !byId.get(x.line_id).cleared);
    if (same) st = status; else take(status);
    paintSummary();
    paintHints();
    if (!same) drawRows();
  }
  const refreshSoon = debounce(() => { if (alive && !pending) refresh(false).catch(() => {}); }, 500);

  // ---- finishing, and leaving
  async function finish() {
    if (busy) return;
    busy = true;
    paintSummary();
    try {
      await queue;
      const would = (await api.bpost('/recon/finish', { account: account.id, dry_run: true })).would_return;
      const left = would.outstanding_count
        ? `${plural(would.outstanding_count, 'line')} dated by then ${would.outstanding_count === 1 ? 'stays' : 'stay'} uncleared (${money(would.outstanding_total_cents)}) and will show on the report.`
        : 'Nothing dated by then is left uncleared.';
      const yes = await confirmDialog({ title: 'Finish this reconciliation?', confirmLabel: 'Finish now',
        message: `${leafName(account)} will be reconciled through ${fmtDate(would.statement_date)} at ${money(would.ending_cents)}. ${left} A finished reconciliation is frozen; undoing it needs a reason.` });
      if (!yes) return;
      const done = (await api.bpost('/recon/finish', { account: account.id, dry_run: false })).result;
      go('reconcile/done', { id: done.reconciliation_id });
    } catch (e) {
      toast(e.message, { kind: 'error' });
      refresh(true).catch(() => {});
    } finally {
      busy = false;
      if (alive) paintSummary();
    }
  }
  // The statement date or ending balance was typed wrong: change it and keep what is ticked.
  async function editInfo() {
    if (busy) return;
    let history;
    try {
      await queue;   // ticks still on their way land first
      history = await api.bget('/recon', { account: account.id });
    } catch (e) {
      toast(e.message, { kind: 'error' });
      return;
    }
    if (!alive) return;
    const firstEver = !history.some((r) => r.status === 'finished');   // only then is the beginning balance the person's to give
    const was = { date: st.statement_date, ending: st.ending_cents, opening: st.opening_cents, diff: totals().diff };
    const date = dateInput(was.date);
    const ending = input({ class: 'input al-right', value: dollars(was.ending), inputmode: 'decimal' });
    const opening = input({ class: 'input al-right', value: firstEver ? dollars(was.opening) : money(was.opening), inputmode: 'decimal', disabled: !firstEver });
    formDrawer({
      title: 'Edit statement info',
      subtitle: accountLabel(account),
      body: [
        h('p', { class: 'muted rec-lead' }, 'Correct what was typed from the statement. The lines you have cleared stay cleared.'),
        field('Beginning balance', opening, { hint: firstEver ? 'From the first statement. 0.00 for a new account.' : 'The last reconciliation\'s ending balance.' }),
        field('Statement ending date', date, { required: true }),
        field(isCard(account) ? 'Ending balance owed' : 'Ending balance', ending, { required: true, hint: isCard(account) ? 'What the statement says is owed.' : null }),
        h('p', { class: 'muted small' }, 'A service charge or interest left out at the start: enter it as an expense or a deposit on this account, then clear it here.'),
      ],
      saveLabel: 'Save changes',
      collect() {
        const end = parseMoney(ending.value);
        const op = firstEver ? parseMoney(opening.value) : was.opening;
        if (!date.value) throw new Error('Give the statement ending date.');
        if (end === null) throw new Error('Give the ending balance from the statement.');
        if (op === null) throw new Error('Give the beginning balance from the statement (0.00 for a new account).');
        const payload = { account: account.id };
        if (date.value !== was.date) payload.statement_date = date.value;
        if (end !== was.ending) payload.ending_balance = dollars(end);
        if (op !== was.opening) payload.opening_balance = dollars(op);
        if (Object.keys(payload).length === 1) throw new Error('Nothing has changed.');
        return payload;
      },
      submit: (payload, dryRun) => api.bpost('/recon/edit', { ...payload, dry_run: dryRun }),
      preview: (answer) => {
        const r = answer.would_return;
        const lines = [
          `Statement ending ${fmtDate(r.statement_date)}, ending balance ${money(r.ending_cents)}${r.opening_cents !== was.opening ? `, beginning balance ${money(r.opening_cents)}` : ''}.`,
          r.difference_cents === 0 ? `The difference will be ${money(0)} (now ${money(was.diff)}): ready to finish.`
            : `The difference will be ${money(r.difference_cents)} (now ${money(was.diff)}).`,
          r.lines_uncleared ? `${plural(r.lines_uncleared, 'cleared line')} will go back to not cleared: ${r.lines_uncleared === 1 ? 'it does' : 'they do'} not fall on a statement ending ${fmtDate(r.statement_date)}.` : null,
          r.auto_cleared ? `${plural(r.auto_cleared, 'line')} the bank feed shows by ${fmtDate(r.statement_date)} will be cleared.` : null,
          !r.lines_uncleared && !r.auto_cleared ? 'Every line cleared so far stays cleared, and no others are added.' : null,
        ];
        return h('ul', { class: 'change-list' }, lines.filter(Boolean).map((x) => h('li', null, x)));
      },
      onSaved: () => {
        toast('Statement info updated.');
        refresh(true).catch((e) => toast(e.message, { kind: 'error' }));
      },
    });
    date.focus();
  }

  async function saveLater() {
    await queue;
    toast('Saved. Pick it up again any time.', { kind: 'info' });
    back();
  }
  async function discard() {
    const reason = await askText({ title: 'Close without saving?', confirmLabel: 'Close without saving', danger: true,
      message: 'Every line cleared here goes back to not cleared. Nothing in the books changes. The attempt stays in the history, marked undone.' });
    if (!reason) return;
    try {
      await queue;
      await api.bpost('/recon/undo', { account: account.id, reason, dry_run: false });
      toast('Reconciliation closed. Nothing was kept.', { kind: 'info' });
      back();
    } catch (e) {
      toast(e.message, { kind: 'error' });
    }
  }

  fill(holder, spinner());
  let first;
  try {
    first = await api.bget('/recon/status', { account: account.id });
  } catch (e) {
    // nothing in progress on this account (it was finished or discarded elsewhere), or the call failed
    if (e.status === 400 && /no reconciliation in progress/i.test(e.message)) {
      fill(holder, pageHeader({ title: `Reconcile ${leafName(account)}` }), h('div', { class: 'card' },
        emptyState('No reconciliation is in progress on this account.', 'Start one from the Reconcile page.', button('Back to Reconcile', { kind: 'primary', onClick: back }))));
    } else {
      fill(holder, errorBox(e, () => { el.replaceChildren(); workPage(el, ctx); }));
    }
    return null;
  }
  {
    take(first);
    fill(holder);
    const cell = (amount, label) => h('div', { class: 'rb-cell' }, amount, typeof label === 'string' ? h('span', null, label) : label);
    const op = (sign) => h('span', { class: 'rb-op', 'aria-hidden': 'true' }, sign);
    add(holder,
      h('div', { class: 'rec-top' },
        crumb(ctx, link('Reconcile', href('reconcile', { account: account.id })), leafName(account)),
        h('div', { class: 'page-header rec-head' },
          h('div', null, h('h1', null, 'Reconcile ', h('span', { class: 'rc-h1-name' }, leafName(account))),
            h('div', { class: 'page-sub' }, 'Statement ending date: ', dateEl, account.number ? `, account ${account.number}` : null)),
          h('div', { class: 'page-actions' }, saving,
            h('button', { type: 'button', class: 'link-btn', title: 'Change the statement date or ending balance', onClick: () => editInfo() }, 'Edit info'),
            menuButton('Save for later', [
              { label: 'Save for later', hint: 'keep what is cleared', onClick: saveLater },
              { label: 'Close without saving', hint: 'every line goes back to not cleared', onClick: discard },
            ], { kind: 'default', align: 'right' }),
            finishBtn)),
        h('div', { class: 'rband' },
          h('div', { class: 'rb-main' },
            h('div', { class: 'rb-top' }, cell(tiles.ending, isCard(account) ? 'Statement ending balance owed' : 'Statement ending balance'), op('−'), cell(tiles.cleared, 'Cleared balance')),
            h('div', { class: 'rb-sub' }, cell(tiles.opening, 'Beginning balance'),
              isCard(account) ? [op('+'), cell(tiles.out, tiles.outCount), op('−'), cell(tiles.in, tiles.inCount)]
                : [op('−'), cell(tiles.out, tiles.outCount), op('+'), cell(tiles.in, tiles.inCount)])),
          op('='),
          diffBox)),
      hintsEl,
      h('div', { class: 'rc-tabrow' },
        h('div', { class: 'rc-tools' }, h('div', { class: 'searchbox rc-search' }, search, icon('search', 16)), countEl,
          h('span', { class: 'muted small' }, h('span', { class: 'rc-feed' }, icon('bank', 14)), ' cleared by the bank feed'), showPick),
        tabsEl),
      h('div', { class: 'table-wrap rec-wrap' }, grid),
      h('div', { class: 'rec-keys muted' }, 'Click a line to clear it. Keyboard: Up and Down move, Space clears or unclears.'));
    paintSummary();
    paintHints();
    drawRows();
    const top = tbody.querySelector('tr[data-id]');
    if (top) focusRow(top, false);
  }
  return () => { alive = false; };
}

// ---------------------------------------------------------------- the kept report

function itemsTable(items, { empty, total }) {
  const sum = items.reduce((s, x) => s + x.amount_cents, 0);
  return h('table', { class: 'rpt rec-rpt' },
    h('thead', null, h('tr', null, ['Date', 'Type', 'Ref no.', 'Payee', 'Memo'].map((x) => h('th', { scope: 'col' }, x)), h('th', { class: 'al-right', scope: 'col' }, 'Amount'))),
    h('tbody', null,
      items.length ? items.map((x) => h('tr', { class: 'r-line', title: 'Open this transaction', onClick: () => showEntry(x.entry_number) },
        h('td', null, fmtDate(x.date)), h('td', null, kindLabel(x.kind)), h('td', null, refOf(x)), h('td', null, x.contact || ''),
        h('td', { class: 'wrap' }, x.description || ''), h('td', { class: 'al-right' }, moneyCell(x.amount_cents))))
        : h('tr', null, h('td', { colspan: 6, class: 'muted' }, empty)),
      items.length ? h('tr', { class: 'r-total' }, h('td', { colspan: 5 }, `${total} (${items.length})`), h('td', { class: 'al-right' }, moneyCell(sum))) : null));
}

async function reportPage(el, ctx) {
  const holder = h('div');
  add(el, holder);
  const draw = () => load(holder, async () => {
    const rep = await api.bget(`/recon/report/${encodeURIComponent(ctx.params.id)}`);
    const [accounts, history] = await Promise.all([moneyAccounts(), api.bget('/recon', { account: rep.account_id })]);
    return { rep, account: accounts.find((a) => a.id === rep.account_id) || { id: rep.account_id, name: rep.account, type: 'Bank' }, history };
  }, ({ rep, account, history }) => {
    const w = words(account);
    const baseline = rep.kind === 'baseline';
    const date = baseline ? rep.as_of : rep.statement_date;
    const open = history.find((r) => r.status === 'open');
    const latest = history.filter((r) => r.status === 'finished').sort((x, y) => (x.statement_date < y.statement_date ? 1 : -1))[0];
    const isLatest = rep.status === 'finished' && latest && latest.id === rep.reconciliation_id;

    async function undo() {
      const reason = await askText({ title: 'Undo this reconciliation?', confirmLabel: 'Continue', danger: true,
        message: `Its lines go back to not cleared and ${leafName(account)} is no longer reconciled through ${fmtDate(date)}. This report is kept, marked undone.` });
      if (!reason) return;
      try {
        const would = (await api.bpost('/recon/undo', { account: account.id, reason, dry_run: true })).would_return;
        if (would.reconciliation_id !== rep.reconciliation_id) throw new Error('This is no longer the latest reconciliation of the account. Reload the page.');
        const yes = await confirmDialog({ title: 'Undo it now?', confirmLabel: 'Undo reconciliation', danger: true,
          message: `${plural(would.lines_uncleared, 'line')} will go back to not cleared. Reason: ${reason}` });
        if (!yes) return;
        await api.bpost('/recon/undo', { account: account.id, reason, dry_run: false });
        toast('Reconciliation undone.', { kind: 'info' });
        draw();
      } catch (e) {
        toast(e.message, { kind: 'error' });
      }
    }

    const row = (label, cents, cls) => h('tr', { class: cls || 'r-row' }, h('td', { class: 'label' }, label), h('td', { class: 'al-right' }, cents === null ? '' : moneyCell(cents)));
    let summary;
    const sections = [];
    if (baseline) {
      summary = h('table', { class: 'rpt rec-sum' }, h('tbody', null,
        row(`${isCard(account) ? 'Balance owed' : 'Statement balance'} on ${fmtDate(date)}`, rep.balance_cents, 'r-strong'),
        h('tr', { class: 'r-row' }, h('td', { class: 'label' }, 'Lines counted as reconciled before this book'), h('td', { class: 'al-right' }, String(rep.cleared_lines))),
        row(`Outstanding on that date (${rep.outstanding.length})`, rep.outstanding.reduce((s, x) => s + x.amount_cents, 0))));
      sections.push(h('h3', { class: 'sheet-section' }, `Outstanding on ${fmtDate(date)}`),
        itemsTable(rep.outstanding, { empty: 'Nothing was outstanding.', total: 'Total outstanding' }));
    } else {
      const f = isCard(account) ? -1 : 1;
      const out = (list) => list.filter((x) => x.amount_cents < 0);
      const in_ = (list) => list.filter((x) => x.amount_cents > 0);
      summary = h('table', { class: 'rpt rec-sum' }, h('tbody', null,
        row('Beginning balance', rep.opening_cents),
        row(`${w.out} cleared (${rep.cleared_out.count})`, f * rep.cleared_out.total_cents),
        row(`${w.in} cleared (${rep.cleared_in.count})`, f * rep.cleared_in.total_cents),
        row(`Statement ending balance, ${fmtDate(date)}`, rep.ending_cents, 'r-strong'),
        row(`Not cleared as of ${fmtDate(date)} (${rep.outstanding.length})`, rep.outstanding_total_cents),
        rep.cleared_dated_after_cents ? row(`Cleared on this statement but dated after ${fmtDate(date)}`, -rep.cleared_dated_after_cents) : null,
        row(`Balance in the books as of ${fmtDate(date)}`, Number(rep.book_balance_cents), 'r-grand')));
      sections.push(
        h('h3', { class: 'sheet-section' }, `${w.out} cleared`), itemsTable(out(rep.cleared), { empty: 'None.', total: `Total ${w.out.toLowerCase()} cleared` }),
        h('h3', { class: 'sheet-section' }, `${w.in} cleared`), itemsTable(in_(rep.cleared), { empty: 'None.', total: `Total ${w.in.toLowerCase()} cleared` }),
        h('h3', { class: 'sheet-section' }, `Not cleared as of ${fmtDate(date)}: ${w.out.toLowerCase()}`),
        itemsTable(out(rep.outstanding), { empty: 'None.', total: `Total ${w.out.toLowerCase()} not cleared` }),
        h('h3', { class: 'sheet-section' }, `Not cleared as of ${fmtDate(date)}: ${w.in.toLowerCase()}`),
        itemsTable(in_(rep.outstanding), { empty: 'None.', total: `Total ${w.in.toLowerCase()} not cleared` }));
    }

    add(holder,
      h('div', { class: 'report-bar' },
        button('Back to History by account', { kind: 'ghost', icon: 'left', onClick: () => go('reconcile/history', { account: account.id, period: 'all' }) }),
        h('span', { class: 'grow' }),
        isLatest ? button('Undo reconciliation', { kind: 'default', disabled: !!open, onClick: undo,
          title: open ? 'Finish or discard the reconciliation in progress on this account first' : 'Only the latest reconciliation of an account can be undone' }) : null,
        button('Print', { kind: 'primary', icon: 'print', onClick: () => window.print() })),
      h('div', { class: 'sheet rec-sheet' },
        h('div', { class: 'sheet-head' },
          h('div', { class: 'sheet-book' }, ctx.book.name),
          h('div', { class: 'sheet-title' }, baseline ? 'Reconciliation starting point' : 'Reconciliation report'),
          h('div', { class: 'sheet-range' }, `${accountLabel(account)}, ${baseline ? 'as of' : 'statement ending'} ${longDate(date)}`)),
        rep.status === 'undone' ? h('div', { class: 'banner banner-danger' }, h('div', null,
          h('strong', null, `Undone${rep.undone_at ? ` ${fmtDateTime(rep.undone_at)}` : ''}${rep.undone_by ? ` by ${rep.undone_by}` : ''}. `), rep.undo_reason || '',
          ' This report is kept as it was; its lines are no longer cleared by it.')) : null,
        h('h3', { class: 'sheet-section' }, 'Summary'),
        summary,
        baseline ? null : h('div', { class: `rec-ties ${rep.ties_to_books ? 'rec-ties-ok' : 'rec-ties-warn'}` }, icon(rep.ties_to_books ? 'check' : 'alert', 16),
          rep.ties_to_books ? 'The balance in the books, less what has not cleared, equals the statement.'
            : 'The balance in the books, less what has not cleared, does not equal the statement: some earlier activity on this account was never reconciled.'),
        sections,
        h('div', { class: 'sheet-foot' },
          rep.finished_at ? `${baseline ? 'Set' : 'Finished'} by ${rep.finished_by || 'someone'} on ${fmtDateTime(rep.finished_at)}. ` : null,
          'Kept as it stood when finished. Amounts: + money in, - money out.')));
    // History by account's Print and Undo land here with ?print=1 or ?undo=1: do it once, then drop the flag
    const { print: doPrint, undo: doUndo } = route().query;
    if (doPrint || doUndo) {
      setQuery({});
      if (doPrint) setTimeout(() => window.print(), 50);
      else if (isLatest && !open) undo();
    }
  });
  await draw();
}
