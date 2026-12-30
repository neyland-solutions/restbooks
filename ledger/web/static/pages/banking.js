// Bank transactions: the inbox of bank and card lines. Pick an account card, then work the For review tab: post a
// line to the books under a category, match it to an entry already there, or exclude it. Each row carries a small
// Match | Categorize switch; opening a row shows the same switch over a panel for that mode.
//
// Address: #/banking?account=<account id>&tab=review|done|excluded
//          &line=<bank line id> opens that line once the list is there (the entry drawer's Edit comes in this way);
//          &mode=match|cat with it says which way the panel opens.
// Find other matches is its own page: #/banking/match?account=<id>&line=<id> (pages/bankmatch.js).
// Rules live on their own page: this screen links to #/rules and #/rules?new=1&account=<id>&line=<bank line id>.
// Keys in the table: Up and Down move between lines, Enter opens a line, Esc closes it, Space ticks its box.
//
// Under Categorized, a line Banking added opens in the same editor, filled in from its entry: saving voids that
// entry and posts the corrected one in its place, and the line stays where it is. Undo sends it back to For review.
//
// Every write here is one the agent tools have (ledger/web/api/banking.py). Posting, matching, post-all and import
// run as a dry run first and show what would happen; the save is a second step.
// There is no attachment column: the ledger keeps no attachments yet.

import { api, ApiError } from '/static/api.js';
import { h, add, fill, icon, svg, button, badge, input, select, field, money, parseMoney, dollars, plural, leafName as leaf, fmtDate, href,
  setQuery, route, menu, formDrawer, confirmDialog, askText, toast, accountPicker, contactPicker, spinner, errorBox, load, debounce,
  today, addDays, downloadText } from '/static/ui.js';
import { showEntry, kindLabel } from '/static/entry.js';

export const title = 'Bank transactions';

const TABS = [['review', 'For review'], ['done', 'Categorized'], ['excluded', 'Excluded']];
const LEVELS = [99, 95, 90, 85, 80, 70];
const PER_PAGE = 50;
const HOW = { same: 'Same amount', part: 'One line of a combined entry', group: 'Bigger: needs other bank lines', group_part: 'Bigger line of a combined entry' };
const BY = { match: 'an entry in the books', rule: 'a rule', history: 'how it was coded before', agent: 'an agent', person: 'a person' };
const DATES = [['all', 'All dates'], ['this', 'This month'], ['last', 'Last month'], ['90', 'Last 90 days']];
const TYPES = [['all', 'All transactions'], ['recognized', 'Recognized'], ['in', 'Money in'], ['out', 'Money out']];

// ---------------------------------------------------------------- small helpers

const pct = (c) => `${Math.round((c || 0) * 100)}%`;
const say = (e) => toast((e && e.message) || String(e), { kind: 'error' });

function payeeOf(row) {
  const s = row.suggestion;
  if (s && s.contact) return s.contact;
  if (row.entry && row.entry.contact) return row.entry.contact;
  return h('span', { class: 'muted' }, (row.payee_key || '').toLowerCase().replace(/\b[a-z]/g, (ch) => ch.toUpperCase()));
}

// A small round status mark in front of a cell: ok (sure), info (a suggestion to check), warn (needs input).
function status(kind, title_) {
  const mark = { ok: 'M8 12.5l2.7 2.7L16 9.5', info: 'M12 11v5.5M12 7.6v.4', warn: 'M12 7v6.5M12 16.4v.4' }[kind];
  const el = svg('svg', { viewBox: '0 0 24 24', width: 18, height: 18, class: `bt-st bt-st-${kind}`, role: 'img', 'aria-label': { ok: 'Ready', info: 'Suggestion to check', warn: 'Needs input' }[kind] },
    svg('circle', { cx: 12, cy: 12, r: 9.5 }), svg('path', { d: mark }));
  if (title_) el.append(svg('title', null, title_));
  return el;
}

function bubble(size = 16) {
  return svg('svg', { viewBox: '0 0 24 24', width: size, height: size, class: 'icon', 'aria-hidden': 'true' },
    svg('path', { d: 'M5 5h14a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1h-7l-4.5 3.5V16H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1z' }));
}

function why(s) {
  if (!s) return 'No suggestion yet';
  return `${s.reason || 'Suggested'}${s.confidence === null || s.confidence === undefined ? '' : ` (${pct(s.confidence)} sure, from ${BY[s.by] || s.by})`}`;
}

// What a card or the big account name shows: a card's balances are what is owed, shown as negative.
const shown = (t, cents) => (t.type === 'Credit Card' ? -cents : cents);
const cardName = (t) => `${t.number ? `${t.number} ` : ''}${leaf(t.name)}`;

function dateWindow(key) {
  const now = today();
  if (key === 'this') return { start: `${now.slice(0, 8)}01`, end: undefined };
  if (key === 'last') { const end = addDays(`${now.slice(0, 8)}01`, -1); return { start: `${end.slice(0, 8)}01`, end }; }
  if (key === '90') return { start: addDays(now, -90), end: undefined };
  return { start: undefined, end: undefined };
}

function entryLink(entry, label) {
  return h('a', { href: '#', onClick: (e) => { e.preventDefault(); e.stopPropagation(); showEntry(entry.id); } }, label || `#${entry.number}`);
}

// The entry a decided line points at was voided afterwards (from the entry itself, not by Undo here).
function voidMark() {
  const el = badge('Entry is void', 'danger');
  el.title = 'This line still points at an entry that has since been voided, so it is not in the books.';
  return el;
}

function entryName(entry) {
  return `${kindLabel(entry.kind)} #${entry.number}`;
}

// Count what a post or accept answer did: entries posted, bank lines matched.
function tally(list) {
  return { posted: list.filter((x) => x.posted).length, matched: list.filter((x) => x.matched).reduce((n, x) => n + (x.lines || 1), 0) };
}

function tallyText({ posted, matched }) {
  const parts = [];
  if (posted) parts.push(`${plural(posted, 'line')} added to the books`);
  if (matched) parts.push(`${plural(matched, 'line')} matched to entries already there`);
  return parts.join(', ') || 'Nothing to do';
}

// The two-step save used inside an open line: the first press runs the dry run and shows what would happen, the
// second saves. Any edit goes back to the first step.
export function twoStep({ reviewLabel = 'Review', saveLabel, collect, submit, preview, onSaved }) {
  let reviewed = null;
  let busy = false;
  const note = h('div', { class: 'form-note', role: 'alert' });
  const main = button(reviewLabel, { kind: 'primary', onClick: () => act() });
  const label = (text) => { main.querySelector('span').textContent = text; };
  function show(kind, content) {
    note.className = `form-note${kind ? ` form-note-${kind}` : ''}`;
    fill(note, content ? [h('div', { class: 'form-note-title' }, kind === 'error' ? 'Not saved' : 'Checked. Nothing is saved yet.'), h('div', null, content)] : null);
  }
  function reset() {
    if (busy) return;
    reviewed = null;
    label(reviewLabel);
    show('', null);
  }
  async function act() {
    if (busy) return;
    busy = true;
    main.disabled = true;
    try {
      if (!reviewed) {
        const payload = collect();
        const answer = await submit(payload, true);
        reviewed = payload;
        show('ok', preview(answer.would_return, payload));
        label(typeof saveLabel === 'function' ? saveLabel() : saveLabel);
      } else {
        const answer = await submit(reviewed, false);
        onSaved(answer.result, reviewed);
      }
    } catch (e) {
      reviewed = null;
      label(reviewLabel);
      show('error', (e && e.message) || String(e));
    } finally {
      main.disabled = false;
      // while still busy: a typed field's 'change' fires as focus leaves it (a review started with Enter), and is not an edit
      if (reviewed && document.contains(main)) main.focus();
      busy = false;
    }
  }
  return { main, note, reset, act };
}

// ---------------------------------------------------------------- upload

async function sendFile(fields, dryRun) {
  const form = new FormData();
  for (const [k, v] of Object.entries(fields)) {
    if (v !== '' && v !== null && v !== undefined) form.append(k, v);
  }
  form.append('dry_run', dryRun ? 'true' : 'false');
  let res;
  try {   // to this machine only: the same local server the page came from
    res = await fetch(api.bpath('/bank/import'), { method: 'POST', headers: { 'X-Ledger-Token': api.session().token }, body: form, credentials: 'same-origin' });
  } catch (e) {
    throw new ApiError('The Ledger server did not answer. Is it still running?', 0);
  }
  const data = await res.json().catch(() => null);
  if (!res.ok) throw new ApiError((data && data.error) || `The server answered ${res.status}.`, res.status);
  return data;
}

