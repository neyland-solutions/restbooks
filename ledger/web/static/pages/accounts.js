// Chart of accounts: the list with the balance in the books and the bank's own balance, filters, and the New and
// Edit drawers.
//
//   #/accounts                 the list
//   #/accounts?new=1           the New account drawer (&type=Bank starts it on a type)
//   #/accounts?edit=<id>       the Edit account drawer
//
// Calls: GET /accounts (find_accounts), POST /accounts (add_account), POST /accounts/<id> (update_account), and
// GET /home for the bank's own balance of each bank and card account. Styles: reconcile.css (.coa-*).
//
// Classes (providers, locations): an account's default class is set in the Edit drawer; accounts named for a class
// are offered in one list (GET/POST /accounts-default-classes); "Set class on past transactions" retags lines
// already posted, in place (POST /reclassify-lines).

import { api } from '/static/api.js';
import { h, add, fill, table, button, input, select, checkbox, field, formDrawer, accountPicker, toast, load, link, href, moneyCell, debounce, route, setQuery, menu,
  menuButton, icon, confirmDialog, plural, dateInput, money } from '/static/ui.js';

export const title = 'Chart of accounts';

// Usual detail types, offered as you type. Any text is taken.
const DETAIL = {
  Bank: ['Checking', 'Savings', 'Money Market', 'Cash on hand'],
  'Accounts Receivable': ['Accounts Receivable'],
  'Other Current Asset': ['Prepaid Expenses', 'Undeposited Funds', 'Inventory', 'Employee Cash Advances', 'Loans to Owners'],
  'Fixed Asset': ['Machinery and Equipment', 'Furniture and Fixtures', 'Vehicles', 'Buildings', 'Leasehold Improvements', 'Accumulated Depreciation'],
  'Other Asset': ['Security Deposits', 'Goodwill', 'Accumulated Amortization'],
  'Accounts Payable': ['Accounts Payable'],
  'Credit Card': ['Credit Card'],
  'Other Current Liability': ['Payroll Liabilities', 'Sales Tax Payable', 'Line of Credit', 'Loan Payable'],
  'Long Term Liability': ['Notes Payable', 'Owner Notes Payable'],
  Equity: ['Owner Equity', 'Owner Contributions', 'Owner Distributions', 'Opening Balance Equity', 'Common Stock', 'Retained Earnings'],
  Income: ['Service Income', 'Sales of Product Income', 'Other Primary Income'],
  'Cost of Goods Sold': ['Supplies and Materials', 'Cost of Labor'],
  Expense: ['Advertising', 'Bank Charges', 'Insurance', 'Legal and Professional Fees', 'Office Expenses', 'Payroll Expenses', 'Rent', 'Repairs and Maintenance',
    'Supplies', 'Taxes and Licenses', 'Travel', 'Utilities'],
  'Other Income': ['Interest Earned', 'Other Miscellaneous Income'],
  'Other Expense': ['Depreciation', 'Amortization', 'Other Miscellaneous Expense'],
};

// Parents first, each followed by its sub-accounts, keeping the server's order (type, number, name).
function asTree(accounts) {
  const byName = new Map(accounts.map((a) => [a.name, a]));
  const kids = new Map();
  const roots = [];
  for (const a of accounts) {
    const at = a.name.lastIndexOf(':');
    const parent = at > 0 ? byName.get(a.name.slice(0, at)) : null;
    if (parent) kids.set(parent.id, [...(kids.get(parent.id) || []), a]);
    else roots.push(a);
  }
  const out = [];
  const walk = (a, depth) => {
    out.push({ ...a, depth, leaf: depth ? a.name.split(':').pop() : a.name });
    (kids.get(a.id) || []).forEach((c) => walk(c, depth + 1));
  };
  roots.forEach((a) => walk(a, 0));
  return out;
}

function typeOptions(types, first) {
  const groups = [];
  for (const t of types) {
    const label = { Asset: 'Assets', Liability: 'Liabilities', Equity: 'Equity', Revenue: 'Income', Expense: 'Expenses' }[t.classification];
    let g = groups.find((x) => x.group === label);
    if (!g) groups.push((g = { group: label, options: [] }));
    g.options.push(t.name);
  }
  return first ? [first, ...groups] : groups;
}

