// One report page: #/reports/<key>?<options>. The options live in the address, so a report can be linked to
// (the amounts on the statements link to the general ledger for that account and period).
//
// To add a report: add it to REPORTS below (controls + run) and to REPORT_LIST in pages/reports.js.

import { api } from '/static/api.js';
import { h, add, fill, button, select, input, checkbox, dateRange, accountPicker, table, money, moneyCell, fmtDate, parseISO, isoDate, today, fyStart, monthEnd,
  presetRange, href, link, setQuery, spinner, errorBox, emptyState, icon, toast, tableToCsv, downloadText, downloadBlob, badge } from '/static/ui.js';
import { showEntry, kindLabel } from '/static/entry.js';

export const title = 'Report';

const longDate = (iso) => parseISO(iso).toLocaleDateString('en-US', { month: 'long', day: 'numeric', year: 'numeric' });
const rangeText = (start, end) => `${longDate(start)} through ${longDate(end)}`;
const fyMonth = (ctx) => ctx.book.fiscal_year_start_month || 1;
const inline = (label, control) => h('label', { class: 'inline-field' }, h('span', null, label), control);
const glLink = (account, start, end) => href('reports/general-ledger', { account, start, end });

// ---------------------------------------------------------------- collapsible statement table

// Rows carry data-anc (the groups they sit in); a group header carries data-group. Collapsing a group hides its
// rows and shows the group's total on the header line.
function collapsing(tbody) {
  const shut = new Set();
  const apply = () => {
    for (const tr of tbody.children) {
      const anc = tr.dataset.anc ? tr.dataset.anc.split(' ') : [];
      tr.hidden = anc.some((g) => shut.has(g));
      if (tr.dataset.group) tr.classList.toggle('collapsed', shut.has(tr.dataset.group));
    }
  };
  return {
    toggle(group) { if (shut.has(group)) shut.delete(group); else shut.add(group); apply(); },
    setAll(collapse) {
      shut.clear();
      if (collapse) for (const tr of tbody.children) if (tr.dataset.group) shut.add(tr.dataset.group);
      apply();
    },
  };
}

function toggleButton(fold, group) {
  return h('button', { class: 'toggle', type: 'button', title: 'Collapse or expand', 'aria-label': 'Collapse or expand', onClick: () => fold.toggle(group) }, icon('right', 14));
}

// nodes: {label, values: [cents] | null, hrefs: [href] | null, children: [nodes], kind: 'strong' | 'grand', grand: bool}
// A node with children becomes a header, its children, and a "Total <label>" line.
function statement(columns, nodes, { blankZero = false, firstLabel = '' } = {}) {
  const tbody = h('tbody');
  const fold = collapsing(tbody);
  let seq = 0;
  const n = columns.length;
  const cell = (v, to, dollar) => h('td', { class: 'al-right' }, moneyCell(v, { href: to, dollar, blankZero }));
  const total = (node) => {
    const out = new Array(n).fill(0);
    (node.values || []).forEach((v, i) => { out[i] += v || 0; });
    (node.children || []).forEach((c) => total(c).forEach((v, i) => { out[i] += v; }));
    return out;
  };
  function emit(node, level, anc) {
    const lvl = `label lvl-${Math.min(level, 5)}`;
    const data = { anc: anc.join(' ') };
    if (node.children && node.children.length) {
      const group = `g${++seq}`;
      const sums = total(node);
      const own = node.values && node.values.some((v) => v);
      tbody.append(h('tr', { class: 'r-head', dataset: { ...data, group } },
        h('td', { class: lvl }, toggleButton(fold, group), node.label),
        sums.map((t, i) => h('td', { class: 'al-right' },
          h('span', { class: 'when-collapsed no-export' }, moneyCell(t, { dollar: false })),
          own ? h('span', { class: 'when-open' }, moneyCell(node.values[i], { href: node.hrefs && node.hrefs[i], dollar: false, blankZero: true })) : null))));
      node.children.forEach((c) => emit(c, level + 1, [...anc, group]));
      tbody.append(h('tr', { class: node.grand ? 'r-grand' : 'r-total', dataset: { anc: [...anc, group].join(' ') } },
        h('td', { class: lvl }, h('span', { class: 'toggle-space' }), `Total ${node.label}`), sums.map((t) => cell(t, null, true))));
    } else {
      const cls = node.kind === 'grand' ? 'r-grand' : node.kind === 'strong' ? 'r-strong' : 'r-row';
      tbody.append(h('tr', { class: cls, dataset: data },
        h('td', { class: lvl }, h('span', { class: 'toggle-space' }), node.label),
        (node.values || new Array(n).fill(null)).map((v, i) => cell(v, node.hrefs && node.hrefs[i], cls !== 'r-row'))));
    }
  }
  nodes.forEach((node) => emit(node, 0, []));
  const el = h('table', { class: 'rpt' },
    h('thead', null, h('tr', null, h('th', null, firstLabel), columns.map((c) => h('th', { class: 'al-right' }, c)))), tbody);
  return { el, fold };
}

