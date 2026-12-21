// Client home: the everyday create actions and the business at a glance. One call, GET /home (the client_home tool):
// bank and card accounts (the bank's balance when a bank file gave one, the balance in the books, lines to review),
// last month's profit and loss, and the last 30 days of spending by category.

import { api } from '/static/api.js';
import { h, add, icon, load, href, link, menu, money, fmtDate, fmtDateTime, greeting, closedLabel, leafName } from '/static/ui.js';
import { openCreate } from '/static/app.js';

export const title = 'Home';

const shortDate = (iso) => `${iso.slice(5, 7)}/${iso.slice(8, 10)}`;
const amount = (cents) => h('span', { class: cents < 0 ? 'money neg' : 'money' }, money(cents));

function bar(label, cents, top, { cls = '', wide = false } = {}) {
  return h('div', { class: `bar-row${wide ? ' wide' : ''}` }, h('span', { class: wide ? 'ell' : 'muted', title: wide ? label : null }, label),
    h('div', { class: `bar ${cls}` }, h('i', { style: { width: `${Math.max(2, Math.min(100, (Math.max(cents, 0) / Math.max(top, 1)) * 100))}%` } })),
    h('span', null, money(cents)));
}

function accountRow(a) {
  const fed = a.feed_through !== null;
  const name = `${a.number ? `${a.number} ` : ''}${leafName(a.name)}`;
  const own = (cents) => (a.type === 'Credit Card' ? -cents : cents);   // a card's balance is what is owed: shown negative, as on Bank transactions
  return h('div', { class: 'hacct' }, h('span', { class: 'acct-ico' }, icon(a.type === 'Bank' ? 'bank' : 'card', 17)),
    h('div', null, h('b', { title: a.name }, name),
      a.bank_balance_cents !== null ? h('div', { class: 'hl', title: `The bank's own figure as of ${fmtDate(a.bank_balance_date)}` },
        h('span', null, 'Bank balance'), amount(own(a.bank_balance_cents))) : null,
      h('div', { class: 'hl' }, h('span', null, 'In books'), amount(own(a.book_balance_cents))),
      h('div', { class: 'hl' }, h('span', { class: 'muted' }, fed ? `File through ${shortDate(a.feed_through)}` : 'No bank data'),
        !fed ? null : a.to_review ? link(`${a.to_review} to review`, href('banking', { account: a.id }), { class: 'strong' })
          : h('span', { class: 'muted' }, '0 to review'))));
}

export async function render(el, ctx) {
  const body = h('div');
  const pill = (label, path) => h('a', { class: 'apill', href: href(path, { new: 1, back: 'home' }) }, label);

  const draw = () => load(body, () => api.bget('/home'), (d) => {
    const { pl, expenses: ex } = d;
    const top = Math.max(pl.income_cents, pl.expense_cents, 1);
    const fed = d.total_bank_balance_cents !== null;
    const registers = h('button', { class: 'link-btn', type: 'button', 'aria-haspopup': 'menu', 'aria-expanded': 'false',
      onClick: () => { if (registers.getAttribute('aria-expanded') !== 'true') menu(registers, d.money_accounts.map((a) => ({ label: leafName(a.name), hint: a.type === 'Bank' ? 'Bank' : 'Card', href: href('register', { account: a.id }) }))); } },
      'Go to registers', icon('down', 16));
    const widest = Math.max(ex.top.length ? ex.top[0].amount_cents : 0, ex.other_cents, 1);
    add(body,
      h('div', { class: 'glance' }, h('h2', null, 'Business at a glance'),
        h('span', { class: 'muted small' }, `${d.book.name}  ·  books ${d.book.closed_through ? `closed through ${closedLabel(d.book.closed_through)}` : 'not closed'}`)),
      h('div', { class: 'hcards' },
        h('section', { class: 'hcard' }, h('div', { class: 'hcard-head' }, h('h3', null, 'Bank accounts'), h('span', { class: 'muted small' }, 'As of today')),
          h('div', { class: 'tile-sub' }, fmtDateTime(new Date().toISOString()), ' ', h('button', { class: 'link-btn', type: 'button', onClick: draw }, 'Refresh')),
          h('div', { class: 'hcard-label' }, fed ? 'Total bank balance' : 'Total in books, bank accounts'),
          h('div', { class: 'hbig' }, money(fed ? d.total_bank_balance_cents : d.total_book_balance_cents)),
          d.money_accounts.length ? d.money_accounts.map(accountRow)
            : h('p', { class: 'hnote' }, 'No bank or card accounts yet. Add one in ', link('Chart of accounts', href('accounts')), '.'),
          d.money_accounts.length ? h('div', { class: 'hfoot' }, registers) : null),
        h('section', { class: 'hcard' }, h('div', { class: 'hcard-head' }, h('h3', null, 'Profit & loss'), h('span', { class: 'muted small' }, 'Last month')),
          h('div', { class: 'hcard-label' }, `${pl.net_cents < 0 ? 'Net loss' : 'Net profit'} for ${pl.month}`),
          h('div', { class: `hbig${pl.net_cents < 0 ? ' neg' : ''}` }, money(pl.net_cents)),
          bar('Income', pl.income_cents, top), bar('Expenses', pl.expense_cents, top, { cls: 'exp' }),
          h('p', { class: 'hcard-link' }, link('Open the report', href('reports/profit-loss', { start: pl.start, end: pl.end })))),
        h('section', { class: 'hcard' }, h('div', { class: 'hcard-head' }, h('h3', null, 'Expenses'), h('span', { class: 'muted small' }, 'Last 30 days')),
          h('div', { class: 'hcard-label' }, 'Spending for last 30 days'),
          h('div', { class: 'hbig' }, money(ex.total_cents)),
          ex.top.length ? ex.top.map((x) => bar(x.name, x.amount_cents, widest, { cls: 'exp', wide: true }))
            : h('p', { class: 'hnote' }, `Nothing spent from ${fmtDate(ex.start)} to ${fmtDate(ex.end)}.`),
          ex.other_cents > 0 ? bar('Everything else', ex.other_cents, widest, { cls: 'exp', wide: true }) : null,
          h('p', { class: 'hcard-link' }, link('See all transactions', href('transactions', { start: ex.start, end: ex.end }))))));
  });

  add(el, h('div', { class: 'page-narrow' },
    h('div', { class: 'greet' }, h('h1', null, greeting(ctx.session.staff))),
    h('div', { class: 'acts' }, h('b', null, 'Create actions'), pill('Record expense', 'expense'), pill('Add bank deposit', 'deposit'),
      pill('Journal entry', 'journal'), pill('Transfer', 'transfer'),
      h('button', { class: 'link-btn', type: 'button', onClick: () => openCreate() }, 'Show all')),
    body));
  draw();
}
