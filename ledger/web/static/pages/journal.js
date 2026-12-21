// Journal entry: enter a new entry, or correct an existing one. Full screen: the shell steps aside.
//
//   #/journal?new=1                a new, empty entry
//   #/journal?account=<id>         new, with the first line on that account (the register's "Add journal entry")
//   #/journal?edit=<entry id>      correct an entry: the form opens filled in; saving voids the original (it stays
//                                  in the book, marked void) and posts the corrected one linked to it
//   &back=<path?query>             where Close, Cancel and "Save and close" return to (default: the page the form
//                                  was opened from)
//
// Save is disabled until debits equal credits. A save runs the dry run first (the whole write, rolled back) and
// posts only when that passes; a correction asks once more before it voids. Save stays on the saved entry, "Save and
// new" starts another, "Save and close" (under the arrow) goes back.

import { api } from '/static/api.js';
import { h, fill, button, input, select, dateInput, icon, accountPicker, contactPicker, money, parseMoney, dollars, fmtDate, today, href, go,
  confirmDialog, spinner, errorBox, emptyState } from '/static/ui.js';
import { kindLabel, bankLinks, openInBanking, matchedWarning, cameFrom, FORM_ROUTES } from '/static/entry.js';
import { frame, footer, saveForm, grip, lineTools, dragRows, errorNote, ticon } from '/static/txnform.js';

export const title = 'Journal entry';
export const fullScreen = true;

const START_ROWS = 8;