function openUpload(lists, accountId, onSaved) {
  const money$ = lists.accounts.filter((a) => a.type === 'Bank' || a.type === 'Credit Card');
  if (!money$.length) { toast('Add a Bank or Credit Card account to the chart first.', { kind: 'error' }); return; }
  const file = h('input', { type: 'file', class: 'input bank-file', accept: '.csv,.ofx,.qfx,.qbo,.txt' });
  const account = select([['', 'Choose an account'], ...money$.map((a) => [a.id, `${a.number ? `${a.number} ` : ''}${a.name}`])], accountId || '');
  const format = select([['', 'Work it out from the file'], ['csv', 'CSV'], ['ofx', 'OFX or QFX']], '');
  const sign = select([['auto', 'Work it out'], ['as_is', 'As the file has them (money out is negative)'], ['flip', 'Flipped (money out is positive)']], 'auto');
  const opening = input({ placeholder: '0.00', class: 'input al-right', inputmode: 'decimal' });
  const closing = input({ placeholder: '0.00', class: 'input al-right', inputmode: 'decimal' });
  const picked = () => money$.find((a) => String(a.id) === account.value);
  const hint = h('div', { class: 'field-hint' });
  const setHint = () => { hint.textContent = picked() && picked().type === 'Credit Card' ? 'For a card, the balances are what is owed.' : 'From the statement the file covers.'; };
  account.addEventListener('change', setHint);
  setHint();

  formDrawer({
    title: 'Upload transactions',
    subtitle: 'A CSV, OFX or QFX file downloaded from the bank or card site. The file stays on this PC.',
    width: 520,
    body: [
      field('File', file, { required: true }),
      field('Bank or card account', account, { required: true }),
      h('div', { class: 'field-row' }, field('Statement opening balance', opening), field('Statement closing balance', closing)),
      hint,
      h('div', { class: 'bank-gap' }),
      h('div', { class: 'field-row' }, field('File type', format), field('Amount signs', sign)),
    ],
    saveLabel: 'Import',
    collect() {
      if (!file.files.length) throw new Error('Choose a file.');
      if (!account.value) throw new Error('Choose the bank or card account the file is for.');
      const o = opening.value.trim();
      const c = closing.value.trim();
      for (const [label, v] of [['opening', o], ['closing', c]]) {
        if (v && parseMoney(v) === null) throw new Error(`The ${label} balance is not an amount.`);
      }
      const isOfx = format.value === 'ofx' || (!format.value && /\.(ofx|qfx|qbo)$/i.test(file.files[0].name));
      if (c && !o) throw new Error('Give the opening balance too, or leave both empty.');
      if (o && !c && !isOfx) throw new Error('Give the closing balance too, or leave both empty.');
      const plain = (v) => (v ? dollars(parseMoney(v)) : '');
      return { file: file.files[0], account: account.value, format: format.value, sign: sign.value, opening: plain(o), closing: plain(c) };
    },
    submit: (payload, dryRun) => sendFile(payload, dryRun),
    preview(answer, p) {
      const r = answer.would_return;
      const s = r.suggested || {};
      const sure = (s.match || 0) + (s.rule || 0) + (s.history || 0) + (s.agent || 0) + (s.person || 0);
      return h('ul', { class: 'change-list' },
        h('li', null, h('strong', null, plural(r.added, 'new line')), ` for ${r.account}, ${fmtDate(r.period[0])} to ${fmtDate(r.period[1])}, net ${money(r.net_cents)}.`),
        r.already_imported ? h('li', null, `${plural(r.already_imported, 'line')} already imported will be skipped.`) : null,
        h('li', null, p.opening ? 'The lines tie to the statement balances.' : 'No statement balances given, so the lines are not checked against the statement.'),
        r.sign_flipped ? h('li', null, 'The file shows money out as positive, so the amounts are flipped.') : null,
        r.added ? h('li', null, `${sure} of ${r.added} come with a suggestion.`) : null);
    },
    onSaved(answer, p) {
      const r = answer.result;
      toast(r.added ? `${plural(r.added, 'line')} imported for ${r.account}.` : 'Every line in that file was already imported.', { kind: r.added ? 'ok' : 'info' });
      onSaved(p.account);
    },
  });
}

// ---------------------------------------------------------------- the open line: categorize, or find a match

// seed: what the fields start with, in place of the line's suggestion: {account_id | splits, contact_id, class_id,
// memo}. A line already in the books is opened with how its entry has it now.
function categorizeForm(row, lists, changed, seed, { split = false } = {}) {
  const s = seed || (row.suggestion && row.suggestion.kind === 'post' ? row.suggestion : null);
  const total = Math.abs(row.amount_cents);
  // "+ Add new" in the pickers: money out is most often an expense paid to a vendor, money in income from a customer
  const out = row.amount_cents < 0;
  const newCategory = { type: out ? 'Expense' : 'Income' };
  const category = accountPicker({ accounts: lists.accounts, value: s && !s.splits ? s.account_id : null, placeholder: 'Select category', allowAdd: newCategory });
  const contact = contactPicker({ contacts: lists.contacts, value: s ? s.contact_id || null : null, placeholder: 'Select payee', allowAdd: { kind: out ? 'vendor' : 'customer' } });
  contact.input.setAttribute('aria-label', 'Payee');
  const cls = select([['', 'None'], ...lists.classes.map((x) => [x.id, x.name])], s ? s.class_id || '' : '', { 'aria-label': 'Class' });
  const memo = input({ value: (s && s.memo) || '', placeholder: row.description, maxlength: 200 });
  const splitRows = [];
  const splitBody = h('div', { class: 'bank-split-rows' });
  const splitNote = h('div', { class: 'bank-split-note' });
  const splitBox = h('div', { class: 'bank-split', hidden: true },
    h('div', { class: 'bank-split-head' }, h('span', null, 'Category'), h('span', null, 'Amount'), h('span', null, lists.classes.length ? 'Class' : ''), h('span', null, 'Memo'), h('span')),
    splitBody,
    h('div', { class: 'bank-split-foot' }, button('Add a line', { kind: 'link', icon: 'plus', onClick: () => { addSplit(); changed(); } }), splitNote));
  const single = field('Category', category.el, { required: true });
  const toggle = h('button', { class: 'link-btn', type: 'button', onClick: () => setSplit(splitBox.hidden) }, h('span', null, '+ Add a split'));
  const meta = h('div', { class: 'bt-meta' }, toggle);

  function left() {
    return total - splitRows.reduce((n, r) => n + (parseMoney(r.amount.value) || 0), 0);
  }
  function note() {
    const rest = left();
    splitNote.textContent = rest === 0 ? `Adds up to ${money(total)}.` : `${money(Math.abs(rest))} ${rest > 0 ? 'left to split' : 'over'} of ${money(total)}.`;
    splitNote.className = `bank-split-note ${rest === 0 ? 'ok' : 'off'}`;
  }
  function addSplit(seed = {}) {
    const r = {
      account: accountPicker({ accounts: lists.accounts, value: seed.account_id || null, placeholder: 'Category', allowAdd: newCategory }),
      amount: input({ class: 'input al-right', inputmode: 'decimal', value: seed.amount_cents ? dollars(seed.amount_cents) : '', 'aria-label': 'Amount' }),
      cls: select([['', 'None'], ...lists.classes.map((x) => [x.id, x.name])], seed.class_id || '', { 'aria-label': 'Class' }),
      memo: input({ value: seed.memo || '', 'aria-label': 'Memo' }),
    };
    r.el = h('div', { class: 'bank-split-row' }, r.account.el, r.amount, lists.classes.length ? r.cls : h('span'), r.memo,
      h('button', { class: 'icon-btn', type: 'button', title: 'Remove this line', 'aria-label': 'Remove this line', onClick: () => {
        if (splitRows.length <= 2) return;
        splitRows.splice(splitRows.indexOf(r), 1);
        r.el.remove();
        note();
        changed();
      } }, icon('x', 15)));
    r.amount.addEventListener('focus', () => { if (!r.amount.value.trim() && left() > 0) { r.amount.value = dollars(left()); note(); } });
    r.amount.addEventListener('input', note);
    splitRows.push(r);
    splitBody.append(r.el);
    note();
  }
  function setSplit(on) {
    splitBox.hidden = !on;
    single.hidden = on;
    toggle.querySelector('span').textContent = on ? 'Remove split' : '+ Add a split';
    if (on && !splitRows.length) {
      addSplit({ account_id: category.value });
      addSplit();
    }
    changed();
  }
  if (s && s.splits) {
    s.splits.forEach((sp) => addSplit(sp));
    splitBox.hidden = false;
    single.hidden = true;
    toggle.querySelector('span').textContent = 'Remove split';
  } else if (split) {
    setSplit(true);
  }

  const el = h('div', { class: 'bank-form' },
    h('div', { class: 'bank-form-grid' }, field(out ? 'To (payee)' : 'From (payee)', contact.el), single, lists.classes.length ? field('Class', cls) : null, field('Memo', memo)),
    splitBox, meta);

  return {
    el,
    meta,
    focus: () => (splitBox.hidden ? category.focus() : splitRows[0].account.focus()),
    focusMemo: () => { memo.focus(); memo.select(); },
    collect() {
      const item = { line_id: row.id, contact: contact.value || undefined, memo: memo.value.trim() || undefined };
      if (splitBox.hidden) {
        if (!category.value) throw new Error('Choose a category.');
        return { ...item, account: category.value, class: cls.value || undefined };
      }
      const parts = splitRows.filter((r) => r.account.value || r.amount.value.trim());
      if (parts.length < 2) throw new Error('A split needs two lines or more.');
      for (const r of parts) {
        if (!r.account.value) throw new Error('Every split line needs a category.');
        const c = parseMoney(r.amount.value);
        if (c === null || c <= 0) throw new Error('Every split line needs an amount above zero.');
      }
      if (left() !== 0) throw new Error(`The split lines must add up to ${money(total)}.`);
      return { ...item, splits: parts.map((r) => ({ account: r.account.value, amount: dollars(parseMoney(r.amount.value)),
        class: r.cls.value || undefined, memo: r.memo.value.trim() || undefined })) };
    },
    describe(item) {
      const name = (id) => (lists.accounts.find((a) => String(a.id) === String(id)) || {}).name || 'the chosen category';
      return item.splits ? item.splits.map((sp) => `${name(sp.account)} ${money(parseMoney(sp.amount))}`).join(', ') : name(item.account);
    },
  };
}

