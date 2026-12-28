// The shell: the dark rail (Create, Home, Reports, Accounting), the top bar (client switcher, search, icons), the
// second-level panel (ACCOUNTING and REPORTS), and the hash router.
//
// Two levels. Firm level (#/firm, #/clients) is about every client. Client level (every other route) is about the
// client that is open: api.book(). The open client is kept in this browser, not in the address. A link can name its
// client with ?client=<book id> on any client-level route (href('home', { client: id })): the router opens that
// client and drops the name from the address.
//
// To add a page:
//   1. Write static/pages/<name>.js exporting
//        export const title = 'My page';
//        export async function render(el, ctx) { ... }   // ctx: {book, session, params, query, path, books}
//      render fills el. It may return a function, called when the page is left. It is called again whenever the
//      route or the client changes. `export const gray = true` gives the page the gray background;
//      `export const fullScreen = true` hides the rail, the menu and the top bar while the page is open.
//   2. Add one line to ROUTES below (level: 'firm' for a firm-level page), and one to PANEL_ACCOUNTING or
//      PANEL_REPORTS if it belongs in the second-level panel. CREATE_ITEMS holds the Create flyout.

import { api } from '/static/api.js';
import { h, fill, icon, button, input, menu, popover, toast, route, href, go, debounce, fmtDate, money, plural, spinner, errorBox, emptyState,
  badge, closeOverlays } from '/static/ui.js';
import { showEntry } from '/static/entry.js';
import { REPORT_LIST } from '/static/pages/reports.js';

export const PRODUCT = 'RestBooks';

// path pattern -> page module. ':name' takes one path part and lands in ctx.params. `nav` says which panel item lights up.
const ROUTES = [
  { path: 'firm', page: 'firm.js', nav: 'firm', level: 'firm' },
  { path: 'clients', page: 'clients.js', nav: 'clients', level: 'firm' },
  { path: 'firm-settings', page: 'firmsettings.js', nav: 'firm-settings', level: 'firm' },
  { path: 'users', page: 'users.js', nav: 'users', level: 'firm', admin: true },   // admins only (the API refuses others too)
  { path: 'home', page: 'home.js', nav: 'home' },
  { path: 'overview', page: 'dashboard.js', nav: 'overview' },
  { path: 'dashboard', page: 'dashboard.js', nav: 'overview' },       // the old address of the client overview
  { path: 'banking', page: 'banking.js', nav: 'banking' },
  { path: 'banking/match', page: 'bankmatch.js', nav: 'banking' },
  { path: 'banking/feeds', page: 'bankfeeds.js', nav: 'feeds' },
  { path: 'rules', page: 'rules.js', nav: 'rules' },
  { path: 'accounts', page: 'accounts.js', nav: 'accounts' },
  { path: 'register', page: 'register.js', nav: 'accounts' },
  { path: 'journal', page: 'journal.js', nav: 'alltxns' },
  { path: 'expense', page: 'moneyform.js', nav: 'alltxns' },
  { path: 'check', page: 'moneyform.js', nav: 'alltxns' },
  { path: 'deposit', page: 'moneyform.js', nav: 'alltxns' },
  { path: 'transfer', page: 'moneyform.js', nav: 'alltxns' },
  { path: 'cc-credit', page: 'moneyform.js', nav: 'alltxns' },
  { path: 'cc-payment', page: 'moneyform.js', nav: 'alltxns' },
  { path: 'transactions', page: 'transactions.js', nav: 'alltxns' },
  { path: 'contacts', page: 'contacts.js', nav: 'contacts' },
  { path: 'reconcile', page: 'reconcile.js', nav: 'reconcile' },
  { path: 'reconcile/:account', page: 'reconcile.js', nav: 'reconcile' },
  { path: 'reconcile/report/:id', page: 'reconcile.js', nav: 'reconcile' },
  { path: 'reports', page: 'reports.js', nav: 'reports' },
  { path: 'reports/:report', page: 'report.js', nav: 'reports' },
  { path: 'settings', page: 'settings.js', nav: 'settings' },
];