export async function render(el, ctx) {
  el.append(spinner());
  const editId = ctx.query.edit || null;
  const sentBack = ctx.query.back && !FORM_ROUTES.test(ctx.query.back) ? ctx.query.back : null;
  const leave = () => { location.hash = `#/${sentBack || cameFrom() || 'transactions'}`; };
  let accounts, contacts, classes, original, next;
  try {
    [accounts, contacts, classes, original, next] = await Promise.all([
      api.accounts(), api.bget('/contacts', { limit: 5000 }), api.bget('/classes'),
      editId ? api.bget(`/entries/${encodeURIComponent(editId)}`) : null, editId ? null : api.bget('/next-entry-number')]);
  } catch (e) {
    fill(el, errorBox(e, () => go('journal', ctx.query, { replace: true })), h('p', null, button('Close', { onClick: leave })));
    return undefined;
  }
  const kindTitle = (k) => (k === 'journal' ? 'Journal Entry' : kindLabel(k));

  if (original && (original.voided_at || bankLinks(original).posted.length)) {
    const F = frame(el, { title: `${kindTitle(original.kind)} #${original.number}`, book: ctx.book, onClose: leave });
    F.body.append(h('div', { class: 'tf-pad' }, original.voided_at
      ? emptyState(`${kindLabel(original.kind)} #${original.number} is void.`, 'A void entry cannot be corrected. Enter a new one instead.',
        button('New journal entry', { kind: 'primary', onClick: () => go('journal', { new: 1, back: sentBack }) }))
      : emptyState(`${kindLabel(original.kind)} #${original.number} was added from Banking.`,
        'It is corrected from its bank line, so the line keeps pointing at the entry in the books. Edit opens the line in Banking, where the category, payee, class, memo or split can be changed. Undo there voids this entry and puts the line back in For review.',
        h('div', { class: 'bank-edit-actions' },
          button('Edit in Banking', { kind: 'primary', icon: 'edit', onClick: () => openInBanking(bankLinks(original).posted[0], { edit: true }) }),
          button('Undo in Banking', { onClick: () => openInBanking(bankLinks(original).posted[0]) })))));
    return undefined;
  }

  // ---- classes: what the cells offer. Accounts and names are pickers; each can add a new one without leaving the entry.
  const classLabel = (k) => (k.parent ? `${k.parent}:${k.name}` : k.name);
  const classOptions = (keep) => [['', ''], ...classes.filter((k) => k.active || k.id === keep).map((k) => [k.id, classLabel(k)])];
  const withClass = classes.some((k) => k.active) || !!(original && original.lines.some((ln) => ln.class));

  // ---- header band
  const dateBox = dateInput(original ? original.txn_date : today(), { 'aria-label': 'Journal date' });
  const docLabel = original && original.kind !== 'journal' ? 'Ref no.' : 'Journal no.';
  const docBox = input({ value: original ? original.doc_number || '' : String(next.number), maxlength: 40, 'aria-label': docLabel });
  const payeeBox = contactPicker({ contacts, value: original ? original.contact : null, placeholder: '', allowAdd: true });
  payeeBox.input.setAttribute('aria-label', 'Name');
  const memoBox = h('textarea', { class: 'input', rows: 4, maxlength: 2000, 'aria-label': 'Memo' }, original ? original.memo || '' : '');
  const reasonBox = input({ placeholder: 'Why is this entry being corrected?', maxlength: 300, 'aria-label': 'Reason for the correction' });
  const dateHint = h('div', { class: 'je-hint' });
  const note = errorNote();
  const closed = ctx.book.closed_through || null;
  const titleText = () => (original ? `${kindTitle(original.kind)} #${original.number}` : `Journal Entry #${docBox.value.trim() || next.number}`);

  function checkDate() {
    const bad = !!closed && !!dateBox.value && dateBox.value <= closed;
    dateBox.classList.toggle('je-invalid', bad);
    dateHint.classList.toggle('je-hint-bad', bad);
    dateHint.textContent = closed ? `Books are closed through ${fmtDate(closed)}.` : '';
  }
  dateBox.addEventListener('change', checkDate);

  // ---- the grid
  const rows = [];
  const tbody = h('tbody');
  const debitTotal = h('td', { class: 'num' });
  const creditTotal = h('td', { class: 'num' });

  const amountOf = (box) => parseMoney(box.value);
  const used = (r) => !!(r.picker.value || r.debit.value.trim() || r.credit.value.trim() || r.desc.value.trim() || r.name.value || (r.cls && r.cls.value));

  function totals() {
    let debits = 0;
    let credits = 0;
    for (const r of rows) {
      debits += Math.max(amountOf(r.debit) || 0, 0);
      credits += Math.max(amountOf(r.credit) || 0, 0);
    }
    return { debits, credits, off: debits - credits };
  }

  // totals under the grid, and whether the entry can be saved: the footer says what stops it
  function sync() {
    const t = totals();
    debitTotal.textContent = money(t.debits);
    creditTotal.textContent = money(t.credits);
    const bare = rows.some((r) => (r.debit.value.trim() || r.credit.value.trim()) && !r.picker.value);
    const msg = t.off ? `Out of balance by ${money(Math.abs(t.off))}` : bare ? 'Choose an account on every line with an amount' : '';
    foot.setState({ ok: t.debits > 0 && !msg, msg });
  }

  function renumber() {
    rows.forEach((r, i) => { r.no.textContent = String(i + 1); });
  }

  // an amount cell: tidy what was typed when the cell is left; a negative amount belongs in the other column
  function tidy(box, other) {
    const text = box.value.trim();
    box.classList.remove('je-invalid');
    if (!text) { box.value = ''; return; }
    const cents = parseMoney(text);
    if (cents === null) { box.classList.add('je-invalid'); return; }
    if (cents === 0) box.value = '';
    else if (cents < 0) { box.value = ''; other.value = money(-cents, { dollar: false }); other.classList.remove('je-invalid'); }
    else box.value = money(cents, { dollar: false });
    sync();
  }

  // what a line holds, in the shape addRow takes (for Duplicate line)
  const copyOf = (r) => ({ account_id: r.picker.value, amount_cents: (amountOf(r.debit) || 0) - (amountOf(r.credit) || 0),
    description: r.desc.value, contact: r.name.value, class_id: r.cls ? r.cls.value : '' });

  function addRow(line, after) {
    const r = {};
    r.no = h('td', { class: 'c-n' });
    r.picker = accountPicker({ accounts, value: line ? line.account_id : null, placeholder: '', allowAdd: true, onChange: (a) => {
      // a fresh line picks up what the entry is out of balance by, on the side that balances it
      if (a && !r.debit.value.trim() && !r.credit.value.trim()) {
        const { off } = totals();
        if (off > 0) r.credit.value = money(off, { dollar: false });
        else if (off < 0) r.debit.value = money(-off, { dollar: false });
      }
      sync();
    } });
    r.picker.input.setAttribute('aria-label', 'Account');
    r.debit = input({ class: 'input al-right', inputmode: 'decimal', 'aria-label': 'Debit', value: line && line.amount_cents > 0 ? money(line.amount_cents, { dollar: false }) : '' });
    r.credit = input({ class: 'input al-right', inputmode: 'decimal', 'aria-label': 'Credit', value: line && line.amount_cents < 0 ? money(-line.amount_cents, { dollar: false }) : '' });
    r.desc = input({ 'aria-label': 'Description', maxlength: 500, value: line ? line.description || '' : '' });
    r.name = contactPicker({ contacts, value: line ? line.contact : null, placeholder: '', allowAdd: true });
    r.name.input.setAttribute('aria-label', 'Name');
    if (withClass) {
      const cls = line && line.class_id ? classes.find((k) => k.id === line.class_id) : line && line.class ? classes.find((k) => k.name === line.class) : null;
      r.cls = select(classOptions(cls ? cls.id : null), cls ? cls.id : '', { 'aria-label': 'Class' });
    }
    r.debit.addEventListener('input', () => { if (r.debit.value.trim()) { r.credit.value = ''; r.credit.classList.remove('je-invalid'); } sync(); });
    r.credit.addEventListener('input', () => { if (r.credit.value.trim()) { r.debit.value = ''; r.debit.classList.remove('je-invalid'); } sync(); });
    r.debit.addEventListener('blur', () => tidy(r.debit, r.credit));
    r.credit.addEventListener('blur', () => tidy(r.credit, r.debit));
    r.tr = h('tr', null, grip(), r.no, h('td', { class: 'je-account' }, r.picker.el), h('td', null, r.debit), h('td', null, r.credit),
      h('td', null, r.desc), h('td', null, r.name.el), r.cls ? h('td', null, r.cls) : null,
      lineTools({
        dup: () => { addRow(copyOf(r), r); sync(); },
        remove: () => {
          rows.splice(rows.indexOf(r), 1);
          r.tr.remove();
          while (rows.length < 2) addRow();
          renumber();
          sync();
        },
      }));
    const at = after ? rows.indexOf(after) + 1 : rows.length;
    rows.splice(at, 0, r);
    tbody.insertBefore(r.tr, after ? after.tr.nextSibling : null);
    renumber();
    return r;
  }

  // typing in the last line adds the next one, so there is always an empty line to move into
  function grow() {
    if (rows.length && used(rows[rows.length - 1])) addRow();
  }
  tbody.addEventListener('input', grow);
  tbody.addEventListener('change', grow);
  dragRows(tbody, rows, renumber);

  // Enter moves down the column (adding a line at the bottom); up and down arrows move between lines in the plain cells.
  // In an account cell with its list open, the picker takes Enter and the arrows first.
  tbody.addEventListener('keydown', (e) => {
    const down = e.key === 'Enter' || e.key === 'ArrowDown';
    if ((!down && e.key !== 'ArrowUp') || e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey) return;
    const cell = e.target.closest('td');
    if (!cell || e.target.matches('button')) return;
    if (e.key !== 'Enter' && (e.target.matches('select') || e.target.matches('.combo-input') || e.target.hasAttribute('list'))) return;
    const tr = cell.parentElement;
    const col = [...tr.children].indexOf(cell);
    let nextRow = down ? tr.nextElementSibling : tr.previousElementSibling;
    if (!nextRow && e.key === 'Enter') { addRow(); nextRow = tr.nextElementSibling; }
    if (!nextRow) return;
    e.preventDefault();
    const target = nextRow.children[col].querySelector('input, select');
    if (target) { target.focus(); if (target.select) target.select(); }
  });

  function reset(lines) {
    rows.length = 0;
    tbody.replaceChildren();
    (lines || []).forEach((ln) => addRow(ln));
    while (rows.length < START_ROWS) addRow();
    if (lines && used(rows[rows.length - 1])) addRow();
    sync();
  }

  // ---- collect and save
  function collect() {
    if (!dateBox.value) throw new Error('The journal date is needed.');
    const lines = [];
    rows.forEach((r, i) => {
      if (!used(r)) return;
      const where = `Line ${i + 1}`;
      for (const box of [r.debit, r.credit]) {
        if (box.value.trim() && parseMoney(box.value) === null) throw new Error(`${where}: "${box.value.trim()}" is not an amount.`);
      }
      const debit = amountOf(r.debit) || 0;
      const credit = amountOf(r.credit) || 0;
      if (!r.picker.value) throw new Error(`${where} needs an account.`);
      if (!debit && !credit) throw new Error(`${where} needs a debit or a credit.`);
      const c = r.name.contact;
      lines.push({ account: r.picker.value, ...(debit ? { debit: dollars(debit) } : { credit: dollars(credit) }),
        description: r.desc.value.trim(), contact: c ? c.id : '', class: r.cls ? r.cls.value : '' });
    });
    if (lines.length < 2) throw new Error('An entry needs two lines or more.');
    const head = payeeBox.contact;
    const body = { date: dateBox.value, doc_number: docBox.value.trim(), memo: memoBox.value.trim(), lines };
    if (original) Object.assign(body, { contact: head ? head.id : '', reason: reasonBox.value.trim() });
    if (original && !body.reason) { reasonBox.focus(); throw new Error('Say why this entry is being corrected. The reason is kept with the void.'); }
    return { body };
  }

  const send = (body, dryRun) => api.bpost(original ? `/entries/${original.id}/replace` : '/entries', { ...body, dry_run: dryRun });
  const save = (how) => saveForm({ how, collect, send, original, noun: 'journal entry', foot, showError: note.show, leave,
    onNew: () => go('journal', { new: Date.now(), back: sentBack }),
    onStay: (saved) => go('journal', { edit: saved.entry_id, back: sentBack }) });

  const dirty = () => rows.some((r) => r.debit.value.trim() || r.credit.value.trim() || r.desc.value.trim()) || !!memoBox.value.trim();
  const close = async () => {
    if (!original && dirty() && !(await confirmDialog({ title: 'Leave this entry?', message: 'It has not been saved.', confirmLabel: 'Leave' }))) return;
    leave();
  };
  const foot = footer({ onCancel: close, onSave: save });

  const clearBtn = button('Clear all lines', { small: true, onClick: async () => {
    if (rows.some(used) && !(await confirmDialog({ title: 'Clear all lines?', message: 'Every line on this entry is emptied. Nothing in the book changes.', confirmLabel: 'Clear lines' }))) return;
    reset();
    note.show(null);
    rows[0].picker.focus();
  } });

  const F = frame(el, { title: titleText(), book: ctx.book, onClose: close,
    tools: h('a', { class: 'icon-btn', href: href('transactions', { kind: 'journal' }), 'aria-label': 'Recent journal entries', title: 'Recent journal entries' }, ticon('clock', 22)) });
  docBox.addEventListener('input', () => F.setTitle(titleText()));

  const labelled = (label, control, hint, cls) => h('label', { class: `tf-field${cls ? ` ${cls}` : ''}` }, h('span', null, label), control, hint || null);
  const heads = ['', '#', 'Account', 'Debits', 'Credits', 'Description', 'Name', ...(withClass ? ['Class'] : []), '', ''];
  const widths = ['28px', '34px', withClass ? '22%' : '24%', withClass ? '11%' : '13%', withClass ? '11%' : '13%', null, withClass ? '15%' : '18%', ...(withClass ? ['11%'] : []), '38px', '38px'];
  fill(F.body,
    h('div', { class: 'tf-top' },
      original ? h('div', { class: 'banner je-edit-banner' }, h('div', { class: 'je-edit-text' },
        h('strong', null, 'Entries are never changed in place. '),
        `Saving voids #${original.number} (it stays in the book, marked void) and posts what is below as a new entry linked to it.`),
        h('label', { class: 'inline-field je-reason' }, h('span', null, 'Reason for the correction *'), reasonBox)) : null,
      original && matchedWarning(original) ? h('div', { class: 'banner' }, icon('alert', 18), h('div', null, matchedWarning(original))) : null,
      note.el),
    h('div', { class: 'tf-band' }, labelled('Journal date', dateBox, dateHint), labelled(docLabel, docBox, null, 'tf-wide'),
      original && (original.kind !== 'journal' || original.contact) ? labelled('Name', payeeBox.el, null, 'tf-w300') : null),
    h('div', { class: 'tf-pad' },
      h('div', { class: 'je-scroll' }, h('table', { class: 'tf-lines' },
        h('colgroup', null, widths.map((w) => h('col', { style: w ? { width: w } : null }))),
        h('thead', null, h('tr', null, heads.map((t) => h('th', { scope: 'col', class: t === 'Debits' || t === 'Credits' ? 'num' : null }, t)))),
        tbody,
        h('tfoot', null, h('tr', { class: 'tot' }, h('td', { colspan: 3, class: 'tot-label' }, 'Total'), debitTotal, creditTotal, h('td', { colspan: heads.length - 5 }))))),
      h('div', { class: 'tf-under' }, button('Add lines', { small: true, onClick: () => { const r = addRow(); addRow(); addRow(); addRow(); r.picker.focus(); } }), clearBtn),
      h('div', { class: 'tf-below' }, labelled('Memo', memoBox))));
  F.setFoot(foot.el);

  const cleared = () => { if (note.el.firstChild) note.show(null); };   // a refusal stays up until something is changed
  F.body.addEventListener('input', cleared);
  F.body.addEventListener('change', cleared);
  checkDate();
  reset(original ? original.lines : ctx.query.account ? [{ account_id: ctx.query.account, amount_cents: 0 }] : null);
  const firstEmpty = rows.find((r) => !used(r)) || rows[0];
  requestAnimationFrame(() => (original ? reasonBox : ctx.query.account ? rows[0].debit : firstEmpty.picker).focus());
  return undefined;
}
