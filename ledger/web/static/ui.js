// Shared UI helpers for every page. Plain DOM, no framework.
//
//   import { h, money, table, formDrawer, accountPicker, toast, ... } from '/static/ui.js';
//
// ---- Elements
//   h(tag, attrs, ...children) -> Element          attrs: class, style, dataset {..}, onClick etc, any attribute.
//                                                  Children: nodes, strings, numbers, arrays; null and false are skipped.
//   add(el, ...children) / fill(el, ...children)   append to el / replace what el holds, with the same child rules.
//                                                  Use these, not el.append: the DOM's own append writes "null".
//   icon(name, size = 18) -> SVGElement            names: see ICONS below.
//   svg(tag, attrs, ...children) -> SVG element    for a drawing (h() makes HTML elements only)
//   greeting(name) -> 'Good morning, Sam!'         by the clock on this PC
//   button(label, {kind, onClick, icon, title, small, type, disabled}) -> <button>
//                                                  kind: 'primary' | 'default' | 'ghost' | 'danger' | 'link'
//   link(label, href, attrs) -> <a>
//   badge(text, kind) -> <span>                    kind: 'neutral' | 'ok' | 'warn' | 'danger' | 'info'
//   field(label, control, {hint, required, wide}) -> labelled form row
//   input(attrs) -> <input>                        select(options, value, attrs) -> <select>
//                                                  options: 'x' | [value, label] | {group, options: [...]}
//   checkbox(label, checked, onChange) -> <label> holding the box (its .box is the input)
//   dateInput(value, attrs) -> <input type=date>   value and .value are 'YYYY-MM-DD'
//   pageHeader({title, subtitle, actions}) -> header element for the top of a page
//   card(title, body, {actions, class}) -> section element
//
// ---- Money and dates (money is integer cents everywhere)
//   money(cents, {blankZero, dollar = true}) -> '$1,234.56', '-$1,234.56'
//   parseMoney(text) -> cents | null               takes '1,234.5', '$12', '(3.10)', '-3.10'
//   moneyCell(cents, {blankZero, href}) -> <span class="money"> (red when negative; a link when href is given)
//   dollars(cents) -> '1234.50', '-3.10'           the plain dollar string the API takes for an amount
//   plural(n, one, many) -> '1 line', '3 lines'    leafName('Parent:Child' | account) -> 'Child'
//   fmtDate('2026-03-31') -> '03/31/2026'          fmtDateTime(timestamp) -> '03/31/2026 2:05 PM'
//   today() -> 'YYYY-MM-DD' (the server's date)    isoDate(Date) / parseISO(str) / addDays(iso, n)
//   monthEnd(iso) / fyStart(iso, fyStartMonth)
//   monthLabel('2026-11-30') -> 'Nov 2026'         closedLabel(closed_through) -> 'Nov 2026' | '11/15/2026' | 'Not closed'
//   RANGE_PRESETS, ASOF_PRESETS                    [[key, label], ...]
//   presetRange(key, {fyStartMonth}) -> {start, end}        presetAsOf(key, {fyStartMonth}) -> 'YYYY-MM-DD'
//   dateRange({mode: 'range' | 'asof', preset, start, end, asOf, fyStartMonth, onChange})
//       -> {el, value()}   value() is {preset, start, end} or {preset, as_of}
//
// ---- Navigation (hash routes: #/accounts, #/reports/profit-loss?start=...)
//   href(path, query) -> '#/path?query'            go(path, query, {replace}) navigates
//   route() -> {path, query}                       setQuery(query) rewrites the query without re-rendering
//
// ---- Tables
//   table({columns, rows, rowKey, onRowClick, empty, sort: {key, dir}, footer, rowClass, filter, maxHeight})
//       -> {el, setRows(rows), setFilter(text), setPredicate(fn), visible(), refresh()}
//     column: {key, label, type: 'text' | 'money' | 'date', align, render(row), value(row), sortable, width, class,
//              blankZero, title}
//     Click a header to sort. setFilter(text) keeps rows where every word is found in some column.
//     footer(visibleRows) -> array of cell contents (one per column) or null. Headers stay in view while scrolling.
//   tableToCsv(tableElement) -> string             downloadBlob(blob, filename) / downloadText(text, filename, mime)
//
// ---- Panels and dialogs
//   drawer({title, subtitle, body, footer, width, onClose}) -> {el, body, footer, close(), setTitle(t)}
//       Slides in from the right. Esc or a click outside closes it.
//   formDrawer({title, subtitle, body, width, collect, submit, preview, reviewLabel, saveLabel, onSaved})
//       -> the drawer, plus .edited() to tell it a custom control changed.
//     The two-step save every write uses: Review runs collect() -> submit(payload, true) (the dry run) and shows
//     preview(result, payload); Save then runs submit(payload, false) and calls onSaved(result, payload).
//     collect may throw an Error to stop with a message. Enter in a field presses the main button; any edit during or after a
//     review goes back to Review. oneStep: true skips the review: the main button (saveLabel) saves at once. For
//     simple, easily undone adds only; the API's dry run stays for agents.
//   confirmDialog({title, message, confirmLabel, cancelLabel, danger}) -> Promise<boolean>
//   askText({title, message, label, placeholder, value, required, confirmLabel, danger}) -> Promise<string | null>
//   closeOverlays()                                closes every open drawer and dialog. The router calls it when the page changes.
//   toast(message, {kind: 'ok' | 'error' | 'info', ms})
//   menu(anchor, items, {align: 'left' | 'right', filter}) -> close()
//       items: {label, hint, icon, onClick, href, disabled, active} or 'divider' or {heading}
//   menuButton(label, items, {kind, icon, align}) -> <button> that opens the menu (items may be a function)
//   popover(anchor, content, {class, place: 'below' | 'right', label, role, focus, onClose}) -> {el, close()}
//       Any content hung on a button (the Create flyout, the client switcher). focus: a selector inside it to start on.
//
// ---- Pickers (type-ahead lists)
//   accountPicker({accounts, value, onChange, placeholder, filter, allowEmpty = true, allowAdd})
//       -> {el, input, value (id or null), account, setValue(id), setAccounts(list), setFilter(fn), focus()}
//     Over the chart: number, name, type. accounts: rows from api.accounts() ({id, number, name: 'Parent:Child', type}).
//     Leave it out to load them. Arrow keys move, Enter or Tab picks, Esc closes. It fires onChange(account | null)
//     and a bubbling 'change'.
//   contactPicker({contacts, value, onChange, placeholder, filter, allowEmpty = true, allowAdd})
//       -> {el, input, value (id or null), contact, setValue(id or name), setContacts(list), setFilter(fn), focus()}
//     Over the payees: name, type. contacts: rows from GET /contacts ({id, name, kind, active}). Leave it out to load
//     them. value may be an id or a name. Inactive payees are not offered. CONTACT_KINDS: [[kind, label], ...].
//   allowAdd (both): true, or {type, types, kind, onAdded(row, list)}. Puts "+ Add new account" or "+ Add new payee"
//     at the top of the list. It opens a small drawer (review, then save), then chooses the new row. Typing a name
//     that is not there and pressing Enter or Tab opens the drawer with the name filled in.
//     Accounts: types: [...] limits the types offered, type is the one first chosen. Payees: kind is the type first
//     chosen. The list the picker was given is updated in place, so pickers sharing it offer the new row too.
//
// ---- Loading, empty and error states
//   spinner(text) / errorBox(error, retry) / emptyState(title, text, action) / comingSoon(title, text)
//   load(el, fetch, render) -> shows a spinner in el, then render(data, el); on failure an error box with Retry.
//   debounce(fn, ms)

import { api } from '/static/api.js';

// ---------------------------------------------------------------- elements

export function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k === 'style' && typeof v === 'object') Object.assign(el.style, v);
    else if (k === 'dataset') Object.assign(el.dataset, v);
    else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2).toLowerCase(), v);
    else if (k === 'value' || k === 'checked' || k === 'disabled' || k === 'selected' || k === 'htmlFor') el[k] = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  add(el, children);
  return el;
}

