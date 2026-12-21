// All transactions: every entry in the book, newest first, with filters kept in the address. Click one to open it
// (Edit and Void are in the drawer).
//
//   #/transactions?start=&end=&kind=&account=&contact=&text=&void=1

import { api } from '/static/api.js';
import { h, add, fill, table, pageHeader, button, input, select, checkbox, dateRange, load, go, setQuery, presetRange, money, badge, accountPicker, leafName as leaf } from '/static/ui.js';
import { showEntry, kindLabel, ENTRIES_CHANGED } from '/static/entry.js';

export const title = 'All transactions';

const LIMIT = 500;

// What an entry posted to, in a few words: "Supplies / Checking", or how many lines when it is split.
function accountsOf(e) {
  if (e.lines.length > 2) return `Split (${e.lines.length} lines)`;
  const debit = e.lines.find((l) => l.amount_cents > 0);
  const credit = e.lines.find((l) => l.amount_cents < 0);
  return [debit, credit].filter(Boolean).map((l) => leaf(l.account)).join(' / ');
}
const nameOf = (e) => e.contact || (e.lines.find((l) => l.contact) || {}).contact || '';
const memoOf = (e) => e.memo || (e.lines.find((l) => l.description) || {}).description || '';

export async function render(el, ctx) {
  const q = ctx.query;
  const [accounts, kinds] = await Promise.all([api.bget('/accounts', { include_inactive: 1 }), api.get(api.bpath('/entry-kinds'))]);
  const fy = ctx.book.fiscal_year_start_month || 1;
  const first = q.start && q.end ? { start: q.start, end: q.end } : presetRange('this_year_to_date', { fyStartMonth: fy });
  const dates = dateRange({ mode: 'range', preset: q.start ? 'custom' : 'this_year_to_date', start: first.start, end: first.end, fyStartMonth: fy });
  const kind = select([['', 'All types'], ...kinds.map((k) => [k, kindLabel(k)])], q.kind || '', { 'aria-label': 'Type' });
  const picker = accountPicker({ accounts, value: q.account || null, placeholder: 'Any account' });
  picker.el.style.minWidth = '240px';
  const contact = input({ placeholder: 'Any name', value: q.contact || '', 'aria-label': 'Name', style: { width: '170px' } });
  const text = input({ type: 'search', placeholder: 'Memo, ref no., description', value: q.text || '', 'aria-label': 'Find', class: 'input toolbar-search' });
  const withVoid = checkbox('Include void', q.void === '1', () => run());
  const holder = h('div');
  const summary = h('div', { class: 'list-summary' });

  const grid = table({
    empty: 'No transaction matches.',
    maxHeight: 'calc(100vh - 330px)',
    sort: null,
    onRowClick: (e) => showEntry(e.id),
    rowClass: (e) => (e.voided_at ? 'txn-void' : null),
    columns: [
      { key: 'txn_date', label: 'Date', type: 'date' },
      { key: 'number', label: 'No.', value: (e) => e.number, render: (e) => `#${e.number}` },
      { key: 'kind', label: 'Type', value: (e) => kindLabel(e.kind) },
      { key: 'doc_number', label: 'Ref no.' },
      { key: 'name', label: 'Name', class: 'wrap', value: nameOf },
      { key: 'memo', label: 'Memo', class: 'wrap', value: memoOf },
      { key: 'accounts', label: 'Accounts', class: 'wrap', value: accountsOf },
      { key: 'total_cents', label: 'Amount', type: 'money' },
      { key: 'status', label: '', sortable: false, value: (e) => (e.voided_at ? 'Void' : ''), render: (e) => (e.voided_at ? badge('Void', 'danger') : null) },
    ],
    footer: (rows) => {
      const live = rows.filter((e) => !e.voided_at);
      return ['', '', '', '', '', '', `Total of ${live.length} posted`, money(live.reduce((s, e) => s + e.total_cents, 0)), ''];
    },
  });

  const filters = () => {
    const v = dates.value();
    return { start: v.start, end: v.end, kind: kind.value || null, account: picker.value, contact: contact.value.trim() || null,
      text: text.value.trim() || null, void: withVoid.box.checked ? '1' : null };
  };

  function run() {
    const f = filters();
    setQuery(f);
    return load(holder, () => api.bget('/entries', { start: f.start, end: f.end, kind: f.kind, account: f.account, contact: f.contact, text: f.text,
      include_void: f.void ? 1 : 0, limit: LIMIT }), (rows) => {
      grid.setRows(rows);
      const voided = rows.filter((e) => e.voided_at).length;
      fill(summary,
        h('span', null, h('strong', null, String(rows.length)), rows.length === 1 ? ' transaction' : ' transactions'),
        voided ? h('span', null, h('strong', null, String(voided)), ' void') : null,
        rows.length >= LIMIT ? h('span', null, badge(`Showing the newest ${LIMIT}. Narrow the dates or filters to see the rest.`, 'warn')) : null);
      holder.append(summary, grid.el);
    });
  }

  for (const box of [contact, text]) box.addEventListener('keydown', (e) => { if (e.key === 'Enter') run(); });
  kind.addEventListener('change', run);
  picker.el.addEventListener('change', run);
  const changed = () => { if (document.contains(holder)) run(); };
  window.addEventListener(ENTRIES_CHANGED, changed);

  const field = (label, control) => h('label', { class: 'inline-field' }, h('span', null, label), control);
  add(el,
    pageHeader({ title: 'All transactions', subtitle: ctx.book.name,
      actions: button('New journal entry', { kind: 'primary', icon: 'plus', onClick: () => go('journal', { new: 1 }) }) }),
    h('div', { class: 'card card-flush' }, h('div', { class: 'card-body' },
      h('div', { class: 'toolbar' }, dates.el, field('Type', kind), field('Account', picker.el), field('Name', contact), field('Find', text),
        button('Show', { kind: 'primary', onClick: run }), withVoid,
        button('Clear filters', { kind: 'link', onClick: () => go('transactions', { reset: Date.now() }) })),
      holder)));
  await run();
  return () => window.removeEventListener(ENTRIES_CHANGED, changed);
}