// The second-level panel at client level: [nav key, label, path].
const PANEL_ACCOUNTING = [
  ['overview', 'Client overview', 'overview'],
  ['banking', 'Bank transactions', 'banking'],
  ['feeds', 'Bank connections', 'banking/feeds'],
  ['reconcile', 'Reconcile', 'reconcile'],
  ['rules', 'Rules', 'rules'],
  ['accounts', 'Chart of accounts', 'accounts'],
  ['alltxns', 'All transactions', 'transactions'],
  ['contacts', 'Payees and classes', 'contacts'],
];
const PANEL_REPORTS = [
  ['reports', 'All reports', 'reports'],
  ['reports/profit-loss', 'Profit and Loss', 'reports/profit-loss'],
  ['reports/balance-sheet', 'Balance Sheet', 'reports/balance-sheet'],
  ['reports/general-ledger', 'General Ledger', 'reports/general-ledger'],
  ['reports/trial-balance', 'Trial Balance', 'reports/trial-balance'],
];

// The Create flyout at client level: [label, link] or [label, null, what to say] for a form that is not built yet.
const CREATE_ITEMS = [
  ['Vendors', [
    ['Expense', href('expense', { new: 1 })],
    ['Check', href('check', { new: 1 })],
    ['Credit card credit', href('cc-credit', { new: 1 })],
    ['Add vendor', href('contacts', { new: 1 })],
  ]],
  ['Other', [
    ['Bank deposit', href('deposit', { new: 1 })],
    ['Transfer', href('transfer', { new: 1 })],
    ['Journal entry', href('journal', { new: 1 })],
    ['Pay down credit card', href('cc-payment', { new: 1 })],
    ['Add account', href('accounts', { new: 1 })],
  ]],
];

const store = {
  get(key, fallback = null) { try { return localStorage.getItem(`restbooks.${key}`) ?? localStorage.getItem(`qbclone.${key}`) ?? fallback; } catch (e) { return fallback; } },
  set(key, value) { try { localStorage.setItem(`restbooks.${key}`, value); } catch (e) { /* private mode: nothing kept */ } },
};

const railEl = document.getElementById('rail');
const topbar = document.getElementById('topbar');
const bodyEl = document.getElementById('body');
const pageEl = document.getElementById('page');
let books = [];
let leave = null;       // the current page's cleanup
let renderSeq = 0;
let lastPath = null;
let level = 'firm';     // 'firm' or 'client': what the route on show is about
let topKey = null;      // what the top bar was last drawn for
let panelShut = false;
let lastFound = null;   // the route the rail was last drawn for (setLogo redraws it)

// ---------------------------------------------------------------- clients: the open one, the recently viewed

function recent() {
  try { return JSON.parse(store.get('recent', '[]')).filter((id) => typeof id === 'string'); } catch (e) { return []; }
}

function setCurrent(book) {
  api.setBook(book);
  store.set('book', book ? book.id : '');
}

function viewed(book) {
  store.set('recent', JSON.stringify([book.id, ...recent().filter((id) => id !== book.id)].slice(0, 6)));
}

// Open a client (a row of GET /api/books, or its id) on one of its pages. Firm pages and the switcher call this,
// or link to href(path, { client: id }), which does the same.
export function openClient(book, path = 'home', query = null) {
  const id = typeof book === 'string' ? book : book && book.id;
  go(path, { ...(query || {}), client: id });
}

// ---------------------------------------------------------------- rail and Create flyout

let createPop = null;