export function add(el, ...children) {
  for (const child of children) {
    if (child === null || child === undefined || child === false) continue;
    if (Array.isArray(child)) add(el, ...child);
    else el.append(child instanceof Node ? child : String(child));
  }
  return el;
}

export function fill(el, ...children) {
  el.replaceChildren();
  return add(el, ...children);
}

const ICONS = {
  home: 'M3 11l9-7 9 7v9a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z',
  bank: 'M3 10l9-6 9 6M5 10v8M9.5 10v8M14.5 10v8M19 10v8M3 20h18',
  list: 'M4 6h16M4 12h16M4 18h16',
  journal: 'M6 3h9l4 4v14H6zM14 3v5h5M9 13h7M9 17h7',
  reconcile: 'M4 12a8 8 0 1 0 16 0 8 8 0 0 0-16 0M8.5 12.5l2.5 2.5 4.5-5',
  chart: 'M4 20V4M4 20h16M8 16v-5M12 16V8M16 16v-3',
  gear: 'M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1M5.6 18.4l2.1-2.1M16.3 7.7l2.1-2.1',
  plus: 'M12 5v14M5 12h14',
  search: 'M10.5 4a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13M15.5 15.5L20 20',
  down: 'M6 9l6 6 6-6',
  right: 'M9 6l6 6-6 6',
  left: 'M15 6l-6 6 6 6',
  x: 'M6 6l12 12M18 6L6 18',
  print: 'M7 8V4h10v4M7 17H5a1 1 0 0 1-1-1v-6a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v6a1 1 0 0 1-1 1h-2M7 14h10v6H7z',
  download: 'M12 4v11M7 11l5 5 5-5M5 20h14',
  book: 'M5 4h13v16H5zM9 4v16M12 8h3M12 12h3',
  check: 'M5 12.5l4.5 4.5L19 7.5',
  alert: 'M12 4l9 16H3zM12 10v4M12 17v.5',
  refresh: 'M20 11a8 8 0 0 0-14.5-4M4 4v4h4M4 13a8 8 0 0 0 14.5 4M20 20v-4h-4',
  edit: 'M4 20h4l10-10-4-4L4 16zM13 7l4 4',
  create: 'M3 12a9 9 0 1 0 18 0a9 9 0 1 0-18 0M12 8v8M8 12h8',
  clients: 'M6 8a3 3 0 1 0 6 0a3 3 0 1 0-6 0M3 20c0-3.3 2.7-6 6-6s6 2.7 6 6M14.5 9a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0-5 0M16.5 14.2c2.7.4 4.5 2.6 4.5 5.8',
  reports: 'M4 4v16h16M7.5 15l3.5-4.5 3 3 5-7',
  team: 'M9 8a3 3 0 1 0 6 0a3 3 0 1 0-6 0M5 20c0-3.9 3.1-7 7-7s7 3.1 7 7',
  accounting: 'M5 4h11a3 3 0 0 1 3 3v13H8a3 3 0 0 1-3-3zM5 17a3 3 0 0 1 3-3h11M9 8h6',
  help: 'M3 12a9 9 0 1 0 18 0a9 9 0 1 0-18 0M9.5 9.5a2.5 2.5 0 1 1 3.6 2.2c-.7.4-1.1.9-1.1 1.8M12 17h.01',
  bell: 'M6 16v-5a6 6 0 1 1 12 0v5l1.5 2h-15zM10 20.5a2 2 0 0 0 4 0',
  collapse: 'M4 6h10M4 12h10M4 18h10M20 9l-3 3 3 3',
  card: 'M5 6h14a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2zM3 10h18M7 15h3',
  export: 'M12 15V4M8 8l4-4 4 4M5 13v6h14v-6',
};

export function icon(name, size = 18) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('width', size);
  svg.setAttribute('height', size);
  svg.setAttribute('class', 'icon');
  svg.setAttribute('aria-hidden', 'true');
  const path = document.createElementNS(ns, 'path');
  path.setAttribute('d', ICONS[name] || ICONS.list);
  svg.append(path);
  return svg;
}

export function svg(tag, attrs, ...children) {
  const el = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v !== null && v !== undefined && v !== false) el.setAttribute(k, v);
  }
  for (const child of children.flat()) {
    if (child !== null && child !== undefined && child !== false) el.append(child instanceof Node ? child : String(child));
  }
  return el;
}

export function greeting(name) {
  const hour = new Date().getHours();
  const first = String(name || '').trim().split(/\s+/)[0];
  return `Good ${hour < 12 ? 'morning' : hour < 17 ? 'afternoon' : 'evening'}${first ? `, ${first}` : ''}!`;
}

export function button(label, { kind = 'default', onClick, icon: ic, title, small, type = 'button', disabled } = {}) {
  return h('button', { type, class: `btn btn-${kind}${small ? ' btn-small' : ''}`, onClick, title, disabled },
    ic ? icon(ic, small ? 14 : 16) : null, label ? h('span', null, label) : null);
}

export function link(label, to, attrs) {
  return h('a', { href: to, ...(attrs || {}) }, label);
}

export function badge(text, kind = 'neutral') {
  return h('span', { class: `badge badge-${kind}` }, text);
}

let fieldSeq = 0;
export function field(label, control, { hint, required, wide } = {}) {
  const target = control.matches && control.matches('input, select, textarea') ? control : control.querySelector && control.querySelector('input, select, textarea');
  if (target && !target.id) target.id = `f${++fieldSeq}`;
  return h('div', { class: `field${wide ? ' field-wide' : ''}` },
    h('label', { class: 'field-label', htmlFor: target ? target.id : null }, label, required ? h('span', { class: 'req', title: 'Needed' }, ' *') : null),
    control,
    hint ? h('div', { class: 'field-hint' }, hint) : null);
}

export function input(attrs) {
  return h('input', { type: 'text', class: 'input', autocomplete: 'off', ...(attrs || {}) });
}

export function select(options, value, attrs) {
  const opt = (o) => {
    if (o && o.group) return h('optgroup', { label: o.group }, o.options.map(opt));
    const [v, label] = Array.isArray(o) ? o : [o, o];
    return h('option', { value: v, selected: String(v) === String(value ?? '') }, label);
  };
  return h('select', { class: 'input', ...(attrs || {}) }, options.map(opt));
}

export function checkbox(label, checked, onChange) {
  const box = h('input', { type: 'checkbox', checked: !!checked, onChange: () => onChange && onChange(box.checked) });
  const el = h('label', { class: 'check' }, box, h('span', null, label));
  el.box = box;
  return el;
}

export function dateInput(value, attrs) {
  return h('input', { type: 'date', class: 'input input-date', value: value || '', ...(attrs || {}) });
}

export function pageHeader({ title, subtitle, actions } = {}) {
  return h('div', { class: 'page-header' },
    h('div', { class: 'page-header-text' }, h('h1', null, title), subtitle ? h('div', { class: 'page-sub' }, subtitle) : null),
    h('div', { class: 'page-actions' }, actions || null));
}

export function card(title, body, { actions, class: cls } = {}) {
  return h('section', { class: `card${cls ? ` ${cls}` : ''}` },
    title || actions ? h('div', { class: 'card-head' }, h('h2', null, title), h('div', { class: 'card-actions' }, actions || null)) : null,
    h('div', { class: 'card-body' }, body));
}

// ---------------------------------------------------------------- money and dates

export function money(cents, { blankZero = false, dollar = true } = {}) {
  if (cents === null || cents === undefined || Number.isNaN(cents)) return '';
  if (blankZero && cents === 0) return '';
  const abs = Math.abs(Math.round(cents));
  const text = `${Math.floor(abs / 100).toLocaleString('en-US')}.${String(abs % 100).padStart(2, '0')}`;
  return `${cents < 0 ? '-' : ''}${dollar ? '$' : ''}${text}`;
}