// Account rows ("Parent:Child" in .account) into nested nodes, parents before their sub-accounts.
function accountNodes(rows, valuesOf, hrefsOf) {
  const roots = [];
  const byPath = new Map();
  const ensure = (path) => {
    if (byPath.has(path)) return byPath.get(path);
    const at = path.lastIndexOf(':');
    const node = { label: at > 0 ? path.slice(at + 1) : path, values: null, hrefs: null, children: [] };
    byPath.set(path, node);
    if (at > 0) ensure(path.slice(0, at)).children.push(node);
    else roots.push(node);
    return node;
  };
  for (const r of rows) {
    const node = ensure(r.account);
    node.values = valuesOf(r);
    node.hrefs = hrefsOf ? hrefsOf(r) : null;
    if (r.number) node.label = `${r.number} ${node.label}`;
  }
  return roots;
}

function monthRanges(start, end) {
  const out = [];
  let d = parseISO(start);
  d = new Date(d.getFullYear(), d.getMonth(), 1);
  while (isoDate(d) <= end) {
    const first = isoDate(d);
    const last = monthEnd(first);
    out.push({ start: first < start ? start : first, end: last > end ? end : last });
    d = new Date(d.getFullYear(), d.getMonth() + 1, 1);
  }
  return out;
}

// ---------------------------------------------------------------- the reports