export function openCreate() {
  const btn = railEl.querySelector('.rail-create');
  if (!btn) return;
  if (createPop) { createPop.close(); return; }
  const client = level === 'client' && api.book();
  const col = (title, items) => h('div', { class: 'fly-col' }, h('h3', null, title), items.map(([label, to, later]) => (to
    ? h('a', { role: 'menuitem', href: to, onClick: () => createPop && createPop.close() }, label)
    : h('button', { type: 'button', role: 'menuitem', onClick: () => { if (createPop) createPop.close(); toast(later, { kind: 'info', ms: 6000 }); } }, label))));
  const content = client
    ? [h('div', { class: 'fly-cols' }, CREATE_ITEMS.map(([title, items]) => col(title, items))),
      h('div', { class: 'fly-note' }, 'Invoices, bills, payroll: not used')]
    : [h('div', { class: 'fly-cols' }, col('Firm', [['Add client', href('clients', { add: 1 })], ...(isAdmin() ? [['Add user', href('users', { add: 1 })]] : [])])),
      h('div', { class: 'fly-note' }, 'Open a client to create transactions')];
  createPop = popover(btn, content, { class: 'flyout', place: 'right', role: 'menu', label: 'Create', onClose: () => { createPop = null; } });
}

// Admins see and change the firm's users; everyone else does not see the way in.
const isAdmin = () => api.session().role === 'admin';

// The corner mark: the firm's logo (Firm settings), or the firm's first letter when it has none.
function mark() {
  const s = api.session();
  const firm = (s.firm || '').trim();
  return h('a', { class: `mark${s.logo ? ' mark-logo' : ''}`, href: href('firm'), title: firm || PRODUCT, 'aria-label': `${firm || PRODUCT}, firm home` },
    s.logo ? h('img', { src: `/api/firm/logo?v=${s.logo}`, alt: '' }) : (firm.charAt(0) || 'R').toUpperCase());
}

// Firm settings calls this after the logo is set (version: when it changed) or removed (null).
export function setLogo(version) {
  api.session().logo = version;
  drawRail(lastFound);
}

function drawRail(found) {
  lastFound = found;
  const nav = found ? found.nav : null;
  const item = (label, ic, to, on) => h('a', { class: `rail-item${on ? ' active' : ''}`, href: to, 'aria-current': on ? 'page' : null },
    h('span', { class: 'ri' }, icon(ic, 22)), label);
  const create = h('button', { class: 'rail-item rail-create', type: 'button', 'aria-haspopup': 'menu', 'aria-expanded': 'false', onClick: openCreate },
    h('span', { class: 'ri' }, icon('create', 24)), 'Create');
  const accounting = PANEL_ACCOUNTING.some(([key]) => key === nav);
  fill(railEl, mark(), create,
    level === 'client'
      ? [item('Home', 'home', href('home'), nav === 'home'), item('Reports', 'reports', href('reports'), nav === 'reports'),
        h('div', { class: 'rail-head' }, 'PINNED'), item('Accounting', 'accounting', href('banking'), accounting)]
      : [item('Home', 'home', href('firm'), nav === 'firm'), item('Clients', 'clients', href('clients'), nav === 'clients'),
        ...(isAdmin() ? [item('Users', 'team', href('users'), nav === 'users')] : [])]);
}

// ---------------------------------------------------------------- second-level panel

function setPanelShut(on) {
  panelShut = on;
  store.set('panel.shut', on ? '1' : '0');
}

function drawPanel(found) {
  bodyEl.querySelectorAll(':scope > .panel, :scope > .panel-open').forEach((n) => n.remove());
  const report = found && found.path === 'reports/:report' ? `reports/${found.params.report}` : null;
  const active = !found ? null : report && PANEL_REPORTS.some(([key]) => key === report) ? report : found.nav;
  const title = (text, first) => h('div', { class: `panel-title${first ? '' : ' panel-gap'}` }, h('span', null, text),
    first ? h('button', { class: 'icon-btn', type: 'button', 'aria-label': 'Collapse menu', title: 'Collapse menu',
      onClick: () => { setPanelShut(true); drawPanel(found); } }, icon('collapse')) : null);
  const link = ([key, label, path]) => h('a', { class: `pl${key === active ? ' active' : ''}`, href: href(path), 'aria-current': key === active ? 'page' : null }, label);
  let content = null;
  if (level === 'client' && api.book()) {
    content = [title('ACCOUNTING', true), PANEL_ACCOUNTING.map(link), title('REPORTS', false), PANEL_REPORTS.map(link)];
  } else if (found && found.nav === 'clients') {
    content = [title('CLIENTS', true), link(['clients', 'Client list', 'clients'])];
  }
  if (!content) return;
  bodyEl.prepend(panelShut
    ? h('button', { class: 'panel-open', type: 'button', 'aria-label': 'Show menu', title: 'Show menu', onClick: () => { setPanelShut(false); drawPanel(found); } }, icon('right', 14))
    : h('nav', { class: 'panel', 'aria-label': 'Section' }, content));
}