export function parseMoney(text) {
  let s = String(text ?? '').trim().replace(/[$,\s]/g, '');
  if (!s) return null;
  let sign = 1;
  if (/^\(.*\)$/.test(s)) { sign = -1; s = s.slice(1, -1); }
  if (s.startsWith('-')) { sign = -sign; s = s.slice(1); }
  if (!/^(\d+\.?\d{0,2}|\.\d{1,2})$/.test(s)) return null;
  const [whole, frac = ''] = s.split('.');
  return sign * (Number(whole || '0') * 100 + Number(frac.padEnd(2, '0')));
}

// Whole cents as the dollar string a write takes: no $ and no commas.
export function dollars(cents) {
  const abs = Math.abs(Math.round(cents));
  return `${cents < 0 ? '-' : ''}${Math.floor(abs / 100)}.${String(abs % 100).padStart(2, '0')}`;
}

export const plural = (n, one, many) => `${n} ${n === 1 ? one : many || `${one}s`}`;

// The last part of an account's full name ("Payroll Expenses:Wages" -> "Wages"). Takes the name or the account.
export function leafName(account) {
  const name = account && typeof account === 'object' ? account.name : account;
  return String(name || '').split(':').pop();
}

export function moneyCell(cents, { blankZero = false, href: to, dollar = true } = {}) {
  const text = money(cents, { blankZero, dollar });
  const cls = `money${cents < 0 ? ' neg' : ''}`;
  return to && text ? h('a', { class: cls, href: to }, text) : h('span', { class: cls }, text);
}

const pad = (n) => String(n).padStart(2, '0');
export const isoDate = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
export function parseISO(s) {
  const [y, m, d] = String(s).slice(0, 10).split('-').map(Number);
  return new Date(y, m - 1, d);
}
export function today() {
  const s = api.session();
  return s && s.today ? s.today : isoDate(new Date());
}
export function addDays(iso, n) {
  const d = parseISO(iso);
  d.setDate(d.getDate() + n);
  return isoDate(d);
}
export function fmtDate(s) {
  if (!s) return '';
  const [y, m, d] = String(s).slice(0, 10).split('-');
  return `${m}/${d}/${y}`;
}
export function fmtDateTime(s) {
  if (!s) return '';
  const d = new Date(String(s).replace(' ', 'T'));
  if (Number.isNaN(d.getTime())) return fmtDate(s);
  const hr = d.getHours();
  return `${fmtDate(isoDate(d))} ${hr % 12 || 12}:${pad(d.getMinutes())} ${hr < 12 ? 'AM' : 'PM'}`;
}
const MONTHS_SHORT = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
// 'Nov 2026' for any day in that month.
export function monthLabel(iso) {
  return iso ? `${MONTHS_SHORT[Number(String(iso).slice(5, 7)) - 1]} ${String(iso).slice(0, 4)}` : '';
}
// How a closed-through date reads: 'Nov 2026' when it is a month end, else the date itself.
export function closedLabel(iso) {
  if (!iso) return 'Not closed';
  return monthEnd(iso) === String(iso).slice(0, 10) ? monthLabel(iso) : fmtDate(iso);
}
export function monthEnd(iso) {
  const d = parseISO(iso);
  return isoDate(new Date(d.getFullYear(), d.getMonth() + 1, 0));
}
export function fyStart(iso, fyStartMonth = 1) {
  const d = parseISO(iso);
  const y = d.getMonth() + 1 >= fyStartMonth ? d.getFullYear() : d.getFullYear() - 1;
  return isoDate(new Date(y, fyStartMonth - 1, 1));
}

export const RANGE_PRESETS = [
  ['this_month', 'This month'], ['last_month', 'Last month'], ['this_quarter', 'This quarter'], ['last_quarter', 'Last quarter'],
  ['this_year_to_date', 'This year to date'], ['this_year', 'This year'], ['last_year', 'Last year'], ['custom', 'Custom'],
];
export const ASOF_PRESETS = [
  ['today', 'Today'], ['last_month_end', 'End of last month'], ['last_quarter_end', 'End of last quarter'],
  ['last_year_end', 'End of last year'], ['custom', 'Custom'],
];

// Quarters and years follow the book's fiscal year (fyStartMonth, 1 to 12).
export function presetRange(key, { fyStartMonth = 1 } = {}) {
  const now = parseISO(today());
  const y = now.getFullYear();
  const m = now.getMonth();
  const span = (a, b) => ({ start: isoDate(a), end: isoDate(b) });
  const fy = parseISO(fyStart(today(), fyStartMonth));
  const quarter = Math.floor((((m - (fyStartMonth - 1)) % 12 + 12) % 12) / 3);
  const qStart = new Date(fy.getFullYear(), fy.getMonth() + quarter * 3, 1);
  switch (key) {
    case 'this_month': return span(new Date(y, m, 1), new Date(y, m + 1, 0));
    case 'last_month': return span(new Date(y, m - 1, 1), new Date(y, m, 0));
    case 'this_quarter': return span(qStart, new Date(qStart.getFullYear(), qStart.getMonth() + 3, 0));
    case 'last_quarter': return span(new Date(qStart.getFullYear(), qStart.getMonth() - 3, 1), new Date(qStart.getFullYear(), qStart.getMonth(), 0));
    case 'this_year': return span(fy, new Date(fy.getFullYear() + 1, fy.getMonth(), 0));
    case 'last_year': return span(new Date(fy.getFullYear() - 1, fy.getMonth(), 1), new Date(fy.getFullYear(), fy.getMonth(), 0));
    case 'this_year_to_date':
    default: return span(fy, now);
  }
}

export function presetAsOf(key, { fyStartMonth = 1 } = {}) {
  switch (key) {
    case 'last_month_end': return presetRange('last_month', { fyStartMonth }).end;
    case 'last_quarter_end': return presetRange('last_quarter', { fyStartMonth }).end;
    case 'last_year_end': return presetRange('last_year', { fyStartMonth }).end;
    default: return today();
  }
}

export function dateRange({ mode = 'range', preset, start, end, asOf, fyStartMonth = 1, onChange } = {}) {
  const range = mode === 'range';
  const presets = range ? RANGE_PRESETS : ASOF_PRESETS;
  let key = preset || (range ? (start || end ? 'custom' : 'this_year_to_date') : (asOf ? 'custom' : 'today'));
  const first = range ? presetRange(key, { fyStartMonth }) : null;
  const from = range ? dateInput(key === 'custom' ? start : first.start, { 'aria-label': 'From' }) : null;
  const to = dateInput(range ? (key === 'custom' ? end : first.end) : (key === 'custom' ? asOf : presetAsOf(key, { fyStartMonth })),
    { 'aria-label': range ? 'To' : 'As of' });
  const pick = select(presets, key, { 'aria-label': 'Period' });
  const value = () => (range ? { preset: pick.value, start: from.value, end: to.value } : { preset: pick.value, as_of: to.value });
  const changed = () => onChange && onChange(value());
  pick.addEventListener('change', () => {
    if (pick.value !== 'custom') {
      if (range) {
        const r = presetRange(pick.value, { fyStartMonth });
        from.value = r.start;
        to.value = r.end;
      } else {
        to.value = presetAsOf(pick.value, { fyStartMonth });
      }
    }
    changed();
  });
  for (const el of [from, to]) {
    if (el) el.addEventListener('change', () => { pick.value = 'custom'; changed(); });
  }
  const el = h('div', { class: 'date-range' },
    h('label', { class: 'inline-field' }, h('span', null, 'Period'), pick),
    range ? h('label', { class: 'inline-field' }, h('span', null, 'From'), from) : null,
    h('label', { class: 'inline-field' }, h('span', null, range ? 'To' : 'As of'), to));
  return { el, value };
}

// ---------------------------------------------------------------- navigation

export function href(path, query) {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(query || {})) {
    if (v !== undefined && v !== null && v !== '') q.set(k, String(v));
  }
  const s = q.toString();
  return `#/${String(path).replace(/^\/+/, '')}${s ? `?${s}` : ''}`;
}

