// Find other matches: one bank line, full screen, against every record in the books on its account that no bank line
// is matched to yet. Tick one record or several; the bank amount, the selected amount and the difference are kept in
// view. A difference that is left can be posted to an account as an adjustment line (a bank fee, a discount).
//
// Address: #/banking/match?account=<account id>&line=<bank line id>   (opened from Bank transactions)
//
// One write: POST /bank/lines/{line}/match with ledger_line_ids and, when there is one, adjustment {account, amount}.
// It is the match_bank_line tool (bank.match_line). Match runs it as a dry run and says what would happen; the save
// is the second press. Records come from GET /bank/lines/{line}/records (bank.match_records, bank_match_records).

import { api } from '/static/api.js';
import { h, fill, icon, button, input, select, dateInput, field, money, dollars, plural, fmtDate, href, go, toast, accountPicker, spinner,
  errorBox, debounce } from '/static/ui.js';
import { showEntry, kindLabel } from '/static/entry.js';
import { twoStep } from '/static/pages/banking.js';

export const title = 'Find other matches';
export const fullScreen = true;

const RANGES = [['near', 'Around the bank date'], ['all', 'All dates'], ['custom', 'Custom']];

export async function render(el, ctx) {
  const lineId = ctx.query.line;
  const back = href('banking', { account: ctx.query.account, line: lineId, mode: 'match' });
  const st = {
    line: null,
    records: [],
    kinds: [],
    picked: new Map(),      // ledger line id -> its record, kept while the filters change
    text: '',
    range: 'near',
    start: '',
    end: '',
    kind: '',
    bothWays: false,
    open: false,            // the "resolve the difference" part
    adjust: null,           // {account, name}: the adjustment line, once added
    seq: 0,
  };
  let alive = true;
  let step = null;
  const changed = () => step && step.reset();

  const body = h('div', { class: 'full-body' });
  const footSlot = h('div', { class: 'full-foot-slot' });
  const page = el;         // the holder itself is the full-screen frame, as in the entry forms (txnform.js)
  el.className = 'full fm-page';
  el.append(h('header', { class: 'full-head' }, h('h1', null, 'Find other matches'), h('span', { class: 'full-tag', title: 'Client' }, ctx.book.name),
    h('span', { class: 'grow' }), h('a', { class: 'icon-btn', href: back, 'aria-label': 'Close', title: 'Close' }, icon('x', 22))), body, footSlot);
  fill(body, spinner());

  const search = input({ type: 'search', class: 'input', 'aria-label': 'Search records' });
  const rangeSel = select(RANGES, st.range, { 'aria-label': 'Date range' });
  const startIn = dateInput('', { 'aria-label': 'From' });
  const endIn = dateInput('', { 'aria-label': 'To' });
  const customEl = h('div', { class: 'fm-custom', hidden: true }, field('From', startIn), field('To', endIn));
  const kindSel = h('select', { class: 'input', 'aria-label': 'Record type' });
  const waysBox = h('input', { type: 'checkbox' });
  const chipEl = h('div', { class: 'fm-chip-row' });
  const listEl = h('div');
  const totalsEl = h('div', { class: 'fm-tot' });
  const resolveEl = h('div', { class: 'fm-resolve' });
  const noteEl = h('div', { class: 'fm-note' });

  const bankAbs = () => Math.abs(st.line.amount_cents);
  const pickedSum = () => [...st.picked.values()].reduce((n, r) => n + r.shown_cents, 0);
  const diff = () => bankAbs() - pickedSum() - (st.adjust ? st.adjust.cents : 0);
  const leftOver = () => bankAbs() - pickedSum();      // before any adjustment line

  function query() {
    const q = { text: st.text, kind: st.kind, both_ways: st.bothWays ? 1 : undefined };
    if (st.range === 'all') q.all_dates = 1;
    if (st.range === 'custom') { q.start = st.start || undefined; q.end = st.end || undefined; }
    return q;
  }

  async function fetchRecords() {
    const mine = ++st.seq;
    const data = await api.bget(`/bank/lines/${lineId}/records`, query());
    if (mine !== st.seq || !alive) return false;
    st.line = data.line;
    st.records = data.records;
    st.kinds = [...new Set([...st.kinds, ...data.kinds])].sort();
    st.window = [data.start, data.end];
    return true;
  }

  async function refetch() {
    fill(listEl, spinner());
    try {
      if (await fetchRecords()) drawList();
    } catch (e) {
      if (alive) fill(listEl, errorBox(e, refetch));
    }
  }

  function toggle(r, on) {
    const id = String(r.ledger_line_id);
    if (on) st.picked.set(id, r); else st.picked.delete(id);
    // an adjustment line was for the difference as it stood: it goes when the selection changes
    if (st.adjust) { st.adjust = null; st.open = true; }
    drawList();
    changed();
  }

  function drawChip() {
    const [lo, hi] = st.window || [];
    fill(chipEl, st.range !== 'all' && lo && hi ? h('span', { class: 'fm-chip' }, `Date: ${fmtDate(lo)} - ${fmtDate(hi)}`,
      h('button', { class: 'icon-btn', type: 'button', 'aria-label': 'Remove the date filter', title: 'Show all dates',
        onClick: () => { st.range = 'all'; rangeSel.value = 'all'; customEl.hidden = true; refetch(); } }, icon('x', 14))) : null);
    fill(kindSel, h('option', { value: '' }, 'All types'), st.kinds.map((k) => h('option', { value: k, selected: st.kind === k }, kindLabel(k))));
  }

  function drawList() {
    drawChip();
    // what is ticked stays on show even when the filters would hide it
    const seen = new Set(st.records.map((r) => String(r.ledger_line_id)));
    const rows = [...[...st.picked.values()].filter((r) => !seen.has(String(r.ledger_line_id))), ...st.records];
    const all = rows.length > 0 && rows.every((r) => st.picked.has(String(r.ledger_line_id)));
    const allBox = h('input', { type: 'checkbox', 'aria-label': 'Select all records', checked: all, disabled: !rows.length, onChange: () => {
      rows.forEach((r) => (allBox.checked ? st.picked.set(String(r.ledger_line_id), r) : st.picked.delete(String(r.ledger_line_id))));
      if (st.adjust) { st.adjust = null; st.open = true; }
      drawList();
      changed();
    } });
    const tbody = h('tbody', null, rows.map((r) => {
      const id = String(r.ledger_line_id);
      const on = st.picked.has(id);
      const box = h('input', { type: 'checkbox', checked: on, 'aria-label': `Select ${kindLabel(r.kind)} ${r.doc_number || r.entry_number}`, onChange: () => {
        toggle(r, box.checked);
        const again = listEl.querySelector(`input[data-id="${id}"]`);
        if (again) again.focus();
      }, dataset: { id } });
      const tr = h('tr', { class: `fm-row${on ? ' picked' : ''}` },
        h('td', { class: 'bt-check' }, box),
        h('td', null, fmtDate(r.txn_date)),
        h('td', null, h('a', { href: '#', title: 'Open the entry', onClick: (e) => { e.preventDefault(); showEntry(r.entry_id); } }, kindLabel(r.kind))),
        h('td', null, r.doc_number || h('span', { class: 'muted' }, `#${r.entry_number}`)),
        h('td', { class: 'bt-ell', title: [r.contact, r.memo].filter(Boolean).join(' / ') }, r.contact || h('span', { class: 'muted' }, r.memo || '')),
        h('td', { class: 'al-right money' }, money(r.shown_cents)),
        h('td', { class: 'al-right money' }, money(r.shown_cents)),
        h('td', { class: 'al-right money' }, on ? money(r.shown_cents) : ''));
      tr.addEventListener('click', (e) => { if (!e.target.closest('a, input')) box.click(); });
      return tr;
    }));
    if (!rows.length) {
      tbody.append(h('tr', { class: 'empty-row' }, h('td', { colspan: 8 }, h('b', null, 'No results found'), h('br'),
        'Try changing the date range. You can also search for a different reference number, payee, or amount.')));
    }
    fill(listEl, h('div', { class: 'table-wrap fm-wrap' }, h('table', { class: 'tbl fm-tbl' },
      h('thead', null, h('tr', null, h('th', { class: 'bt-check' }, allBox), h('th', { class: 'fm-date' }, 'Date'), h('th', { class: 'fm-type' }, 'Type'),
        h('th', { class: 'fm-ref' }, 'Ref no.'), h('th', null, 'Payee'), h('th', { class: 'al-right fm-num' }, 'Transaction amount'),
        h('th', { class: 'al-right fm-num' }, 'Open balance'), h('th', { class: 'al-right fm-num' }, 'Payment'))), tbody)),
      h('div', { class: 'fm-count muted' }, `${plural(rows.length, 'record')}${rows.length >= 500 ? '. Only the first 500 are listed: narrow the dates or search.' : ''}`));
    drawTotals();
  }

  function drawTotals() {
    const d = diff();
    fill(totalsEl,
      h('span', null, 'Bank transaction amount:'), h('span', null, money(bankAbs())),
      h('span', null, 'Selected amount:'), h('span', null, money(pickedSum())),
      st.adjust ? [h('span', null, 'Adjustment:'), h('span', null, money(st.adjust.cents))] : null,
      h('span', null, 'Difference:'), h('span', { class: d ? 'fm-off' : 'fm-ok' }, money(d)));
    drawResolve();
    const ready = st.picked.size > 0 && d === 0;
    if (step) step.main.disabled = !ready;
    fill(noteEl, ready ? null : !st.picked.size ? 'Select the record or records this bank line is.'
      : `${money(Math.abs(d))} ${d > 0 ? 'still to find' : 'too much selected'}. Select other records, or resolve the difference.`);
  }

  function drawResolve() {
    const left = leftOver();
    const head = h('button', { class: 'fm-tog', type: 'button', 'aria-expanded': String(st.open), onClick: () => { st.open = !st.open; drawResolve(); } },
      icon(st.open ? 'down' : 'right', 14), h('span', { class: 'strong' }, 'If needed, resolve the difference'));
    const hint = h('span', { class: 'muted small' }, 'Post what is left over to an account, for example a bank fee or a discount.');
    if (!st.open) { fill(resolveEl, head, ' ', hint); return; }
    if (st.adjust) {
      fill(resolveEl, head, ' ', hint, h('div', { class: 'fm-adj' }, h('span', null, 'Adjustment line: ', h('b', null, st.adjust.name), '  ', money(st.adjust.cents)),
        h('button', { class: 'link-btn', type: 'button', onClick: () => { st.adjust = null; drawTotals(); changed(); } }, 'Remove')));
      return;
    }
    const err = h('div', { class: 'fm-err', role: 'alert' });
    const account = accountPicker({ accounts: st.accounts, placeholder: 'Select account' });
    const amount = input({ class: 'input al-right', value: dollars(left), readonly: true, 'aria-label': 'Amount', title: 'The difference between the bank line and the selected records' });
    fill(resolveEl, head, ' ', hint, h('div', { class: 'fm-adj' }, h('div', { class: 'fm-adj-acct' }, field('Account', account.el)), h('div', { class: 'fm-adj-amt' }, field('Amount', amount)),
      h('div', { class: 'field' }, button('Add adjustment line', { onClick: () => {
        if (!st.picked.size) { err.textContent = 'Select at least one record first.'; return; }
        if (!left) { err.textContent = 'There is no difference to resolve.'; return; }
        if (!account.value) { err.textContent = 'Choose the account the difference goes to.'; return; }
        const a = st.accounts.find((x) => String(x.id) === String(account.value));
        st.adjust = { account: account.value, name: a ? a.name : 'the chosen account', cents: left };
        drawTotals();
        changed();
      } }))), err);
  }

  function collect() {
    if (!st.picked.size) throw new Error('Select the record or records this bank line is.');
    if (diff() !== 0) throw new Error('The selected records do not add up to the bank line yet.');
    const out = { ledger_line_ids: [...st.picked.keys()] };
    if (st.adjust) out.adjustment = { account: st.adjust.account, amount: dollars(st.adjust.cents) };
    return out;
  }

  try {
    const [accounts] = await Promise.all([api.accounts(), fetchRecords()]);
    st.accounts = accounts;
  } catch (e) {
    fill(body, h('div', { class: 'fm-pad' }, errorBox(e), h('p', null, h('a', { class: 'btn', href: back }, 'Back to Bank transactions'))));
    return () => { alive = false; };
  }
  if (!alive || !st.line) return () => { alive = false; };
  const l = st.line;
  if (l.status !== 'new') {
    fill(body, h('div', { class: 'fm-pad bt-stub' }, h('p', null, `This bank line is already ${l.status === 'excluded' ? 'excluded' : 'in the books'}. Undo it in Bank transactions to match it again.`),
      h('a', { class: 'btn', href: href('banking', { account: l.account_id }) }, 'Back to Bank transactions')));
    return () => { alive = false; };
  }
  for (const r of st.records) if (r.suggested) st.picked.set(String(r.ledger_line_id), r);

  step = twoStep({
    reviewLabel: 'Match',
    saveLabel: 'Confirm match',
    collect,
    submit: (payload, dryRun) => api.bpost(`/bank/lines/${lineId}/match`, { ...payload, dry_run: dryRun }),
    preview: (out) => {
      const numbers = out.entry_numbers || [out.entry_number];
      const fix = out.adjustment;
      return `This bank line is matched to ${numbers.length > 1 ? `entries ${numbers.map((n) => `#${n}`).join(', ')}` : `entry #${numbers[0]}`}, already in the books.`
        + `${fix ? ` Entry #${fix.entry_number} is posted for the difference: ${money(fix.amount_cents)} under ${fix.account}.` : ' Nothing new is posted.'}`;
    },
    onSaved: (out) => {
      const n = (out.entry_numbers || [out.entry_number]).length;
      toast(n > 1 ? `Matched to ${n} entries.` : `Matched to entry #${out.entry_number}.`);
      api.changed('accounts');
      go('banking', { account: l.account_id });
    },
  });

  const who = (l.payee_key || '').toLowerCase().replace(/\b[a-z]/g, (ch) => ch.toUpperCase()) || l.description;
  fill(body, h('div', { class: 'fm-pad' },
    h('div', { class: 'fm-sum' }, h('div', null, h('h2', null, who), h('div', { class: 'fm-desc' }, l.description, l.check_number ? `  (check ${l.check_number})` : null),
      h('div', null, fmtDate(l.txn_date), h('span', { class: 'muted' }, `  ${l.account}`))),
      h('div', { class: 'fm-amt' }, h('div', null, l.amount_cents < 0 ? 'Spent' : 'Received'), h('strong', null, money(Math.abs(l.amount_cents))))),
    h('div', { class: 'strong fm-lead' }, 'Find and select record(s) to match'),
    h('div', { class: 'fm-filters' },
      h('div', { class: 'fm-f-search' }, field('Search', h('div', { class: 'searchbox' }, search, icon('search', 16)))),
      h('div', { class: 'fm-f' }, field('Date range', rangeSel)), customEl,
      h('div', { class: 'fm-f' }, field('Record type', kindSel)),
      h('label', { class: 'fm-ways', title: 'Also list records that go the other way, such as a refund taken out of a deposit' }, waysBox, h('span', null, 'Show records going the other way')),
      h('span', { class: 'grow' }),
      h('button', { class: 'icon-btn no-print', type: 'button', 'aria-label': 'Print', title: 'Print', onClick: () => window.print() }, icon('print'))),
    chipEl, listEl, totalsEl, resolveEl, step.note));
  fill(footSlot, h('footer', { class: 'full-foot' }, h('a', { class: 'btn', href: back }, 'Cancel'), h('span', { class: 'grow' }), noteEl, step.main));
  drawList();

  search.addEventListener('input', debounce(() => { st.text = search.value.trim(); refetch(); }, 250));
  rangeSel.addEventListener('change', () => {
    st.range = rangeSel.value;
    customEl.hidden = st.range !== 'custom';
    if (st.range === 'custom' && st.window && st.window[0]) {
      startIn.value = st.start = String(st.window[0]).slice(0, 10);
      endIn.value = st.end = String(st.window[1]).slice(0, 10);
    }
    refetch();
  });
  startIn.addEventListener('change', () => { st.start = startIn.value; refetch(); });
  endIn.addEventListener('change', () => { st.end = endIn.value; refetch(); });
  kindSel.addEventListener('change', () => { st.kind = kindSel.value; refetch(); });
  waysBox.addEventListener('change', () => { st.bothWays = waysBox.checked; refetch(); });
  page.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !e.defaultPrevented && !document.querySelector('#overlays > *')) location.hash = back; });
  search.focus();
  return () => { alive = false; };
}