let listSeq = 0;
// The detail type box: free text, with the usual ones for the chosen type and the ones this chart already uses.
function detailBox(value, typeOf, accounts) {
  const list = h('datalist', { id: `coa-detail-${++listSeq}` });
  const box = input({ value: value || '', list: list.id, maxlength: 80 });
  const refill = () => {
    const used = accounts.filter((a) => a.type === typeOf() && a.detail_type).map((a) => a.detail_type);
    fill(list, [...new Set([...(DETAIL[typeOf()] || []), ...used])].map((x) => h('option', { value: x })));
  };
  refill();
  return { box, list, refill };
}

function newAccount(types, accounts, onSaved, startType) {
  const type = select(typeOptions(types, ['', 'Choose a type']), types.some((t) => t.name === startType) ? startType : '');
  const name = input({ maxlength: 120 });
  const number = input({ maxlength: 20, inputmode: 'numeric', class: 'input coa-number' });
  const detail = detailBox('', () => type.value, accounts);
  const sameType = (a) => !type.value || a.type === type.value;
  const parent = accountPicker({ accounts, placeholder: 'Select parent account', filter: sameType });
  const parentField = field('Parent account', parent.el, { required: true, hint: 'Parents are accounts of the same type.' });
  parentField.hidden = true;
  const sub = checkbox('Make this a subaccount', false, (on) => { parentField.hidden = !on; if (on) parent.focus(); });
  sub.classList.add('coa-check');
  const tax = input({ placeholder: 'Optional, for example 1065:L13' });
  const description = input({ maxlength: 200 });
  type.addEventListener('change', () => { parent.setFilter(sameType); detail.refill(); if (parent.account && parent.account.type !== type.value) parent.setValue(null); });
  parent.el.addEventListener('change', () => { if (parent.account && !type.value) { type.value = parent.account.type; detail.refill(); } });

  const d = formDrawer({
    title: 'New account',
    body: [
      field('Account name', name, { required: true }),
      field('Account number', number),
      field('Account type', type, { required: true }),
      field('Detail type', h('div', null, detail.box, detail.list)),
      sub, parentField,
      field('Description', description),
      field('Tax line', tax),
      h('p', { class: 'muted small' }, 'A new account starts at zero. To bring in a balance, post an opening journal entry against Opening Balance Equity.'),
    ],
    saveLabel: 'Save',
    collect() {
      if (!name.value.trim()) throw new Error('Give the account a name.');
      if (!type.value) throw new Error('Choose an account type.');
      if (sub.box.checked && !parent.value) throw new Error('Choose the parent account, or untick "Make this a subaccount".');
      return { name: name.value.trim(), type: type.value, number: number.value.trim(), parent: sub.box.checked ? parent.value : '', detail_type: detail.box.value.trim(),
        tax_line: tax.value.trim(), description: description.value.trim() };
    },
    submit: (payload, dryRun) => api.bpost('/accounts', { ...payload, dry_run: dryRun }),
    preview: (result, p) => h('div', null, 'This will add ',
      h('strong', null, `${p.number ? `${p.number} ` : ''}${p.parent && parent.account ? `${parent.account.name}:` : ''}${p.name}`), `, a${/^[AEIO]/.test(p.type) ? 'n' : ''} ${p.type} account.`),
    onSaved: (result, p) => { toast(`Account ${p.name} added.`); onSaved(); },
  });
  name.focus();
  return d;
}

const classOptions = (classes, current) => [['', 'None'], ...classes.filter((c) => c.active || c.name === current)
  .map((c) => [c.name, c.parent ? `${c.parent}:${c.name}` : c.name])];