export function route() {
  const raw = (location.hash || '').replace(/^#\/?/, '');
  const [path, qs = ''] = raw.split('?');
  return { path: path.replace(/\/+$/, ''), query: Object.fromEntries(new URLSearchParams(qs)) };
}

export function go(path, query, { replace = false } = {}) {
  const to = href(path, query);
  if (replace) location.replace(to);
  else location.hash = to;
}

export function setQuery(query) {
  history.replaceState(null, '', href(route().path, query));
}

// ---------------------------------------------------------------- tables

export function table({ columns, rows = [], rowKey, onRowClick, empty = 'Nothing to show.', sort = null, footer, rowClass,
  filter, maxHeight } = {}) {
  let all = rows;
  let text = '';
  let predicate = null;
  let order = sort ? { ...sort } : null;
  let shown = [];

  const valueOf = (col, row) => (col.value ? col.value(row) : row[col.key]);
  const alignOf = (col) => col.align || (col.type === 'money' ? 'right' : 'left');
  const tbody = h('tbody');
  const tfoot = h('tfoot');
  const headCells = columns.map((col) => {
    const sortable = col.sortable !== false && !!col.key;
    const th = h('th', { class: `al-${alignOf(col)}${sortable ? ' sortable' : ''}${col.class ? ` ${col.class}` : ''}`, title: col.title,
      style: col.width ? { width: col.width } : null, scope: 'col' }, h('span', null, col.label || ''));
    if (sortable) {
      th.tabIndex = 0;
      const flip = () => {
        order = order && order.key === col.key ? { key: col.key, dir: order.dir === 'asc' ? 'desc' : 'asc' } : { key: col.key, dir: 'asc' };
        refresh();
      };
      th.addEventListener('click', flip);
      th.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); flip(); } });
    }
    return th;
  });
  const tableEl = h('table', { class: 'tbl' }, h('thead', null, h('tr', null, headCells)), tbody, tfoot);
  const el = h('div', { class: 'table-wrap', style: maxHeight ? { maxHeight } : null }, tableEl);

  function matches(row) {
    if (predicate && !predicate(row)) return false;
    if (!text) return true;
    if (filter) return filter(row, text);
    const hay = columns.map((col) => {
      const v = valueOf(col, row);
      if (v === null || v === undefined) return '';
      return col.type === 'money' ? `${money(v)} ${money(v, { dollar: false }).replace(/,/g, '')}` : col.type === 'date' ? `${v} ${fmtDate(v)}` : String(v);
    }).join(' ').toLowerCase();
    return text.split(/\s+/).every((word) => hay.includes(word));
  }

  function cell(col, row) {
    const td = h('td', { class: `al-${alignOf(col)}${col.class ? ` ${col.class}` : ''}` });
    if (col.render) add(td, col.render(row));
    else {
      const v = valueOf(col, row);
      if (col.type === 'money') td.append(moneyCell(v, { blankZero: col.blankZero }));
      else if (col.type === 'date') td.append(fmtDate(v));
      else if (v !== null && v !== undefined) td.append(String(v));
    }
    return td;
  }

  function refresh() {
    shown = all.filter(matches);
    if (order) {
      const col = columns.find((c) => c.key === order.key);
      if (col) {
        const dir = order.dir === 'desc' ? -1 : 1;
        shown = shown.map((row, i) => [row, i]).sort(([a, i], [b, j]) => {
          const x = valueOf(col, a);
          const y = valueOf(col, b);
          const blankX = x === null || x === undefined || x === '';
          const blankY = y === null || y === undefined || y === '';
          if (blankX || blankY) return blankX === blankY ? i - j : blankX ? 1 : -1;   // blanks last either way
          const c = typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y), 'en', { numeric: true, sensitivity: 'base' });
          return c ? c * dir : i - j;
        }).map(([row]) => row);
      }
    }
    headCells.forEach((th, i) => {
      const on = order && columns[i].key === order.key;
      th.classList.toggle('sorted-asc', !!on && order.dir !== 'desc');
      th.classList.toggle('sorted-desc', !!on && order.dir === 'desc');
      th.setAttribute('aria-sort', on ? (order.dir === 'desc' ? 'descending' : 'ascending') : 'none');
    });
    tbody.replaceChildren(...shown.map((row) => {
      const tr = h('tr', { class: rowClass ? rowClass(row) : null, dataset: rowKey ? { key: String(row[rowKey]) } : null }, columns.map((col) => cell(col, row)));
      if (onRowClick) {
        tr.classList.add('clickable');
        tr.tabIndex = 0;
        tr.addEventListener('click', (e) => { if (!e.target.closest('a, button, input, select, label')) onRowClick(row, e); });
        tr.addEventListener('keydown', (e) => { if (e.key === 'Enter' && e.target === tr) onRowClick(row, e); });
      }
      return tr;
    }));
    if (!shown.length) {
      tbody.append(h('tr', { class: 'empty-row' }, h('td', { colspan: columns.length }, all.length ? 'Nothing matches the filter.' : empty)));
    }
    const foot = footer ? footer(shown) : null;
    tfoot.replaceChildren(...(foot ? [h('tr', null, columns.map((col, i) => {
      const td = h('td', { class: `al-${alignOf(col)}` });
      add(td, foot[i]);
      return td;
    }))] : []));
  }

  refresh();
  return {
    el,
    setRows(next) { all = next || []; refresh(); },
    setFilter(next) { text = String(next || '').trim().toLowerCase(); refresh(); },
    setPredicate(fn) { predicate = fn; refresh(); },
    visible: () => shown.slice(),
    refresh,
  };
}

