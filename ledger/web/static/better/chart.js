// Charts for the Better pages: plain SVG drawn at the width it has, so labels stay readable. The last month is bright, the
// ones before it are faded and brighten on hover. Every mark says its figures on hover, on focus and to a screen reader.

import { h, fill, svg } from '/static/ui.js';
import { axisLabel, scale, whole } from '/static/better/figures.js';
import { tip } from '/static/better/shell.js';

// Columns: one or two series over months, on one scale. labels: 'Nov 2026', ...
export function columns(labels, series, names, height = 200) {
  const s = scale(series.flat());
  if (!s) return h('p', { class: 'b-none' }, 'Nothing posted in these 12 months.');
  const plot = h('div', { class: 'b-plot', style: { height: `${height}px` } });
  let drawn = 0;
  new ResizeObserver(() => {
    const w = Math.floor(plot.clientWidth);
    if (w > 0 && w !== drawn) { drawn = w; fill(plot, draw(w, height, s, labels, series, names)); }
  }).observe(plot);
  return h('div', null, series.length > 1 ? h('div', { class: 'b-legend' }, names.map((n, k) => h('span', null, h('i', { class: `k${k}` }), n))) : null, plot);
}

function draw(W, H, { top, bottom, step }, labels, series, names) {
  const L = 50, B = 22, T = 8, last = labels.length - 1;
  const y = (v) => T + (H - B - T) * ((top - v) / (top - bottom));
  const slot = (W - L) / labels.length;
  const bw = Math.min(24, (slot * 0.66) / series.length);
  const out = svg('svg', { viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: 'group', 'aria-label': `${names.join(' and ')} by month, ${labels[0]} to ${labels[last]}` },
    svg('defs', null, svg('linearGradient', { id: 'b-fresh', x1: 0, y1: 0, x2: 0, y2: 1 }, svg('stop', { offset: 0, 'stop-color': '#8de3e9' }), svg('stop', { offset: 1, 'stop-color': '#aaefd7' }))));
  for (let i = 0; i <= Math.round((top - bottom) / step); i += 1) {
    const v = bottom + i * step;
    out.append(svg('line', { x1: L, x2: W, y1: y(v), y2: y(v), class: v === 0 ? 'b-zero' : 'b-grid-line' }), svg('text', { x: L - 6, y: y(v) + 4, class: 'b-axis', 'text-anchor': 'end' }, axisLabel(v, step)));
  }
  labels.forEach((label, i) => {
    const text = `${label}: ${series.map((d, k) => `${names[k]} ${whole(d[i])}`).join(', ')}`;
    const g = svg('g', { class: 'b-slot', tabindex: 0, role: 'img', 'aria-label': text }, svg('rect', { x: L + slot * i, y: T, width: slot, height: H - B - T, class: 'b-hit' }));
    const x0 = L + slot * i + (slot - bw * series.length - 2 * (series.length - 1)) / 2;
    series.forEach((d, k) => {
      const at = y(d[i]), base = y(0), tall = Math.abs(base - at);
      if (tall < 0.5) return;
      const x = x0 + k * (bw + 2), r = Math.min(4, tall, bw / 2), end = at < base ? r : -r;     // rounded at the far end, up or down
      g.append(svg('path', { class: `${series.length > 1 ? `b-s${k}` : 'b-one'}${i === last ? ' now' : ''}`,
        d: `M${x},${base}V${at + end}Q${x},${at} ${x + r},${at}H${x + bw - r}Q${x + bw},${at} ${x + bw},${at + end}V${base}Z` }));
    });
    out.append(tip(g, text));
    if (slot >= 27 || (last - i) % 2 === 0) out.append(svg('text', { x: L + slot * (i + 0.5), y: H - 6, class: 'b-axis', 'text-anchor': 'middle' }, label.slice(0, 3)));
  });
  return out;
}

// Bars across, one row each: {name, title, cents, onClick}.
export function bars(rows) {
  const top = Math.max(...rows.map((r) => r.cents), 1);
  return h('div', null, rows.map((r) => h('button', { type: 'button', class: 'b-bar', title: r.title, onClick: r.onClick },
    h('span', { class: 'b-ell' }, r.name), h('span', { class: 'b-track' }, h('i', { style: { width: `${Math.max(0, r.cents / top) * 100}%` } })), h('span', { class: 'b-num' }, whole(r.cents)))));
}