async function editAccount(id, types, accounts, classes, onSaved) {
  const a = await api.bget(`/accounts/${encodeURIComponent(id)}`);
  const defaultClass = select(classOptions(classes, a.default_class), a.default_class || '');
  const name = input({ value: a.name, maxlength: 120 });
  const number = input({ value: a.number || '', maxlength: 20, inputmode: 'numeric', class: 'input coa-number' });
  const type = select(typeOptions(types), a.type, { disabled: a.retained_earnings });
  const detail = detailBox(a.detail_type, () => type.value, accounts);
  const tax = input({ value: a.tax_line || '' });
  const description = input({ value: a.description || '', maxlength: 200 });
  const active = checkbox('Active', a.active);
  const labels = { name: 'Name', number: 'Number', type: 'Type', detail_type: 'Detail type', tax_line: 'Tax line', description: 'Description', active: 'Active',
    default_class: 'Default class' };
  type.addEventListener('change', detail.refill);

  formDrawer({
    title: 'Edit account',
    subtitle: a.full_name,
    body: [
      field('Account name', name, { required: true }),
      field('Account number', number),
      field('Account type', type, { required: true, hint: a.retained_earnings ? 'Retained Earnings stays an Equity account.' : 'The type can change only while nothing has posted to the account.' }),
      field('Detail type', h('div', null, detail.box, detail.list)),
      a.parent ? field('Subaccount of', input({ value: a.parent, disabled: true }), { hint: 'The parent of an account cannot be changed here.' }) : null,
      field('Description', description),
      field('Tax line', tax),
      classes.length ? field('Default class', defaultClass, { hint: 'New transactions on this account take this class (the provider, say) when they are given none. '
        + 'Transactions already posted keep theirs: use "Set class on past transactions" for those.' }) : null,
      field('Status', active, { hint: 'An account needs a zero balance before it can be made inactive.' }),
    ],
    saveLabel: 'Save',
    collect() {
      const now = { name: name.value.trim(), number: number.value.trim(), type: type.value, detail_type: detail.box.value.trim(), tax_line: tax.value.trim(),
        description: description.value.trim(), active: active.box.checked, ...(classes.length ? { default_class: defaultClass.value } : {}) };
      const changes = {};
      for (const [k, v] of Object.entries(now)) {
        if (v !== (k === 'active' ? a.active : (a[k] || ''))) changes[k] = v;
      }
      if (!Object.keys(changes).length) throw new Error('Nothing has changed.');
      return changes;
    },
    submit: (changes, dryRun) => api.bpost(`/accounts/${a.id}`, { ...changes, dry_run: dryRun }),
    preview: (result, changes) => h('ul', { class: 'change-list' }, Object.entries(changes).map(([k, v]) => h('li', null,
      h('strong', null, `${labels[k]}: `), k === 'active' ? (v ? 'made active' : 'made inactive') : `${a[k] || '(empty)'} to ${v || '(empty)'}`))),
    onSaved: () => { toast(`Account ${name.value.trim()} saved.`); onSaved(); },
  });
}

// Set the class on lines already posted to an account (and its sub-accounts): a class is a reporting tag, so it
// changes in place and each transaction changed is noted in the audit trail.
function reclassifyAccount(a, classes, onSaved) {
  const cls = select([['', 'Choose a class'], ...classOptions(classes, null).slice(1), ['-', 'No class (clear it)']], a.default_class || '');
  const which = select([['none', 'Only lines with no class'], ['any', 'Every line, whatever its class']], 'none');
  const start = dateInput('');
  const end = dateInput('');
  const subs = checkbox('Include sub-accounts', true);
  const per = (r) => h('ul', { class: 'change-list' }, r.by_account.map((x) => h('li', null, h('strong', null, `${x.account}: `),
    `${plural(x.lines, 'line')}, ${money(x.amount_cents)}`)));
  const skipped = (r) => [r.skipped_closed_period ? `${plural(r.skipped_closed_period, 'line')} in the closed period (through ${r.closed_through}) left as they are.` : null,
    r.skipped_void ? `${plural(r.skipped_void, 'line')} on void transactions left out.` : null].filter(Boolean).join(' ');
  formDrawer({
    title: 'Set class on past transactions',
    subtitle: a.name,
    body: [
      field('Class', cls, { required: true }),
      field('Which lines', which),
      h('div', { class: 'coa-dates' }, field('From', start), field('To', end)),
      h('p', { class: 'muted small' }, 'Leave the dates empty for every date. Only the class changes: accounts and amounts stay as they are.'),
      subs,
    ],
    reviewLabel: 'Review',
    saveLabel: 'Set class',
    collect() {
      if (!cls.value) throw new Error('Choose the class to set.');
      if (start.value && end.value && end.value < start.value) throw new Error('The period ends before it starts.');
      return { class: cls.value === '-' ? '' : cls.value, account: a.id, current: which.value, start: start.value, end: end.value, subaccounts: subs.box.checked };
    },
    submit: (p, dryRun) => api.bpost('/reclassify-lines', { ...p, dry_run: dryRun }),
    preview: (res) => {
      const r = res.would_return;
      return r.lines_changed
        ? h('div', null, `${plural(r.lines_changed, 'line')} on ${plural(r.entries_changed, 'transaction')} will be set to `,
          h('strong', null, r.class || 'no class'), '.', per(r), skipped(r) ? h('p', { class: 'muted small' }, skipped(r)) : null)
        : h('div', null, 'No line matches, so nothing would change.', skipped(r) ? h('p', { class: 'muted small' }, skipped(r)) : null);
    },
    onSaved: (res) => { toast(`${plural(res.result.lines_changed, 'line')} set to ${res.result.class || 'no class'}.`); onSaved(); },
  });
}

