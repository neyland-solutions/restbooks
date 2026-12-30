// Manage users: the firm's staff, who may sign in to the hosted app, and their role. Firm-wide, not per client.
// Admins only: the shell hides the way in from everyone else, and the API refuses them (403).
//
//   #/users          the Users tab (GET /api/firm/staff, the staff_members tool)
//   Reset authenticator   POST /api/firm/staff/reset-mfa (a person only: no agent tool does it)
//   #/users?add=1    opens the Add user drawer (POST /api/firm/staff, the set_staff_signin tool)
//
// Each row's Action: Edit (the sign-in email), and in its menu Make admin / Make staff, Make inactive / Make active,
// Offer the Better view (POST /api/firm/staff/view, the set_staff_view tool), Reset sign-in and Reset authenticator. A changed email, a reset or making someone inactive ends their open sessions. Admins see and change
// users; staff work on every client but cannot. The firm always keeps one active admin (the server refuses otherwise).

import { api } from '/static/api.js';
import { h, add, table, button, icon, input, select, field, formDrawer, menu, load, plural, setQuery, toast, confirmDialog } from '/static/ui.js';
import { setBetterOffered } from '/static/app.js';

export const title = 'Manage users';

const post = (body, dryRun) => api.post('/api/firm/staff', { ...body, dry_run: dryRun });

const statusOf = (s) => (!s.active ? 'Inactive' : !s.email ? 'No email' : s.linked ? 'Active' : 'Invited');
const ROLE = { admin: 'Admin', staff: 'Staff' };
const roleHint = (r) => (r === 'admin' ? 'Works on every client, and sees and changes users' : 'Works on every client; cannot see or change users');
const statusHint = (s) => (!s.active ? 'Cannot sign in' : !s.email ? 'Cannot sign in until an email is set: use Edit' : s.linked ? 'Has signed in' : 'Has not signed in yet');

function addUser(hosted, everyone, onSaved) {
  const name = input({ placeholder: 'First and last name', autocomplete: 'off' });
  const email = input({ type: 'email', placeholder: 'name@example.com', autocomplete: 'off' });
  const role = select([['staff', 'Staff'], ['admin', 'Admin']], 'staff');
  const roleNote = h('div', { class: 'muted' }, roleHint('staff'));
  role.addEventListener('change', () => { roleNote.textContent = roleHint(role.value); });
  return formDrawer({
    title: 'Add user',
    subtitle: 'They can work on every client of the firm.',
    width: 460,
    body: [
      field('Name', name, { required: true, hint: 'Shown in the audit log beside everything they do.' }),
      field('Email', email, { required: true, hint: 'The address they sign in with: their Google account, or the mailbox their sign-in codes go to.' }),
      field('Role', h('div', null, role, roleNote)),
    ],
    saveLabel: 'Add user',
    collect() {
      if (!name.value.trim()) throw new Error('Enter their name.');
      if (!email.value.trim()) throw new Error('Enter the email they sign in with.');
      return { name: name.value.trim(), email: email.value.trim(), role: role.value };
    },
    oneStep: true,
    submit: post,
    onSaved: (r, p) => {
      const as = p.role === 'admin' ? ' as an admin' : '';
      toast(hosted
        ? `${p.name} added${as}. They sign in at this site as ${p.email.toLowerCase()}${everyone ? ' and set up an authenticator app the first time' : ''}. Nothing is emailed: send them the address.`
        : `${p.name} added${as}. They sign in to the hosted site as ${p.email.toLowerCase()}.`, { ms: 8000 });
      onSaved();
    },
  });
}

function editUser(s, onSaved) {
  const email = input({ type: 'email', value: s.email || '', autocomplete: 'off' });
  return formDrawer({
    title: 'Edit user',
    subtitle: s.name,
    width: 460,
    body: [
      field('Email', email, { required: true, hint: 'The address they sign in with. Changing it ends their open sessions, and their next sign-in links afresh.' }),
    ],
    collect() {
      const v = email.value.trim();
      if (!v) throw new Error('Enter the email they sign in with.');
      if (v.toLowerCase() === (s.email || '').toLowerCase()) throw new Error('That is the email they sign in with now.');
      return { name: s.name, email: v };
    },
    submit: post,
    preview: (r, p) => `${s.name} will sign in as ${p.email.toLowerCase()} from now on${s.sessions ? `. ${plural(s.sessions, 'open session')} will end` : ''}.`,
    onSaved: (r, p) => { toast(`${s.name} now signs in as ${p.email.toLowerCase()}.`); onSaved(); },
  });
}