// ---------------------------------------------------------------- top bar

let switchPop = null;

function openSwitcher(btn) {
  if (switchPop) { switchPop.close(); return; }
  const current = level === 'client' ? api.book() : null;
  const find = input({ type: 'search', placeholder: 'Find a client', 'aria-label': 'Find a client', autocomplete: 'off' });
  const list = h('div', { class: 'sw-list' });
  const row = (b) => h('a', { class: `sw-row${current && b.id === current.id ? ' current' : ''}`, href: href('home', { client: b.id }), title: b.name }, b.name);
  function draw() {
    const q = find.value.trim().toLowerCase();
    if (q) {
      const hits = books.filter((b) => b.name.toLowerCase().includes(q));
      fill(list, h('div', { class: 'sw-h' }, 'MATCHING CLIENTS'),
        h('div', { class: 'sw-all' }, hits.length ? hits.map(row) : h('div', { class: 'sw-none' }, 'No clients match.')));
      return;
    }
    const seen = recent().map((id) => books.find((b) => b.id === id)).filter((b) => b && !(current && b.id === current.id)).slice(0, 2);
    fill(list, seen.length ? [h('div', { class: 'sw-h' }, 'RECENTLY VIEWED'), seen.map(row), h('hr')] : null,
      h('div', { class: 'sw-h' }, 'ALL CLIENTS'),
      h('div', { class: 'sw-all' }, books.length ? books.map(row) : h('div', { class: 'sw-none' }, 'No clients yet.')),
      h('div', { class: 'sw-foot' }, plural(books.length, 'client')));
  }
  find.addEventListener('input', draw);
  find.addEventListener('keydown', (e) => {
    const first = list.querySelector('.sw-row');
    if (e.key === 'Enter' && find.value.trim() && first) { e.preventDefault(); first.click(); }
    else if (e.key === 'ArrowDown' && first) { e.preventDefault(); first.focus(); }
  });
  list.addEventListener('keydown', (e) => {
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
    const rows = [...list.querySelectorAll('.sw-row')];
    const at = rows.indexOf(document.activeElement);
    if (at < 0) return;
    e.preventDefault();
    (e.key === 'ArrowDown' ? rows[at + 1] || rows[0] : rows[at - 1] || find).focus();
  });
  draw();
  switchPop = popover(btn, [
    level === 'client' ? h('a', { class: 'sw-back', href: href('firm') }, icon('left', 16), 'Back to firm') : null,
    h('div', { class: 'sw-find' }, find, icon('search', 16)), list,
  ], { class: 'switcher', label: 'Switch client', focus: 'input', onClose: () => { switchPop = null; } });
}

// Every report by name, for the search box.
const REPORTS = REPORT_LIST.flatMap((g) => g.items.map((r) => ({ label: r.title, path: `reports/${r.key}` })));