export function tableToCsv(tableEl) {
  const quote = (s) => (/[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s);
  return [...tableEl.querySelectorAll('tr')].filter((tr) => !tr.classList.contains('empty-row')).map((tr) => (
    [...tr.children].map((td) => {
      const text = [...td.childNodes].filter((n) => !(n.classList && n.classList.contains('no-export'))).map((n) => n.textContent).join('').trim();
      const cents = td.classList.contains('al-right') ? parseMoney(text) : null;
      const cell = quote(cents === null ? text : (cents / 100).toFixed(2));
      return td.colSpan > 1 ? [cell, ...Array(td.colSpan - 1).fill('')] : [cell];   // keep columns lined up
    }).flat().join(','))).join('\r\n');
}

export function downloadBlob(blob, filename) {
  const a = h('a', { href: URL.createObjectURL(blob), download: filename });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}

export function downloadText(text, filename, mime = 'text/csv') {
  downloadBlob(new Blob([text], { type: `${mime};charset=utf-8` }), filename);
}

// ---------------------------------------------------------------- overlays: toast, menu, drawer, dialogs

const overlays = () => document.getElementById('overlays');
const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

export function toast(message, { kind = 'ok', ms } = {}) {
  const el = h('div', { class: `toast toast-${kind}` }, icon(kind === 'error' ? 'alert' : 'check', 16), h('span', null, message),
    h('button', { class: 'toast-x', type: 'button', 'aria-label': 'Dismiss', onClick: () => el.remove() }, icon('x', 14)));
  document.getElementById('toasts').append(el);
  setTimeout(() => el.remove(), ms || (kind === 'error' ? 8000 : 4000));
}

export function menu(anchor, items, { align = 'left', filter = false } = {}) {
  const list = h('div', { class: 'menu-items' });
  const search = filter ? input({ placeholder: 'Filter', class: 'input menu-filter' }) : null;
  const el = h('div', { class: 'menu', role: 'menu' }, search, list);
  const previous = document.activeElement;

  function close() {
    el.remove();
    document.removeEventListener('mousedown', outside, true);
    window.removeEventListener('resize', close);
    window.removeEventListener('hashchange', close);
    anchor.setAttribute('aria-expanded', 'false');
  }
  function outside(e) {
    if (!el.contains(e.target) && !anchor.contains(e.target)) close();
  }
  function draw() {
    const words = search ? search.value.trim().toLowerCase() : '';
    list.replaceChildren(...items.filter((it) => !words || (it.label && it.label.toLowerCase().includes(words))).map((it) => {
      if (it === 'divider') return h('div', { class: 'menu-divider' });
      if (it.heading) return h('div', { class: 'menu-heading' }, it.heading);
      const inner = [it.icon ? icon(it.icon, 16) : null, h('span', { class: 'menu-label' }, it.label), it.hint ? h('span', { class: 'menu-hint' }, it.hint) : null];
      const cls = `menu-item${it.active ? ' active' : ''}`;
      const pick = (e) => {
        if (it.disabled) { e.preventDefault(); return; }
        close();
        if (it.onClick) it.onClick(e);
      };
      return it.href && !it.disabled
        ? h('a', { class: cls, href: it.href, role: 'menuitem', onClick: pick }, inner)
        : h('button', { class: cls, type: 'button', role: 'menuitem', disabled: it.disabled, onClick: pick }, inner);
    }));
    if (!list.children.length) list.append(h('div', { class: 'menu-heading' }, 'Nothing matches.'));
  }
  el.addEventListener('keydown', (e) => {
    const options = [...list.querySelectorAll('.menu-item:not([disabled])')];
    const at = options.indexOf(document.activeElement);
    if (e.key === 'Escape') { e.stopPropagation(); close(); if (previous && previous.focus) previous.focus(); }
    else if (e.key === 'ArrowDown') { e.preventDefault(); (options[at + 1] || options[0] || el).focus(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); (options[at - 1] || options[options.length - 1] || el).focus(); }
    else if (e.key === 'Enter' && e.target === search && options[0]) { e.preventDefault(); options[0].click(); }
  });
  if (search) search.addEventListener('input', draw);
  draw();
  overlays().append(el);
  const r = anchor.getBoundingClientRect();
  el.style.top = `${Math.min(r.bottom + 4, window.innerHeight - 80)}px`;
  el.style.maxHeight = `${Math.max(160, window.innerHeight - r.bottom - 16)}px`;
  if (align === 'right') el.style.right = `${Math.max(8, window.innerWidth - r.right)}px`;
  else el.style.left = `${Math.max(8, Math.min(r.left, window.innerWidth - el.offsetWidth - 8))}px`;
  anchor.setAttribute('aria-expanded', 'true');
  document.addEventListener('mousedown', outside, true);
  window.addEventListener('resize', close);
  window.addEventListener('hashchange', close);
  const firstFocus = search || list.querySelector('.menu-item:not([disabled])');
  if (firstFocus) firstFocus.focus();
  return close;
}

// A free-form popover anchored to a button: the Create flyout, the client switcher. It closes on Esc, a click
// outside, a resize or a change of page. place 'below' hangs it under the anchor, 'right' beside it.
export function popover(anchor, content, { class: cls = '', place = 'below', label, role = 'dialog', focus, onClose } = {}) {
  const el = h('div', { class: `pop ${cls}`, role, 'aria-label': label, tabindex: '-1' }, content);
  const previous = document.activeElement;
  let open = true;

  function close({ refocus = false } = {}) {
    if (!open) return;
    open = false;
    el.remove();
    document.removeEventListener('mousedown', outside, true);
    window.removeEventListener('resize', shut);
    window.removeEventListener('hashchange', shut);
    anchor.setAttribute('aria-expanded', 'false');
    if (refocus && previous && previous.focus && document.contains(previous)) previous.focus();
    if (onClose) onClose();
  }
  function shut() { close(); }
  function outside(e) {
    if (!el.contains(e.target) && !anchor.contains(e.target)) close();
  }
  el.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { e.stopPropagation(); e.preventDefault(); close({ refocus: true }); }
  });
  overlays().append(el);
  const r = anchor.getBoundingClientRect();
  if (place === 'right') {
    const top = Math.max(8, Math.min(r.top - 12, window.innerHeight - el.offsetHeight - 8));
    Object.assign(el.style, { top: `${top}px`, left: `${r.right + 8}px`, maxHeight: `${window.innerHeight - top - 8}px` });
  } else {
    Object.assign(el.style, { top: `${r.bottom + 6}px`, maxHeight: `${window.innerHeight - r.bottom - 14}px`,
      left: `${Math.max(8, Math.min(r.left, window.innerWidth - el.offsetWidth - 8))}px` });
  }
  anchor.setAttribute('aria-expanded', 'true');
  document.addEventListener('mousedown', outside, true);
  window.addEventListener('resize', shut);
  window.addEventListener('hashchange', shut);
  const first = (focus && el.querySelector(focus)) || el.querySelector(FOCUSABLE) || el;
  first.focus();
  return { el, close };
}

export function menuButton(label, items, { kind = 'default', icon: ic, align = 'left', caret = true, title, filter } = {}) {
  let close = null;
  const btn = h('button', { type: 'button', class: `btn btn-${kind}`, 'aria-haspopup': 'menu', 'aria-expanded': 'false', title },
    ic ? icon(ic, 16) : null, label ? h('span', null, label) : null, caret ? icon('down', 14) : null);
  btn.addEventListener('click', () => {
    if (btn.getAttribute('aria-expanded') === 'true' && close) { close(); return; }
    close = menu(btn, typeof items === 'function' ? items() : items, { align, filter });
  });
  return btn;
}

const stack = [];   // open drawers and dialogs: Esc closes the top one only
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && stack.length && !e.defaultPrevented) {
    e.preventDefault();
    stack[stack.length - 1].dismiss();
  }
});

// The router calls this when the page changes, so a drawer never outlives the page that opened it.
export function closeOverlays() {
  [...stack].reverse().forEach((entry) => entry.dismiss());
  document.querySelectorAll('.combo-list').forEach((n) => n.remove());
}