async function setActive(s, on, onSaved) {
  const yes = await confirmDialog(on
    ? { title: `Make ${s.name} active?`, message: `${s.name} will be able to sign in again as ${s.email || '(no email)'}.`, confirmLabel: 'Make active' }
    : { title: `Make ${s.name} inactive?`, message: `${s.name} will not be able to sign in, and any open session ends now. What they did stays in the audit log. You can make them active again later.`,
      confirmLabel: 'Make inactive', danger: true });
  if (!yes) return;
  try {
    await post({ name: s.name, active: on }, false);
    toast(on ? `${s.name} is active.` : `${s.name} is inactive.`);
    onSaved();
  } catch (e) { toast(e.message, { kind: 'error' }); }
}

async function setRole(s, role, onSaved) {
  const yes = await confirmDialog(role === 'admin'
    ? { title: `Make ${s.name} an admin?`, message: `${s.name} will be able to see and change every user, including adding people and turning them off.`, confirmLabel: 'Make admin' }
    : { title: `Make ${s.name} staff?`, message: `${s.name} keeps working on every client but will no longer see or change users.`, confirmLabel: 'Make staff' });
  if (!yes) return;
  try {
    await post({ name: s.name, role }, false);
    toast(`${s.name} is ${role === 'admin' ? 'an admin' : 'staff'}.`);
    onSaved();
  } catch (e) { toast(e.message, { kind: 'error' }); }
}

async function offerBetter(s, on, onSaved) {
  try {
    await api.post('/api/firm/staff/view', { name: s.name, offered: on, dry_run: false });
    toast(on ? `${s.name} can now switch to the Better view, with the button at the bottom left${s.me ? '' : ' (after they reload)'}.` : `${s.name} works in the Familiar view.`);
    if (s.me) setBetterOffered(on);
    onSaved();
  } catch (e) { toast(e.message, { kind: 'error' }); }
}

async function resetLink(s, onSaved) {
  const yes = await confirmDialog({ title: `Reset ${s.name}'s sign-in?`,
    message: `Forgets the account linked at ${s.name}'s first sign-in and ends their open sessions. Their email stays ${s.email}. Use it when their Google account or sign-in account was made again.`,
    confirmLabel: 'Reset sign-in' });
  if (!yes) return;
  try {
    await post({ name: s.name, reset_link: true }, false);
    toast(`${s.name}'s sign-in was reset. Their next sign-in links afresh.`);
    onSaved();
  } catch (e) { toast(e.message, { kind: 'error' }); }
}

async function resetMfa(s, onSaved) {
  const yes = await confirmDialog({ title: `Reset ${s.name}'s authenticator?`,
    message: `For someone who lost their phone. Make sure it is really ${s.name} asking. Their open sessions and connected apps end, and two-step sign-in is off for them until they set it up again.`,
    confirmLabel: 'Reset authenticator', danger: true });
  if (!yes) return;
  try {
    await api.post('/api/firm/staff/reset-mfa', { name: s.name, dry_run: false });
    toast(`${s.name}'s authenticator was reset. They can set up a new one after they sign in.`);
    onSaved();
  } catch (e) { toast(e.message, { kind: 'error' }); }
}