function searchBox() {
  const box = h('input', { type: 'search', placeholder: 'Navigate. Find clients, accounts, payees, reports, and more.', 'aria-label': 'Search', autocomplete: 'off' });
  const results = h('div', { class: 'search-results', role: 'listbox' });
  let found = [];
  let at = -1;
  let seq = 0;

  const close = () => { results.remove(); at = -1; };
  function pick(item) {
    close();
    box.value = '';
    box.blur();
    if (item.onPick) item.onPick();
    else if (location.hash === item.href) render();
    else location.hash = item.href;
  }
  function show(nodes) {
    const r = box.getBoundingClientRect();
    Object.assign(results.style, { left: `${r.left}px`, top: `${r.bottom + 6}px`, width: `${Math.max(r.width, 420)}px`, maxHeight: `${window.innerHeight - r.bottom - 30}px` });
    fill(results, nodes);
    document.getElementById('overlays').append(results);
  }
  function draw() {
    show(found.length ? found.map((item, i) => h('button', { type: 'button', class: `search-result${i === at ? ' active' : ''}`, role: 'option',
      onMousedown: (ev) => { ev.preventDefault(); pick(item); } },
      h('span', { class: 'sr-main' }, item.label, item.extra || null), h('span', { class: 'sr-hint' }, item.hint)))
      : h('div', { class: 'search-note' }, 'Nothing found.'));
  }
  // What the box looks through: clients and pages at once; at client level also reports, accounts, payees and entries.
  async function look(text) {
    const q = text.toLowerCase();
    const hit = (s) => String(s || '').toLowerCase().includes(q);
    const out = books.filter((b) => hit(b.name)).slice(0, 5).map((b) => ({ label: b.name, hint: 'Client', href: href('home', { client: b.id }) }));
    if (level !== 'client' || !api.book()) {
      for (const [label, path] of [['Firm home', 'firm'], ['Client list', 'clients'], ...(isAdmin() ? [['Manage users', 'users']] : [])]) if (hit(label)) out.push({ label, hint: 'Page', href: href(path) });
      return out;
    }
    for (const [, label, path] of [['home', 'Home', 'home'], ...PANEL_ACCOUNTING, ['settings', 'Settings', 'settings']]) if (hit(label)) out.push({ label, hint: 'Page', href: href(path) });
    for (const r of REPORTS) if (hit(r.label)) out.push({ label: r.label, hint: 'Report', href: href(r.path) });
    const [accounts, payees, entries] = await Promise.all([
      api.accounts().catch(() => []),
      api.bget('/contacts', { text, limit: 5 }).catch(() => []),
      api.bget('/entries', { text, limit: 8, include_void: 1 }).catch(() => []),
    ]);
    for (const a of accounts.filter((x) => hit(x.name) || (x.number && String(x.number).startsWith(text))).slice(0, 6)) {
      out.push({ label: `${a.number ? `${a.number} ` : ''}${a.name}`, hint: a.type, href: href('register', { account: a.id }) });
    }
    for (const c of payees) out.push({ label: c.name, hint: 'Payee', href: href('transactions', { contact: c.name }) });
    for (const e of entries) {
      out.push({ label: `#${e.number} ${e.contact || e.memo || (e.lines[0] && e.lines[0].description) || e.kind}`,
        extra: e.voided_at ? [' ', badge('void', 'danger')] : null, hint: `${fmtDate(e.txn_date)}  ${money(e.total_cents)}`, onPick: () => showEntry(e.id) });
    }
    return out;
  }
  const run = debounce(async () => {
    const text = box.value.trim();
    const mine = ++seq;
    if (text.length < 2) { close(); return; }
    try {
      const rows = await look(text);
      if (mine !== seq || document.activeElement !== box) return;
      found = rows;
      at = -1;
      draw();
    } catch (e) {
      if (mine === seq) show(h('div', { class: 'search-note' }, e.message));
    }
  }, 220);

  box.addEventListener('input', run);
  box.addEventListener('focus', () => { if (box.value.trim().length >= 2) run(); });
  box.addEventListener('blur', () => setTimeout(close, 120));
  box.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { e.stopPropagation(); close(); box.blur(); }
    else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      if (!found.length || !results.isConnected) return;
      e.preventDefault();
      at = (at + (e.key === 'ArrowDown' ? 1 : -1) + found.length) % found.length;
      draw();
    } else if (e.key === 'Enter' && found.length && results.isConnected) { e.preventDefault(); pick(found[Math.max(at, 0)]); }
  });
  return h('div', { class: 'gsearch' }, icon('search'), box);
}

