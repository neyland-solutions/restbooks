// Client overview (#/overview, once the dashboard): bank and card balances, profit and loss, where the books stand, what needs attention.

import { api } from '/static/api.js';
import { h, add, card, pageHeader, money, moneyCell, fmtDate, fmtDateTime, badge, link, href, select, load, icon, today, parseISO, isoDate, button, go } from '/static/ui.js';

export const title = 'Client overview';

// audit rows in plain words
const DID = { create: 'added', update: 'changed', post: 'posted', void: 'voided', close: 'closed', reopen: 'reopened', import: 'imported' };
const THING = { entry: 'entry', book: 'the books', account: 'an account', contact: 'a name', class: 'a class', import_batch: 'bank lines',
  bank_line: 'a bank line', bank_rule: 'a bank rule', reconciliation: 'a reconciliation' };

function monthOptions() {
  const now = parseISO(today());
  const out = [];
  for (let i = 0; i < 12; i += 1) {
    const d = new Date(now.getFullYear(), now.getMonth() - i, 1);
    const label = d.toLocaleString('en-US', { month: 'long', year: 'numeric' });
    out.push([isoDate(d).slice(0, 7), i === 0 ? `This month (${label})` : i === 1 ? `Last month (${label})` : label]);
  }
  return out;
}

function plColumn(p) {
  const top = Math.max(p.income_cents, p.expense_cents, 1);
  const bar = (label, cents, cls) => h('div', { class: 'bar-row' }, h('span', { class: 'muted' }, label),
    h('div', { class: `bar ${cls}` }, h('i', { style: { width: `${Math.max(0, Math.min(100, (cents / top) * 100))}%` } })), moneyCell(cents));
  return h('div', null,
    h('div', { class: 'stat-label' }, p.label),
    h('div', { class: `stat-big${p.net_cents < 0 ? ' money neg' : ''}` }, money(p.net_cents)),
    h('div', { class: 'muted' }, p.net_cents < 0 ? 'Net loss' : 'Net income'),
    bar('Income', p.income_cents, 'bar-income'),
    bar('Expenses', p.expense_cents, 'bar-expense'),
    h('div', { style: { marginTop: '10px' } }, link('Open the report', href('reports/profit-loss', { start: p.start, end: p.end }))));
}

function accountRow(a) {
  const meta = [];
  if (a.inbox_open) meta.push(link(`${a.inbox_open} to review`, href('banking', { account: a.id })));
  else meta.push(h('span', null, 'Nothing to review'));
  if (a.reconciling) meta.push(badge('Reconciling', 'info'));
  meta.push(h('span', null, a.reconciled_through ? `Reconciled through ${fmtDate(a.reconciled_through)}` : 'Never reconciled'));
  return h('div', { class: 'acct-row' },
    h('div', null, link(`${a.number ? `${a.number} ` : ''}${a.name}`, href('register', { account: a.id }), { class: 'acct-name' }),
      ' ', badge(a.type === 'Bank' ? 'Bank' : 'Card')),
    h('div', { class: 'acct-amount' }, moneyCell(a.balance_cents), h('small', null, a.type === 'Bank' ? 'in books' : 'owed, in books')),
    h('div', { class: 'acct-meta' }, meta));
}