export async function render(el, ctx) {
  const hosted = !!ctx.session.hosted;
  const everyone = hosted && ctx.session.two_step.policy === 'everyone';     // the firm asks for a code at every sign-in
  const holder = h('div');
  const count = h('div', { class: 'mu-count' });
  const search = input({ type: 'search', placeholder: 'Search...', 'aria-label': 'Search users' });
  let grid = null;
  let rows = [];

  // You cannot end your own session from here (hosted): the server refuses it too.
  const self = (s) => hosted && s.me;
  const more = (s, btn) => menu(btn, [
    s.role === 'admin'
      ? { label: 'Make staff', disabled: self(s), hint: self(s) ? 'This is you' : '', onClick: () => setRole(s, 'staff', draw) }
      : { label: 'Make admin', disabled: !s.active, hint: !s.active ? 'Inactive' : '', onClick: () => setRole(s, 'admin', draw) },
    s.active ? { label: 'Make inactive', disabled: self(s), hint: self(s) ? 'This is you' : '', onClick: () => setActive(s, false, draw) }
      : { label: 'Make active', onClick: () => setActive(s, true, draw) },
    s.better_offered ? { label: 'Stop offering the Better view', onClick: () => offerBetter(s, false, draw) }
      : { label: 'Offer the Better view', onClick: () => offerBetter(s, true, draw) },
    { label: 'Reset sign-in', disabled: !s.linked || self(s), hint: !s.linked ? 'Not signed in yet' : self(s) ? 'This is you' : '',
      onClick: () => resetLink(s, draw) },
    { label: 'Reset authenticator', disabled: !s.mfa || self(s), hint: !s.mfa ? 'Not set up yet' : self(s) ? 'This is you' : '',
      onClick: () => resetMfa(s, draw) },
  ], { align: 'right' });

  function showCount() {
    const n = grid ? grid.el.querySelectorAll('tbody tr:not(.empty-row)').length : 0;
    count.textContent = n ? `1 - ${n} of ${plural(n, 'item')}` : '0 - 0 of 0 items';
  }

  const draw = () => load(holder, () => api.get('/api/firm/staff'), (data) => {
    rows = data;
    grid = table({
      rows,
      rowKey: 'id',
      empty: [h('strong', null, 'No data'), h('div', null, 'Nothing to show')],
      sort: { key: 'name', dir: 'asc' },
      filter: (s, text) => s.name.toLowerCase().includes(text) || (s.email || '').toLowerCase().includes(text),
      rowClass: (s) => (s.active ? '' : 'inactive'),
      columns: [
        { key: 'name', label: 'Name', render: (s) => [s.name, s.me ? h('span', { class: 'muted' }, ' (you)') : null] },
        { key: 'email', label: 'Email', render: (s) => s.email || '--' },
        { key: 'status', label: 'Status', width: '14%', value: statusOf, render: (s) => h('span', { title: statusHint(s) }, statusOf(s)) },
        { key: 'mfa', label: 'Two-step sign-in', width: '14%', value: (s) => (s.mfa ? 'On' : 'Off'),
          render: (s) => h('span', { title: s.mfa ? 'Signs in with a code from their authenticator app, except on computers they had remembered' : everyone ? 'Sets up an authenticator app at the next sign-in' : 'They can turn it on from their account menu' }, s.mfa ? 'On' : 'Off') },
        { key: 'role', label: 'Role', width: '14%', value: (s) => ROLE[s.role] || s.role, render: (s) => h('span', { title: roleHint(s.role) }, ROLE[s.role] || s.role) },
        { key: 'action', label: 'Action', align: 'right', width: '160px', sortable: false, render: (s) => {
          const caret = h('button', { type: 'button', class: 'mu-caret', 'aria-haspopup': 'menu', 'aria-expanded': 'false', 'aria-label': `More for ${s.name}`,
            onClick: () => { if (caret.getAttribute('aria-expanded') !== 'true') more(s, caret); } }, icon('down', 14));
          const edit = h('button', { type: 'button', disabled: self(s), title: self(s) ? 'Another user can change your sign-in email' : null,
            onClick: () => editUser(s, draw) }, 'Edit');
          return h('span', { class: 'mu-split' }, edit, caret);
        } },
      ],
    });
    add(holder, grid.el);
    if (search.value) grid.setFilter(search.value);
    showCount();
  });

  const openAdd = () => addUser(hosted, everyone, draw);
  search.addEventListener('input', () => { if (grid) { grid.setFilter(search.value); showCount(); } });
  add(el,
    h('div', { class: 'mu' },
      h('h1', { class: 'mu-title' }, 'Manage users'),
      h('div', { class: 'bt-tabs mu-tabs', role: 'tablist' }, h('button', { type: 'button', role: 'tab', 'aria-selected': 'true' }, 'Users')),
      h('div', { class: 'mu-bar' },
        h('div', { class: 'searchbox mu-search' }, search, icon('search', 16)),
        h('span', { class: 'grow' }),
        button('Add user', { kind: 'primary', onClick: openAdd })),
      holder,
      h('div', { class: 'mu-foot' }, count)));
  await draw();
  if (ctx.query.add) { setQuery({ add: null }); openAdd(); }
}
