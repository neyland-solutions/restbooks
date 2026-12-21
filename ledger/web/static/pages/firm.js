// Firm home: what waits across every client. Three tiles from one call, GET /api/firm/clients (the firm_clients tool):
// clients with bank lines to review, accounts not reconciled through the last month end, and how far each client's
// books are closed.

import { api } from '/static/api.js';
import { h, add, svg, load, href, plural, fmtDate, fmtDateTime, greeting, monthLabel, addDays } from '/static/ui.js';

export const title = 'Firm home';

// The month end before the one given.
const monthBefore = (iso) => addDays(`${iso.slice(0, 8)}01`, -1);

function rows(list, text) {
  if (!list.length) return h('div', { class: 'tile-none' }, 'Nothing waiting. Every client is up to date.');
  return list.map(([c, n]) => h('a', { class: 'tile-row', href: href('home', { client: c.id }) },
    h('span', null, h('b', null, c.name), h('small', null, text(n))), h('span', { class: 'go' }, 'Open')));
}

// The donut: one arc per bucket that has clients, the count in the middle.
function donut(buckets, total) {
  let off = 25;
  const arcs = buckets.filter((b) => b.n).map((b) => {
    const pct = (b.n / total) * 100;
    const len = Math.max(pct - (buckets.filter((x) => x.n).length > 1 ? 0.8 : 0), 0.1);
    const arc = svg('circle', { class: b.cls, cx: 21, cy: 21, r: 15.915, fill: 'none', 'stroke-width': 6.5, 'stroke-dasharray': `${len} ${100 - len}`, 'stroke-dashoffset': off },
      svg('title', null, `${b.label}: ${b.n}`));
    off -= pct;
    return arc;
  });
  return svg('svg', { class: 'donut', viewBox: '0 0 42 42', role: 'img', 'aria-label': `Books close status across ${plural(total, 'client')}` },
    total ? arcs : svg('circle', { class: 'close-5', cx: 21, cy: 21, r: 15.915, fill: 'none', 'stroke-width': 6.5 }),
    svg('text', { class: 'donut-n', x: 21, y: 21.5, 'text-anchor': 'middle' }, String(total)),
    svg('text', { class: 'donut-l', x: 21, y: 26.5, 'text-anchor': 'middle' }, total === 1 ? 'client' : 'clients'));
}

export async function render(el, ctx) {
  const body = h('div');
  const draw = () => load(body, () => api.get('/api/firm/clients'), (d) => {
    const clients = d.clients;
    const review = clients.filter((c) => c.to_review).map((c) => [c, c.to_review]).sort((a, b) => b[1] - a[1]);
    const unrec = clients.filter((c) => c.unreconciled_accounts).map((c) => [c, c.unreconciled_accounts]).sort((a, b) => b[1] - a[1]);
    const m0 = d.month_end;
    const m1 = monthBefore(m0);
    const m2 = monthBefore(m1);
    const buckets = [
      { label: `Closed through ${monthLabel(m0)}`, cls: 'close-1', test: (c) => c.closed_through && c.closed_through >= m0 },
      { label: `Through ${monthLabel(m1)}`, cls: 'close-2', test: (c) => c.closed_through && c.closed_through < m0 && c.closed_through >= m1 },
      { label: `Through ${monthLabel(m2)}`, cls: 'close-3', test: (c) => c.closed_through && c.closed_through < m1 && c.closed_through >= m2 },
      { label: 'Earlier', cls: 'close-4', test: (c) => c.closed_through && c.closed_through < m2 },
      { label: 'Not closed yet', cls: 'close-5', test: (c) => !c.closed_through },
    ].map((b) => ({ ...b, n: clients.filter(b.test).length }));
    add(body,
      h('div', { class: 'glance' }, h('h2', null, 'Firm at a glance'),
        h('span', { class: 'muted small' }, fmtDateTime(new Date().toISOString()), ' ',
          h('button', { class: 'link-btn', type: 'button', onClick: draw }, 'Refresh'))),
      h('div', { class: 'tiles' },
        h('section', { class: 'tile' }, h('div', { class: 'tile-head' }, h('h3', null, 'Clients with lines to review')),
          h('div', { class: 'tile-sub' }, 'Bank and card lines waiting in For review'),
          h('div', { class: 'tile-count' }, String(review.length)),
          h('div', { class: 'tile-rows' }, rows(review, (n) => `${n} to review`))),
        h('section', { class: 'tile' }, h('div', { class: 'tile-head' }, h('h3', null, 'Accounts not reconciled')),
          h('div', { class: 'tile-sub' }, `Through ${fmtDate(m0)}, last month end`),
          h('div', { class: 'tile-count' }, String(unrec.reduce((s, x) => s + x[1], 0))),
          h('div', { class: 'tile-rows' }, rows(unrec, (n) => `${plural(n, 'account')} not reconciled`))),
        h('section', { class: 'tile' }, h('div', { class: 'tile-head' }, h('h3', null, 'Books close status')),
          h('div', { class: 'tile-sub' }, "Month each client's books are closed through"),
          h('div', { class: 'donut-wrap' }, donut(buckets, clients.length),
            h('ul', { class: 'legend' }, buckets.map((b) => h('li', null, h('i', { class: b.cls }), h('span', null, b.label), h('b', null, String(b.n)))))),
          h('a', { class: 'btn', href: href('clients') }, 'Go to client list'))));
  });

  add(el, h('div', { class: 'page-narrow' },
    h('div', { class: 'greet' }, h('h1', null, greeting(ctx.session.staff))),
    h('span', { class: 'pill' }, ctx.session.firm),
    body));
  draw();
}
