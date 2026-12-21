// Rules: the bank rules of the open client, in the order they are tried. A rule only suggests: a bank line that
// meets its conditions gets the rule's category, payee, class and memo filled in and waits in For review.
//
//   #/rules                                      the list
//   #/rules?new=1                                the New rule drawer
//   #/rules?new=1&account=<id>&line=<line id>    the same, started from a bank line (Bank transactions sends people here)
//   #/rules?edit=<rule id>                       the Edit rule drawer
//
// Calls (ledger/web/api/rules.py, the same commands as the rule tools): GET /rules, /rules/proposed,
// /rules/from-line/<line>; POST /rules, /rules/<id>, /rules/<id>/move, /rules/<id>/delete. Styles: rules.css.

import { api } from '/static/api.js';
import { h, add, fill, svg, button, input, select, field, link, href, route, setQuery, menu, icon, toast, formDrawer, confirmDialog, accountPicker, contactPicker,
  plural, leafName, money, dollars, parseMoney, debounce, spinner, errorBox } from '/static/ui.js';

export const title = 'Rules';

const MONEY_TYPES = ['Bank', 'Credit Card'];
const DIRECTION = { out: 'Money out', in: 'Money in', any: 'Money in or out' };
const FIELDS = [['description', 'Description'], ['amount', 'Amount']];
const OPS = {
  description: [['contains', 'Contains'], ['not_contains', 'Doesn\'t contain'], ['is', 'Is exactly']],
  amount: [['is', 'Is exactly'], ['at_least', 'Is at least'], ['at_most', 'Is at most']],
};

const drawn = (size, ...shapes) => svg('svg', { viewBox: '0 0 24 24', width: size, height: size, class: 'icon', 'aria-hidden': 'true' }, shapes);
const grip = () => drawn(16, [[9, 6], [15, 6], [9, 12], [15, 12], [9, 18], [15, 18]].map(([cx, cy]) => svg('circle', { cx, cy, r: 1.4, fill: 'currentColor', stroke: 'none' })));
const trash = () => drawn(16, svg('path', { d: 'M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6' }));

// What a rule sets, in words.
function settings(r) {
  return [`Set Category to "${r.account}"`, r.contact ? `Payee to "${r.contact}"` : null, r.class ? `Class to "${r.class}"` : null,
    r.set_memo ? `Memo to "${r.set_memo}"` : null].filter(Boolean).join(', ');
}
const startCase = (text) => String(text || '').toLowerCase().replace(/(^|\s)\S/g, (c) => c.toUpperCase());

// ---------------------------------------------------------------- the drawer

