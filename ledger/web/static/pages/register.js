// Account register: one account's posted lines, newest first, with the other side of each entry, a running balance
// and a mark on bank and card lines: R in a finished reconciliation, C cleared in the one in progress. Click a line to open the transaction (Edit and Void are there).
// "Add transaction" opens a form with this account filled in: the ones that suit its type (a bank account: expense, check,
// deposit, transfer; a card: expense, credit card credit, pay down credit card), and always a journal entry with the
// account on its first line. Styles for the heading: reconcile.css (.reg-*).

import { api } from '/static/api.js';
import { h, add, fill, table, button, menuButton, icon, input, dateRange, load, href, link, go, setQuery, fyStart, fmtDate, presetRange, moneyCell, money, emptyState, accountPicker, debounce } from '/static/ui.js';
import { showEntry, kindLabel, ENTRIES_CHANGED } from '/static/entry.js';

export const title = 'Register';

// The forms the "Add" menu offers for an account, by its type. Each opens with the account filled in.
function addItems(account, backTo) {
  const t = account.type;
  const kinds = t === 'Bank' ? ['expense', 'check', 'deposit', 'transfer'] : t === 'Credit Card' ? ['expense', 'cc-credit', 'cc-payment']
    : /Income/.test(t) ? ['deposit'] : /Expense|Cost of Goods/.test(t) ? ['expense', 'check'] : ['transfer'];
  const icons = { expense: 'list', check: 'edit', deposit: 'bank', transfer: 'refresh', 'cc-credit': 'card', 'cc-payment': 'card' };
  const names = { 'cc-credit': 'Credit card credit', 'cc-payment': 'Pay down credit card' };
  return [...kinds.map((k) => ({ label: names[k] || kindLabel(k), icon: icons[k], onClick: () => go(k, { new: 1, account: account.id, back: backTo() }) })),
    'divider', { label: 'Journal entry', icon: 'journal', onClick: () => go('journal', { new: 1, account: account.id, back: backTo() }) }];
}

// What the two amount columns are called, by account type (money out or down first, then in or up).
function columnNames(type) {
  if (type === 'Bank') return ['Payment', 'Deposit'];
  if (type === 'Credit Card') return ['Charge', 'Payment'];
  return ['Debit', 'Credit'];
}

