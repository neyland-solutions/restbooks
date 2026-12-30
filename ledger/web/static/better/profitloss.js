// Better's Profit and loss: the month in a sentence, 12 months of income and costs, and the statement with this month, the
// month before and the fiscal year to date. Every figure and total is the server's own (/reports/profit-loss).

import { api } from '/static/api.js';
import { h, add, fyStart, href, link, load, money, monthEnd } from '/static/ui.js';
import { addMonths, monthName, tree, whole } from '/static/better/figures.js';
import { columns } from '/static/better/chart.js';
import { COSTS, REVENUE, openAccount, plYear } from '/static/better/account.js';
import { bcard, delta, head, notOver, pageMonth } from '/static/better/shell.js';

export const title = 'Profit and loss';

const NAMES = { Income: 'Income', 'Cost of Goods Sold': 'Cost of goods sold', Expense: 'Expenses', 'Other Income': 'Other income', 'Other Expense': 'Other expenses' };

function sentence(p, month, open) {
  const n = p.net.length - 1;
  const before = monthName(addMonths(month, -1), false);
  const d = p.net[n] - p.net[n - 1];
  const moved = COSTS.flatMap((s) => p.sections[s].map((r) => ({ r, s, d: r.cents[n] - r.cents[n - 1] }))).filter((x) => x.d).sort((a, b) => Math.abs(b.d) - Math.abs(a.d))[0];
  return h('p', { class: 'b-say' }, `${p.net[n] < 0 ? 'Net loss' : 'Net income'} was ${whole(Math.abs(p.net[n]))} in ${monthName(month)}. `,
    d ? `The bottom line is ${whole(Math.abs(d))} ${d > 0 ? 'higher' : 'lower'} than in ${before}. ` : `The bottom line is the same as in ${before}. `,
    moved ? [`The cost that changed most was ${moved.r.account.split(':').pop()}, ${moved.d > 0 ? 'up' : 'down'} ${whole(Math.abs(moved.d))}. `,
      h('button', { type: 'button', class: 'btn btn-link', onClick: () => open(moved.r, moved.s) }, 'See why')] : null);
}

function statement(p, ytd, month, open) {
  const n = p.net.length - 1;
  const year = new Map(Object.values(ytd.sections).flat().map((r) => [r.account_id, r.cents[0]]));
  const line = (name, [now, was, total], { cls, goodUp, depth = 0, row, section } = {}) => h('tr', { class: cls },
    h('th', { scope: 'row', style: { paddingLeft: `${8 + depth * 18}px` } }, name),
    h('td', { class: 'b-num' }, row ? h('button', { type: 'button', class: 'b-fig', 'aria-label': `${name}, ${money(now)}. Open its history`, onClick: () => open(row, section) }, money(now)) : money(now)),
    h('td', { class: 'b-num' }, money(was)), h('td', { class: 'b-num b-chg' }, delta(now, was, month, { goodUp, brief: true })), h('td', { class: 'b-num' }, money(total)));
  const total = (name, key, opts) => line(name, [p.totals[key][n], p.totals[key][n - 1], ytd.totals[key][0]], opts);
  const any = (key) => p.sections[key].some((r) => r.cents[n] || r.cents[n - 1] || year.get(r.account_id));

  function section(key) {
    if (!any(key) && key !== 'Income' && key !== 'Expense') return null;
    const goodUp = REVENUE.includes(key);
    const rows = new Map(p.sections[key].map((r) => [r.account_id, r]));
    const nodes = tree(p.sections[key].map((r) => ({ account: r.account, account_id: r.account_id, cents: [r.cents[n], r.cents[n - 1], year.get(r.account_id) || 0] })).filter((r) => r.cents.some(Boolean)));
    const walk = (node, depth) => (node.children.length
      ? [line(node.label, node.cents, { cls: 'b-parent', goodUp, depth }),
        node.own ? line(`${node.label}, not in a sub-account`, node.own, { goodUp, depth: depth + 1, row: rows.get(node.id), section: key }) : null,
        node.children.map((c) => walk(c, depth + 1))]
      : line(node.label, node.cents, { goodUp, depth, row: rows.get(node.id), section: key }));
    return [h('tr', { class: 'b-sec' }, h('th', { colspan: 5, scope: 'colgroup' }, NAMES[key])), nodes.map((x) => walk(x, 1)), total(`Total ${NAMES[key].toLowerCase()}`, key, { cls: 'b-tot', goodUp })];
  }

  const other = any('Other Income') || any('Other Expense');
  const heads = [monthName(month), monthName(addMonths(month, -1)), 'Change', `${ytd.start.slice(5, 7) === '01' ? 'Year' : 'Fiscal year'} to date`];
  return h('div', { class: 'b-scroll' }, h('table', { class: 'b-table' }, h('thead', null, h('tr', null, h('td'), heads.map((x) => h('th', { class: 'b-num', scope: 'col' }, x)))),
    h('tbody', null, section('Income'), any('Cost of Goods Sold') ? [section('Cost of Goods Sold'), total('Gross profit', 'Gross Profit', { cls: 'b-tot', goodUp: true })] : null,
      section('Expense'), other ? [total('Net operating income', 'Net Operating Income', { cls: 'b-tot', goodUp: true }), section('Other Income'), section('Other Expense')] : null,
      total('Net income', 'Net Income', { cls: 'b-net', goodUp: true }))));
}

export async function render(el, ctx) {
  const month = pageMonth(ctx.query);
  const end = monthEnd(`${month}-01`);
  const start = fyStart(end, ctx.book.fiscal_year_start_month || 1);
  head(title, month, 'reports/profit-loss');
  const body = h('div');
  add(el, notOver(month), body);
  await load(body, () => Promise.all([plYear(month), api.bget('/reports/profit-loss', { start, end })]), ([p, ytd]) => {
    const open = (row, section) => openAccount(p, row, section, month);
    add(body, sentence(p, month, open), h('div', { class: 'b-cards' },
      bcard('Income and costs, 12 months', columns(p.months, [p.income, p.costs], ['Income', 'Costs'], 210)),
      bcard('Statement', statement(p, ytd, month, open), { right: link('Full report, export and print', href('reports/profit-loss', { preset: 'custom', start: `${month}-01`, end })) })));
  });
}