// Match mode of an open line: the entries in the books it could be (same amount, or a group of bank lines that add up
// to one entry), as radio rows. With none, a line that says so and a link to Find other matches.
function matchForm(row, changed, matchHref, onState) {
  const holder = h('div', { class: 'bank-cands' });
  const state = { data: null, picked: null, withIds: new Set() };
  const group = row.suggestion && row.suggestion.group ? row.suggestion.group.map(String) : [];

  function pick(c) {
    state.picked = c;
    state.withIds = new Set(c && c.suggested && c.how.startsWith('group') ? group.filter((id) => id !== String(row.id)) : []);
    draw();
    changed();
  }

  function groupBox(c) {
    const need = Math.abs(c.needs_cents);
    const sum = () => Math.abs(row.amount_cents) + state.data.open_lines.filter((o) => state.withIds.has(String(o.id))).reduce((n, o) => n + Math.abs(o.amount_cents), 0);
    const total = h('div', { class: 'bank-split-note' });
    const tell = () => {
      const got = sum();
      total.textContent = got === need ? `Adds up to ${money(need)}.` : `${money(got)} picked of ${money(need)}: ${money(Math.abs(need - got))} ${got < need ? 'to go' : 'over'}.`;
      total.className = `bank-split-note ${got === need ? 'ok' : 'off'}`;
    };
    const rows = state.data.open_lines.map((o) => {
      const box = h('input', { type: 'checkbox', checked: state.withIds.has(String(o.id)), onChange: () => {
        if (box.checked) state.withIds.add(String(o.id)); else state.withIds.delete(String(o.id));
        tell();
        changed();
      } });
      return h('label', { class: 'bank-group-line' }, box, h('span', null, fmtDate(o.txn_date)), h('span', { class: 'grow' }, o.description), h('span', { class: 'money' }, money(Math.abs(o.amount_cents))));
    });
    tell();
    return h('div', { class: 'bank-group' },
      h('div', { class: 'bank-group-title' }, `That entry is ${money(need)}. Tick the other bank lines that make it up together with this one (${money(Math.abs(row.amount_cents))}).`),
      rows.length ? rows : h('div', { class: 'muted' }, 'No other open lines on this account are close enough in date.'), total);
  }

  function draw() {
    const d = state.data;
    onState(d.candidates.length > 0);
    if (!d.candidates.length) {
      fill(holder, h('div', { class: 'bt-meta' }, 'There is no match suggestion for this transaction. ', h('a', { class: 'strong', href: matchHref }, 'Find match')));
      return;
    }
    fill(holder, h('div', { class: 'small muted bt-found-title' }, 'Matching records found in the books'),
      h('div', { class: 'bank-cand-list', role: 'radiogroup', 'aria-label': 'Records in the books' }, d.candidates.map((c) => {
        const on = state.picked && state.picked.ledger_line_id === c.ledger_line_id;
        const radio = h('input', { type: 'radio', name: `cand-${row.id}`, checked: on, onChange: () => pick(c) });
        return [h('label', { class: `bank-cand${on ? ' on' : ''}` }, radio,
          h('span', null, h('a', { class: 'strong', href: '#', onClick: (e) => { e.preventDefault(); showEntry(c.entry_id); } }, `${kindLabel(c.kind)} #${c.entry_number}`),
            c.doc_number ? h('span', { class: 'muted' }, ` no. ${c.doc_number}`) : null),
          h('span', null, fmtDate(c.txn_date)),
          h('span', { class: 'grow bank-ellipsis' }, [c.contact, c.memo || c.description, c.how.endsWith('part') ? leaf(c.account) : null].filter(Boolean).join(' / ')),
          c.how === 'same' ? null : h('span', null, badge(HOW[c.how], c.how === 'part' ? 'info' : 'warn')),
          h('span', { class: 'money strong' }, money(Math.abs(c.needs_cents)))),
        on && c.how.startsWith('group') ? groupBox(c) : null];
      })),
      h('div', { class: 'bt-meta' }, h('a', { class: 'strong', href: matchHref }, 'Find other matches')));
  }

  function fetchList() {
    return load(holder, () => api.bget(`/bank/lines/${row.id}/candidates`, { date: row.txn_date }), (data) => {
      state.data = data;
      state.picked = data.candidates.find((c) => c.suggested) || (data.candidates.length === 1 && data.candidates[0].how === 'same' ? data.candidates[0] : null);
      if (state.picked) state.withIds = new Set(state.picked.how.startsWith('group') ? group.filter((id) => id !== String(row.id)) : []);
      draw();
    });
  }

  let loaded = false;
  return {
    el: h('div', { class: 'bank-form' }, holder),
    show() { if (!loaded) { loaded = true; fetchList(); } },
    focus: () => { const r = holder.querySelector('input[type=radio]:checked') || holder.querySelector('input[type=radio]') || holder.querySelector('a'); if (r) r.focus(); },
    collect() {
      const c = state.picked;
      if (!c) throw new Error('Choose the record this line matches.');
      const body = { ledger_line_id: c.ledger_line_id, with_line_ids: [...state.withIds] };
      if (c.how.startsWith('group')) {
        const got = Math.abs(row.amount_cents) + state.data.open_lines.filter((o) => state.withIds.has(String(o.id))).reduce((n, o) => n + Math.abs(o.amount_cents), 0);
        if (got !== Math.abs(c.needs_cents)) throw new Error(`The bank lines picked must add up to ${money(Math.abs(c.needs_cents))}.`);
      } else {
        body.with_line_ids = [];
      }
      return body;
    },
  };
}

// ---------------------------------------------------------------- the page