function trapFocus(panel) {
  panel.addEventListener('keydown', (e) => {
    if (e.key !== 'Tab') return;
    const items = [...panel.querySelectorAll(FOCUSABLE)].filter((x) => x.offsetParent !== null);
    if (!items.length) return;
    const first = items[0];
    const last = items[items.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  });
}

export function drawer({ title, subtitle, body, footer, width = 480, onClose } = {}) {
  const previous = document.activeElement;
  const titleEl = h('h2', null, title);
  const bodyEl = h('div', { class: 'drawer-body' }, body);
  const footEl = h('div', { class: 'drawer-foot' }, footer);
  const panel = h('aside', { class: 'drawer', role: 'dialog', 'aria-modal': 'true', 'aria-label': title, style: { width: `min(${width}px, 100vw)` } },
    h('div', { class: 'drawer-head' }, h('div', null, titleEl, subtitle ? h('div', { class: 'drawer-sub' }, subtitle) : null),
      h('button', { class: 'icon-btn', type: 'button', 'aria-label': 'Close', title: 'Close (Esc)', onClick: () => close() }, icon('x'))),
    bodyEl, footEl);
  const backdrop = h('div', { class: 'backdrop', onMousedown: (e) => { if (e.target === backdrop) close(); } }, panel);
  const entry = { dismiss: () => close() };
  let open = true;

  function close() {
    if (!open) return;
    open = false;
    stack.splice(stack.indexOf(entry), 1);
    backdrop.classList.remove('open');
    setTimeout(() => backdrop.remove(), 160);
    if (previous && previous.focus && document.contains(previous)) previous.focus();
    if (onClose) onClose();
  }

  if (!footer) footEl.hidden = true;
  trapFocus(panel);
  overlays().append(backdrop);
  stack.push(entry);
  requestAnimationFrame(() => {
    backdrop.classList.add('open');
    const first = bodyEl.querySelector('[autofocus]') || bodyEl.querySelector('input:not([type=checkbox]):not([disabled]), select, textarea') || panel.querySelector(FOCUSABLE);
    if (first) first.focus();
  });
  return {
    el: panel,
    body: bodyEl,
    footer: footEl,
    close,
    setTitle(t) { titleEl.textContent = t; },
    setFooter(...nodes) { footEl.hidden = false; footEl.replaceChildren(...nodes); },
  };
}

export function formDrawer({ title, subtitle, body, width, collect, submit, preview, reviewLabel = 'Review', saveLabel = 'Save',
  onSaved, oneStep = false } = {}) {
  if (oneStep) reviewLabel = saveLabel;   // one click saves: no dry run shown first
  let reviewed = null;   // the payload that passed its dry run
  let busy = false;
  let closed = false;
  let revision = 0;
  const note = h('div', { class: 'form-note', role: 'alert' });
  const main = button(reviewLabel, { kind: 'primary', onClick: () => act() });
  const cancel = button('Cancel', { kind: 'ghost', onClick: () => d.close() });
  const d = drawer({ title, subtitle, width, body: [body, note], footer: [cancel, main], onClose: () => { closed = true; } });

  function show(kind, content) {
    note.className = `form-note${kind ? ` form-note-${kind}` : ''}`;
    note.replaceChildren();
    if (content) {
      note.append(h('div', { class: 'form-note-title' }, kind === 'error' ? 'Not saved' : 'Checked. Nothing is saved yet.'), h('div', null, content));
      note.scrollIntoView({ block: 'nearest' });
    }
  }
  function edited(e) {
    // Edits during a dry run invalidate its response. A write already submitted cannot be changed.
    if (busy && (oneStep || reviewed)) return;
    // A typed field announces every edit with 'input'. Its 'change' comes later, when it loses focus (to the main
    // button after a review started with Enter, say) and is not a new edit: it must not undo the review.
    if (e && e.type === 'change' && e.target.matches && e.target.matches('input:not([type=checkbox]):not([type=radio]), textarea')) return;
    revision++;
    if (reviewed) {
      reviewed = null;
      main.querySelector('span').textContent = reviewLabel;
    }
    show('', null);
  }
  async function act() {
    if (busy || closed) return;
    const started = revision;
    const stale = () => closed || revision !== started;
    busy = true;
    main.disabled = true;
    try {
      if (oneStep) {
        const payload = await collect();
        const result = await submit(payload, false);
        d.close();
        if (onSaved) onSaved(result, payload);
      } else if (!reviewed) {
        const payload = await collect();
        if (stale()) return;
        const result = await submit(payload, true);
        if (stale()) return;
        reviewed = payload;
        show('ok', preview ? preview(result, payload) : 'This passed every check.');
        main.querySelector('span').textContent = saveLabel;
      } else {
        const payload = reviewed;
        const result = await submit(payload, false);
        reviewed = null;   // saved: closing hands focus back to where it was, and the main button must not take it again
        d.close();
        if (onSaved) onSaved(result, payload);
      }
    } catch (e) {
      if (stale()) return;
      reviewed = null;
      main.querySelector('span').textContent = reviewLabel;
      show('error', e.message || String(e));
    } finally {
      main.disabled = false;
      busy = false;
      // Moving focus can commit a picker change on blur. That selection needs a fresh review.
      if (!closed && reviewed && document.contains(main)) main.focus();
    }
  }

  d.body.addEventListener('input', edited);
  d.body.addEventListener('change', edited);
  d.el.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter' || e.defaultPrevented) return;
    const t = e.target;
    const inField = t.matches('input:not([type=checkbox]), select');
    if ((inField && !e.shiftKey) || ((e.ctrlKey || e.metaKey) && t.matches('textarea'))) {
      e.preventDefault();
      act();
    }
  });
  return Object.assign(d, { edited });
}

function dialog({ title, message, content, confirmLabel = 'OK', cancelLabel = 'Cancel', danger = false, result }) {
  return new Promise((resolve) => {
    const previous = document.activeElement;
    const ok = button(confirmLabel, { kind: danger ? 'danger' : 'primary', onClick: () => finish(true) });
    const box = h('div', { class: 'dialog', role: 'alertdialog', 'aria-modal': 'true', 'aria-label': title },
      h('h2', null, title), message ? h('p', null, message) : null, content || null,
      h('div', { class: 'dialog-foot' }, button(cancelLabel, { kind: 'ghost', onClick: () => finish(false) }), ok));
    const backdrop = h('div', { class: 'backdrop backdrop-center open', onMousedown: (e) => { if (e.target === backdrop) finish(false); } }, box);
    const entry = { dismiss: () => finish(false) };
    let done = false;
    function finish(yes) {
      if (done) return;
      const value = result(yes);
      if (value === undefined) return;   // not acceptable yet (a needed answer is empty)
      done = true;
      stack.splice(stack.indexOf(entry), 1);
      backdrop.remove();
      if (previous && previous.focus && document.contains(previous)) previous.focus();
      resolve(value);
    }
    box.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.target.matches('textarea, button')) { e.preventDefault(); finish(true); }
    });
    trapFocus(box);
    overlays().append(backdrop);
    stack.push(entry);
    const first = box.querySelector('input, textarea') || ok;
    first.focus();
  });
}

export function confirmDialog({ title = 'Are you sure?', message, confirmLabel = 'OK', cancelLabel = 'Cancel', danger = false } = {}) {
  return dialog({ title, message, confirmLabel, cancelLabel, danger, result: (yes) => yes });
}

export function askText({ title, message, label = 'Reason', placeholder, value = '', required = true, confirmLabel = 'OK', danger = false } = {}) {
  const box = input({ value, placeholder });
  const need = h('div', { class: 'field-error' });
  return dialog({
    title, message, confirmLabel, danger, content: h('div', null, field(label, box, { required }), need),
    result: (yes) => {
      if (!yes) return null;
      const text = box.value.trim();
      if (required && !text) { need.textContent = `${label} is needed.`; box.focus(); return undefined; }
      return text;
    },
  });
}

// ---------------------------------------------------------------- pickers (accounts, payees)

const ADD = -1;    // the "+ Add new" row is the active one
const NONE = -2;   // nothing in the list is active