function attention(d) {
  const r = d.readiness;
  const items = [];
  for (const f of d.banks_to_reconnect) {
    items.push(h('div', { class: 'todo' }, icon('alert', 16), h('div', null, h('strong', null, f.institution || 'A bank'),
      f.status === 'needs_attention' ? ' stopped sending activity and needs a new login. ' : ` stops sending activity ${fmtDateTime(f.access_ends_at)} unless it is reconnected. `,
      link('Reconnect it', href('banking/feeds')))));
  }
  for (const a of r.not_reconciled_through_month_end) {
    items.push(h('div', { class: 'todo' }, icon('alert', 16), h('div', null, h('strong', null, a.account),
      a.reconciled_through ? ` is reconciled through ${fmtDate(a.reconciled_through)}, not ${fmtDate(r.through)}.` : ` has never been reconciled.`)));
  }
  if (r.bank_lines_in_inbox) {
    items.push(h('div', { class: 'todo' }, icon('alert', 16), h('div', null,
      `${r.bank_lines_in_inbox} bank ${r.bank_lines_in_inbox === 1 ? 'line' : 'lines'} dated through ${fmtDate(r.through)} still wait in the inbox. `, link('Review them', href('banking')))));
  }
  const later = d.money_accounts.reduce((s, a) => s + a.inbox_open, 0) - r.bank_lines_in_inbox;
  if (later > 0) {
    items.push(h('div', { class: 'todo' }, icon('alert', 16), h('div', null, `${later} newer bank ${later === 1 ? 'line waits' : 'lines wait'} in the inbox. `, link('Review them', href('banking')))));
  }
  if (!items.length) {
    items.push(h('div', { class: 'todo done' }, icon('check', 16), h('div', null, `Every bank and card account is reconciled through ${fmtDate(r.through)} and the inbox is empty.`)));
  }
  return items;
}

export async function render(el, ctx) {
  let month = ctx.query.month || today().slice(0, 7);
  const body = h('div');
  const pick = select(monthOptions(), month, { 'aria-label': 'Month', style: 'width:auto', onChange: () => { month = pick.value; draw(); } });

  function draw() {
    return load(body, () => api.bget('/dashboard', { month }), (d) => {
      const b = d.book;
      const facts = (rows) => h('dl', { class: 'kv' }, rows.map(([k, v]) => [h('dt', null, k), h('dd', null, v)]));
      add(body, h('div', { class: 'dash' },
        card('Profit and loss', h('div', { class: 'pl-cols' }, plColumn(d.pl.month), plColumn(d.pl.ytd)), { actions: pick, class: 'span-8' }),
        card('The books', [
          facts([
            ['Closed through', b.closed_through ? fmtDate(b.closed_through) : h('span', { class: 'muted' }, 'Not closed')],
            ['Entries', `${b.entries.toLocaleString('en-US')}${b.voided_entries ? ` (${b.voided_entries} void)` : ''}`],
            ['First entry', fmtDate(b.first_entry_date) || '-'],
            ['Last entry', fmtDate(b.last_entry_date) || '-'],
            ['Accounts', link(String(b.accounts), href('accounts'))],
            ['Classes', String(b.classes)],
            ['Names', String(b.contacts)],
          ]),
          h('div', { style: { marginTop: '12px' } }, link('Close the books', href('settings'))),
        ], { class: 'span-4' }),
        card('Bank and card accounts', d.money_accounts.length ? d.money_accounts.map(accountRow)
          : h('div', { class: 'muted' }, 'This book has no bank or card account yet.'),
          { actions: link('Go to bank transactions', href('banking')), class: 'span-8' }),
        card('Needs attention', attention(d), { actions: link('Reconcile', href('reconcile')), class: 'span-4' }),
        card('Recent activity', d.recent.length ? h('div', { class: 'activity' }, d.recent.map((x) => [
          h('span', { class: 'muted' }, fmtDateTime(x.at)),
          h('span', null, `${x.actor} ${DID[x.action] || x.action} ${THING[x.table_name] || `a ${x.table_name.replace(/_/g, ' ')}`}`,
            x.table_name === 'entry' && x.after && x.after.number ? ` #${x.after.number}` : ''),
          h('span', { class: 'muted' }, `${x.actor_kind}${x.via ? `, ${x.via}` : ''}`),
        ])) : h('div', { class: 'muted' }, 'Nothing has been written to this book yet.'),
          { actions: link('See the audit log', href('settings')), class: 'span-12' })));
    });
  }

  add(el, pageHeader({
    title: 'Client overview',
    subtitle: `${ctx.book.name}. Today is ${fmtDate(today())}.`,
    actions: [button('Run a report', { icon: 'chart', onClick: () => go('reports') })],
  }), body);
  draw();
}