export async function render(el, ctx) {
  const [accounts, contacts, classes] = await Promise.all([api.accounts(), api.bget('/contacts', { limit: 5000 }), api.bget('/classes')]);
  // every payee: the picker offers the active ones, and still shows an inactive one an entry already has
  const lists = { accounts, contacts, classes: classes.filter((x) => x.active !== false) };

  const st = {
    tiles: [],
    account: ctx.query.account || null,
    tab: TABS.some(([k]) => k === ctx.query.tab) ? ctx.query.tab : 'review',
    rows: [],
    more: false,
    serverText: false,      // the list is longer than one fetch: the search then also runs on the server
    openId: null,
    selected: new Set(),
    modes: new Map(),       // bank line id -> 'match' | 'cat', where the row's switch was pressed
    splitOpen: null,        // a line to open with its split lines showing (the row menu's Split)
    text: '',
    dates: 'all',
    type: 'all',
    page: 0,
    dateAsc: false,
    seq: 0,
  };
  let alive = true;

  const pickEl = h('div', { class: 'bt-pick-holder' });
  const cardsEl = h('div', { class: 'bt-cards' });
  const tabsEl = h('div', { class: 'bt-seg', role: 'tablist', 'aria-label': 'Lines' });
  const registerEl = h('div', { class: 'bt-tab-right' });
  const search = input({ type: 'search', placeholder: 'Search', class: 'input', 'aria-label': 'Search lines' });
  const datesSel = select(DATES, st.dates, { 'aria-label': 'Dates', class: 'input bt-filter' });
  const typeSel = h('select', { class: 'input bt-filter', 'aria-label': 'Kind of transaction' });
  const pagerEl = h('span', { class: 'bt-pager' });
  const batchEl = h('div');
  const listEl = h('div', { class: 'bank-list' });
  const filtersEl = h('div', { class: 'bt-filters no-print' },
    h('div', { class: 'searchbox' }, search, icon('search', 16)), datesSel, typeSel, h('span', { class: 'grow' }), pagerEl,
    h('button', { class: 'icon-btn', type: 'button', 'aria-label': 'Print', title: 'Print this list', onClick: () => window.print() }, icon('print')),
    h('button', { class: 'icon-btn', type: 'button', 'aria-label': 'Export', title: 'Export this list as a CSV file', onClick: () => exportCsv() }, icon('export')));
  const cardEl = h('div', { class: 'bt-tablecard' }, filtersEl, batchEl, listEl);
  const main = h('div');

  const tile = () => st.tiles.find((t) => String(t.id) === String(st.account)) || null;
  const keepAddress = () => setQuery({ ...route().query, account: st.account || undefined, tab: st.tab === 'review' ? undefined : st.tab, line: undefined, mode: undefined });
  const matchHref = (row) => href('banking/match', { account: st.account, line: row.id });
  const ruleHref = (row) => href('rules', { new: 1, account: st.account, line: row.id });
  const modeOf = (row) => st.modes.get(row.id) || (row.suggestion && row.suggestion.kind === 'match' ? 'match' : 'cat');

  // ---- what is on show: the fetched lines, narrowed by the search box and the type filter, in date order, one page

  function hay(row) {
    const s = row.suggestion || {};
    const e = row.entry || {};
    return [row.description, row.payee_key, row.check_number, fmtDate(row.txn_date), money(Math.abs(row.amount_cents)), dollars(Math.abs(row.amount_cents)),
      s.account, s.contact, s.class, s.memo, e.category, e.contact, e.memo, row.exclude_reason].filter(Boolean).join(' ').toLowerCase();
  }

  function visible() {
    const words = st.text.toLowerCase().split(/\s+/).filter(Boolean);
    const rows = st.rows.filter((r) => (st.type === 'in' ? r.amount_cents > 0 : st.type === 'out' ? r.amount_cents < 0 : st.type === 'recognized' ? !!r.suggestion || r.status !== 'new' : true)
      && (!words.length || words.every((w) => hay(r).includes(w))));
    return st.dateAsc ? rows.slice().reverse() : rows;
  }

  function pageRows() {
    const all = visible();
    const pages = Math.max(1, Math.ceil(all.length / PER_PAGE));
    st.page = Math.min(st.page, pages - 1);
    return { all, pages, rows: all.slice(st.page * PER_PAGE, (st.page + 1) * PER_PAGE) };
  }

  // ---- account name, cards, tabs

  function drawCards() {
    const t = tile();
    const pick = h('button', { class: 'bt-pick', type: 'button', 'aria-haspopup': 'menu', 'aria-expanded': 'false', title: 'Choose an account',
      onClick: () => { if (pick.getAttribute('aria-expanded') !== 'true') menu(pick, st.tiles.map((x) => ({ label: cardName(x), hint: x.open ? `${x.open} to review` : x.type === 'Bank' ? 'Bank' : 'Card', active: x === t, onClick: () => chooseAccount(x.id) }))); } },
      h('span', { class: 'bt-pick-ico' }, icon(t && t.type === 'Credit Card' ? 'card' : 'bank', 20)), h('span', { class: 'bt-pick-name' }, t ? cardName(t) : ''), icon('down', 20));
    fill(pickEl, pick);
    fill(cardsEl, st.tiles.map((x) => {
      const on = String(x.id) === String(st.account);
      return h('button', { type: 'button', class: `bt-card${on ? ' selected' : ''}`, 'aria-pressed': String(on), title: x.name, onClick: () => chooseAccount(x.id) },
        h('div', { class: 'bt-card-top' }, h('span', { class: 'bt-card-name' }, cardName(x)),
          x.open ? h('span', { class: 'bt-bubble', title: `${x.open} to review` }, String(x.open)) : x.feed ? status('ok', 'Nothing to review') : null),
        h('div', { class: 'bt-card-bank', title: x.bank_balance_date ? `The bank's own figure as of ${fmtDate(x.bank_balance_date)}, from ${x.bank_balance_from === 'file' ? 'the bank file' : 'the last reconciliation'}` : 'The bank has not given a balance yet' },
          'Bank: ', x.bank_balance_cents === null ? '--' : money(shown(x, x.bank_balance_cents))),
        h('div', { class: 'bt-card-books' }, h('span', null, `In books: ${money(shown(x, x.book_balance_cents))}`),
          h('small', null, x.latest ? `File through ${x.latest.slice(5, 7)}/${x.latest.slice(8, 10)}` : 'No bank data')));
    }));
  }

  function drawTabs() {
    const t = tile() || {};
    const counts = { review: t.open, done: t.done, excluded: t.excluded };
    fill(tabsEl, TABS.map(([key, label]) => h('button', { type: 'button', role: 'tab', 'aria-selected': String(st.tab === key), onClick: () => chooseTab(key) },
      `${label} (${counts[key] ?? 0})`)));
    fill(registerEl, st.account ? h('a', { href: href('register', { account: st.account }) }, t.type === 'Credit Card' ? 'Go to credit card register' : 'Go to bank register') : null);
  }

  function drawFilters(all, pages) {
    const n = all.length;
    fill(typeSel, TYPES.map(([k, label]) => h('option', { value: k, selected: st.type === k }, k === st.type ? `${label} (${n})` : label)));
    const from = n ? st.page * PER_PAGE + 1 : 0;
    const to = Math.min(n, (st.page + 1) * PER_PAGE);
    const turn = (by) => { st.page += by; st.openId = null; drawRows(); };
    fill(pagerEl, h('span', null, `${n ? `${from}-${to}` : '0'} of ${n}`),
      h('button', { class: 'icon-btn', type: 'button', 'aria-label': 'Previous page', disabled: st.page === 0, onClick: () => turn(-1) }, icon('left', 16)),
      'Page ', h('span', { class: 'bt-pg' }, String(st.page + 1)), ` of ${pages}`,
      h('button', { class: 'icon-btn', type: 'button', 'aria-label': 'Next page', disabled: st.page >= pages - 1, onClick: () => turn(1) }, icon('right', 16)));
  }

  function drawBatch(all) {
    const picked = all.filter((r) => st.selected.has(String(r.id)));
    fill(batchEl, st.tab === 'review' && picked.length ? h('div', { class: 'bt-batch', role: 'region', 'aria-label': 'Selected lines' },
      h('b', null, `${picked.length} selected`),
      button('Post selected', { kind: 'primary', small: true, onClick: () => acceptSelected().catch(say) }),
      button('Exclude', { small: true, onClick: () => excludeSelected().catch(say) }),
      h('button', { class: 'link-btn', type: 'button', onClick: () => { st.selected.clear(); drawRows(); } }, 'Clear'),
      h('span', { class: 'grow' }), h('span', { class: 'muted small' }, 'Lines without a category stay in the list.')) : null);
  }

  // ---- data

  async function loadTiles() {
    st.tiles = await api.bget('/bank/accounts');
    if (!tile()) st.account = st.tiles.length ? (st.tiles.find((t) => t.open) || st.tiles.find((t) => t.feed) || st.tiles[0]).id : null;
  }

  async function loadRows() {
    const mine = ++st.seq;
    if (!st.account) { st.rows = []; return; }
    const data = await api.bget('/bank/lines', { tab: st.tab, account: st.account, text: st.serverText ? st.text : '', ...dateWindow(st.dates) });
    if (mine !== st.seq) return;
    st.rows = data.lines;
    st.more = data.more;
    if (data.more && !st.serverText) st.serverText = true;
    const ids = new Set(st.rows.map((r) => String(r.id)));
    st.selected = new Set([...st.selected].filter((id) => ids.has(id)));
    if (!ids.has(String(st.openId))) st.openId = null;
  }

  // Fetch again after a write (or a change of account, tab or dates) and redraw, keeping the keyboard's place.
  async function refresh({ tiles = true, focusIndex = null } = {}) {
    try {
      if (tiles) await loadTiles();
      await loadRows();
    } catch (e) {
      if (alive) fill(main.contains(cardEl) ? listEl : main, errorBox(e, () => refresh()));
      return;
    }
    if (!alive) return;
    drawAll();
    if (focusIndex !== null) {
      const trs = listEl.querySelectorAll('tr.bank-row');
      const target = trs[Math.min(focusIndex, trs.length - 1)];
      if (target) target.focus();
    }
  }

  function drawAll() {
    if (!st.tiles.length) {
      fill(main, h('div', { class: 'bt-stub' }, h('p', null, 'This client has no bank or card accounts yet.'),
        h('a', { class: 'btn', href: href('accounts') }, 'Go to Chart of accounts')));
      return;
    }
    if (!main.contains(cardEl)) fill(main, pickEl, cardsEl, h('div', { class: 'bt-tabrow no-print' }, tabsEl, registerEl), cardEl);
    drawCards();
    drawTabs();
    drawRows();
  }

  function chooseAccount(id) {
    if (String(id) === String(st.account)) return;
    st.account = id;
    st.openId = null;
    st.page = 0;
    st.serverText = false;
    st.selected.clear();
    keepAddress();
    drawCards();
    drawTabs();
    fill(listEl, spinner());
    refresh({ tiles: false });
  }

  function chooseTab(key) {
    if (key === st.tab) return;
    st.tab = key;
    st.openId = null;
    st.page = 0;
    st.serverText = false;
    st.selected.clear();
    keepAddress();
    drawTabs();
    fill(listEl, spinner());
    refresh({ tiles: false });
  }

  // ---- writes

  const indexOf = (row) => [...listEl.querySelectorAll('tr.bank-row')].findIndex((tr) => tr.dataset.id === String(row.id));
  const done = (message, row) => { toast(message); st.openId = null; const at = row ? Math.max(indexOf(row), 0) : null; return refresh({ focusIndex: at }); };

  async function quickAccept(row) {
    const s = row.suggestion;
    const items = [{ line_id: row.id }];
    const check = (await api.bpost('/bank/post', { items, dry_run: true })).would_return[0];
    const amount = money(Math.abs(row.amount_cents));
    const message = check.matched
      ? `${row.description}, ${amount}, is matched to entry #${check.entry_number} already in the books${check.lines > 1 ? `, together with ${plural(check.lines - 1, 'other bank line')}` : ''}. Nothing new is posted.`
      : `${row.description}, ${amount}, is posted as entry #${check.entry_number} under ${s.splits ? 'the suggested split' : s.account}${s.contact ? `, payee ${s.contact}` : ''}.`;
    if (!await confirmDialog({ title: check.matched ? 'Match this line?' : 'Post this line?', message, confirmLabel: check.matched ? 'Match' : 'Post' })) return;
    const result = (await api.bpost('/bank/post', { items, dry_run: false })).result[0];
    await done(!result.matched ? `Posted as entry #${result.entry_number}.`
      : result.lines > 1 ? `${result.lines} lines matched to entry #${result.entry_number}.` : `Matched to entry #${result.entry_number}.`, row);
  }

  async function acceptSelected() {
    const picked = st.rows.filter((r) => st.selected.has(String(r.id)));
    const ready = picked.filter((r) => r.suggestion);
    const skipped = picked.length - ready.length;
    if (!ready.length) { toast('None of the selected lines has a category or a match yet. Open each one to categorize it.', { kind: 'info' }); return; }
    const items = ready.map((r) => ({ line_id: r.id }));
    const check = tally((await api.bpost('/bank/post', { items, dry_run: true })).would_return);
    const message = `${tallyText(check)}.${skipped ? ` ${plural(skipped, 'selected line')} with no category ${skipped === 1 ? 'stays' : 'stay'} in the list.` : ''}`;
    if (!await confirmDialog({ title: `Post ${plural(ready.length, 'line')}?`, message, confirmLabel: 'Post' })) return;
    const result = tally((await api.bpost('/bank/post', { items, dry_run: false })).result);
    st.selected.clear();
    await done(`${tallyText(result)}.`);
  }

  async function excludeSelected() {
    const ids = [...st.selected];
    const reason = await askText({ title: `Exclude ${plural(ids.length, 'line')}?`, message: 'Excluded lines stay out of the books. They can be put back from the Excluded tab.',
      label: 'Reason', placeholder: 'For example: duplicate, or the owner\'s own spending', confirmLabel: 'Exclude' });
    if (!reason) return;
    await api.bpost('/bank/exclude', { line_ids: ids, reason, dry_run: false });
    st.selected.clear();
    await done(`${plural(ids.length, 'line')} excluded.`);
  }

  // Post or match every open line on the account whose suggestion is sure enough: checked first, then saved.
  function postAllSuggested() {
    const t = tile();
    if (!t) return;
    const level = select(LEVELS.map((v) => [v, `${v}% sure or more`]), 95, { 'aria-label': 'How sure' });
    formDrawer({
      title: 'Post all suggested',
      subtitle: `${cardName(t)}: lines with a category or a match the inbox is sure enough about. The rest stay in For review.`,
      width: 460,
      body: [field('Post lines that are', level)],
      saveLabel: 'Post all',
      collect: () => ({ min_confidence: Number(level.value) / 100, account: st.account }),
      submit: (payload, dryRun) => api.bpost('/bank/post-suggested', { ...payload, dry_run: dryRun }),
      preview: (answer) => {
        const r = answer.would_return;
        return !r.posted && !r.matched ? 'No open line on this account has a suggestion that sure. Nothing would be posted.'
          : `${tallyText(r)}. ${plural(Math.max(t.open - r.posted - r.matched, 0), 'line')} would stay for review.`;
      },
      onSaved: (answer) => { st.selected.clear(); done(`${tallyText(answer.result)}.`); },
    });
  }

  async function update() {
    const counts = await api.bpost('/bank/suggest', {});
    const n = Object.entries(counts).filter(([k]) => k !== 'none').reduce((sum, [, v]) => sum + v, 0);
    await refresh();
    toast(`Suggestions worked out again: ${plural(n, 'open line')} with a category or a match.`, { kind: 'info' });
  }

  async function excludeOne(row) {
    const reason = await askText({ title: 'Exclude this line?', message: `${row.description}, ${money(Math.abs(row.amount_cents))}. It stays out of the books and can be put back from the Excluded tab.`,
      label: 'Reason', placeholder: 'For example: duplicate', confirmLabel: 'Exclude' });
    if (!reason) return;
    await api.bpost(`/bank/lines/${row.id}/exclude`, { reason, dry_run: false });
    await done('Line excluded.', row);
  }

  async function undoOne(row) {
    const others = (row.matched_with || []).length;
    const also = row.also_entries || [];
    const fix = also.filter((x) => x.adjustment && !x.void);
    const what = row.status === 'posted' ? `Entry #${row.entry_number} is voided and the line goes back to For review.`
      : row.status === 'matched' ? `The match to entry #${row.entry_number}${also.length ? ` and ${plural(also.length, 'other entry', 'other entries')}` : ''} is taken off${others ? `, for this line and the ${plural(others, 'other line')} matched with it` : ''}. `
        + `${fix.length ? `Entry #${fix[0].number}, posted for the difference, is voided. The other entries stay.` : also.length ? 'The entries themselves stay.' : 'The entry itself stays.'}`
        : 'The line goes back to For review.';
    const reason = await askText({ title: 'Undo this line?', message: what, label: 'Reason', confirmLabel: 'Undo', danger: row.status === 'posted' || fix.length > 0 });
    if (!reason) return;
    const result = (await api.bpost(`/bank/lines/${row.id}/undo`, { reason, dry_run: false })).result;
    await done(result.lines > 1 ? `${result.lines} lines are back in For review.` : 'The line is back in For review.', row);
  }

  function exportCsv() {
    const q = (v) => `"${String(v ?? '').replace(/"/g, '""')}"`;
    const out = [['Date', 'Bank description', 'Spent', 'Received', 'Payee', 'Category or match', 'Status'].map(q).join(',')];
    for (const r of visible()) {
      const s = r.suggestion || {};
      const e = r.entry || {};
      const what = r.status === 'new' ? (s.kind === 'match' ? `Match: entry ${s.entry ? s.entry.number : ''}` : s.splits ? 'Split' : s.account || '')
        : r.status === 'excluded' ? r.exclude_reason : `${r.status === 'matched' ? 'Matched to' : 'Added as'} entry ${r.entry_number}${e.category ? `, ${e.category}` : ''}`;
      out.push([r.txn_date, r.description, r.amount_cents < 0 ? dollars(-r.amount_cents) : '', r.amount_cents > 0 ? dollars(r.amount_cents) : '',
        s.contact || e.contact || '', what, { new: 'For review', posted: 'Categorized', matched: 'Matched', excluded: 'Excluded' }[r.status]].map(q).join(','));
    }
    const t = tile();
    downloadText(out.join('\r\n'), `bank-transactions-${t ? leaf(t.name).toLowerCase().replace(/[^a-z0-9]+/g, '-') : 'account'}-${st.tab}.csv`);
  }

  // ---- the table

  // The small Match | Categorize switch: in a row's cell and again at the top of its open panel.
  function modeSwitch(row) {
    const now = modeOf(row);
    return h('span', { class: 'bt-seg bt-seg-mini', role: 'group', 'aria-label': 'Match or categorize' }, [['match', 'Match'], ['cat', 'Categorize']].map(([key, label]) =>
      h('button', { type: 'button', 'aria-selected': String(now === key), 'aria-pressed': String(now === key), onClick: (e) => { e.stopPropagation(); setMode(row, key); } }, label)));
  }

  function setMode(row, key, { focus = true } = {}) {
    st.modes.set(row.id, key);
    st.openId = row.id;
    drawRows();
    const box = listEl.querySelector('.bank-detail-box');
    if (box) box.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    if (focus && box && box.focusFirst) setTimeout(() => box.focusFirst(), 30);
  }

  function categoryCell(row) {
    const s = row.suggestion;
    if (row.status === 'new') {
      if (modeOf(row) === 'match') {
        if (s && s.kind === 'match') {
          const n = s.group ? s.group.length : 1;
          const e = s.entry;
          return [status('info', why(s)), h('span', { class: 'bt-match-badge' }, n > 1 ? `MATCH ${n} LINES` : 'MATCH'),
            h('span', { class: 'bt-match-lines' }, h('span', null, e ? [entryLink(e, entryName(e)), ` - ${fmtDate(e.txn_date)}`] : 'A record in the books'),
              e && e.contact ? h('span', null, e.contact) : null, h('span', null, money(e ? e.total_cents : Math.abs(row.amount_cents)))), modeSwitch(row)];
        }
        return [h('a', { class: 'strong', href: matchHref(row), onClick: (e) => e.stopPropagation() }, 'Find match'), modeSwitch(row)];
      }
      const post = s && s.kind === 'post' ? s : null;
      const text = !post ? h('span', { class: 'bt-ph bt-ell' }, 'Select category')
        : h('span', { class: 'bt-ell', title: why(post) }, post.splits ? `Split (${post.splits.length} lines)` : leaf(post.account || 'Suggested'), post.class ? h('span', { class: 'muted' }, ` / ${post.class}`) : null);
      return [status(!post ? 'warn' : post.confidence >= 0.95 ? 'ok' : 'info', post ? why(post) : 'Choose a category, or find a match'), text, modeSwitch(row)];
    }
    if (row.status === 'excluded') return h('span', { class: 'muted bt-ell' }, row.exclude_reason || 'Excluded');
    const e = row.entry;
    if (!e) return h('span', { class: 'muted' }, `Entry #${row.entry_number}`);
    const gone = e.void ? [' ', voidMark()] : null;
    const also = row.also_entries || [];
    return h('span', { class: 'bt-ell' }, row.status === 'matched'
      ? ['Matched to ', entryLink(e, entryName(e)), also.length ? h('span', { class: 'muted' }, ` and ${plural(also.length, 'more entry', 'more entries')}`) : null,
        (row.matched_with || []).length ? h('span', { class: 'muted' }, ` with ${plural(row.matched_with.length, 'other line')}`) : null, gone]
      : ['Added to ', h('b', null, e.category ? leaf(e.category) : 'Entry'), ' ', entryLink(e), gone]);
  }

  function rowMenu(anchor, row) {
    if (anchor.getAttribute('aria-expanded') === 'true') return;
    menu(anchor, [
      { label: 'Exclude', onClick: () => excludeOne(row).catch(say) },
      { label: 'Find match', href: matchHref(row) },
      { label: 'Split', onClick: () => { st.splitOpen = row.id; setMode(row, 'cat'); } },
      { label: 'Create rule', href: ruleHref(row) },
    ], { align: 'right' });
  }

  function postRow(row) {
    const s = row.suggestion;
    if (s && s.kind === 'post') { quickAccept(row).catch(say); return; }
    setMode(row, 'cat');
    toast('Pick a category, then post.', { kind: 'info' });
  }

  function actionCell(row) {
    if (row.status !== 'new') return h('button', { class: 'link-btn', type: 'button', onClick: () => undoOne(row).catch(say) }, 'Undo');
    const s = row.suggestion;
    const main$ = modeOf(row) === 'match'
      ? (s && s.kind === 'match' ? h('button', { class: 'link-btn', type: 'button', title: 'Checks it first and asks before saving.', onClick: () => quickAccept(row).catch(say) }, 'Match')
        : h('a', { class: 'link-btn', href: matchHref(row), title: 'Find the records this line matches' }, 'Match'))
      : h('button', { class: 'link-btn', type: 'button', title: 'Checks it first and asks before saving.', onClick: () => postRow(row) }, 'Post');
    const more = h('button', { class: 'link-btn bt-caret', type: 'button', 'aria-haspopup': 'menu', 'aria-expanded': 'false', 'aria-label': 'More actions', onClick: () => rowMenu(more, row) }, icon('down', 16));
    return h('div', { class: 'bt-rowact' }, main$, more);
  }

  function memoCell(row) {
    if (row.status === 'new') {
      const memo = row.suggestion && row.suggestion.memo;
      return h('button', { class: 'bt-plus', type: 'button', 'aria-label': memo ? 'Edit memo' : 'Add memo', title: memo || 'Add memo',
        onClick: () => { setMode(row, 'cat', { focus: false }); const box = listEl.querySelector('.bank-detail-box'); if (box && box.focusMemo) setTimeout(() => box.focusMemo(), 30); } }, memo ? bubble(15) : icon('plus', 15));
    }
    const memo = row.entry && row.entry.memo && row.entry.memo !== row.description ? row.entry.memo : null;
    return memo ? h('span', { class: 'muted', title: memo }, bubble(15)) : null;
  }

  function panelTop(row, { toggle = true } = {}) {
    return [h('div', { class: 'bt-ed-top' }, toggle ? modeSwitch(row) : h('span'),
      h('button', { class: 'icon-btn', type: 'button', 'aria-label': 'Close', title: 'Close', onClick: () => openRow(null, true) }, icon('x'))),
    h('div', { class: 'bt-tabs', role: 'tablist' }, h('button', { type: 'button', role: 'tab', 'aria-selected': 'true' }, 'Details')),
    h('div', { class: 'bt-ed-label' }, 'Full bank description'),
    h('div', { class: 'bt-ed-raw' }, row.description, row.check_number ? `  (check ${row.check_number})` : null)];
  }

  function detail(row) {
    const s = row.suggestion;

    if (row.status === 'posted' && row.entry && !row.entry.void) return recategorizeBox(row);

    if (row.status !== 'new') {
      const e = row.entry;
      const facts = [];
      if (row.status === 'excluded') facts.push(['Excluded because', row.exclude_reason || '']);
      if (e) {
        facts.push([row.status === 'matched' ? 'Matched to' : 'Added as', [entryLink(e, entryName(e)), ` dated ${fmtDate(e.txn_date)}`, e.void ? [' ', voidMark()] : null]]);
        for (const x of row.also_entries || []) {
          facts.push([x.adjustment ? 'Difference posted as' : 'And', [entryLink({ id: x.id, number: x.number }, `${kindLabel(x.kind)} #${x.number}`), ` ${money(Math.abs(x.amount_cents))}`, x.void ? [' ', voidMark()] : null]]);
        }
        if (e.category) facts.push(['Category', e.category]);
        if (e.contact) facts.push(['Payee', e.contact]);
        if (e.memo) facts.push(['Memo', e.memo]);
      }
      const group = (row.matched_with || []).map((id) => st.rows.find((r) => r.id === id)).filter(Boolean);
      if (group.length) {
        facts.push(['Matched together with', h('div', null, group.map((g) => h('div', null, `${fmtDate(g.txn_date)}  ${g.description}  ${money(Math.abs(g.amount_cents))}`)))]);
      }
      return h('div', { class: 'bank-detail-box' }, panelTop(row, { toggle: false }),
        e && e.void ? h('div', { class: 'banner banner-danger bank-void-note' }, icon('alert', 18), h('div', null,
          h('strong', null, `Entry #${e.number} is void, so this line is not in the books. `),
          row.status === 'matched' ? 'Undo the match to put the line back in For review, then match or add it again.'
            : 'The entry was voided outside Bank transactions. Undo puts the line back in For review, where it can be added again.')) : null,
        h('dl', { class: 'kv' }, facts.map(([k, v]) => [h('dt', null, k), h('dd', null, v)])),
        h('div', { class: 'bank-detail-foot' }, button('Undo', { kind: row.status === 'posted' ? 'danger' : 'default', onClick: () => undoOne(row).catch(say) }),
          e ? button('Open the entry', { onClick: () => showEntry(e.id) }) : null));
    }

    const mode = modeOf(row);
    let step = null;
    const changed = () => step && step.reset();
    const exclude = h('button', { class: 'link-btn', type: 'button', onClick: () => excludeOne(row).catch(say) }, 'Exclude');
    const foot = h('div', { class: 'bank-detail-foot' });
    const noteHolder = h('div');
    let form;
    if (mode === 'match') {
      form = matchForm(row, changed, matchHref(row), (found) => fill(foot, found ? step.main : null, h('span', { class: 'grow' }), exclude));
      step = twoStep({
        reviewLabel: 'Match',
        saveLabel: 'Confirm match',
        collect: () => form.collect(),
        submit: (body, dryRun) => api.bpost(`/bank/lines/${row.id}/match`, { ...body, dry_run: dryRun }),
        preview: (out) => `${out.lines > 1 ? `These ${out.lines} bank lines are` : 'This line is'} entry #${out.entry_number}, already in the books. Nothing new is posted.`,
        onSaved: (out) => done(out.lines > 1 ? `${out.lines} lines matched to entry #${out.entry_number}.` : `Matched to entry #${out.entry_number}.`, row),
      });
      fill(foot, h('span', { class: 'grow' }), exclude);
      form.show();
    } else {
      const split = st.splitOpen === row.id;
      st.splitOpen = null;
      form = categorizeForm(row, lists, changed, null, { split });
      step = twoStep({
        reviewLabel: 'Post',
        saveLabel: 'Confirm post',
        collect: () => form.collect(),
        submit: (item, dryRun) => api.bpost('/bank/post', { items: [item], dry_run: dryRun }),
        preview: (out, item) => out[0].matched
          ? `This is the other side of entry #${out[0].entry_number}, already in the books. The line is matched to it and nothing new is posted.`
          : `Entry #${out[0].entry_number} will be posted on ${fmtDate(row.txn_date)}: ${money(Math.abs(row.amount_cents))} ${row.amount_cents < 0 ? 'out of' : 'into'} ${leaf(row.account)}, under ${form.describe(item)}.`,
        onSaved: (out) => done(`${out[0].matched ? 'Matched to' : 'Posted as'} entry #${out[0].entry_number}.`, row),
      });
      const post = s && s.kind === 'post' ? s : null;
      form.meta.append(h('a', { class: 'strong', href: ruleHref(row) }, 'Create a rule'));
      if (post) form.meta.append(h('span', { class: 'muted' }, post.by === 'rule' ? 'Coded by rule' : post.by === 'history' ? 'Suggested from how it was coded before' : why(post)));
      fill(foot, step.main, h('span', { class: 'grow' }), exclude);
    }
    fill(noteHolder, step.note);
    const groupNote = mode === 'match' && s && s.group ? h('div', { class: 'bank-sub' }, `The suggestion matches ${plural(s.group.length, 'bank line')} together: `,
      s.group.map((id) => st.rows.find((r) => String(r.id) === String(id))).filter(Boolean).map((g) => `${fmtDate(g.txn_date)} ${money(Math.abs(g.amount_cents))}`).join(', '), '.') : null;
    const box = h('div', { class: 'bank-detail-box' }, panelTop(row), groupNote, form.el, noteHolder, foot);
    box.addEventListener('input', changed);
    box.addEventListener('change', changed);
    box.addEventListener('keydown', (e) => {   // Enter in a field presses the main button, as in the drawers
      if (e.key === 'Enter' && !e.defaultPrevented && e.target.matches('input:not([type=checkbox]):not([type=radio]):not([type=search]), select')) {
        e.preventDefault();
        step.act();
      }
    });
    box.focusFirst = () => form.focus();
    box.focusMemo = () => form.focusMemo && form.focusMemo();
    return box;
  }

  // A line Banking added, opened under Categorized: the Categorize editor filled in from the entry as it stands.
  // Review runs the change as a dry run; Save changes voids the entry and posts the corrected one in its place.
  // What cannot be changed here (a closed period, an entry cleared in a reconciliation) says why instead.
  function recategorizeBox(row) {
    const e = row.entry;
    const holder = h('div');
    const undo = () => button('Undo', { title: 'Void the entry and put the line back in For review', onClick: () => undoOne(row).catch(say) });
    const open = () => button('Open the entry', { kind: 'link', onClick: () => showEntry(e.id) });
    const box = h('div', { class: 'bank-detail-box' }, panelTop(row, { toggle: false }),
      h('div', { class: 'bank-detail-top' }, h('div', { class: 'bank-why' }, icon('check', 15), h('span', null, h('strong', null, 'In the books as '),
        entryLink(e, entryName(e)), ` dated ${fmtDate(e.txn_date)}${row.check_number ? `, check ${row.check_number}` : ''}. Change the category, payee, class, memo or split here.`))),
      holder);
    let step = null;
    let focus = null;
    const changed = () => step && step.reset();

    load(holder, () => api.bget(`/bank/lines/${row.id}/coding`), (now) => {
      if (!now.can_recategorize) {
        const facts = [['Category', e.category], ['Payee', e.contact], ['Memo', e.memo]].filter(([, v]) => v);
        add(holder,
          h('div', { class: 'banner bank-void-note' }, icon('alert', 18), h('div', null, h('strong', null, 'This line cannot be changed here. '), now.why_not)),
          h('dl', { class: 'kv' }, facts.map(([k, v]) => [h('dt', null, k), h('dd', null, v)])),
          h('div', { class: 'bank-detail-foot' }, undo(), open()));
        return;
      }
      // a class since made inactive is still offered for this entry, so opening it does not drop it (the payee picker
      // keeps an inactive payee that is already chosen)
      const kept = (all, ids) => all.filter((x) => x.active === false && ids.some((id) => String(id) === String(x.id)));
      const own = { ...lists, classes: [...lists.classes, ...kept(classes, [now.class_id, ...(now.splits || []).map((sp) => sp.class_id)])] };
      const cat = categorizeForm(row, own, changed, now);
      const reason = input({ placeholder: 'Why is it being changed?', maxlength: 200 });
      const id = (v) => (v ? String(v) : '');
      const same = (item) => JSON.stringify([id(item.account), id(item.class), id(item.contact), item.memo || '',
        (item.splits || []).map((sp) => [id(sp.account), parseMoney(sp.amount), id(sp.class), sp.memo || ''])])
        === JSON.stringify([id(now.account_id), id(now.class_id), id(now.contact_id), now.memo || '',
          (now.splits || []).map((sp) => [id(sp.account_id), sp.amount_cents, id(sp.class_id), sp.memo || ''])]);
      step = twoStep({
        saveLabel: 'Save changes',
        collect() {
          const item = cat.collect();
          if (same(item)) throw new Error('Nothing has changed yet.');
          const { line_id: _line, ...coding } = item;
          if (!reason.value.trim()) throw new Error('Say why it is being changed.');
          return { ...coding, reason: reason.value.trim() };
        },
        submit: (body, dryRun) => api.bpost(`/bank/lines/${row.id}/recategorize`, { ...body, dry_run: dryRun }),
        preview: (out, body) => `Entry #${out.replaced_entry_number} will be voided and entry #${out.entry_number} posted in its place on ${fmtDate(row.txn_date)}: `
          + `${money(Math.abs(row.amount_cents))} ${row.amount_cents < 0 ? 'out of' : 'into'} ${leaf(row.account)}, under ${cat.describe(body)}. The line stays under Categorized.`,
        onSaved: (out) => { api.changed('accounts'); return done(`Changed: entry #${out.entry_number} replaces #${out.replaced_entry_number}.`, row); },
      });
      add(holder, cat.el, h('div', { class: 'bank-reason' }, field('Reason for the change', reason, { required: true })), step.note,
        h('div', { class: 'bank-detail-foot' }, step.main, undo(), open()));
      focus = () => cat.focus();
      if (document.contains(box)) setTimeout(focus, 30);
    });

    box.addEventListener('input', changed);
    box.addEventListener('change', changed);
    box.addEventListener('keydown', (ev) => {   // Enter in a field presses the main button, as in For review
      if (ev.key === 'Enter' && step && !ev.defaultPrevented && ev.target.matches('input:not([type=checkbox]):not([type=radio]):not([type=search]), select')) {
        ev.preventDefault();
        step.act();
      }
    });
    box.focusFirst = () => focus && focus();
    return box;
  }

  // Open a line (closing any other), or close it when it is the open one or id is null.
  function openRow(id, focusRow) {
    const before = st.openId;
    st.openId = id && before !== id ? id : null;
    drawRows();
    if (st.openId) {
      const box = listEl.querySelector('.bank-detail-box');
      if (box) box.scrollIntoView({ block: 'nearest', inline: 'nearest' });
      if (box && box.focusFirst) setTimeout(() => box.focusFirst(), 30);
      else if (box) { const b = box.querySelector('button'); if (b) b.focus(); }
    } else if (focusRow && before) {
      const tr = listEl.querySelector(`tr.bank-row[data-id="${before}"]`);
      if (tr) tr.focus();
    }
  }

  function drawRows() {
    const review = st.tab === 'review';
    const { all, pages, rows } = pageRows();
    drawFilters(all, pages);
    drawBatch(all);
    const t = tile();
    const cols = 9;
    const pickedAll = review && rows.length > 0 && rows.every((r) => st.selected.has(String(r.id)));
    const allBox = review ? h('input', { type: 'checkbox', 'aria-label': 'Select all lines', checked: pickedAll,
      onChange: () => { rows.forEach((r) => (allBox.checked ? st.selected.add(String(r.id)) : st.selected.delete(String(r.id)))); drawRows(); } }) : null;
    if (allBox) allBox.indeterminate = !pickedAll && rows.some((r) => st.selected.has(String(r.id)));
    const head = h('tr', null, h('th', { class: 'bt-check' }, allBox),
      h('th', { class: 'bt-date' }, h('button', { class: 'bt-th-btn', type: 'button', title: 'Sort by date', onClick: () => { st.dateAsc = !st.dateAsc; st.openId = null; drawRows(); } },
        'Date ', icon(st.dateAsc ? 'right' : 'down', 14))),
      h('th', null, 'Bank description'), h('th', { class: 'al-right bt-amt' }, 'Spent'), h('th', { class: 'al-right bt-amt' }, 'Received'),
      h('th', { class: 'bt-plus-col', title: 'Memo', 'aria-label': 'Memo' }, bubble(16)),
      h('th', { class: 'bt-from' }, 'From/To'), h('th', { class: 'bt-cat' }, review ? 'Match/Categorize' : st.tab === 'done' ? 'Added or matched' : 'Reason'),
      h('th', { class: 'al-right bt-act' }, 'Action'));
    const body = h('tbody');
    for (const row of rows) {
      const id = String(row.id);
      const open = st.openId === row.id;
      const box = review ? h('input', { type: 'checkbox', 'aria-label': `Select ${row.description}`, checked: st.selected.has(id), onChange: () => {
        if (box.checked) st.selected.add(id); else st.selected.delete(id);
        drawRows();
        const again = listEl.querySelector(`tr.bank-row[data-id="${id}"] input[type=checkbox]`);
        if (again) again.focus();
      } }) : null;
      const s = row.suggestion;
      const who = (s && s.contact) || (row.entry && row.entry.contact);
      const tr = h('tr', { class: `bank-row clickable${open ? ' open' : ''}${st.selected.has(id) ? ' picked' : ''}`, tabindex: '0', dataset: { id }, 'aria-expanded': String(open) },
        h('td', { class: 'bt-check' }, box),
        h('td', null, fmtDate(row.txn_date)),
        h('td', { class: 'bt-ell', title: row.description }, row.description, row.check_number ? h('span', { class: 'muted' }, `  check ${row.check_number}`) : null),
        h('td', { class: 'al-right' }, row.amount_cents < 0 ? h('span', { class: 'money' }, money(-row.amount_cents)) : null),
        h('td', { class: 'al-right' }, row.amount_cents > 0 ? h('span', { class: 'money' }, money(row.amount_cents)) : null),
        h('td', { class: 'bt-plus-col' }, memoCell(row)),
        h('td', { class: 'bt-ell', title: who || 'No payee chosen yet. The name is read from the bank description.' }, who || (review ? h('span', { class: 'bt-ph' }, payeeOf(row)) : payeeOf(row))),
        h('td', null, h('div', { class: 'bt-c-cat' }, categoryCell(row))),
        h('td', { class: 'al-right' }, actionCell(row)));
      tr.addEventListener('click', (e) => { if (!e.target.closest('a, button, input, select, label')) openRow(row.id, false); });
      tr.box = box;
      body.append(tr);
      if (open) body.append(h('tr', { class: 'bank-detail' }, h('td', { colspan: cols }, detail(row))));
    }
    if (!rows.length) {
      const text = st.text || st.type !== 'all' || st.dates !== 'all' ? 'No lines match the search.'
        : t && !t.feed ? 'No bank data for this account. Its transactions are entered in the books only. Upload a bank file to bring lines in.'
          : review ? 'Nothing to review. This account is up to date.' : st.tab === 'done' ? 'Nothing here yet. Lines you post or match show up here.' : 'Nothing excluded.';
      body.append(h('tr', { class: 'empty-row' }, h('td', { colspan: cols }, text)));
    }
    body.addEventListener('keydown', onKey);
    fill(listEl, h('div', { class: 'table-wrap bank-wrap' }, h('table', { class: 'tbl bank-tbl bt-grid' }, h('thead', null, head), body)),
      st.more ? h('div', { class: 'bank-more muted' }, 'Only the newest lines are shown. Search or narrow the dates to find older ones.') : null);
  }

  function onKey(e) {
    const tr = e.target.closest('tr');
    if (!tr) return;
    if (tr.classList.contains('bank-detail')) {
      if (e.key === 'Escape' && !e.defaultPrevented) { e.preventDefault(); openRow(st.openId, true); }
      return;
    }
    if (e.target !== tr) return;   // a key pressed on a button or box inside the row is that control's own
    const rowsEl = [...listEl.querySelectorAll('tr.bank-row')];
    const at = rowsEl.indexOf(tr);
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      const next = rowsEl[at + (e.key === 'ArrowDown' ? 1 : -1)];
      if (next) { next.focus(); next.scrollIntoView({ block: 'nearest' }); }
    } else if (e.key === 'Enter') {
      e.preventDefault();
      openRow(st.rows.find((r) => String(r.id) === tr.dataset.id).id, true);
    } else if (e.key === 'Escape' && st.openId) {
      e.preventDefault();
      openRow(st.openId, true);
    } else if (e.key === ' ' && tr.box) {
      e.preventDefault();
      tr.box.click();
    }
  }

  // ---- header actions

  function upload() {
    openUpload(lists, st.account, (accountId) => { st.account = accountId; st.tab = 'review'; st.openId = null; st.page = 0; keepAddress(); refresh(); });
  }

  search.addEventListener('input', debounce(() => {
    st.text = search.value.trim();
    st.page = 0;
    st.openId = null;
    if (st.serverText) refresh({ tiles: false }); else drawRows();
  }, 200));
  datesSel.addEventListener('change', () => { st.dates = datesSel.value; st.page = 0; st.openId = null; st.serverText = false; fill(listEl, spinner()); refresh({ tiles: false }); });
  typeSel.addEventListener('change', () => { st.type = typeSel.value; st.page = 0; st.openId = null; drawRows(); });

  const more = h('button', { class: 'btn btn-primary bt-split-more', type: 'button', 'aria-haspopup': 'menu', 'aria-expanded': 'false', 'aria-label': 'More upload options',
    onClick: () => { if (more.getAttribute('aria-expanded') !== 'true') menu(more, [
      { label: 'Upload from file', hint: 'CSV, QFX, OFX', onClick: upload },
      { label: 'Post all suggested', onClick: postAllSuggested },
      { label: 'Manage rules', href: href('rules') },
      { label: 'Bank connections', hint: 'Connect a bank (Plaid)', href: href('banking/feeds') },
    ], { align: 'right' }); } }, icon('down', 16));
  add(el,
    h('nav', { class: 'bt-crumb no-print', 'aria-label': 'Breadcrumb' }, h('a', { href: href('overview') }, 'Accounting'), h('span', null, '/'), 'Bank transactions'),
    h('div', { class: 'page-header bt-head' }, h('div', { class: 'page-header-text' }, h('h1', null, 'Bank transactions')),
      h('div', { class: 'page-actions' },
        h('button', { class: 'bt-text-btn', type: 'button', title: 'Work the suggestions out again for every open line', onClick: () => update().catch(say) }, icon('refresh'), 'Update'),
        h('div', { class: 'bt-split' }, button('Upload transactions', { kind: 'primary', onClick: upload }), more))),
    main);
  fill(main, spinner());
  await refresh();
  keepAddress();
  if (ctx.query.line && alive) {      // came in to one line: open it, or say why it is not on show
    const all = visible();
    const at = all.findIndex((r) => String(r.id) === String(ctx.query.line));
    if (at >= 0) {
      if (ctx.query.mode === 'match' || ctx.query.mode === 'cat') st.modes.set(all[at].id, ctx.query.mode);
      st.page = Math.floor(at / PER_PAGE);
      openRow(all[at].id, false);
    } else toast('That bank line is not in this list. Search for it by its description.', { kind: 'info' });
  }
  return () => { alive = false; };
}