const REPORTS = {
  'profit-loss': {
    title: 'Profit and Loss',
    defaults: (ctx) => ({ preset: 'this_year_to_date', ...presetRange('this_year_to_date', { fyStartMonth: fyMonth(ctx) }), by: 'total', class_name: '' }),
    async controls(ctx, q) {
      const classes = await api.bget('/classes');
      const dates = dateRange({ mode: 'range', preset: q.preset, start: q.start, end: q.end, fyStartMonth: fyMonth(ctx) });
      const by = select([['total', 'Total only'], ['month', 'Months'], ['class', 'Classes']], q.by);
      const cls = select([['', 'All classes'], ...classes.filter((c) => c.active).map((c) => c.name)], q.class_name);
      by.addEventListener('change', () => { if (by.value === 'class') cls.value = ''; });
      cls.addEventListener('change', () => { if (cls.value && by.value === 'class') by.value = 'total'; });
      return { els: [dates.el, inline('Columns', by), classes.length ? inline('Class', cls) : null],
        values: () => ({ ...dates.value(), by: by.value, class_name: cls.value }) };
    },
    async run(ctx, q) {
      const d = await api.bget('/reports/profit-loss', { start: q.start, end: q.end, by: q.by, class_name: q.class_name });
      const whole = { start: d.start, end: d.end };
      const ranges = q.by === 'month' ? [...monthRanges(d.start, d.end), whole] : d.columns.map(() => whole);
      // an amount links to the general ledger unless it is one class's share (the ledger report is not split by class)
      const linked = (i) => !q.class_name && (q.by !== 'class' || i === d.columns.length - 1);
      const hrefs = (r) => d.columns.map((c, i) => (linked(i) ? glLink(r.account_id, ranges[i].start, ranges[i].end) : null));
      const section = (key, label) => (d.sections[key].length ? [{ label, children: accountNodes(d.sections[key], (r) => r.cents, hrefs) }] : []);
      const line = (key, label, kind) => ({ label, values: d.totals[key], kind });
      const nodes = [
        ...section('Income', 'Income'),
        ...section('Cost of Goods Sold', 'Cost of Goods Sold'),
        line('Gross Profit', 'Gross Profit', 'strong'),
        ...section('Expense', 'Expenses'),
        line('Net Operating Income', 'Net Operating Income', 'strong'),
        ...section('Other Income', 'Other Income'),
        ...section('Other Expense', 'Other Expenses'),
        line('Net Income', 'Net Income', 'grand'),
      ];
      const t = statement(d.columns, nodes);
      return { book: d.book, title: `Profit and Loss${q.by === 'month' ? ' by Month' : q.by === 'class' ? ' by Class' : ''}`,
        range: `${rangeText(d.start, d.end)}${q.class_name ? `, class ${q.class_name}` : ''}`, body: t.el, fold: t.fold, wide: d.columns.length > 4 };
    },
  },

  'provider-summary': {
    title: 'Provider Summary',
    defaults: (ctx) => ({ preset: 'this_year_to_date', ...presetRange('this_year_to_date', { fyStartMonth: fyMonth(ctx) }), split: '' }),
    async controls(ctx, q) {
      const dates = dateRange({ mode: 'range', preset: q.preset, start: q.start, end: q.end, fyStartMonth: fyMonth(ctx) });
      const split = checkbox('Share practice overhead by collections', q.split === '1');
      return { els: [dates.el, split], values: () => ({ ...dates.value(), split: split.box.checked ? '1' : '' }) };
    },
    async run(ctx, q) {
      const d = await api.bget('/reports/provider-summary', { start: q.start, end: q.end, split_overhead: q.split === '1' ? 1 : '' });
      if (!d.providers.length) {
        return { book: d.book, title: 'Provider Summary', range: rangeText(d.start, d.end),
          body: emptyState('No transaction in this period has a class.', 'Give accounts a default class on the Chart of accounts, and set the class on past transactions there.') };
      }
      const rows = (list) => list.map((r) => ({ label: r.account, values: r.cents }));
      const nodes = [
        { label: 'Collections', children: rows(d.income) },
        { label: 'Expenses', children: rows(d.expenses) },
        { label: 'Contribution', values: d.totals.Contribution, kind: 'grand' },
      ];
      const t = statement(d.columns, nodes);
      const tbody = t.el.querySelector('tbody');
      const pctRow = (label, list) => h('tr', { class: 'r-row' }, h('td', { class: 'label lvl-0 muted' }, h('span', { class: 'toggle-space' }), label),
        list.map((v) => h('td', { class: 'al-right muted' }, v === null || v === undefined ? '' : `${v.toFixed(1)}%`)));
      tbody.append(pctRow('Share of collections kept', d.contribution_pct));
      const split = d.overhead_split;
      let note = d.practice_column ? 'Practice: income and expenses not tagged to a provider (shared overhead). Sub-accounts are rolled into their parent.'
        : 'Sub-accounts are rolled into their parent.';
      if (split && split.applied) {
        const money2 = (label, vals, cls) => h('tr', { class: cls }, h('td', { class: 'label lvl-0' }, h('span', { class: 'toggle-space' }), label),
          vals.map((v) => h('td', { class: 'al-right' }, moneyCell(v))));
        tbody.append(pctRow('Share of provider collections', split.share_pct),
          money2('Practice net shared by collections', split.allocated, 'r-strong'),
          money2('Contribution after the practice share', split.net_after, 'r-grand'));
      } else if (split) {
        note = `${split.reason} ${note}`;
      }
      return { book: d.book, title: 'Provider Summary', range: rangeText(d.start, d.end), body: t.el, fold: t.fold, wide: d.columns.length > 4, note };
    },
  },

  'balance-sheet': {
    title: 'Balance Sheet',
    defaults: () => ({ preset: 'today', as_of: today() }),
    async controls(ctx, q) {
      const dates = dateRange({ mode: 'asof', preset: q.preset, asOf: q.as_of, fyStartMonth: fyMonth(ctx) });
      return { els: [dates.el], values: () => dates.value() };
    },
    async run(ctx, q) {
      const d = await api.bget('/reports/balance-sheet', { as_of: q.as_of });
      const from = fyStart(d.as_of, fyMonth(ctx));
      const hrefs = (r) => [glLink(r.account_id, from, d.as_of)];
      const ofType = (rows, type, label) => {
        const picked = rows.filter((r) => r.type === type);
        return picked.length ? [{ label, children: accountNodes(picked, (r) => [r.cents], hrefs) }] : [];
      };
      const wrap = (label, children) => (children.length ? [{ label, children }] : []);
      const A = d.sections.Asset;
      const L = d.sections.Liability;
      const nodes = [
        { label: 'Assets', grand: true, children: [
          ...wrap('Current Assets', [...ofType(A, 'Bank', 'Bank Accounts'), ...ofType(A, 'Accounts Receivable', 'Accounts Receivable'), ...ofType(A, 'Other Current Asset', 'Other Current Assets')]),
          ...ofType(A, 'Fixed Asset', 'Fixed Assets'), ...ofType(A, 'Other Asset', 'Other Assets')] },
        { label: 'Liabilities and Equity', grand: true, children: [
          ...wrap('Liabilities', [
            ...wrap('Current Liabilities', [...ofType(L, 'Accounts Payable', 'Accounts Payable'), ...ofType(L, 'Credit Card', 'Credit Cards'), ...ofType(L, 'Other Current Liability', 'Other Current Liabilities')]),
            ...ofType(L, 'Long Term Liability', 'Long-Term Liabilities')]),
          { label: 'Equity', children: [...accountNodes(d.sections.Equity, (r) => [r.cents], hrefs),
            { label: 'Net Income', values: [d.net_income_cents], hrefs: [href('reports/profit-loss', { start: from, end: d.as_of })] }] }] },
      ];
      const t = statement(['Total'], nodes);
      return { book: d.book, title: 'Balance Sheet', range: `As of ${longDate(d.as_of)}`, body: t.el, fold: t.fold,
        warning: d.balanced ? null : 'Assets do not equal liabilities plus equity. Something is wrong with this book.' };
    },
  },

  'trial-balance': {
    title: 'Trial Balance',
    defaults: () => ({ preset: 'today', as_of: today() }),
    async controls(ctx, q) {
      const dates = dateRange({ mode: 'asof', preset: q.preset, asOf: q.as_of, fyStartMonth: fyMonth(ctx) });
      return { els: [dates.el], values: () => dates.value() };
    },
    async run(ctx, q) {
      const d = await api.bget('/reports/trial-balance', { as_of: q.as_of });
      const from = fyStart(d.as_of, fyMonth(ctx));
      const nodes = d.rows.map((r) => {
        const to = glLink(r.account_id, from, d.as_of);
        return { label: `${r.number ? `${r.number} ` : ''}${r.account}`, values: [r.debit_cents, r.credit_cents], hrefs: [to, to] };
      });
      nodes.push({ label: 'Total', values: [d.total_debit_cents, d.total_credit_cents], kind: 'grand' });
      const t = statement(['Debit', 'Credit'], nodes, { blankZero: true, firstLabel: 'Account' });
      return { book: d.book, title: 'Trial Balance', range: `As of ${longDate(d.as_of)}`, body: t.el,
        warning: d.total_debit_cents === d.total_credit_cents ? null : 'Debits do not equal credits. Something is wrong with this book.' };
    },
  },

  'general-ledger': {
    title: 'General Ledger',
    defaults: (ctx) => ({ preset: 'this_month', ...presetRange('this_month', { fyStartMonth: fyMonth(ctx) }), account: '' }),
    async controls(ctx, q) {
      const dates = dateRange({ mode: 'range', preset: q.preset, start: q.start, end: q.end, fyStartMonth: fyMonth(ctx) });
      const accounts = await api.bget('/accounts', { include_inactive: 1 });
      const given = accounts.find((a) => a.id === q.account || (q.account && (a.number === q.account || a.name === q.account)));   // a link may name it any way
      const acct = accountPicker({ accounts, value: given ? given.id : null, placeholder: 'All accounts' });
      acct.el.style.minWidth = '260px';
      return { els: [dates.el, inline('Account', acct.el)], values: () => ({ ...dates.value(), account: acct.value || '' }) };
    },
    async run(ctx, q) {
      const [d, types] = await Promise.all([api.bget('/reports/general-ledger', { start: q.start, end: q.end, account: q.account }), api.accountTypes()]);
      const yearStart = fyStart(q.end, fyMonth(ctx));
      const spansYears = q.start < yearStart;
      const sign = Object.fromEntries(types.map((t) => [t.name, t.normal_sign]));
      const tbody = h('tbody');
      const fold = collapsing(tbody);
      const num = (v, opts) => h('td', { class: 'al-right' }, moneyCell(v, { dollar: false, ...(opts || {}) }));
      d.forEach((a, i) => {
        const group = `a${i}`;
        const s = sign[a.type] || 1;
        const debits = a.rows.reduce((t, r) => t + (r.amount_cents > 0 ? r.amount_cents : 0), 0);
        const credits = a.rows.reduce((t, r) => t + (r.amount_cents < 0 ? -r.amount_cents : 0), 0);
        const closed = (v) => h('td', { class: 'al-right' }, h('span', { class: 'when-collapsed no-export' }, moneyCell(v, { dollar: false })));
        tbody.append(
          h('tr', { class: 'r-head', dataset: { group, anc: '' } },
            h('td', { colspan: 6, class: 'label' }, toggleButton(fold, group), a.account, ' ', h('span', { class: 'muted no-export' }, a.type)),
            closed(debits), closed(credits), closed(a.closing_cents * s)),
          h('tr', { class: 'r-row', dataset: { anc: group } }, h('td', { colspan: 8, class: 'label lvl-1 muted' }, 'Beginning balance'), num(a.opening_cents * s)),
          ...a.rows.map((r) => h('tr', { class: 'r-line', dataset: { anc: group }, tabindex: 0, title: 'Open this transaction',
            onClick: () => showEntry(r.entry_id), onKeydown: (e) => { if (e.key === 'Enter') showEntry(r.entry_id); } },
            h('td', { class: 'lvl-1' }, fmtDate(r.date)), h('td', null, kindLabel(r.kind)), h('td', null, r.doc_number || `#${r.number}`),
            h('td', null, r.contact || ''), h('td', { class: 'wrap' }, r.memo || ''), h('td', null, r.class || ''),
            num(r.amount_cents > 0 ? r.amount_cents : null), num(r.amount_cents < 0 ? -r.amount_cents : null), num(r.balance_cents * s))),
          h('tr', { class: 'r-total', dataset: { anc: group } }, h('td', { colspan: 6, class: 'label lvl-1' }, `Total for ${a.account}`),
            num(debits), num(credits), num(a.closing_cents * s)));
      });
      const body = d.length ? h('table', { class: 'rpt' }, h('thead', null, h('tr', null,
        ['Date', 'Type', 'No.', 'Name', 'Memo', 'Class'].map((c) => h('th', null, c)), ['Debit', 'Credit', spansYears ? 'Cumulative balance' : 'Balance'].map((c) => h('th', { class: 'al-right' }, c)))), tbody)
        : emptyState('Nothing posted in this period.', 'Try a wider period or another account.');
      return { book: ctx.book.name, title: 'General Ledger', range: rangeText(q.start, q.end), body, fold: d.length ? fold : null, wide: true,
        note: (spansYears ? `Balances accumulate posted transactions across fiscal years. To compare with the trial balance, start on ${fmtDate(yearStart)}. ` : '')
          + 'Assets and expenses show debit balances as positive. Liabilities, equity and income show credit balances as positive.' };
    },
  },

  1099: {
    title: '1099 Vendors',
    defaults: () => ({ year: String(parseISO(today()).getFullYear()), threshold: '' }),
    async controls(ctx, q) {
      const now = parseISO(today()).getFullYear();
      const year = select([0, 1, 2, 3].map((i) => String(now - i)), q.year);
      const threshold = input({ value: q.threshold || '', placeholder: 'Standard', style: 'width:120px', inputmode: 'decimal' });
      return { els: [inline('Calendar year', year), inline('Threshold ($)', threshold)], values: () => ({ year: year.value, threshold: threshold.value.trim() }) };
    },
    async run(ctx, q) {
      const d = await api.bget('/reports/1099', { year: q.year, threshold: q.threshold });
      const vendors = (rows, withBox) => table({
        rows, empty: 'None.', sort: { key: 'paid_cents', dir: 'desc' },
        columns: [
          { key: 'contact', label: 'Vendor' },
          ...(withBox ? [{ key: 'box', label: 'Box' }] : []),
          { key: 'payments', label: 'Payments', align: 'right' },
          { key: 'paid_cents', label: 'Paid', type: 'money' },
          { key: 'accounts', label: 'Paid for', class: 'wrap', value: (v) => v.accounts.join(', ') },
        ],
        footer: (shown) => (shown.length ? ['Total', ...(withBox ? [''] : []), '', money(shown.reduce((t, v) => t + v.paid_cents, 0)), ''] : null),
      }).el;
      const unnamed = table({
        rows: d.unnamed.largest, empty: 'None.',
        onRowClick: (u) => showEntry(u.entry_number),
        columns: [
          { key: 'date', label: 'Date', type: 'date' },
          { key: 'entry_number', label: 'Entry', render: (u) => `#${u.entry_number}` },
          { key: 'memo', label: 'Memo', class: 'wrap' },
          { key: 'amount_cents', label: 'Amount', type: 'money' },
        ],
      }).el;
      const body = h('div', null,
        h('h3', { class: 'sheet-section' }, `To file: marked for a 1099 and paid ${money(d.threshold_cents)} or more (${d.file.length})`), vendors(d.file, true),
        h('h3', { class: 'sheet-section' }, `To review: not marked, paid ${money(d.threshold_cents)} or more (${d.review.length})`), vendors(d.review, true),
        h('h3', { class: 'sheet-section' }, `Bank payments with no name: ${d.unnamed.count}, ${money(d.unnamed.total_cents)} in all${d.unnamed.count > d.unnamed.largest.length ? ` (largest ${d.unnamed.largest.length} shown)` : ''}`), unnamed,
        h('ul', { class: 'notes' },
          h('li', null, `Threshold: ${money(d.threshold_cents)}. ${d.threshold_note}.`),
          h('li', null, 'Cash basis, payments from bank accounts only. Card payments and payroll are left out.'),
          d.marked_but_under_threshold ? h('li', null, `${d.marked_but_under_threshold} marked ${d.marked_but_under_threshold === 1 ? 'vendor is' : 'vendors are'} under the threshold.`) : null,
          d.unmarked_paid_only_for_never_1099 ? h('li', null, `${d.unmarked_paid_only_for_never_1099} unmarked ${d.unmarked_paid_only_for_never_1099 === 1 ? 'vendor was' : 'vendors were'} paid only for things that never get a 1099 (insurance, utilities and the like).`) : null,
          d.payroll_left_out_cents ? h('li', null, `${money(d.payroll_left_out_cents)} of payroll paid from the bank is left out.`) : null));
      return { book: d.book, title: '1099 Vendors', range: `Calendar year ${d.year}`, body };
    },
  },

  'statement-package': {
    title: 'Statement Package',
    manual: true,
    defaults: () => ({ month: presetRange('last_month').start.slice(0, 7), by_class: '', by_provider: '', split: '' }),
    async controls(ctx, q) {
      const month = input({ type: 'month', value: q.month, style: 'width:170px' });
      const byClass = checkbox('Add profit and loss by class', q.by_class === '1');
      const byProvider = checkbox('Add provider summary', q.by_provider === '1');
      const split = checkbox('Share practice overhead by collections', q.split === '1');
      const flag = (c) => (c.box.checked ? '1' : '');
      return { els: [inline('Month', month), byClass, byProvider, split], runLabel: 'Build PDF', runIcon: 'download',
        values: () => ({ month: month.value, by_class: flag(byClass), by_provider: flag(byProvider), split: flag(split) }) };
    },
    intro: () => emptyState('Statement package', 'Pick the month and press Build PDF. You get a cover, the balance sheet and the profit and loss for the month and the year to date.'),
    async run(ctx, q) {
      if (!q.month) throw new Error('Pick a month.');
      const f = await api.bfile('/reports/statement-package.pdf', { month: q.month, by_class: q.by_class, by_provider: q.by_provider,
        split_overhead: q.split });
      downloadBlob(f.blob, f.filename);
      const info = f.info || {};
      const behind = info.not_reconciled_through_month_end || [];
      const body = h('div', null,
        h('div', { class: `banner ${info.ready ? 'banner-ok' : ''}` }, icon(info.ready ? 'check' : 'alert', 18), h('div', null,
          h('strong', null, info.ready ? 'Built, and the month is reconciled.' : 'Built. Look at this before you send it.'),
          behind.map((a) => h('div', null, `${a.account}: ${a.reconciled_through ? `reconciled through ${fmtDate(a.reconciled_through)}` : 'never reconciled'}.`)),
          info.bank_lines_in_inbox ? h('div', null, `${info.bank_lines_in_inbox} bank lines for the period still wait in the inbox.`) : null)),
        h('dl', { class: 'kv' },
          h('dt', null, 'File'), h('dd', null, f.filename),
          h('dt', null, 'Pages'), h('dd', null, `${info.pages} (${(info.sections || []).join(', ')})`),
          h('dt', null, 'Net income, month'), h('dd', null, moneyCell(info.net_income_month_cents)),
          h('dt', null, 'Net income, year to date'), h('dd', null, moneyCell(info.net_income_ytd_cents)),
          h('dt', null, 'Total assets'), h('dd', null, moneyCell(info.total_assets_cents))),
        h('p', { class: 'notes' }, 'The PDF is in your downloads folder. Nothing was written to the books.'));
      const m = parseISO(`${q.month}-01`);
      return { book: ctx.book.name, title: 'Statement Package', range: m.toLocaleDateString('en-US', { month: 'long', year: 'numeric' }), body };
    },
  },
};

