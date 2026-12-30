// The Better view's frame: its menu, the page name and month at the top, and the two hints every page shares.
// app.js decides which view is on and calls drawMenu; each Better page calls head() when it starts.

import { h, fill, icon, svg, select, go, href, today } from '/static/ui.js';
import { addMonths, change, chooseMonth, monthName } from '/static/better/figures.js';

// ---------------------------------------------------------------- the month every Better page is about

let kept = null;      // stays when the person moves to another page or client

export function pageMonth(query) {
  kept = chooseMonth(query.month, kept, today());
  return kept;
}

const MONTHS_BACK = 36;     // in the list; the arrows go further

// The page's name and its month, in the bar at the top. path: the page's own address.
export function head(title, month, path) {
  hideTip();
  const box = document.getElementById('b-head');
  if (!box) return;
  const had = box.contains(document.activeElement) ? document.activeElement.dataset.k : null;
  const now = today().slice(0, 7);
  const to = (m) => go(path, { month: m });
  const months = Array.from({ length: MONTHS_BACK }, (_, i) => addMonths(now, -i));
  if (!months.includes(month)) months.push(month);
  const step = (k, label, ic, m, off) => h('button', { type: 'button', class: 'b-step', dataset: { k }, 'aria-label': label, title: label, disabled: off, onClick: () => to(m) }, icon(ic, 16));
  const pick = select(months.map((m) => [m, monthName(m)]), month, { 'aria-label': 'Month', class: 'b-month', 'data-k': 'pick' });
  pick.addEventListener('change', () => to(pick.value));
  fill(box, h('h1', null, title), h('div', { class: 'b-months' },
    step('back', 'Month before', 'left', addMonths(month, -1), false), pick, step('on', 'Month after', 'right', addMonths(month, 1), month >= now)));
  const again = had && box.querySelector(`[data-k="${had}"]:not(:disabled)`);
  if (again) again.focus();
}

// A month that has not ended: say so, so nobody reads half a month as a whole one.
export const notOver = (month) => (month >= today().slice(0, 7)
  ? h('p', { class: 'b-part' }, `${monthName(month)} is not over, so its figures are not complete.`) : null);

// ---------------------------------------------------------------- the menu

// groups: [[heading or null, [[label, icon, address, is it on show], ...]], ...]
export function drawMenu(el, { mark, client, create, groups }) {
  const item = ([label, ic, to, on]) => h('a', { class: `b-nav${on ? ' on' : ''}`, href: to, 'aria-current': on ? 'page' : null }, icon(ic, 18), h('span', null, label));
  fill(el, h('div', { class: 'b-brand' }, mark, client), create,
    h('nav', { class: 'b-menu', 'aria-label': 'Pages' }, groups.map(([heading, items]) => [heading ? h('h3', null, heading) : null, items.map(item)])));
}

// ---------------------------------------------------------------- shared pieces

export function bcard(title, body, { right, wide = 12 } = {}) {
  return h('section', { class: `b-card b-w${wide}` }, h('div', { class: 'b-card-h' }, h('h2', null, title), right || null), body);
}

// The move from the month before. goodUp: is a rise good news? brief leaves out what it is compared with.
export function delta(now, was, month, { goodUp = true, brief = false } = {}) {
  const c = change(now, was);
  if (!c.dir) return h('span', { class: 'muted' }, brief ? c.text : `Same as ${monthName(addMonths(month, -1), false)}`);
  return h('span', { class: `b-delta ${(c.dir > 0) === goodUp ? 'good' : 'bad'}` },
    h('span', { 'aria-hidden': 'true' }, c.dir > 0 ? '▲ ' : '▼ '), h('span', { class: 'b-sr' }, c.dir > 0 ? 'Up ' : 'Down '),
    c.text, brief ? null : ` from ${monthName(addMonths(month, -1), false)}`);
}

let tipEl = null;
export function hideTip() { if (tipEl) tipEl.hidden = true; }

// A small label over a mark, on hover and on keyboard focus.
export function tip(el, text) {
  const show = () => {
    if (!tipEl) {
      tipEl = h('div', { class: 'b-tip', role: 'tooltip' });
      document.body.append(tipEl);
      window.addEventListener('scroll', hideTip, true);
    }
    const r = el.getBoundingClientRect();
    tipEl.textContent = text;
    tipEl.hidden = false;
    tipEl.style.left = `${Math.max(6, Math.min(window.innerWidth - tipEl.offsetWidth - 6, r.left + r.width / 2 - tipEl.offsetWidth / 2))}px`;
    tipEl.style.top = `${Math.max(6, r.top - tipEl.offsetHeight - 6)}px`;
  };
  el.addEventListener('mouseenter', show);
  el.addEventListener('focus', show);
  el.addEventListener('mouseleave', hideTip);
  el.addEventListener('blur', hideTip);
  return el;
}

// The Switch view button: the same spot in both views (styles: better.css).
export function viewButton(onClick) {
  return h('button', { type: 'button', class: 'view-switch', onClick },
    svg('svg', { viewBox: '0 0 20 20', width: 16, height: 16, class: 'icon', 'aria-hidden': 'true' }, svg('path', { d: 'M3 3h10v10H3zM7 13v4h10V7h-4' })), 'Switch view');
}

export const plHref = (month) => href('reports/profit-loss', { month });