// `rule` is a listed rule to edit, or null for a new one that starts from `start`: {name, direction, bank_account_id,
// match_any, conditions, account_id, contact, class, memo}.
function ruleDrawer({ rule, start, lists, onSaved, onClose }) {
  const from = rule ? { name: rule.name, direction: rule.direction, bank_account_id: rule.bank_account_id, match_any: rule.match_any, conditions: rule.conditions,
    account_id: rule.account_id, contact: rule.contact, class: rule.class, memo: rule.set_memo } : (start || {});
  const name = input({ value: from.name || '', maxlength: 120, placeholder: 'What do you want to call this rule?' });
  const dir = select(Object.entries(DIRECTION), from.direction || 'out', { 'aria-label': 'Money in or out' });
  const bankAccounts = lists.accounts.filter((a) => MONEY_TYPES.includes(a.type));
  const acct = select([['', 'All bank accounts'], ...bankAccounts.map((a) => [a.id, `${a.number ? `${a.number} ` : ''}${a.name}`])], from.bank_account_id || '', { 'aria-label': 'Bank account' });
  const any = select([['all', 'All'], ['any', 'Any']], from.match_any ? 'any' : 'all', { 'aria-label': 'All or any of the conditions' });
  const condsEl = h('div');
  let conds = (from.conditions && from.conditions.length ? from.conditions : [{ field: 'description', op: 'contains', value: '' }])
    .map((c) => ({ field: c.field, op: c.op, value: c.field === 'amount' && typeof c.value === 'number' ? dollars(c.value) : String(c.value ?? '') }));
  const payee = contactPicker({ contacts: lists.contacts, value: (lists.contacts.find((c) => c.name === from.contact) || {}).id || null, placeholder: 'Select payee' });
  const category = accountPicker({ accounts: lists.accounts, value: from.account_id || null, placeholder: 'Select category' });
  const cls = select([['', 'No class'], ...lists.classes.map((c) => [c.name, c.name])], from.class || '');
  const memo = input({ value: from.memo || '', maxlength: 200, placeholder: 'Text for the memo' });
  let d = null;

  function drawConds() {
    fill(condsEl, conds.map((c, i) => {
      const fieldPick = select(FIELDS, c.field, { 'aria-label': 'Field' });
      const opPick = select(OPS[c.field], c.op, { 'aria-label': 'Test' });
      const value = input({ value: c.value, 'aria-label': 'Value', placeholder: c.field === 'amount' ? '0.00' : 'Enter text', inputmode: c.field === 'amount' ? 'decimal' : null,
        class: c.field === 'amount' ? 'input al-right' : 'input' });
      fieldPick.addEventListener('change', () => { c.field = fieldPick.value; c.op = OPS[c.field][0][0]; c.value = ''; drawConds(); });
      opPick.addEventListener('change', () => { c.op = opPick.value; });
      value.addEventListener('input', () => { c.value = value.value; });
      const del = conds.length > 1 ? h('button', { type: 'button', class: 'rl-x', 'aria-label': 'Remove condition', title: 'Remove condition',
        onClick: () => { conds.splice(i, 1); drawConds(); if (d) d.edited(); } }, trash()) : h('span');
      return h('div', { class: 'rl-cond' }, fieldPick, opPick, value, del);
    }));
  }
  drawConds();

  d = formDrawer({
    title: rule ? 'Edit rule' : 'New rule',
    width: 640,
    body: [
      field('Rule name', name, { required: true }),
      h('div', { class: 'rl-sentence' }, h('span', null, 'Apply this to transactions that are'), dir, h('span', null, 'in'), acct),
      h('div', { class: 'rl-sentence' }, h('span', null, 'and include the following:'), any),
      condsEl,
      h('button', { type: 'button', class: 'link-btn', onClick: () => { conds.push({ field: 'description', op: 'contains', value: '' }); drawConds(); d.edited();
        condsEl.lastChild.querySelector('input').focus(); } }, '+ Add a condition'),
      h('div', { class: 'rl-sec' }, 'Then'),
      field('Payee', payee.el),
      field('Category', category.el, { required: true }),
      lists.classes.length || from.class ? field('Class', cls) : null,
      field('Memo', memo),
      h('p', { class: 'muted small' }, 'A rule only suggests. A bank line that meets the conditions gets this filled in and waits in For review until a person accepts it. ',
        'Rules are tried from priority 1 down, and the first one that matches wins.'),
    ],
    saveLabel: 'Save',
    collect() {
      if (!name.value.trim()) { name.focus(); throw new Error('Give the rule a name.'); }
      const conditions = conds.map((c) => {
        if (!c.value.trim()) throw new Error('Fill in every condition, or remove the empty one.');
        if (c.field !== 'amount') return { field: c.field, op: c.op, value: c.value.trim() };
        const cents = parseMoney(c.value);
        if (cents === null || cents < 0) throw new Error(`"${c.value}" is not an amount.`);
        return { field: 'amount', op: c.op, value: dollars(cents) };
      });
      if (!category.value) { category.focus(); throw new Error('Choose the category this rule sets.'); }
      return { name: name.value.trim(), direction: dir.value, bank_account: acct.value, match_any: any.value === 'any', conditions, account: category.value,
        contact: payee.contact ? payee.contact.name : '', class: cls.value, memo: memo.value.trim() };
    },
    submit: (payload, dryRun) => api.bpost(rule ? `/rules/${rule.id}` : '/rules', { ...payload, dry_run: dryRun }),
    preview: (answer, p) => {
      const hits = ((answer.would_return || {}).resuggested || {}).rule || 0;
      const words = p.conditions.map((c) => `${c.field === 'amount' ? 'Amount' : 'Description'} ${OPS[c.field].find((o) => o[0] === c.op)[1].toLowerCase()} ${c.field === 'amount' ? `$${c.value}` : `"${c.value}"`}`);
      return h('ul', { class: 'change-list' },
        h('li', null, `${DIRECTION[p.direction]} in ${acct.value ? acct.selectedOptions[0].textContent : 'all bank accounts'}: ${words.join(p.match_any ? ' or ' : ' and ')}.`),
        h('li', null, `Suggests ${category.account ? category.account.name : 'the category'}${p.contact ? `, payee ${p.contact}` : ''}${p.class ? `, class ${p.class}` : ''}${p.memo ? `, memo "${p.memo}"` : ''}.`),
        h('li', null, `With this saved, rules would be suggesting ${plural(hits, 'bank line')} now waiting for review. Nothing is posted.`));
    },
    onSaved: () => { toast(rule ? 'Rule saved.' : 'Rule added.'); onSaved(); },
  });
  const wasClose = d.close;
  d.close = (...args) => { wasClose(...args); if (onClose) onClose(); };
  if (!rule) name.focus();
  return d;
}