// The type-ahead both pickers are built on. `kind` says what the rows are: how one is labelled, searched, ranked and
// drawn, what the empty list says, and how a new one is added (the drawer) and the list read again afterwards.
function combo({ rows, value = null, onChange, placeholder, filter = null, allowEmpty = true, allowAdd = false, kind, fetchRows }) {
  let all = rows || [];
  let allow = filter;
  let current = null;
  let options = [];
  let nodes = [];
  let addNode = null;
  let at = NONE;
  let open = false;
  let typedText = '';
  const adding = allowAdd ? (allowAdd === true ? {} : allowAdd) : null;

  const box = input({ placeholder, class: 'input combo-input', role: 'combobox', 'aria-expanded': 'false', 'aria-autocomplete': 'list' });
  const caret = h('span', { class: 'combo-caret' }, icon('down', 14));
  const el = h('div', { class: 'combo' }, box, caret);
  const list = h('div', { class: 'combo-list', role: 'listbox' });

  const label = (a) => (a ? kind.label(a, all) : '');
  const byId = (id) => all.find((a) => String(a.id) === String(id)) || (kind.byName ? kind.byName(all, id) : null) || null;

  function place() {
    const r = box.getBoundingClientRect();
    const below = window.innerHeight - r.bottom;
    const height = Math.min(320, Math.max(below, r.top) - 12);
    list.style.left = `${r.left}px`;
    list.style.width = `${Math.max(r.width, kind.width || 340)}px`;
    list.style.maxHeight = `${height}px`;
    if (below < 200 && r.top > below) { list.style.top = ''; list.style.bottom = `${window.innerHeight - r.top + 2}px`; }
    else { list.style.bottom = ''; list.style.top = `${r.bottom + 2}px`; }
  }

  function draw(typed) {
    typedText = typed ? box.value.trim() : '';
    const words = typedText.toLowerCase().split(/\s+/).filter(Boolean);
    const pool = all.filter((a) => (!allow || allow(a)) && (!kind.offered || kind.offered(a) || (current && a.id === current.id)));
    options = pool.filter((a) => {
      const hay = kind.hay(a).toLowerCase();
      return words.every((w) => hay.includes(w));
    });
    if (words.length) {
      const q = words.join(' ');
      options = options.map((a, i) => [a, i]).sort(([a, i], [b, j]) => kind.rank(a, q) - kind.rank(b, q) || i - j).map(([a]) => a);
    }
    const more = options.length > 200;
    options = options.slice(0, 200);
    at = words.length ? (options.length ? 0 : adding ? ADD : NONE) : options.findIndex((a) => current && a.id === current.id);
    if (at === -1 && !words.length) at = NONE;
    addNode = adding ? h('div', { class: 'combo-add', role: 'option' }, icon('plus', 14),
      h('span', null, typedText && !options.length ? `${kind.addLabel}: "${typedText}"` : kind.addLabel)) : null;
    nodes = options.map((a, i) => h('div', { class: `combo-option${kind.optionClass ? ` ${kind.optionClass}` : ''}`, role: 'option', dataset: { i: String(i) } },
      kind.option(a, words.length > 0, all)));
    fill(list, addNode, nodes,
      !options.length ? h('div', { class: 'combo-empty' }, pool.length ? kind.none : kind.noRows) : null,
      more ? h('div', { class: 'combo-empty' }, 'Keep typing to narrow the list.') : null);
    mark();
  }

  function mark() {
    if (addNode) addNode.classList.toggle('active', at === ADD);
    nodes.forEach((n, i) => n.classList.toggle('active', i === at));
    const node = at === ADD ? addNode : nodes[at];
    if (node && node.scrollIntoView) node.scrollIntoView({ block: 'nearest' });
  }
  function move(step) {
    const stops = [...(adding ? [ADD] : []), ...options.keys()];
    if (!stops.length) return;
    const i = stops.indexOf(at);
    // from nothing, down goes to the first row that can be chosen (the add row is one more press up from there)
    at = i < 0 ? (step > 0 ? (options.length ? 0 : stops[0]) : stops[stops.length - 1]) : stops[(i + step + stops.length) % stops.length];
    mark();
  }
  function show(typed) {
    if (!open) {
      open = true;
      overlays().append(list);
      box.setAttribute('aria-expanded', 'true');
      window.addEventListener('scroll', place, true);
      window.addEventListener('resize', place);
    }
    draw(typed);
    place();
  }
  function hide() {
    if (!open) return;
    open = false;
    list.remove();
    box.setAttribute('aria-expanded', 'false');
    window.removeEventListener('scroll', place, true);
    window.removeEventListener('resize', place);
  }
  function set(row, announce) {
    const before = current;
    current = row || null;
    box.value = label(current);
    if (announce && (before ? before.id : null) !== (current ? current.id : null)) {
      if (onChange) onChange(current);
      el.dispatchEvent(new Event('change', { bubbles: true }));
    }
  }

  // "+ Add new": the drawer adds it (review, then save), the list is read again, and the new row is chosen.
  function startAdd() {
    const text = typedText;
    hide();
    kind.add({ text, options: adding, done: async (id) => {
      let fresh;
      try { fresh = await kind.reload(); } catch (e) { toast(e.message, { kind: 'error' }); return; }
      if (fresh !== all) all.splice(0, all.length, ...fresh);   // in place: pickers given the same list see it too
      const row = all.find((a) => String(a.id) === String(id)) || null;
      if (row && (!allow || allow(row))) set(row, true);
      else if (row) toast(`${label(row)} was added. It is not one this field takes.`, { kind: 'info' });
      if (adding.onAdded) adding.onAdded(row, all);
    } });
  }

  box.addEventListener('focus', () => { box.select(); });
  box.addEventListener('mousedown', () => { if (!open) show(false); });
  box.addEventListener('input', (e) => { e.stopPropagation(); show(true); });
  box.addEventListener('change', (e) => e.stopPropagation());   // only a real pick announces a change
  box.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      if (!open) show(false);
      else move(e.key === 'ArrowDown' ? 1 : -1);
    } else if (e.key === 'Enter' && open) {
      e.preventDefault();
      e.stopPropagation();
      if (at === ADD) { startAdd(); return; }
      if (options[at]) set(options[at], true);
      hide();
    } else if (e.key === 'Tab' && open) {
      if (at === ADD && typedText && !e.shiftKey) { e.preventDefault(); startAdd(); return; }   // a name that is not there yet
      if (options[at] && box.value.trim()) set(options[at], true);
      hide();
    } else if (e.key === 'Escape' && open) {
      e.preventDefault();
      e.stopPropagation();
      box.value = label(current);
      hide();
    }
  });
  box.addEventListener('blur', () => {
    hide();
    if (!box.value.trim() && allowEmpty) set(null, true);
    else box.value = label(current);
  });
  caret.addEventListener('mousedown', (e) => { e.preventDefault(); box.focus(); if (open) hide(); else show(false); });
  list.addEventListener('mousedown', (e) => {
    e.preventDefault();   // keep focus in the box
    if (e.target.closest('.combo-add')) { startAdd(); return; }
    const row = e.target.closest('.combo-option');
    if (row) { set(options[Number(row.dataset.i)], true); hide(); }
  });

  const ready = rows ? Promise.resolve() : fetchRows().then((got) => { all = got; }).catch(() => { box.placeholder = 'The list did not load'; });
  ready.then(() => { if (value) set(byId(value), false); });

  return {
    el,
    input: box,
    get value() { return current ? current.id : null; },
    get row() { return current; },
    setValue(id) { set(id ? byId(id) : null, false); },
    setRows(next) { all = next || []; set(current ? byId(current.id) : null, false); },
    setFilter(fn) { allow = fn; if (current && allow && !allow(current)) set(null, true); },
    focus() { box.focus(); },
  };
}

// ---- accounts

const TYPE_GROUPS = { Asset: 'Assets', Liability: 'Liabilities', Equity: 'Equity', Revenue: 'Income', Expense: 'Expenses' };

// The small "New account" drawer a picker opens: type, name, parent, number.
// options: {types: [only these], type: the one first chosen}.
async function addAccountDrawer({ text, options, done }) {
  let types;
  let accounts;
  try {
    [types, accounts] = await Promise.all([api.accountTypes(), api.accounts()]);
  } catch (e) {
    toast(e.message, { kind: 'error' });
    return;
  }
  const offered = types.filter((t) => !options.types || options.types.includes(t.name));
  const groups = [];
  for (const t of offered) {
    let g = groups.find((x) => x.group === TYPE_GROUPS[t.classification]);
    if (!g) groups.push((g = { group: TYPE_GROUPS[t.classification], options: [] }));
    g.options.push(t.name);
  }
  const first = offered.length === 1 ? offered[0].name : offered.some((t) => t.name === options.type) ? options.type : '';
  const type = select(offered.length === 1 ? groups : [['', 'Choose a type'], ...groups], first);
  const name = input({ maxlength: 120, value: text || '', autofocus: true });
  const number = input({ maxlength: 20, placeholder: 'Optional' });
  const parent = accountPicker({ accounts, placeholder: 'None', filter: (a) => !type.value || a.type === type.value });
  type.addEventListener('change', () => parent.setFilter((a) => !type.value || a.type === type.value));
  parent.el.addEventListener('change', () => { if (parent.account && !type.value) type.value = parent.account.type; });
  formDrawer({
    title: 'New account',
    subtitle: 'It is added to the chart of accounts and chosen here.',
    body: [
      field('Account type', type, { required: true }),
      field('Name', name, { required: true }),
      field('Sub-account of', parent.el, { hint: 'A sub-account has the same type as its parent.' }),
      field('Number', number),
    ],
    saveLabel: 'Save account',
    collect() {
      if (!type.value) throw new Error('Choose an account type.');
      if (!name.value.trim()) throw new Error('Give the account a name.');
      return { name: name.value.trim(), type: type.value, number: number.value.trim(), parent: parent.value || '' };
    },
    submit: (payload, dryRun) => api.bpost('/accounts', { ...payload, dry_run: dryRun }),
    preview: (result, p) => h('div', null, 'This will add ',
      h('strong', null, `${p.number ? `${p.number} ` : ''}${parent.account ? `${parent.account.name}:` : ''}${p.name}`), `, a${/^[AEIO]/.test(p.type) ? 'n' : ''} ${p.type} account.`),
    onSaved: (answer, p) => { toast(`Account ${p.name} added.`); done(answer.result); },
  });
}