function topKeyNow() {
  const book = level === 'client' ? api.book() : null;
  return `${level}:${book ? `${book.id}:${book.name}` : ''}:${books.length}:${api.book() ? 1 : 0}`;
}

// Two-step sign-in, each person's own (hosted): the pages are the server's (ledger/web/mfa_http.py).
function twoStepItem(t) {
  if (!t || (!t.offered && !t.on)) return [];
  if (!t.on) return [{ label: 'Turn on two-step sign-in', icon: 'gear', onClick: () => location.assign('/mfa') }];
  return t.policy === 'everyone' ? [] : [{ label: 'Turn off two-step sign-in', icon: 'gear', onClick: () => location.assign('/mfa/off') }];
}

function drawTopbar() {
  const s = api.session();
  const book = level === 'client' ? api.book() : null;
  topKey = topKeyNow();
  const demo = /demo/i.test(s.data_home) || /demo/i.test(s.firm);
  const sw = h('button', { class: 'switch', type: 'button', title: 'Switch client', 'aria-haspopup': 'dialog', 'aria-expanded': 'false',
    onClick: () => openSwitcher(sw) }, h('span', null, book ? book.name : s.firm), icon('down', 16));
  const stub = (label, ic, text) => h('button', { class: 'icon-btn', type: 'button', 'aria-label': label, title: label,
    onClick: () => toast(text, { kind: 'info' }) }, icon(ic, 20));
  const avatar = h('button', { class: 'avatar', type: 'button', 'aria-label': `Account: ${s.staff}`, title: `${s.staff}, ${s.firm}`, 'aria-haspopup': 'menu', 'aria-expanded': 'false' },
    (s.staff || '?').trim().charAt(0).toUpperCase());
  avatar.addEventListener('click', () => {
    if (avatar.getAttribute('aria-expanded') === 'true') return;
    menu(avatar, [{ heading: `Signed in as ${s.staff}` }, { heading: s.firm },
      ...(api.book() ? [{ label: 'Settings', icon: 'gear', href: href('settings') }] : []),
      { label: 'Firm settings', icon: 'gear', href: href('firm-settings') },
      ...(isAdmin() ? [{ label: 'Manage users', icon: 'team', href: href('users') }] : []),
      ...twoStepItem(s.two_step),
      ...(s.hosted ? ['divider', { label: 'Sign out', onClick: () => api.signOut() }] : [])], { align: 'right' });
  });
  fill(topbar,
    h('div', { class: 'top-left' }, sw),
    searchBox(),
    h('div', { class: 'top-right' },
      h('span', { class: `chip chip-home ${demo ? 'chip-demo' : 'chip-real'}`, title: `Where this data lives: ${s.data_home}` }, demo ? `Demo data: ${s.data_home}` : `Live data: ${s.data_home}`),
      stub('Help', 'help', 'Help is not here yet.'),
      stub('Notifications', 'bell', 'There are no notifications yet.'),
      api.book() ? h('a', { class: 'icon-btn', href: href('settings'), 'aria-label': 'Settings', title: 'Settings' }, icon('gear', 20))
        : stub('Settings', 'gear', 'Settings belong to a client. Open one first.'),
      avatar));
}

// ---------------------------------------------------------------- router

function match(path) {
  const parts = path.split('/').filter(Boolean);
  for (const r of ROUTES) {
    const want = r.path.split('/');
    if (want.length !== parts.length) continue;
    const params = {};
    if (want.every((w, i) => (w.startsWith(':') ? ((params[w.slice(1)] = decodeURIComponent(parts[i])), true) : w === parts[i]))) return { ...r, params };
  }
  return null;
}