// ---------------------------------------------------------------- the page

export async function render(el, ctx) {
  let rules = [];
  let proposed = [];
  let lists = null;            // accounts, contacts and classes for the drawer, read on first use
  let text = '';
  let show = 'all';
  let dragged = null;
  const tbody = h('tbody');
  const pager = h('div', { class: 'rl-pager' });
  const suggEl = h('div');
  const search = input({ type: 'search', placeholder: 'Search by name or conditions', 'aria-label': 'Search rules' });
  const showPick = select([['all', 'All rules'], ['active', 'Active'], ['inactive', 'Inactive']], show, { 'aria-label': 'Show', class: 'input rl-show' });
  const fail = (e) => toast(e.message, { kind: 'error' });

  async function need() {
    if (!lists) {
      const [accounts, contacts, classes] = await Promise.all([api.accounts(), api.bget('/contacts', { limit: 5000 }), api.bget('/classes').catch(() => [])]);
      lists = { accounts, contacts, classes: classes.filter((c) => c.active !== false) };
    }
    return lists;
  }
  async function open(options) {
    try {
      ruleDrawer({ ...options, lists: await need(), onSaved: reload });
    } catch (e) {
      fail(e);
    }
  }
  const save = async (path, body, done) => {
    try {
      await api.bpost(path, { ...body, dry_run: false });
      if (done) toast(done);
    } catch (e) {
      fail(e);
    }
    return reload();
  };
  const move = (r, position) => save(`/rules/${r.id}/move`, { position }, `${r.name} is now priority ${position}.`);
  async function remove(r) {
    try {
      await api.bpost(`/rules/${r.id}/delete`, { dry_run: true });
      const yes = await confirmDialog({ title: `Delete ${r.name}?`, confirmLabel: 'Delete', danger: true,
        message: `${r.hits_open ? `${plural(r.hits_open, 'bank line')} it is suggesting now ${r.hits_open === 1 ? 'goes' : 'go'} back to the other rules and what was done before. ` : ''}Nothing already in the books changes. To stop it for a while, turn it off instead.` });
      if (yes) await save(`/rules/${r.id}/delete`, {}, 'Rule deleted.');
    } catch (e) {
      fail(e);
    }
  }
  const copy = (r) => open({ start: { name: `Copy of ${r.name}`, direction: r.direction, bank_account_id: r.bank_account_id, match_any: r.match_any, conditions: r.conditions,
    account_id: r.account_id, contact: r.contact, class: r.class, memo: r.set_memo } });

  function rowMenu(anchor, r) {
    menu(anchor, [
      { label: 'Edit', onClick: () => open({ rule: r }) },
      { label: 'Copy', onClick: () => copy(r) },
      { label: r.active ? 'Turn off' : 'Turn on', onClick: () => save(`/rules/${r.id}`, { active: !r.active }, r.active ? 'Rule turned off.' : 'Rule turned on.') },
      'divider',
      { label: 'Move up', disabled: r.position <= 1, onClick: () => move(r, r.position - 1) },
      { label: 'Move down', disabled: r.position >= rules.length, onClick: () => move(r, r.position + 1) },
      'divider',
      { label: 'Delete', onClick: () => remove(r) },
    ], { align: 'right' });
  }

  function draw() {
    const words = text.split(/\s+/).filter(Boolean);
    const rows = rules.filter((r) => (show === 'all' || (show === 'active') === r.active)
      && words.every((word) => `${r.name} ${r.conditions_text} ${settings(r)} ${r.bank_account || 'all accounts'}`.toLowerCase().includes(word)));
    tbody.replaceChildren(...rows.map((r) => {
      const more = h('button', { type: 'button', 'aria-haspopup': 'menu', 'aria-label': `More for ${r.name}` }, icon('down', 16));
      more.addEventListener('click', () => rowMenu(more, r));
      const tr = h('tr', { draggable: 'true', class: r.active ? null : 'inactive', dataset: { id: r.id } },
        h('td', { class: 'rl-grip', title: 'Drag to change priority' }, grip()),
        h('td', null, String(r.position)),
        h('td', { class: 'rl-ell strong', title: r.name }, r.name),
        h('td', { class: 'rl-ell', title: `${DIRECTION[r.direction]}, ${r.bank_account || 'all accounts'}` }, r.bank_account ? leafName({ name: r.bank_account }) : 'All accounts',
          h('div', { class: 'muted small' }, DIRECTION[r.direction])),
        h('td', { class: 'rl-wrap', title: r.conditions_text }, r.conditions_text),
        h('td', { class: 'rl-wrap', title: settings(r) }, settings(r),
          r.hits_open ? h('div', { class: 'muted small' }, `suggesting ${plural(r.hits_open, 'line')} in For review`) : null),
        h('td', { class: 'rl-status' }, h('span', { class: `dot ${r.active ? 'ok' : 'off'}` }), r.active ? 'Active' : 'Inactive'),
        h('td', { class: 'al-right' }, h('span', { class: 'split-link' }, h('button', { type: 'button', class: 'link-btn', onClick: () => open({ rule: r }) }, 'Edit'), more)));
      tr.addEventListener('dragstart', (e) => { dragged = r; e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', r.name); tr.classList.add('rl-dragging'); });
      tr.addEventListener('dragend', () => { dragged = null; tbody.querySelectorAll('.rl-over, .rl-dragging').forEach((x) => x.classList.remove('rl-over', 'rl-dragging')); });
      tr.addEventListener('dragover', (e) => { if (dragged && dragged.id !== r.id) { e.preventDefault(); tr.classList.add('rl-over'); } });
      tr.addEventListener('dragleave', () => tr.classList.remove('rl-over'));
      tr.addEventListener('drop', (e) => {
        e.preventDefault();
        const it = dragged;
        dragged = null;
        if (it && it.id !== r.id) move(it, r.position);
      });
      return tr;
    }));
    if (!rows.length) {
      tbody.append(h('tr', { class: 'empty-row' }, h('td', { colspan: 8 },
        rules.length ? 'No rules match.' : 'No rules yet. A rule fills in the payee and category on bank lines that match its conditions.')));
    }
    pager.textContent = rules.length ? `${rows.length === rules.length ? `1-${rows.length}` : rows.length} of ${plural(rules.length, 'item')}` : '';
    fill(suggEl, proposed.length ? h('section', { class: 'rl-sugg' }, h('h2', null, 'Suggested rules'),
      proposed.slice(0, 5).map((p) => h('div', { class: 'rl-sugg-row' },
        h('span', null, h('b', null, startCase(p.match_text)), `: Description contains "${p.match_text}", set Category to "${p.account}"`,
          h('span', { class: 'muted small' }, `  coded this way ${plural(p.times, 'time')} in ${leafName({ name: p.bank_account })}`)),
        h('button', { type: 'button', class: 'link-btn', onClick: () => suggested(p) }, 'Add rule')))) : null);
  }

  async function suggested(p) {
    const l = await need().catch(() => null);
    if (!l) return;
    const byName = (name) => (l.accounts.find((a) => a.name === name) || {}).id || null;
    open({ start: { name: `${startCase(p.match_text)} money in or out`, direction: 'any', bank_account_id: byName(p.bank_account),
      conditions: [{ field: 'description', op: 'contains', value: p.match_text }], account_id: byName(p.account) } });
  }

  async function reload() {
    try {
      [rules, proposed] = await Promise.all([api.bget('/rules'), api.bget('/rules/proposed').catch(() => [])]);
      draw();
    } catch (e) {
      fill(tbody, h('tr', null, h('td', { colspan: 8 }, errorBox(e, reload))));
    }
  }

  search.addEventListener('input', debounce(() => { text = search.value.trim().toLowerCase(); draw(); }, 120));
  showPick.addEventListener('change', () => { show = showPick.value; draw(); });

  add(el,
    h('nav', { class: 'rc-crumb', 'aria-label': 'Where this page is' }, link(ctx.book.name, href('home')), h('span', { class: 'rc-crumb-sep', 'aria-hidden': 'true' }, '›'),
      h('span', null, 'Rules')),
    h('div', { class: 'page-header' }, h('h1', null, 'Rules'),
      h('div', { class: 'page-actions' }, button('New rule', { kind: 'primary', onClick: () => open({}) }))),
    h('div', { class: 'list-filters' }, h('div', { class: 'searchbox rl-search' }, search, icon('search', 16)), showPick),
    h('div', { class: 'table-wrap rl-list' }, h('table', { class: 'tbl rl-tbl' },
      h('thead', null, h('tr', null, h('th', { class: 'rl-grip', scope: 'col' }),
        h('th', { class: 'rl-prio', scope: 'col', title: 'Rules are tried from 1 down. The first one that matches wins.' }, 'Priority ▲'),
        h('th', { class: 'rl-name', scope: 'col' }, 'Rule name'), h('th', { class: 'rl-app', scope: 'col' }, 'Applied to'), h('th', { scope: 'col' }, 'Conditions'),
        h('th', { class: 'rl-set', scope: 'col' }, 'Settings'), h('th', { class: 'rl-st', scope: 'col' }, 'Status'), h('th', { class: 'al-right rl-act', scope: 'col' }, 'Actions'))),
      tbody)),
    pager, suggEl);
  fill(tbody, h('tr', null, h('td', { colspan: 8 }, spinner())));
  await reload();

  // opened with ?new=1 (optionally from a bank line) or ?edit=<id>: open the drawer once and tidy the address
  const q = route().query;
  if (q.new || q.edit) {
    setQuery({});
    if (q.edit) {
      const r = rules.find((x) => x.id === q.edit);
      if (r) open({ rule: r }); else toast('That rule is not in this book.', { kind: 'error' });
    } else if (q.line) {
      try {
        const ln = await api.bget(`/rules/from-line/${encodeURIComponent(q.line)}`);
        const words = ln.payee_key || ln.description || '';
        open({ start: { name: `${ln.contact || startCase(words)} money ${ln.direction}`, direction: ln.direction, bank_account_id: q.account || ln.bank_account_id,
          conditions: [{ field: 'description', op: 'contains', value: words }], account_id: ln.account_id, contact: ln.contact, class: ln.class } });
      } catch (e) {
        fail(e);
        open({ start: { bank_account_id: q.account || null } });
      }
    } else {
      open({ start: { bank_account_id: q.account || null } });
    }
  }
}