export async function render(el, ctx) {
  const [accounts, types] = await Promise.all([api.bget('/accounts', { include_inactive: 1 }), api.accountTypes()]);
  const account = accounts.find((a) => a.id === ctx.query.account) || null;
  const picker = accountPicker({ accounts, value: account ? account.id : null, allowEmpty: false, placeholder: 'Choose an account',
    onChange: (a) => { if (a) go('register', { account: a.id }); } });
  picker.el.style.minWidth = '300px';

  if (!account) {
    add(el, h('a', { class: 'reg-back', href: href('accounts') }, icon('left', 16), ' Back to Chart of accounts'),
      h('div', { class: 'page-header' }, h('div', null, h('h1', null, 'Register'), h('div', { class: 'page-sub' }, ctx.book.name))),
      h('div', { class: 'card' }, h('div', { class: 'card-body' }, emptyState('Choose an account to see its register.', null, picker.el))));
    return undefined;
  }

  const type = types.find((t) => t.name === account.type);
  const sign = type?.normal_sign || 1;
  const fy = ctx.book.fiscal_year_start_month || 1;
  const first = ctx.query.start && ctx.query.end ? { start: ctx.query.start, end: ctx.query.end } : presetRange('this_year_to_date', { fyStartMonth: fy });
  const dates = dateRange({ mode: 'range', preset: ctx.query.start ? 'custom' : 'this_year_to_date', start: first.start, end: first.end, fyStartMonth: fy });
  const search = input({ type: 'search', placeholder: 'Find in this register', class: 'input toolbar-search', 'aria-label': 'Find in this register', value: ctx.query.text || '' });
  const holder = h('div');
  const balance = h('div', { class: 'acct-amount' });
  const summary = h('div', { class: 'list-summary' });
  const [outLabel, inLabel] = columnNames(account.type);
  const money$ = account.type === 'Bank' || account.type === 'Credit Card';
  // a bank account's payments are credits; a card's charges are credits too; everything else reads debit then credit
  const outIsCredit = account.type === 'Bank';
  const isOut = (r) => (account.type === 'Credit Card' ? r.amount_cents < 0 : outIsCredit ? r.amount_cents < 0 : r.amount_cents > 0);
  const outOf = (r) => (r.entry_id && isOut(r) ? Math.abs(r.amount_cents) : null);
  const inOf = (r) => (r.entry_id && !isOut(r) ? Math.abs(r.amount_cents) : null);
  const here = () => { const v = dates.value(); return { account: account.id, start: v.start, end: v.end, text: search.value.trim() || null }; };

  const grid = table({
    empty: 'Nothing posted in this period.',
    maxHeight: 'calc(100vh - 330px)',
    onRowClick: (r) => { if (r.entry_id) showEntry(r.entry_id); },
    rowClass: (r) => (r.entry_id ? null : 'reg-forward'),
    columns: [
      { key: 'date', label: 'Date', type: 'date', sortable: false },
      { key: 'ref', label: 'Ref no. / Type', sortable: false, value: (r) => (r.entry_id ? `${r.doc_number || `#${r.number}`} ${kindLabel(r.kind)}` : ''),
        render: (r) => (r.entry_id ? [h('div', null, r.doc_number || `#${r.number}`), h('div', { class: 'reg-sub' }, kindLabel(r.kind))] : null) },
      { key: 'payee', label: 'Payee', sortable: false, class: 'wrap' },
      { key: 'other', label: 'Account', sortable: false, class: 'wrap', value: (r) => (r.split ? 'Split' : r.other_account || ''),
        render: (r) => (r.split ? h('span', { class: 'reg-split', title: 'This entry is split over several accounts. Open it to see them.' }, 'Split')
          : r.other_account_id ? link(r.other_account, href('register', { account: r.other_account_id }), { title: 'Open this account\'s register' }) : r.other_account || '') },
      { key: 'memo', label: 'Memo', sortable: false, class: 'wrap' },
      { key: 'out', label: outLabel, type: 'money', sortable: false, value: outOf },
      { key: 'in', label: inLabel, type: 'money', sortable: false, value: inOf },
      ...(money$ ? [{ key: 'rec', label: '', sortable: false, align: 'center', width: '34px',
        title: 'R: in a finished reconciliation. C: cleared in the reconciliation in progress.', value: (r) => (r.reconciled ? 'R' : r.cleared ? 'C' : ''),
        render: (r) => (r.reconciled ? h('span', { class: 'reg-mark', title: 'Reconciled: in a finished reconciliation' }, 'R')
          : r.cleared ? h('span', { class: 'reg-mark reg-mark-c', title: 'Cleared in the reconciliation in progress' }, 'C') : null) }] : []),
      { key: 'balance', label: 'Balance', type: 'money', sortable: false, value: (r) => r.balance_cents * sign },
    ],
  });

  function summarize() {
    const shown = grid.visible().filter((r) => r.entry_id);
    const out = shown.reduce((s, r) => s + (outOf(r) || 0), 0);
    const inn = shown.reduce((s, r) => s + (inOf(r) || 0), 0);
    fill(summary,
      h('span', null, h('strong', null, String(shown.length)), shown.length === 1 ? ' line' : ' lines'),
      h('span', null, `${outLabel}s `, h('strong', null, money(out))),
      h('span', null, `${inLabel}s `, h('strong', null, money(inn))),
      money$ ? h('span', null, 'Reconciled ', h('strong', null, String(shown.filter((r) => r.reconciled).length))) : null,
      money$ && shown.some((r) => r.cleared) ? h('span', null, 'Cleared, not yet reconciled ', h('strong', null, String(shown.filter((r) => r.cleared && !r.reconciled).length))) : null);
  }

  function run() {
    const v = dates.value();
    setQuery(here());
    return load(holder, () => api.bget('/register', { account: account.id, start: v.start, end: v.end }), (data) => {
      const rows = [...data.rows].reverse();
      rows.push({ date: data.start, memo: 'Balance brought forward', balance_cents: data.opening_cents, entry_id: null });
      grid.setRows(rows);
      grid.setFilter(search.value);
      const yearStart = fyStart(data.end, fy);
      if ((type?.statement === 'PL' || account.retained_earnings) && data.start < yearStart) {
        holder.append(h('p', { class: 'notes' }, `This balance includes posted transactions across fiscal years. To compare with the trial balance, start on ${fmtDate(yearStart)}.`));
      }
      holder.append(summary, grid.el);
      summarize();
      balance.replaceChildren(moneyCell(data.closing_cents * sign), h('small', null, `balance on ${v.end.slice(5, 7)}/${v.end.slice(8, 10)}/${v.end.slice(0, 4)}`));
    });
  }

  search.addEventListener('input', debounce(() => { grid.setFilter(search.value); summarize(); setQuery(here()); }, 120));
  const changed = () => { if (document.contains(holder)) run(); };
  window.addEventListener(ENTRIES_CHANGED, changed);

  const backTo = () => { const q = here(); return `register?account=${q.account}&start=${q.start}&end=${q.end}`; };
  add(el,
    h('a', { class: 'reg-back', href: href('accounts') }, icon('left', 16), ' Back to Chart of accounts'),
    h('div', { class: 'page-header' },
      h('div', null, h('div', { class: 'reg-title' }, h('h1', null, account.type === 'Bank' ? 'Bank register' : account.type === 'Credit Card' ? 'Credit card register' : 'Register'), picker.el),
        h('div', { class: 'page-sub' }, account.type, account.detail_type ? `, ${account.detail_type}` : '', account.active === false ? ' (inactive)' : '')),
      h('div', { class: 'page-actions' }, h('div', { class: 'reg-end' }, h('div', { class: 'reg-end-label' }, 'ENDING BALANCE'), balance),
        money$ && account.active !== false ? h('a', { class: 'btn btn-default rc-out', href: href('reconcile', { account: account.id }) }, 'Reconcile') : null,
        account.active === false ? button('Add transaction', { disabled: true, title: 'This account is inactive' })
          : menuButton('Add transaction', () => addItems(account, backTo), { kind: 'default', align: 'right', title: 'Enter a transaction with this account filled in' }))),
    h('div', { class: 'card card-flush' }, h('div', { class: 'card-body' },
      h('div', { class: 'toolbar' }, dates.el,
        button('Show', { kind: 'primary', onClick: run }), search, h('span', { class: 'grow' }),
        h('a', { href: href('reports/general-ledger', { account: account.id, start: first.start, end: first.end }),
          onClick: (e) => { const v = dates.value(); e.currentTarget.href = href('reports/general-ledger', { account: account.id, start: v.start, end: v.end }); } },
          'Open in general ledger')),
      holder)));
  await run();
  return () => window.removeEventListener(ENTRIES_CHANGED, changed);
}