async function render() {
  let { path, query } = route();
  if (!path) { go('firm', null, { replace: true }); return; }
  const mine = ++renderSeq;
  if (lastPath !== null && lastPath !== path) closeOverlays();
  lastPath = path;
  // A search result list can outlive its box when the top bar is redrawn: no page starts with one open.
  for (const n of document.querySelectorAll('#overlays .search-results')) n.remove();
  if (leave) { try { leave(); } catch (e) { console.error(e); } leave = null; }
  const found = match(path);
  level = found && found.level === 'firm' ? 'firm' : 'client';
  let missing = false;
  if (query.client) {       // a link that names its client: open it, and keep the address clean
    const wanted = books.find((b) => b.id === query.client);
    if (wanted) setCurrent(wanted);
    else missing = true;
    query = { ...query };
    delete query.client;
    history.replaceState(null, '', href(path, query));
  }
  const book = api.book();
  if (level === 'client' && book && !missing) viewed(book);
  drawRail(found);
  drawPanel(found);
  if (topKey !== topKeyNow()) drawTopbar();
  pageEl.scrollTop = 0;
  pageEl.classList.remove('gray');
  document.getElementById('shell').classList.remove('full-screen');
  const say = (...nodes) => fill(pageEl, h('div', { class: 'page-pad' }, nodes));
  if (!found) {
    document.title = `Not found - ${PRODUCT}`;
    say(emptyState('There is no such page.', null, button('Go to the firm home', { kind: 'primary', onClick: () => go('firm') })));
    return;
  }
  if (found.admin && !isAdmin()) {
    document.title = `Manage users - ${PRODUCT}`;
    say(emptyState('Only an admin can manage users.', 'Ask an admin of your firm to add someone or change a sign-in.',
      button('Go to the firm home', { kind: 'primary', onClick: () => go('firm') })));
    return;
  }
  if (missing) {
    say(emptyState('That client is not in this firm.', null, button('Go to the client list', { kind: 'primary', onClick: () => go('clients') })));
    return;
  }
  if (level === 'client' && !book) {
    say(emptyState('This firm has no clients yet.', 'Add the first one to start its books.', button('Add client', { kind: 'primary', onClick: () => go('clients', { add: 1 }) })));
    return;
  }
  const holder = h('div', { class: 'page-pad' }, spinner());
  fill(pageEl, holder);
  try {
    const page = await import(`/static/pages/${found.page}`);
    if (mine !== renderSeq) return;
    document.title = level === 'client' ? `${page.title || PRODUCT} - ${book.name} - ${PRODUCT}` : `${page.title || PRODUCT} - ${PRODUCT}`;
    pageEl.classList.toggle('gray', !!page.gray);
    document.getElementById('shell').classList.toggle('full-screen', !!page.fullScreen);   // the shell steps aside (styles: journal.css)
    holder.replaceChildren();
    const out = await page.render(holder, { book, session: api.session(), params: found.params, query, path, books });
    if (mine === renderSeq) leave = typeof out === 'function' ? out : null;
    else if (typeof out === 'function') out();
  } catch (e) {
    console.error(e);
    if (mine === renderSeq) holder.replaceChildren(errorBox(e, render));
  }
}

async function loadBooks() {
  books = (await api.get('/api/books')).filter((b) => b.active !== false);
  const current = api.book();
  const keep = books.find((b) => b.id === (current ? current.id : store.get('book'))) || books[0] || null;
  api.setBook(keep);
  return keep;
}

// Pages call this after a write that changes what the shell shows (a closed-through date, a new client).
export async function refreshBooks() {
  await loadBooks();
  drawTopbar();
  return books;
}

async function start() {
  panelShut = store.get('panel.shut') === '1' || (store.get('panel.shut') === null && window.innerWidth < 1000);
  try {
    await api.start();
    await loadBooks();
  } catch (e) {
    fill(pageEl, h('div', { class: 'page-pad' }, errorBox(e, () => location.reload())));
    return;
  }
  window.addEventListener('hashchange', render);
  document.addEventListener('keydown', (e) => {   // "/" jumps to search, unless something is being typed into
    const box = topbar.querySelector('.gsearch input');
    if (e.key === '/' && box && !e.target.closest('input, textarea, select, [contenteditable]')) { e.preventDefault(); box.focus(); }
  });
  window.addEventListener('unhandledrejection', (e) => { if (e.reason && e.reason.name === 'ApiError') toast(e.reason.message, { kind: 'error' }); });
  render();
}

start();
