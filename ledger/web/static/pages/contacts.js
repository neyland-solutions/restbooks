// Payees and classes. Payees are the names on transactions: vendors (with the 1099 mark), customers, employees and
// others. Add one, or click one to change its name, email, 1099 mark or whether it is active. Classes: list and add.
//
//   #/contacts?kind=vendor&text=...      #/contacts?new=1 opens "Add vendor" (the Create flyout's link)

import { api } from '/static/api.js';
import { h, add, table, pageHeader, button, input, select, checkbox, field, formDrawer, load, href, link, setQuery, toast, badge, debounce } from '/static/ui.js';

export const title = 'Payees and classes';

const KINDS = [['vendor', 'Vendor'], ['customer', 'Customer'], ['employee', 'Employee'], ['other', 'Other']];
const kindName = (k) => (KINDS.find(([v]) => v === k) || [k, k])[1];

export async function render(el, ctx) {
  const q = ctx.query;
  const kind = select([['', 'All types'], ...KINDS], q.kind || '', { 'aria-label': 'Type' });
  const search = input({ type: 'search', placeholder: 'Find a payee', class: 'input toolbar-search', 'aria-label': 'Find a payee', value: q.text || '' });
  const showInactive = checkbox('Show inactive', q.inactive === '1', () => apply());
  const only1099 = checkbox('1099 vendors only', q.only1099 === '1', () => apply());
  const holder = h('div');
  const classHolder = h('div');
  const summary = h('div', { class: 'list-summary' });
  let classes = [];

  const grid = table({
    empty: 'No payees yet. Add the first one.',
    maxHeight: 'calc(100vh - 300px)',
    sort: { key: 'name', dir: 'asc' },
    onRowClick: (c) => editPayee(c),
    rowClass: (c) => (c.active ? null : 'inactive'),
    columns: [
      { key: 'name', label: 'Name', class: 'clip' },
      { key: 'kind', label: 'Type', value: (c) => kindName(c.kind) },
      { key: 'vendor_1099', label: '1099', value: (c) => (c.vendor_1099 ? 'Yes' : ''), render: (c) => (c.vendor_1099 ? badge('1099', 'info') : null) },
      { key: 'email', label: 'Email', class: 'clip' },
      { key: 'active', label: 'Status', value: (c) => (c.active ? 'Active' : 'Inactive'), render: (c) => (c.active ? 'Active' : badge('Inactive', 'neutral')) },
      { key: 'open', label: '', sortable: false, class: 'actions', render: (c) => link('Transactions', href('transactions', { contact: c.name }), { title: 'Transactions with this name' }) },
    ],
  });

  function apply() {
    setQuery({ kind: kind.value || null, text: search.value.trim() || null, inactive: showInactive.box.checked ? '1' : null, only1099: only1099.box.checked ? '1' : null });
    grid.setPredicate((c) => (!kind.value || c.kind === kind.value) && (showInactive.box.checked || c.active) && (!only1099.box.checked || c.vendor_1099));
    grid.setFilter(search.value);
    const shown = grid.visible();
    summary.replaceChildren(h('span', null, h('strong', null, String(shown.length)), shown.length === 1 ? ' payee' : ' payees'),
      h('span', null, h('strong', null, String(shown.filter((c) => c.vendor_1099).length)), ' marked 1099'));
  }

  function loadPayees() {
    return load(holder, () => api.bget('/contacts', { limit: 5000 }), (rows) => {
      grid.setRows(rows);
      holder.append(summary, grid.el);
      apply();
    });
  }

  function loadClasses() {
    return load(classHolder, () => api.bget('/classes'), (rows) => {
      classes = rows;
      classHolder.append(table({
        rows, empty: 'No classes yet.', maxHeight: 'calc(100vh - 300px)',
        rowClass: (k) => (k.active ? null : 'inactive'),
        columns: [
          { key: 'name', label: 'Class', sortable: false, value: (k) => (k.parent ? `${k.parent}:${k.name}` : k.name),
            render: (k) => (k.parent ? h('span', { style: { paddingLeft: '16px' } }, k.name) : k.name) },
          { key: 'active', label: 'Status', sortable: false, value: (k) => (k.active ? 'Active' : 'Inactive') },
        ],
      }).el);
    });
  }

  // "Add vendor" (vendor: true): name, email and the 1099 mark, as the Create flyout offers it. "New payee" adds
  // the type, for a customer, an employee or another name.
  function newPayee({ vendor = false } = {}) {
    const name = input({ maxlength: 200 });
    const type = select(KINDS, vendor ? 'vendor' : kind.value || 'vendor');
    const email = input({ type: 'email', maxlength: 200, placeholder: 'name@example.com' });
    const flag = checkbox('Track payments for 1099', false);
    const flagRow = h('div', { class: 'check-row' }, flag);
    const sync = () => { flagRow.hidden = type.value !== 'vendor'; if (flagRow.hidden) flag.box.checked = false; };
    type.addEventListener('change', sync);
    sync();
    formDrawer({
      title: vendor ? 'Add vendor' : 'New payee',
      body: h('div', null, field(vendor ? 'Vendor name' : 'Name', name, { required: true }),
        vendor ? null : field('Type', type, { required: true, hint: 'The type cannot be changed later.' }),
        field('Email', email), flagRow),
      collect: () => {
        if (!name.value.trim()) throw new Error('A payee needs a name.');
        return { name: name.value.trim(), kind: type.value, vendor_1099: flag.box.checked, email: email.value.trim() };
      },
      submit: (payload, dryRun) => api.bpost('/contacts', { ...payload, dry_run: dryRun }),
      preview: (answer, p) => h('div', null, 'Will add the ', kindName(p.kind).toLowerCase(), ' ', h('strong', null, p.name), p.vendor_1099 ? ', marked for a 1099' : '', '.'),
      onSaved: (answer, p) => { toast(`${p.name} added.`); loadPayees(); },
    });
  }

  function editPayee(c) {
    const name = input({ maxlength: 200, value: c.name });
    const email = input({ type: 'email', maxlength: 200, value: c.email || '' });
    const flag = checkbox('Track payments for 1099', c.vendor_1099);
    const active = checkbox('Active', c.active);
    formDrawer({
      title: c.name,
      subtitle: kindName(c.kind),
      body: h('div', null, field('Name', name, { required: true }),
        field('Email', email, { hint: c.email ? 'An email can be changed here, not removed.' : null }),
        c.kind === 'vendor' ? h('div', { class: 'check-row' }, flag) : null,
        h('div', { class: 'field-check' }, active, h('div', { class: 'field-hint' }, 'An inactive payee stays on its transactions and is no longer offered on new ones.'))),
      collect: () => {
        const changes = {};
        if (!name.value.trim()) throw new Error('A payee needs a name.');
        if (name.value.trim() !== c.name) changes.name = name.value.trim();
        if (email.value.trim() && email.value.trim() !== (c.email || '')) changes.email = email.value.trim();
        if (c.kind === 'vendor' && flag.box.checked !== c.vendor_1099) changes.vendor_1099 = flag.box.checked;
        if (active.box.checked !== c.active) changes.active = active.box.checked;
        if (!Object.keys(changes).length) throw new Error('Nothing was changed.');
        return changes;
      },
      submit: (changes, dryRun) => api.bpost(`/contacts/${c.id}`, { ...changes, dry_run: dryRun }),
      preview: (answer, changes) => h('div', null, `Will change on ${c.name}: `, Object.entries(changes).map(([k, v], i) => [i ? ', ' : '',
        h('strong', null, { name: 'name', email: 'email', vendor_1099: '1099 mark', active: 'status' }[k]), ' to ',
        typeof v === 'boolean' ? (k === 'active' ? (v ? 'active' : 'inactive') : (v ? 'yes' : 'no')) : v]), '.'),
      onSaved: () => { toast('Payee saved.'); loadPayees(); },
    });
  }

  function newClass() {
    const name = input({ maxlength: 200 });
    const parent = select([['', 'None (a top-level class)'], ...classes.filter((k) => !k.parent && k.active).map((k) => [k.id, k.name])], '');
    formDrawer({
      title: 'New class',
      body: h('div', null, field('Name', name, { required: true }), field('Under', parent, { hint: 'Choose a class to make this one a sub-class.' })),
      collect: () => {
        if (!name.value.trim()) throw new Error('A class needs a name.');
        return { name: name.value.trim(), parent: parent.value };
      },
      submit: (payload, dryRun) => api.bpost('/classes', { ...payload, dry_run: dryRun }),
      preview: (answer, p) => h('div', null, 'Will add the class ', h('strong', null, p.name), p.parent ? ` under ${parent.selectedOptions[0].textContent}` : '', '.'),
      onSaved: (answer, p) => { toast(`Class ${p.name} added.`); loadClasses(); },
    });
  }

  kind.addEventListener('change', apply);
  search.addEventListener('input', debounce(apply, 120));
  add(el,
    pageHeader({ title: 'Payees and classes', subtitle: ctx.book.name, actions: [
      button('New class', { icon: 'plus', onClick: newClass }), button('New payee', { kind: 'primary', icon: 'plus', onClick: () => newPayee() })] }),
    h('div', { class: 'two-col' },
      h('div', { class: 'card card-flush' }, h('div', { class: 'card-body' },
        h('div', { class: 'toolbar' }, h('label', { class: 'inline-field' }, h('span', null, 'Type'), kind), search, only1099, showInactive), holder)),
      h('div', { class: 'card card-flush' }, h('div', { class: 'card-head', style: { padding: '12px 14px' } }, h('h2', null, 'Classes')), h('div', { class: 'card-body' }, classHolder))));
  await Promise.all([loadPayees(), loadClasses()]);
  if (q.new) newPayee({ vendor: true });
}