// ---------------------------------------------------------------- the page

export async function render(el, ctx) {
  const key = ctx.params.report;
  const def = REPORTS[key];
  if (!def) {
    el.append(emptyState('There is no such report.', null, link('See all reports', href('reports'))));
    return;
  }
  document.title = `${def.title} - ${ctx.book.name} - Ledger`;
  const q = { ...def.defaults(ctx), ...ctx.query };
  if (ctx.query.start || ctx.query.end || ctx.query.as_of) q.preset = ctx.query.preset || 'custom';
  const controls = await def.controls(ctx, q);
  const sheet = h('div', { class: 'sheet' });
  const tools = h('div', { class: 'page-actions' });
  let seq = 0;

  async function run(values) {
    const mine = ++seq;
    sheet.className = 'sheet';
    sheet.replaceChildren(spinner('Running the report'));
    tools.replaceChildren();
    try {
      const r = await def.run(ctx, values);
      if (mine !== seq) return;
      sheet.classList.toggle('sheet-wide', !!r.wide);
      fill(sheet,
        h('div', { class: 'sheet-head' }, h('div', { class: 'sheet-book' }, r.book), h('div', { class: 'sheet-title' }, r.title), h('div', { class: 'sheet-range' }, r.range)),
        r.warning ? h('div', { class: 'banner banner-danger' }, icon('alert', 18), h('div', null, r.warning)) : null,
        h('div', { class: 'sheet-scroll' }, r.body),
        h('div', { class: 'sheet-foot' }, r.note ? h('div', null, r.note) : null,
          `${ctx.session.firm}. Run ${new Date().toLocaleString('en-US', { dateStyle: 'medium', timeStyle: 'short' })}. No assurance is provided.`));
      const tables = () => [...sheet.querySelectorAll('table')];
      tools.replaceChildren(...[
        r.fold ? button('Collapse all', { kind: 'ghost', small: true, onClick: () => r.fold.setAll(true) }) : null,
        r.fold ? button('Expand all', { kind: 'ghost', small: true, onClick: () => r.fold.setAll(false) }) : null,
        tables().length ? button('Export CSV', { small: true, icon: 'download', onClick: () => downloadText(tables().map(tableToCsv).join('\r\n\r\n'), `${ctx.book.name} ${r.title}.csv`) }) : null,
        button('Print', { small: true, icon: 'print', onClick: () => window.print() }),
      ].filter(Boolean));
    } catch (e) {
      if (mine !== seq) return;
      console.error(e);
      sheet.replaceChildren(errorBox(e, () => run(values)));
    }
  }

  const go = () => {
    const values = controls.values();
    setQuery(values);
    run(values);
  };
  const bar = h('div', { class: 'report-bar' }, controls.els, button(controls.runLabel || 'Run report', { kind: 'primary', icon: controls.runIcon, onClick: go }));
  bar.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && e.target.matches('input, select') && !e.defaultPrevented) { e.preventDefault(); go(); }
  });

  add(el,
    h('div', { class: 'page-header' },
      h('div', null, h('div', { class: 'page-sub' }, link('Reports', href('reports')), ' / ', def.title), h('h1', null, def.title)),
      tools),
    bar, sheet);

  if (def.manual) sheet.replaceChildren(def.intro());
  else run(q);
}
