// Twelve months of profit and loss, and the card that opens on one of its figures: the account's history, who was paid,
// and the largest transactions. Reads only: /reports/profit-loss and /reports/general-ledger, the same as Familiar's.

import { api } from '/static/api.js';
import { h, add, drawer, button, load, fmtDate, go, leafName, money, monthEnd } from '/static/ui.js';
import { showEntry } from '/static/entry.js';
import { addMonths, monthName } from '/static/better/figures.js';
import { columns } from '/static/better/chart.js';
import { delta, hideTip } from '/static/better/shell.js';

export const REVENUE = ['Income', 'Other Income'];
export const COSTS = ['Cost of Goods Sold', 'Expense', 'Other Expense'];

// The 12 months that end with this one. income and costs take in Other Income and Other Expense, as Familiar's Home does.
export async function plYear(month) {
  const p = await api.bget('/reports/profit-loss', { start: `${addMonths(month, -11)}-01`, end: monthEnd(`${month}-01`), by: 'month' });
  const months = p.columns.slice(0, -1);
  const total = (sections) => months.map((_, i) => sections.reduce((sum, s) => sum + p.totals[s][i], 0));
  return { ...p, months, income: total(REVENUE), costs: total(COSTS), net: p.totals['Net Income'].slice(0, -1) };
}

// p: what plYear gave. row: one of its account rows. section: the section it is in.
export function openAccount(p, row, section, month) {
  const revenue = REVENUE.includes(section);
  const sign = revenue ? -1 : 1;              // the ledger is debit positive
  const months = row.cents.slice(0, -1);
  const now = months[months.length - 1];
  const start = `${month}-01`;
  const end = monthEnd(start);
  const detail = h('div');
  const d = drawer({ title: leafName(row.account), subtitle: row.account.includes(':') ? row.account.split(':').slice(0, -1).join(' / ') : section, width: 740, onClose: hideTip,
    body: [h('div', { class: 'b-big' }, money(now)), h('p', { class: 'b-sub' }, `${monthName(month)}  `, delta(now, months[months.length - 2], month, { goodUp: revenue })),
      columns(p.months, [months], [leafName(row.account)], 170), detail],
    footer: [button('Open the register', { onClick: () => go('register', { account: row.account_id, start, end }) }), button('Close', { kind: 'primary', onClick: () => d.close() })] });
  d.el.parentElement.classList.add('b-center');
  load(detail, () => api.bget('/reports/general-ledger', { start, end, account: row.account_id }), (gl) => {
    const rows = gl.length ? gl[0].rows.map((r) => ({ ...r, cents: sign * r.amount_cents })) : [];
    if (!rows.length) { add(detail, h('p', { class: 'b-none' }, `Nothing posted in ${monthName(month)}.`)); return; }
    const who = new Map();
    for (const r of rows) who.set(r.contact || 'No name', (who.get(r.contact || 'No name') || 0) + r.cents);
    const people = [...who].sort((a, b) => Math.abs(b[1]) - Math.abs(a[1]));
    const biggest = [...rows].sort((a, b) => Math.abs(b.cents) - Math.abs(a.cents));
    const more = (n) => (n > 5 ? h('p', { class: 'b-more' }, `and ${n - 5} more in the register`) : null);
    add(detail, h('div', { class: 'b-two' },
      h('div', null, h('h3', null, revenue ? 'Who paid' : 'Who was paid'),
        people.slice(0, 5).map(([name, c]) => h('div', { class: 'b-line' }, h('span', { class: 'b-ell' }, name), h('span', { class: 'b-num' }, money(c)))), more(people.length)),
      h('div', null, h('h3', null, 'Largest transactions'),
        biggest.slice(0, 5).map((r) => h('button', { type: 'button', class: 'b-line', title: 'Open this transaction', onClick: () => showEntry(r.entry_id) },
          h('span', { class: 'muted' }, fmtDate(r.date).slice(0, 5)), h('span', { class: 'b-ell' }, r.memo || r.contact || `Entry ${r.number}`), h('span', { class: 'b-num' }, money(r.cents)))), more(biggest.length))));
  });
}