const ACCOUNTS = {
  label: (a) => `${a.number ? `${a.number} ` : ''}${a.name}`,
  hay: (a) => `${a.number || ''} ${a.name} ${a.type}`,
  rank: (a, q) => ((a.number || '').startsWith(q) ? 0 : a.name.split(':').pop().toLowerCase().startsWith(q) ? 1 : a.name.toLowerCase().startsWith(q) ? 2 : 3),
  option(a, typed) {
    const parts = a.name.split(':');
    const name = typed
      ? h('span', { class: 'combo-name' }, parts.length > 1 ? h('span', { class: 'muted' }, `${parts.slice(0, -1).join(':')}:`) : null, parts[parts.length - 1])
      : h('span', { class: 'combo-name', style: { paddingLeft: `${(parts.length - 1) * 14}px` } }, parts[parts.length - 1]);
    return [h('span', { class: 'combo-num' }, a.number || ''), name, h('span', { class: 'combo-type' }, a.type)];
  },
  none: 'No account matches.',
  noRows: 'No accounts to choose from.',
  addLabel: 'Add new account',
  add: addAccountDrawer,
  reload: () => { api.changed('accounts'); return api.accounts(); },
};

export function accountPicker({ accounts, value = null, onChange, placeholder = 'Choose an account', filter = null, allowEmpty = true, allowAdd = false } = {}) {
  const c = combo({ rows: accounts, value, onChange, placeholder, filter, allowEmpty, allowAdd, kind: ACCOUNTS, fetchRows: () => api.accounts() });
  return {
    el: c.el,
    input: c.input,
    get value() { return c.value; },
    get account() { return c.row; },
    setValue: c.setValue,
    setAccounts: c.setRows,
    setFilter: c.setFilter,
    focus: c.focus,
  };
}

// ---- payees (contacts)

export const CONTACT_KINDS = [['vendor', 'Vendor'], ['customer', 'Customer'], ['employee', 'Employee'], ['other', 'Other']];
const contactKind = (k) => (CONTACT_KINDS.find(([v]) => v === k) || [k, k])[1];

// How many contacts share each name, so two of them can be told apart by their type. Counted once per list length.
const nameCounts = new WeakMap();
function sharedName(rows, c) {
  let known = nameCounts.get(rows);
  if (!known || known.size !== rows.length) {
    known = { size: rows.length, counts: new Map() };
    for (const x of rows) known.counts.set(x.name.toLowerCase(), (known.counts.get(x.name.toLowerCase()) || 0) + 1);
    nameCounts.set(rows, known);
  }
  return known.counts.get(c.name.toLowerCase()) > 1;
}

// The contact a name stands for: its label ("Name (Vendor)") or its plain name, active ones first.
function contactByName(rows, text) {
  const want = String(text || '').trim().toLowerCase();
  if (!want) return null;
  const pool = [...rows].sort((a, b) => Number(b.active !== false) - Number(a.active !== false));
  return pool.find((c) => CONTACTS.label(c, rows).toLowerCase() === want) || pool.find((c) => c.name.toLowerCase() === want) || null;
}

// The small "New payee" drawer a picker opens: name, type, the 1099 mark. options: {kind: the type first chosen}.
function addContactDrawer({ text, options, done }) {
  const name = input({ maxlength: 200, value: text || '', autofocus: true });
  const type = select(CONTACT_KINDS, options.kind || 'vendor');
  const flag = checkbox('This vendor gets a 1099', false);
  const flagRow = h('div', { class: 'field-check' }, flag);
  const sync = () => { flagRow.hidden = type.value !== 'vendor'; if (flagRow.hidden) flag.box.checked = false; };
  type.addEventListener('change', sync);
  sync();
  formDrawer({
    title: 'New payee',
    subtitle: 'It is added to the payees and chosen here.',
    body: h('div', null, field('Name', name, { required: true }), field('Type', type, { required: true, hint: 'The type cannot be changed later.' }), flagRow),
    saveLabel: 'Save payee',
    collect: () => {
      if (!name.value.trim()) throw new Error('A payee needs a name.');
      return { name: name.value.trim(), kind: type.value, vendor_1099: flag.box.checked };
    },
    submit: (payload, dryRun) => api.bpost('/contacts', { ...payload, dry_run: dryRun }),
    preview: (answer, p) => h('div', null, 'Will add the ', contactKind(p.kind).toLowerCase(), ' ', h('strong', null, p.name), p.vendor_1099 ? ', marked for a 1099' : '', '.'),
    onSaved: (answer, p) => { toast(`${p.name} added.`); done(answer.result); },
  });
}

const CONTACTS = {
  label: (c, rows) => (sharedName(rows, c) ? `${c.name} (${contactKind(c.kind)})` : c.name),
  hay: (c) => `${c.name} ${c.kind}`,
  rank: (c, q) => (c.name.toLowerCase().startsWith(q) ? 0 : c.name.toLowerCase().split(/\s+/).some((w) => w.startsWith(q)) ? 1 : 2),
  option: (c) => [h('span', { class: 'combo-name' }, c.name), h('span', { class: 'combo-type' }, contactKind(c.kind))],
  optionClass: 'combo-option-plain',
  offered: (c) => c.active !== false,
  byName: contactByName,
  width: 280,
  none: 'No payee matches.',
  noRows: 'No payees yet.',
  addLabel: 'Add new payee',
  add: addContactDrawer,
  reload: () => api.bget('/contacts', { limit: 5000 }),
};

export function contactPicker({ contacts, value = null, onChange, placeholder = 'Choose a payee', filter = null, allowEmpty = true, allowAdd = false } = {}) {
  const c = combo({ rows: contacts, value, onChange, placeholder, filter, allowEmpty, allowAdd, kind: CONTACTS, fetchRows: CONTACTS.reload });
  return {
    el: c.el,
    input: c.input,
    get value() { return c.value; },
    get contact() { return c.row; },
    setValue: c.setValue,
    setContacts: c.setRows,
    setFilter: c.setFilter,
    focus: c.focus,
  };
}

// ---------------------------------------------------------------- states

export function spinner(text = 'Loading') {
  return h('div', { class: 'state state-loading' }, h('span', { class: 'spin', 'aria-hidden': 'true' }), h('span', null, text));
}

export function errorBox(error, retry) {
  return h('div', { class: 'state state-error', role: 'alert' }, icon('alert', 20),
    h('div', null, h('strong', null, 'That did not work.'), h('div', null, (error && error.message) || String(error))),
    retry ? button('Try again', { onClick: retry, icon: 'refresh' }) : null);
}

export function emptyState(title, text, action) {
  return h('div', { class: 'state state-empty' }, h('strong', null, title), text ? h('div', null, text) : null, action || null);
}

export function comingSoon(title, text) {
  return h('div', { class: 'page-pad' }, pageHeader({ title }),
    h('div', { class: 'card' }, h('div', { class: 'card-body' }, emptyState('Coming soon', text || 'This screen is not built yet.'))));
}

export async function load(el, fetcher, render) {
  el.replaceChildren(spinner());
  try {
    const data = await fetcher();
    el.replaceChildren();
    await render(data, el);
  } catch (e) {
    console.error(e);
    el.replaceChildren(errorBox(e, () => load(el, fetcher, render)));
  }
}

export function debounce(fn, ms = 250) {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
}
