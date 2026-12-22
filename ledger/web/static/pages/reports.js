// Reports landing page: the list of reports. Each opens pages/report.js at #/reports/<key>.

import { h, add, pageHeader, href } from '/static/ui.js';

export const title = 'Reports';

export const REPORT_LIST = [
  { group: 'Financial statements', items: [
    { key: 'profit-loss', title: 'Profit and loss', text: 'Income, cost of goods sold and expenses for a period. Total, by month or by class.' },
    { key: 'balance-sheet', title: 'Balance sheet', text: 'Assets, liabilities and equity as of a date.' },
    { key: 'trial-balance', title: 'Trial balance', text: 'Debit and credit balance of every account as of a date.' },
  ] },
  { group: 'Providers', items: [
    { key: 'provider-summary', title: 'Provider summary', text: 'Collections, expenses and contribution per provider (class), with shared overhead in its own column.' },
  ] },
  { group: 'Detail', items: [
    { key: 'general-ledger', title: 'General ledger', text: 'Every posted line in a period by account, with opening, running and closing balances.' },
  ] },
  { group: 'Year end', items: [
    { key: '1099', title: '1099 vendors', text: 'Who to file for, who to review and payments with no name, for a calendar year.' },
  ] },
  { group: 'For the client', items: [
    { key: 'statement-package', title: 'Statement package (PDF)', text: 'Cover, balance sheet and profit and loss for a month and the year to date, ready to send.' },
  ] },
];

export async function render(el, ctx) {
  add(el, pageHeader({ title: 'Reports', subtitle: ctx.book.name }),
    REPORT_LIST.map((g) => [
      h('div', { class: 'report-group' }, g.group),
      h('div', { class: 'report-list' }, g.items.map((r) => h('a', { class: 'card report-tile', href: href(`reports/${r.key}`) }, h('h2', null, r.title), h('p', null, r.text)))),
    ]));
}