// Accounts named for a class ("Auto - ADAMS"), offered as default classes: tick the ones to accept.
function suggestedDefaults(list, onSaved) {
  const boxes = list.map((s) => ({ s, box: checkbox(`${s.account} → ${s.class}`, true) }));
  formDrawer({
    title: 'Default classes from account names',
    body: [
      h('p', { class: 'muted small' }, 'These accounts are named for a class. Accept a default and new transactions on the account take that class when '
        + 'they are given none. Nothing already posted changes.'),
      ...boxes.map((b) => b.box),
    ],
    saveLabel: 'Accept',
    collect() {
      const accounts = boxes.filter((b) => b.box.box.checked).map((b) => String(b.s.account_id));
      if (!accounts.length) throw new Error('Tick at least one account.');
      return { accounts };
    },
    submit: (p, dryRun) => api.bpost('/accounts-default-classes', { ...p, dry_run: dryRun }),
    preview: (res) => h('div', null, `${plural(res.would_return.length, 'account')} will get a default class.`),
    onSaved: (res) => { toast(`${plural(res.result.length, 'account')} given a default class.`); onSaved(); },
  });
}

export async function render(el, ctx) {
  const types = await api.accountTypes();
  const typeOf = Object.fromEntries(types.map((t) => [t.name, t]));
  const onSheet = (a) => (typeOf[a.type] || {}).statement === 'BS';
  let accounts = [];
  let classes = [];
  let suggested = [];
  let bankSaid = new Map();     // account id -> the bank's own balance, where the bank gave one
  let showInactive = false;
  const picked = new Set();

  const search = input({ type: 'search', placeholder: 'Filter by name or number', 'aria-label': 'Filter by name or number' });
  const typePick = select([['', 'All'], ...typeOptions(types)], ctx.query.type || '', { 'aria-label': 'Account type', class: 'input coa-type' });
  const count = h('span', { class: 'coa-count' });
  const batch = h('div');
  const hint = h('div');
  const holder = h('div');
  const allBox = h('input', { type: 'checkbox', 'aria-label': 'Select all accounts' });
  const glHref = (a) => href('reports/general-ledger', { account: a.id });
  const fail = (e) => toast(e.message, { kind: 'error' });
  const openEdit = (id) => editAccount(id, types, accounts, classes, reload).catch(fail);
  const openNew = (type) => api.accounts().then((active) => newAccount(types, active, reload, type)).catch(fail);

  // Make accounts active or inactive: each is checked first (a dry run), then one question, then the saves.
  async function setActive(list, active) {
    const word = active ? 'active' : 'inactive';
    const ok = [];
    const refused = [];
    for (const a of list) {
      try {
        await api.bpost(`/accounts/${a.id}`, { active, dry_run: true });
        ok.push(a);
      } catch (e) {
        refused.push(`${a.name}: ${e.message}`);
      }
    }
    if (!ok.length) { toast(refused.join(' '), { kind: 'error' }); return; }
    const yes = await confirmDialog({ title: `Make ${ok.length === 1 ? ok[0].name : plural(ok.length, 'account')} ${word}?`, confirmLabel: `Make ${word}`,
      message: `${active ? 'It can be chosen on new transactions again.' : 'An inactive account keeps its history and reports, and is no longer offered on new transactions.'}`
        + `${refused.length ? ` Not changed: ${refused.join(' ')}` : ''}` });
    if (!yes) return;
    try {
      for (const a of ok) await api.bpost(`/accounts/${a.id}`, { active, dry_run: false });
      toast(`${ok.length === 1 ? ok[0].name : plural(ok.length, 'account')} made ${word}.`);
    } catch (e) {
      fail(e);
    }
    picked.clear();
    reload();
  }

  function rowMenu(anchor, a) {
    menu(anchor, [
      { label: 'Edit', onClick: () => openEdit(a.id) },
      { label: a.active ? 'Make inactive' : 'Make active', disabled: a.retained_earnings, onClick: () => setActive([a], !a.active) },
      classes.length ? { label: 'Set class on past transactions', onClick: () => reclassifyAccount(a, classes, reload) } : null,
      { label: 'Run report', href: glHref(a) },
      onSheet(a) ? { label: 'View register', href: href('register', { account: a.id }) } : null,
    ].filter(Boolean), { align: 'right' });
  }

  const grid = table({
    rowKey: 'id',
    empty: 'This book has no accounts yet.',
    maxHeight: 'none',
    rowClass: (a) => (a.active ? '' : 'inactive'),
    columns: [
      { key: 'pick', label: allBox, sortable: false, class: 'coa-check-col', render: (a) => {
        const box = h('input', { type: 'checkbox', checked: picked.has(a.id), 'aria-label': `Select ${a.name}` });
        box.addEventListener('change', () => { if (box.checked) picked.add(a.id); else picked.delete(a.id); drawBatch(); });
        return box;
      } },
      { key: 'name', label: 'Name', sortable: false, value: (a) => `${a.number || ''} ${a.name}`,
        render: (a) => h('span', { class: a.flat ? '' : `coa-sub-${Math.min(a.depth, 4)}` }, a.number ? h('span', { class: 'acct-no' }, a.number) : null,
          h('span', { title: a.description || null }, a.flat ? a.name : a.leaf, a.active ? null : ' (inactive)')) },
      { key: 'type', label: 'Account type', sortable: false, width: '17%' },
      { key: 'detail_type', label: 'Detail type', sortable: false, width: '15%' },
      { key: 'default_class', label: 'Default class', sortable: false, width: '11%', title: 'The class new transactions on the account take when given none.' },
      { key: 'books', label: 'Books balance', type: 'money', sortable: false, width: '12%', value: (a) => (onSheet(a) ? a.balance_cents * typeOf[a.type].normal_sign : null),
        title: 'In the books as of today. Income and expense accounts have no balance: run their report.' },
      { key: 'bank', label: 'Bank balance', type: 'money', sortable: false, width: '12%', value: (a) => (bankSaid.has(a.id) ? bankSaid.get(a.id) : null),
        title: 'What the bank says: the newest bank file\'s closing balance, or the last statement reconciled.' },
      { key: 'actions', label: 'Action', sortable: false, align: 'right', width: '160px', render: (a) => {
        const more = h('button', { type: 'button', 'aria-haspopup': 'menu', 'aria-label': `More for ${a.name}` }, icon('down', 16));
        more.addEventListener('click', () => rowMenu(more, a));
        return h('span', { class: 'split-link' }, onSheet(a) ? link('View register', href('register', { account: a.id }))
          : link('Run report', glHref(a), { title: `General ledger for ${a.name}` }), more);
      } },
    ],
  });

  function drawBatch() {
    const shown = grid.visible();
    const on = shown.filter((a) => picked.has(a.id)).length;
    allBox.checked = shown.length > 0 && on === shown.length;
    allBox.indeterminate = on > 0 && on < shown.length;
    const chosen = accounts.filter((a) => picked.has(a.id));
    fill(batch, chosen.length ? h('div', { class: 'coa-batch', role: 'region', 'aria-label': 'Selected accounts' }, h('b', null, `${chosen.length} selected`),
      chosen.some((a) => a.active) ? button('Make inactive', { small: true, onClick: () => setActive(chosen.filter((a) => a.active), false) }) : null,
      chosen.some((a) => !a.active) ? button('Make active', { small: true, onClick: () => setActive(chosen.filter((a) => !a.active), true) }) : null,
      h('button', { type: 'button', class: 'link-btn', onClick: () => { picked.clear(); apply(); } }, 'Clear')) : null);
  }

  function apply() {
    const text = search.value.trim().toLowerCase();
    const rows = accounts.filter((a) => !typePick.value || a.type === typePick.value);
    grid.setRows(text ? rows.map((a) => ({ ...a, flat: true })) : asTree(rows));
    grid.setFilter(text);
    const n = grid.visible().length;
    count.textContent = n ? `1 - ${n} of ${n}` : '0';
    drawBatch();
  }
  allBox.addEventListener('change', () => {
    for (const a of grid.visible()) { if (allBox.checked) picked.add(a.id); else picked.delete(a.id); }
    apply();
  });

  function reload() {
    api.changed('accounts');
    return load(holder, async () => {
      const [rows, home, cls, sug] = await Promise.all([api.bget('/accounts', { include_inactive: showInactive }), api.bget('/home').catch(() => null),
        api.bget('/classes'), api.bget('/accounts-default-classes')]);
      return { rows, home, cls, sug };
    }, ({ rows, home, cls, sug }) => {
      accounts = rows;
      classes = cls;
      suggested = sug;
      fill(hint, suggested.length ? h('div', { class: 'coa-batch', role: 'status' },
        `${plural(suggested.length, 'account is', 'accounts are')} named for a class and could take it as their default class.`,
        button('Review', { small: true, onClick: () => suggestedDefaults(suggested, reload) })) : null);
      bankSaid = new Map(((home && home.money_accounts) || []).filter((m) => m.bank_balance_cents !== null && m.bank_balance_cents !== undefined)
        .map((m) => [m.id, m.bank_balance_cents]));
      for (const id of [...picked]) if (!rows.some((a) => a.id === id)) picked.delete(id);
      holder.append(grid.el);
      apply();
    });
  }

  search.addEventListener('input', debounce(apply, 120));
  typePick.addEventListener('change', apply);

  const cleanUp = menuButton('Clean up', () => {
    const chosen = accounts.filter((a) => picked.has(a.id) && a.active);
    return [
      { label: chosen.length ? `Make ${plural(chosen.length, 'selected account')} inactive` : 'Make selected accounts inactive', disabled: !chosen.length,
        hint: chosen.length ? null : 'tick accounts first', onClick: () => setActive(chosen, false) },
      { label: showInactive ? 'Hide inactive accounts' : 'Show inactive accounts', onClick: () => { showInactive = !showInactive; reload(); } },
    ];
  }, { kind: 'default', align: 'right' });
  cleanUp.classList.add('rc-out');
  const newMore = h('button', { type: 'button', class: 'btn btn-primary', 'aria-haspopup': 'menu', 'aria-label': 'More account options' }, icon('down', 16));
  newMore.addEventListener('click', () => menu(newMore, [
    { label: 'New account', onClick: () => openNew() },
    'divider',
    { label: 'New bank account', onClick: () => openNew('Bank') },
    { label: 'New credit card account', onClick: () => openNew('Credit Card') },
    { label: 'New income account', onClick: () => openNew('Income') },
    { label: 'New expense account', onClick: () => openNew('Expense') },
  ], { align: 'right' }));

  add(el,
    h('nav', { class: 'rc-crumb', 'aria-label': 'Where this page is' }, link(ctx.book.name, href('home')), h('span', { class: 'rc-crumb-sep', 'aria-hidden': 'true' }, '›'),
      h('span', null, 'Chart of accounts')),
    h('div', { class: 'page-header' }, h('h1', null, 'Chart of accounts'),
      h('div', { class: 'page-actions' }, cleanUp,
        h('a', { class: 'btn btn-default rc-out', href: href('reports/trial-balance') }, 'Run report'),
        h('div', { class: 'coa-split' }, button('New account', { kind: 'primary', onClick: () => openNew() }), newMore))),
    h('div', { class: 'list-filters coa-filters' }, h('div', { class: 'searchbox' }, search, icon('search', 16)), typePick, h('span', { class: 'grow' }), count),
    hint,
    batch,
    h('div', { class: 'coa-list' }, holder));

  await reload();
  const q = { ...route().query };
  if (q.new || q.edit) {
    const { edit, type } = q;
    const wantsNew = !!q.new;
    delete q.new; delete q.edit;
    if (wantsNew) delete q.type;
    setQuery(q);
    if (wantsNew) { typePick.value = ''; apply(); openNew(type); } else openEdit(edit);
  }
}
