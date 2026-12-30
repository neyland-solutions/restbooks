// Better's Home: how the month came out, what is left to close it, the last 12 months, cash today and where the money
// went. Reads only: /reports/profit-loss, /month-close and /home.

import { api } from '/static/api.js';
import { h, add, badge, href, icon, leafName, link, load, money, plural } from '/static/ui.js';
import { monthName, whole } from '/static/better/figures.js';
import { bars, columns } from '/static/better/chart.js';
import { COSTS, openAccount, plYear } from '/static/better/account.js';
import { bcard, delta, head, notOver, pageMonth, plHref } from '/static/better/shell.js';

export const title = 'Home';

const last = (list, back = 1) => list[list.length - back];

function closing(c, month) {
  const n = c.accounts.length;
  const good = c.accounts.filter((a) => a.reconciled).length;
  const behind = c.accounts.find((a) => !a.reconciled);
  const steps = [
    { name: 'Book', done: c.over && !c.to_review, note: c.to_review ? `${c.to_review} to review` : c.over ? 'Nothing waiting' : 'Not over yet', to: href('banking') },
    { name: 'Reconcile', done: c.over && good === n, note: n ? `${good} of ${plural(n, 'account')}` : c.over ? 'No accounts' : 'Not over yet', to: href('reconcile', behind ? { account: behind.id } : null) },
    { name: 'Lock', done: c.locked, note: c.locked ? 'Locked' : c.over ? 'Not locked' : 'Not over yet', to: href('settings') },
  ];
  const next = steps.find((s) => !s.done);
  const end = !next ? h('p', { class: 'b-sub' }, 'This month is closed.')
    : c.over ? h('a', { class: 'btn btn-primary', href: next.to }, `Continue with ${next.name}`)
      : h('p', { class: 'b-sub' }, `${monthName(month, false)} can be closed once it is over.`);
  return bcard(`Closing ${monthName(month, false)}`, [
    h('div', { class: 'b-steps' }, steps.map((s) => h('a', { class: `b-st${s.done ? ' done' : ''}`, href: s.to },
      h('span', { class: 'b-dot' }, s.done ? icon('check', 15) : null), h('b', null, s.name), h('small', null, s.note)))), end],
  { wide: 7, right: h('span', { class: 'muted' }, `${steps.filter((s) => s.done).length} of ${steps.length} done`) });
}

function cash(d) {
  return bcard('Cash today', [
    h('div', { class: 'b-big' }, whole(d.total_book_balance_cents)), h('p', { class: 'b-sub' }, 'In the books, all bank accounts'),
    d.money_accounts.length ? d.money_accounts.map((a) => h('a', { class: 'b-line', href: href('register', { account: a.id }) },
      h('span', { class: 'muted' }, icon(a.type === 'Bank' ? 'bank' : 'card', 17)), h('span', { class: 'b-ell' }, leafName(a.name), h('small', null, a.type === 'Bank' ? 'Bank' : 'Card, owed')),
      a.to_review ? badge(`${a.to_review} to review`, 'warn') : null, h('span', { class: 'b-num' }, money(a.book_balance_cents))))
      : h('p', { class: 'b-none' }, 'No bank or card accounts yet. Add one in ', link('Chart of accounts', href('accounts')), '.')], { wide: 5 });
}

export async function render(el, ctx) {
  const month = pageMonth(ctx.query);
  head(title, month, 'home');
  const body = h('div');
  add(el, notOver(month), body);
  await load(body, () => Promise.all([plYear(month), api.bget('/month-close', { month }), api.bget('/home')]), ([p, close, home]) => {
    const net = last(p.net);
    const half = (name, list, goodUp) => h('div', null, h('span', { class: 'muted' }, name), h('b', null, whole(last(list))), delta(last(list), last(list, 2), month, { goodUp }));
    const spent = COSTS.flatMap((s) => p.sections[s].map((r) => ({ r, s, cents: r.cents[r.cents.length - 2] }))).filter((x) => x.cents > 0).sort((a, b) => b.cents - a.cents);
    add(body, h('div', { class: 'b-cards' },
      bcard(net < 0 ? 'Net loss' : 'Net income', [h('div', { class: 'b-hero' }, whole(net)), h('p', { class: 'b-sub' }, delta(net, last(p.net, 2), month)),
        h('div', { class: 'b-pair' }, half('Income', p.income, true), half('Costs', p.costs, false))], { wide: 5, right: link('See the statement', plHref(month)) }),
      closing(close, month),
      bcard('Income and costs', columns(p.months, [p.income, p.costs], ['Income', 'Costs'], 210)),
      cash(home),
      bcard('Where the money went', spent.length ? bars(spent.slice(0, 7).map(({ r, s, cents }) => ({ name: leafName(r.account), title: r.account, cents, onClick: () => openAccount(p, r, s, month) })))
        : h('p', { class: 'b-none' }, `No costs in ${monthName(month)}.`), { wide: 7, right: h('span', { class: 'muted' }, monthName(month)) })));
  });
}
