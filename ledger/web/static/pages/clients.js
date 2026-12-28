// Client list: every client with what waits on it, and the Add client drawer.
//
//   #/clients                the list (GET /api/firm/clients, the firm_clients tool)
//   #/clients?add=1          opens the Add client drawer (POST /api/books, the add_book tool)
//   #/clients?show=review    starts on a filter: review, unrec, banks or open

import { api } from '/static/api.js';
import { h, add, table, button, icon, input, select, field, formDrawer, menu, load, href, link, fmtDate, monthLabel, closedLabel, plural,
  setQuery, toast, tableToCsv, downloadText } from '/static/ui.js';
import { refreshBooks } from '/static/app.js';

export const title = 'Client list';

const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];

function addClient(onSaved) {
  const name = input({ placeholder: 'Name shown in the client list', autocomplete: 'off' });
  const legal = input({ autocomplete: 'off' });
  const fy = select(MONTHS.map((m, i) => [String(i + 1), m]), '1');
  return formDrawer({
    title: 'Add client',
    width: 460,
    body: [
      field('Client name', name, { required: true }),
      field('Legal name', legal, { hint: 'Printed on reports. Leave empty to use the client name.' }),
      field('Fiscal year start month', fy),
    ],
    collect() {
      if (!name.value.trim()) throw new Error('Enter the client name.');
      return { name: name.value.trim(), legal_name: legal.value.trim(), fiscal_year_start_month: Number(fy.value) };
    },
    submit: (payload, dryRun) => api.post('/api/books', { ...payload, dry_run: dryRun }),
    preview: (answer, p) => `Will add ${p.name} with an empty chart of accounts. Its fiscal year starts in ${MONTHS[p.fiscal_year_start_month - 1]}.`,
    onSaved: (answer, p) => { toast(`${p.name} added.`); onSaved(answer.result); },
  });
}

export async function render(el, ctx) {
  const holder = h('div', { class: 'client-list' });
  const chipRow = h('div', { class: 'fchips', role: 'group', 'aria-label': 'Filter' });
  const search = input({ type: 'search', placeholder: 'Search by name', 'aria-label': 'Search clients' });
  let chip = ['review', 'unrec', 'banks', 'open'].includes(ctx.query.show) ? ctx.query.show : 'all';
  let grid = null;
  let data = null;

  const chips = () => [
    ['all', 'All', () => true],
    ['review', 'Lines to review', (c) => c.to_review > 0],
    ['unrec', 'Not reconciled', (c) => c.unreconciled_accounts > 0],
    ['banks', 'Banks to reconnect', (c) => c.banks_to_reconnect > 0],
    ['open', `Not closed through ${monthLabel(data.month_end)}`, (c) => !c.closed_through || c.closed_through < data.month_end],
  ];
  function apply() {
    const all = chips();
    grid.setPredicate(all.find(([k]) => k === chip)[2]);
    grid.setFilter(search.value);
    chipRow.replaceChildren(...all.map(([k, label, test]) => h('button', { class: `fchip${chip === k ? ' on' : ''}`, type: 'button', 'aria-pressed': String(chip === k),
      onClick: () => { chip = k; setQuery({ show: k === 'all' ? null : k }); apply(); } }, label, h('b', null, String(data.clients.filter(test).length)))));
  }
  const more = (c, btn) => menu(btn, [
    { label: 'Home', href: href('home', { client: c.id }) },
    { label: 'Client overview', href: href('overview', { client: c.id }) },
    { label: 'Bank transactions', href: href('banking', { client: c.id }), hint: c.to_review ? `${c.to_review} to review` : '' },
    { label: 'Reconcile', href: href('reconcile', { client: c.id }) },
    c.banks_to_reconnect ? { label: 'Bank connections', href: href('banking/feeds', { client: c.id }), hint: `${c.banks_to_reconnect} to reconnect` } : null,
  ].filter(Boolean), { align: 'right' });

  const draw = () => load(holder, () => api.get('/api/firm/clients'), (d) => {
    data = d;
    grid = table({
      rows: d.clients,
      rowKey: 'id',
      empty: 'No clients yet. Add the first one.',
      sort: { key: 'name', dir: 'asc' },
      filter: (c, text) => c.name.toLowerCase().includes(text),
      columns: [
        { key: 'name', label: 'Name', render: (c) => link(c.name, href('home', { client: c.id }), { class: 'strong' }) },
        { key: 'closed_through', label: 'Closed through', width: '15%', render: (c) => [
          h('span', { class: `dot ${!c.closed_through ? 'off' : c.closed_through >= d.month_end ? 'ok' : ''}` }), closedLabel(c.closed_through)] },
        { key: 'to_review', label: 'To review', align: 'right', width: '10%',
          render: (c) => (c.to_review ? link(String(c.to_review), href('banking', { client: c.id })) : h('span', { class: 'muted' }, '0')) },
        { key: 'unreconciled_accounts', label: 'Unreconciled accounts', align: 'right', width: '15%', title: `Bank and card accounts not reconciled through ${fmtDate(d.month_end)}`,
          render: (c) => (c.unreconciled_accounts ? link(`${c.unreconciled_accounts} of ${c.money_accounts}`, href('reconcile', { client: c.id }))
            : h('span', { class: 'muted' }, c.money_accounts ? 'None' : '--')) },
        { key: 'reconciled_through_oldest', label: 'Reconciled through (oldest)', width: '18%',
          value: (c) => (c.never_reconciled_accounts ? '0000' : c.reconciled_through_oldest),
          render: (c) => (c.never_reconciled_accounts ? 'Never reconciled' : c.reconciled_through_oldest ? fmtDate(c.reconciled_through_oldest) : h('span', { class: 'muted' }, '--')) },
        { key: 'action', label: 'Action', align: 'right', width: '110px', sortable: false, render: (c) => {
          const btn = h('button', { type: 'button', 'aria-haspopup': 'menu', 'aria-expanded': 'false', 'aria-label': `More for ${c.name}`,
            onClick: () => { if (btn.getAttribute('aria-expanded') !== 'true') more(c, btn); } }, icon('down', 16));
          return h('span', { class: 'split-link' }, link('Open', href('home', { client: c.id })), btn);
        } },
      ],
    });
    add(holder, grid.el);
    apply();
  });

  const openAdd = () => addClient(async () => { await refreshBooks(); draw(); });
  search.addEventListener('input', () => { if (grid) grid.setFilter(search.value); });
  add(el,
    h('div', { class: 'page-header' }, h('h1', null, 'Client list'),
      h('div', { class: 'page-actions' }, button('Add client', { kind: 'primary', icon: 'plus', onClick: openAdd }))),
    h('div', { class: 'list-filters' }, h('div', { class: 'searchbox' }, search, icon('search', 16)), chipRow, h('span', { class: 'grow' }),
      h('button', { class: 'icon-btn', type: 'button', 'aria-label': 'Export', title: 'Export the list as a spreadsheet file (CSV)',
        onClick: () => { if (grid) downloadText(tableToCsv(grid.el.querySelector('table')), 'client-list.csv'); } }, icon('export'))),
    holder);
  await draw();
  if (ctx.query.add) { setQuery({ show: chip === 'all' ? null : chip }); openAdd(); }
}
