// Expense, Check, Credit card credit, Bank deposit, Transfer and Pay down credit card: the everyday forms. One file,
// because they share nearly everything. Full screen: the shell steps aside.
//
//   #/expense   #/check   #/cc-credit   #/deposit   #/transfer   #/cc-payment      ?new=1: a new, empty one
//   ?account=<id>          new, with that account filled in: the bank or card account when it is one the form takes
//                          there, else the first line's account (a transfer: the account the money leaves)
//   ?edit=<entry id>       correct an entry: the form opens filled in; saving voids the original (it stays in the
//                          book, marked void) and posts the corrected one linked to it. An entry that does not fit
//                          its form, or that Banking added, goes to the journal entry screen, which handles both.
//   &back=<path?query>     where Close, Cancel and "Save and close" return to (default: the page the form was
//                          opened from)
//
// What is typed here is not debits and credits. POST /forms/<kind> turns it into signed lines (the bank or card side
// first) and posts them with the same post_entry or replace_entry call the agent tools make. A save runs the dry run
// first (the whole write, rolled back) and posts only when that passes; a correction asks once more before it voids.
// A credit card credit is stored as an expense on the card with its lines turned round, as Banking stores one, so an
// expense that reads that way opens here.

import { api } from '/static/api.js';
import { h, fill, button, input, select, dateInput, icon, accountPicker, contactPicker, money, parseMoney, dollars, fmtDate,
  today, href, go, confirmDialog, spinner, errorBox, emptyState } from '/static/ui.js';
import { kindLabel, bankLinks, matchedWarning, cameFrom, formRoute, FORM_ROUTES } from '/static/entry.js';
import { frame, footer, saveForm, grip, lineTools, dragRows, errorNote, ticon } from '/static/txnform.js';

export const title = 'Transaction';
export const fullScreen = true;

const START_ROWS = 2;

// What differs between the forms. api: the kind POST /forms/<kind> takes. types: the account types the main account may be.
const FORMS = {
  expense: { api: 'expense', name: 'Expense', lower: 'expense', account: 'Payment account', types: ['Bank', 'Credit Card'], date: 'Payment date', doc: 'Ref no.',
    lines: 'Category details', lineAccount: 'Category', newLineType: 'Expense', payeeKind: 'vendor', payeeHint: 'Who did you pay?', recent: 'expense',
    needAccount: 'Choose the account this was paid from.' },
  check: { api: 'check', name: 'Check', lower: 'check', account: 'Bank account', types: ['Bank'], date: 'Payment date', doc: 'Check no.',
    lines: 'Category details', lineAccount: 'Category', newLineType: 'Expense', payeeKind: 'vendor', payeeHint: 'Who did you pay?', recent: 'check',
    needAccount: 'Choose the bank account the check is written on.' },
  'cc-credit': { api: 'card_credit', name: 'Credit Card Credit', lower: 'credit card credit', account: 'Credit card account', types: ['Credit Card'], date: 'Payment date',
    doc: 'Ref no.', lines: 'Category details', lineAccount: 'Category', newLineType: 'Expense', payeeKind: 'vendor', payeeHint: 'Who gave the credit?', recent: 'expense',
    needAccount: 'Choose the credit card the credit is on.' },
  deposit: { api: 'deposit', name: 'Bank Deposit', lower: 'deposit', account: 'Account', types: ['Bank'], date: 'Date', doc: null,
    lines: 'Add funds to this deposit', lineAccount: 'Account', newLineType: 'Income', payeeKind: 'customer', recent: 'deposit',
    needAccount: 'Choose the bank account the deposit goes into.' },
  transfer: { api: 'transfer', name: 'Transfer', lower: 'transfer', date: 'Date', doc: null, recent: 'transfer' },
  'cc-payment': { api: 'card_payment', name: 'Pay down credit card', lower: 'credit card payment', date: 'Date of payment', doc: null, recent: 'card_payment' },
};

export async function render(el, ctx) {
  const kind = ctx.path;
  const F = FORMS[kind];
  document.title = `${F.name} - ${ctx.book.name} - Ledger`;
  el.append(spinner());
  const editId = ctx.query.edit || null;
  const sentBack = ctx.query.back && !FORM_ROUTES.test(ctx.query.back) ? ctx.query.back : null;
  const leave = () => { location.hash = `#/${sentBack || cameFrom() || 'transactions'}`; };
  let accounts, contacts, classes, types, original;
  try {
    [accounts, contacts, classes, types, original] = await Promise.all([
      api.accounts(), api.bget('/contacts', { limit: 5000 }), api.bget('/classes'), api.accountTypes(),
      editId ? api.bget(`/entries/${encodeURIComponent(editId)}`) : null]);
  } catch (e) {
    fill(el, errorBox(e, () => go(kind, ctx.query, { replace: true })), h('p', null, button('Close', { onClick: leave })));
    return undefined;
  }

  if (original && original.voided_at) {
    const V = frame(el, { title: `${F.name} #${original.number}`, book: ctx.book, onClose: leave });
    V.body.append(h('div', { class: 'tf-pad' }, emptyState(`${kindLabel(original.kind)} #${original.number} is void.`,
      'A void entry cannot be corrected. Enter a new one instead.', button(`New ${F.lower}`, { kind: 'primary', onClick: () => go(kind, { new: 1, back: sentBack }) }))));
    return undefined;
  }
  // Not this form's to correct: Banking added it, or it is built another way. The journal entry screen takes both.
  if (original && (bankLinks(original).posted.length || !original.form)) {
    go('journal', { edit: original.id, back: sentBack }, { replace: true });
    return undefined;
  }
  let form = original ? original.form : null;
  if (form) {
    let want = formRoute(form.kind);
    if (want === 'expense') {      // an expense on a card that puts money back is a credit card credit
      const paid = accounts.find((a) => a.id === form.account_id);
      if (paid && paid.type === 'Credit Card' && form.lines.reduce((s, ln) => s + ln.amount_cents, 0) < 0) want = 'cc-credit';
    }
    if (want !== kind) {
      go(want, { edit: original.id, back: sentBack }, { replace: true });
      return undefined;
    }
    if (kind === 'cc-credit') form = { ...form, lines: form.lines.map((ln) => ({ ...ln, amount_cents: -ln.amount_cents })) };
  }

  const typeOf = (name) => types.find((t) => t.name === name) || { normal_sign: 1, statement: 'BS' };
  const onBalanceSheet = (a) => typeOf(a.type).statement === 'BS';
  const balanceSheetTypes = types.filter((t) => t.statement === 'BS').map((t) => t.name);
  const given = !original && ctx.query.account ? accounts.find((a) => a.id === ctx.query.account) || null : null;

  // ---- what every form has: date, memo, the reason when correcting, the message line
  const dateBox = dateInput(original ? original.txn_date : today(), { 'aria-label': F.date });
  const memoBox = h('textarea', { class: 'input', rows: 4, maxlength: 2000, 'aria-label': 'Memo' }, original ? original.memo || '' : '');
  const reasonBox = input({ placeholder: `Why is this ${F.lower} being corrected?`, maxlength: 300, 'aria-label': 'Reason for the correction' });
  const docBox = F.doc ? input({ value: original ? original.doc_number || '' : '', maxlength: 40, 'aria-label': F.doc }) : null;
  const dateHint = h('div', { class: 'je-hint' });
  const note = errorNote();
  const amountBig = h('strong', null, money(0));
  const closed = ctx.book.closed_through || null;

  function checkDate() {
    const bad = !!closed && !!dateBox.value && dateBox.value <= closed;
    dateBox.classList.toggle('je-invalid', bad);
    dateHint.classList.toggle('je-hint-bad', bad);
    dateHint.textContent = closed ? `Books are closed through ${fmtDate(closed)}.` : '';
  }
  dateBox.addEventListener('change', checkDate);

  let sync = () => {};     // set by the form below: totals, and whether it can be saved

  // An account picker for the head of the form, and its balance in the books beside it. With nothing chosen and
  // only one account that fits, that one is chosen.
  function headAccount(label, value, allowed, newTypes) {
    const bal = h('span', { class: 'tf-balance' });
    const show = (a) => { bal.textContent = a ? money((a.balance_cents || 0) * typeOf(a.type).normal_sign) : ''; };
    const fits = accounts.filter((a) => a.active !== false && allowed(a));
    if (!value && !original && fits.length === 1) value = fits[0].id;
    const picker = accountPicker({ accounts, value, allowEmpty: false, placeholder: 'Choose an account', filter: allowed,
      allowAdd: { types: newTypes }, onChange: (a) => { show(a); sync(); } });
    picker.input.setAttribute('aria-label', label);
    show(accounts.find((a) => a.id === value) || null);
    return { picker, bal };
  }

  const labelled = (label, control, hint, cls) => h('label', { class: `tf-field${cls ? ` ${cls}` : ''}` }, h('span', null, label), control, hint || null);
  const amountText = (cents) => money(cents, { dollar: false });

  // an amount box: tidy what was typed when the box is left. Returns the box; cents(box) reads it.
  const cents = (box) => parseMoney(box.value);
  function amountBox(value, label, attrs) {
    const box = input({ class: 'input al-right', inputmode: 'decimal', 'aria-label': label, value: value ? amountText(value) : '', ...(attrs || {}) });
    box.addEventListener('input', () => sync());
    box.addEventListener('blur', () => {
      const text = box.value.trim();
      box.classList.remove('je-invalid');
      if (!text) { box.value = ''; return; }
      const c = parseMoney(text);
      if (c === null) { box.classList.add('je-invalid'); return; }
      box.value = c === 0 ? '' : amountText(c);
      sync();
    });
    return box;
  }

  // ---- save: the same on every form
  const send = (body, dryRun) => api.bpost(`/forms/${F.api}`, { ...body, dry_run: dryRun });
  let collect = null;      // set by the form below: reads it into {body, keep} or throws
  let dirty = () => false;
  function gather() {
    if (!dateBox.value) throw new Error(`The ${F.date.toLowerCase()} is needed.`);
    const payload = collect();
    Object.assign(payload.body, { date: dateBox.value, memo: memoBox.value.trim(), doc_number: docBox ? docBox.value.trim() : (original && original.doc_number) || '' });
    if (original) {
      Object.assign(payload.body, { replaces: original.id, reason: reasonBox.value.trim() });
      if (!payload.body.reason) { reasonBox.focus(); throw new Error(`Say why this ${F.lower} is being corrected. The reason is kept with the void.`); }
    }
    return payload;
  }
  const save = (how) => saveForm({ how, collect: gather, send, original, noun: F.lower, foot, showError: note.show, leave,
    onNew: (payload) => go(kind, { new: Date.now(), account: payload.keep || null, back: sentBack }),
    onStay: (saved) => go(kind, { edit: saved.entry_id, back: sentBack }) });
  const close = async () => {
    if (!original && dirty() && !(await confirmDialog({ title: `Leave this ${F.lower}?`, message: 'It has not been saved.', confirmLabel: 'Leave' }))) return;
    leave();
  };
  const foot = footer({ onCancel: close, onSave: save });

  let band = null;         // the gray band under the title (the forms with lines)
  let pad;                 // the rest of the form
  let focusFirst;          // where the cursor starts
  let titleText = () => (original ? `${F.name} #${original.number}` : F.name);

  if (kind === 'transfer' || kind === 'cc-payment') {
    // ---- transfer and card payment: two accounts and an amount
    const pay = kind === 'cc-payment';
    const isBank = (a) => a.type === 'Bank';
    const isCard = (a) => a.type === 'Credit Card';
    // an account handed over from its register: a card is the one being paid, anything else the one the money leaves
    const intoGiven = !!given && isCard(given);
    const from = pay
      ? headAccount('What did you use to make this payment?', form ? form.from_account_id : given && isBank(given) ? given.id : null, isBank, ['Bank'])
      : headAccount('Transfer funds from', form ? form.from_account_id : given && onBalanceSheet(given) && !intoGiven ? given.id : null, onBalanceSheet, balanceSheetTypes);
    const to = pay
      ? headAccount('Which credit card did you pay?', form ? form.to_account_id : intoGiven ? given.id : null, isCard, ['Credit Card'])
      : headAccount('Transfer funds to', form ? form.to_account_id : intoGiven ? given.id : null, onBalanceSheet, balanceSheetTypes);
    const amount = amountBox(form ? form.amount_cents : 0, pay ? 'How much did you pay?' : 'Transfer amount', { placeholder: '0.00' });
    const payee = pay ? contactPicker({ contacts, value: form ? form.contact : null, placeholder: '', allowAdd: { kind: 'vendor' } }) : null;
    if (payee) payee.input.setAttribute('aria-label', 'Payee (optional)');
    sync = () => {
      const c = cents(amount);
      const same = !!from.picker.value && from.picker.value === to.picker.value;
      foot.setState({ ok: c > 0 && !!from.picker.value && !!to.picker.value && !same, msg: same ? 'Choose two different accounts' : '' });
    };
    collect = () => {
      if (!from.picker.value) { from.picker.focus(); throw new Error(pay ? 'Choose the bank account that paid.' : 'Choose the account the money leaves.'); }
      if (!to.picker.value) { to.picker.focus(); throw new Error(pay ? 'Choose the credit card that was paid.' : 'Choose the account the money goes to.'); }
      if (from.picker.value === to.picker.value) throw new Error('A transfer moves money between two different accounts.');
      const c = cents(amount);
      if (amount.value.trim() && c === null) throw new Error(`"${amount.value.trim()}" is not an amount.`);
      if (!c || c < 0) { amount.focus(); throw new Error(pay ? 'Enter the amount paid, above zero.' : 'Enter the amount to move, above zero. To move money the other way, swap the two accounts.'); }
      return { body: { from_account: from.picker.value, to_account: to.picker.value, amount: dollars(c), ...(pay ? { contact: payee.value || '' } : {}) },
        keep: pay ? to.picker.value : null };
    };
    dirty = () => !!(amount.value.trim() || memoBox.value.trim());
    const withBalance = (label, a) => h('div', { class: 'tf-row' }, labelled(label, a.picker.el, null, 'tf-w430'),
      h('div', { class: 'tf-field' }, h('span', null, 'Balance'), h('div', { class: 'tf-ro' }, a.bal)));
    const amountRow = h('div', { class: 'tf-row' }, labelled(pay ? 'How much did you pay?' : 'Transfer amount', amount, null, 'tf-w190'), labelled(F.date, dateBox, dateHint));
    pad = h('div', { class: 'tf-pad tf-simple' }, pay
      ? [withBalance('Which credit card did you pay?', to), h('div', { class: 'tf-row' }, labelled('Payee (optional)', payee.el, null, 'tf-w430')), amountRow,
        withBalance('What did you use to make this payment?', from)]
      : [withBalance('Transfer funds from', from), withBalance('Transfer funds to', to), amountRow],
    h('div', { class: 'tf-below' }, labelled('Memo', memoBox)));
    const order = pay ? [to.picker, amount, from.picker] : [from.picker, to.picker, amount];
    focusFirst = () => (original ? reasonBox : order.find((x) => !x.value) || amount).focus();
  } else {
    // ---- expense, check, credit card credit, deposit: the account, then a grid of lines
    const deposit = kind === 'deposit';
    const takes = (a) => F.types.includes(a.type);
    const head = headAccount(F.account, form ? form.account_id : given && takes(given) ? given.id : null, takes, F.types);
    const payee = deposit ? null : contactPicker({ contacts, value: form ? form.contact : null, placeholder: F.payeeHint, allowAdd: { kind: F.payeeKind } });
    if (payee) payee.input.setAttribute('aria-label', 'Payee');
    const classLabel = (k) => (k.parent ? `${k.parent}:${k.name}` : k.name);
    const classOptions = (keep) => [['', ''], ...classes.filter((k) => k.active || k.id === keep).map((k) => [k.id, classLabel(k)])];
    const withClass = classes.some((k) => k.active) || !!(form && form.lines.some((ln) => ln.class));

    const rows = [];
    const tbody = h('tbody');
    const totalEl = h('td', { class: 'num' });
    const used = (r) => !!(r.picker.value || r.amount.value.trim() || r.desc.value.trim() || (r.from && r.from.value) || (r.cls && r.cls.value));
    const total = () => rows.reduce((s, r) => s + (cents(r.amount) || 0), 0);
    sync = () => {
      const t = total();
      totalEl.textContent = money(t);
      totalEl.classList.toggle('neg', t < 0);
      amountBig.textContent = money(t);
      const bare = rows.some((r) => cents(r.amount) && !r.picker.value);
      const msg = bare ? `Choose ${deposit ? 'an account' : 'a category'} on every line with an amount` : t && !head.picker.value ? 'Choose the account' : '';
      foot.setState({ ok: t !== 0 && !msg, msg });
    };
    const renumber = () => rows.forEach((r, i) => { r.no.textContent = String(i + 1); });

    function addRow(line) {
      const r = {};
      r.no = h('td', { class: 'c-n' });
      if (deposit) {
        r.from = contactPicker({ contacts, value: line ? line.contact : null, placeholder: '', allowAdd: { kind: F.payeeKind } });
        r.from.input.setAttribute('aria-label', 'Received from');
      }
      r.picker = accountPicker({ accounts, value: line ? line.account_id : null, placeholder: '', allowAdd: { type: F.newLineType }, onChange: () => sync() });
      r.picker.input.setAttribute('aria-label', F.lineAccount);
      r.desc = input({ 'aria-label': 'Description', maxlength: 500, value: line ? line.description || '' : '' });
      r.amount = amountBox(line ? line.amount_cents : 0, 'Amount');
      if (withClass) {
        const k = line && line.class ? classes.find((x) => x.name === line.class) : null;
        r.cls = select(classOptions(k ? k.id : null), k ? k.id : '', { 'aria-label': 'Class' });
      }
      r.tr = h('tr', null, grip(), r.no, r.from ? h('td', null, r.from.el) : null, h('td', { class: 'je-account' }, r.picker.el), h('td', null, r.desc),
        h('td', null, r.amount), r.cls ? h('td', null, r.cls) : null,
        lineTools({ remove: () => {
          rows.splice(rows.indexOf(r), 1);
          r.tr.remove();
          if (!rows.length) addRow();
          renumber();
          sync();
        } }));
      rows.push(r);
      tbody.append(r.tr);
      renumber();
      return r;
    }

    // typing in the last line adds the next one, so there is always an empty line to move into
    const grow = () => { if (rows.length && used(rows[rows.length - 1])) addRow(); };
    tbody.addEventListener('input', grow);
    tbody.addEventListener('change', grow);
    dragRows(tbody, rows, renumber);

    // Enter moves down the column (adding a line at the bottom); up and down arrows move between lines in the plain
    // cells. In a picker cell with its list open, the picker takes Enter and the arrows first.
    tbody.addEventListener('keydown', (e) => {
      const down = e.key === 'Enter' || e.key === 'ArrowDown';
      if ((!down && e.key !== 'ArrowUp') || e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey) return;
      const cell = e.target.closest('td');
      if (!cell || e.target.matches('button')) return;
      if (e.key !== 'Enter' && (e.target.matches('select') || e.target.matches('.combo-input'))) return;
      const tr = cell.parentElement;
      const col = [...tr.children].indexOf(cell);
      let next = down ? tr.nextElementSibling : tr.previousElementSibling;
      if (!next && e.key === 'Enter') { addRow(); next = tr.nextElementSibling; }
      if (!next) return;
      e.preventDefault();
      const target = next.children[col].querySelector('input, select');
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

    collect = () => {
      if (!head.picker.value) { head.picker.focus(); throw new Error(F.needAccount); }
      const lines = [];
      rows.forEach((r, i) => {
        if (!used(r)) return;
        const where = `Line ${i + 1}`;
        if (r.amount.value.trim() && cents(r.amount) === null) throw new Error(`${where}: "${r.amount.value.trim()}" is not an amount.`);
        if (!r.picker.value) throw new Error(`${where} needs ${deposit ? 'an account' : 'a category'}.`);
        if (!cents(r.amount)) throw new Error(`${where} needs an amount.`);
        lines.push({ account: r.picker.value, amount: dollars(cents(r.amount)), description: r.desc.value.trim(), class: r.cls ? r.cls.value : '',
          ...(deposit ? { contact: r.from.value || '' } : {}) });
      });
      if (!lines.length) throw new Error(`Add at least one line with ${deposit ? 'an account' : 'a category'} and an amount.`);
      if (!total()) throw new Error('The lines add up to zero, so nothing would move in or out of the account.');
      return { body: { account: head.picker.value, lines, ...(deposit ? {} : { contact: payee.value || '' }) }, keep: head.picker.value };
    };
    dirty = () => rows.some((r) => r.amount.value.trim() || r.desc.value.trim()) || !!memoBox.value.trim();

    // a new check takes the next number after the highest one written on the account, until a number is typed
    if (kind === 'check') {
      titleText = () => (original ? `Check #${original.number}` : docBox.value.trim() ? `Check #${docBox.value.trim()}` : 'Check');
      let docTyped = !!original;
      docBox.addEventListener('input', () => { docTyped = true; shell.setTitle(titleText()); });
      const nextNumber = async () => {
        const account = head.picker.value;
        if (docTyped || !account) return;
        try {
          const found = await api.bget('/entries', { kind: 'check', account, limit: 50 });
          const numbers = found.map((e) => e.doc_number).filter((n) => /^\d{1,9}$/.test(n || '')).map(Number);
          if (!docTyped && head.picker.value === account) { docBox.value = numbers.length ? String(Math.max(...numbers) + 1) : ''; shell.setTitle(titleText()); }
        } catch (e) { /* no suggestion: the box stays as it is */ }
      };
      head.picker.el.addEventListener('change', nextNumber);
      nextNumber();
    }

    const clearBtn = button('Clear all lines', { small: true, onClick: async () => {
      if (rows.some(used) && !(await confirmDialog({ title: 'Clear all lines?', message: `Every line on this ${F.lower} is emptied. Nothing in the book changes.`, confirmLabel: 'Clear lines' }))) return;
      reset();
      note.show(null);
      rows[0].picker.focus();
    } });
    const heads = ['', '#', ...(deposit ? ['Received from'] : []), F.lineAccount, 'Description', 'Amount', ...(withClass ? ['Class'] : []), ''];
    const widths = ['28px', '34px', ...(deposit ? ['20%'] : []), deposit ? '22%' : '26%', null, '14%', ...(withClass ? ['16%'] : []), '38px'];
    const amountCol = heads.indexOf('Amount');
    band = h('div', { class: 'tf-band' },
      payee ? labelled('Payee', payee.el, null, 'tf-w300') : null, labelled(F.account, head.picker.el, null, 'tf-w300'),
      h('div', { class: 'tf-bal' }, 'Balance ', head.bal),
      deposit ? labelled(F.date, dateBox, dateHint) : null,
      h('div', { class: 'tf-amount' }, h('div', null, 'AMOUNT'), amountBig));
    pad = h('div', { class: 'tf-pad' },
      deposit ? null : h('div', { class: 'tf-row' }, labelled(F.date, dateBox, dateHint), labelled(F.doc, docBox, null, 'tf-w150')),
      h('h2', null, F.lines),
      h('div', { class: 'je-scroll' }, h('table', { class: 'tf-lines' },
        h('colgroup', null, widths.map((w) => h('col', { style: w ? { width: w } : null }))),
        h('thead', null, h('tr', null, heads.map((t, i) => h('th', { scope: 'col', class: i === amountCol ? 'num' : null }, t)))),
        tbody,
        h('tfoot', null, h('tr', { class: 'tot' }, h('td', { colspan: amountCol, class: 'tot-label' }, 'Total'), totalEl,
          h('td', { colspan: heads.length - amountCol - 1 }))))),
      h('div', { class: 'tf-under' }, button('Add lines', { small: true, onClick: () => { const r = addRow(); addRow(); addRow(); addRow(); (r.from || r.picker).focus(); } }), clearBtn),
      h('div', { class: 'tf-below' }, labelled('Memo', memoBox)));

    reset(form ? form.lines : given && !takes(given) ? [{ account_id: given.id, amount_cents: 0 }] : null);
    focusFirst = () => {
      const row = rows.find((r) => !used(r)) || rows[0];
      (original ? reasonBox : payee && !payee.value ? payee : !head.picker.value ? head.picker : (row.from || row.picker)).focus();
    };
  }

  const shell = frame(el, { title: titleText(), book: ctx.book, onClose: close,
    tools: h('a', { class: 'icon-btn', href: href('transactions', { kind: F.recent }), 'aria-label': 'Recent entries', title: 'Recent entries' }, ticon('clock', 22)) });
  fill(shell.body,
    h('div', { class: 'tf-top' },
      original ? h('div', { class: 'banner je-edit-banner' }, h('div', { class: 'je-edit-text' },
        h('strong', null, 'Entries are never changed in place. '),
        `Saving voids #${original.number} (it stays in the book, marked void) and posts what is below as a new ${F.lower} linked to it.`),
        h('label', { class: 'inline-field je-reason' }, h('span', null, 'Reason for the correction *'), reasonBox)) : null,
      original && matchedWarning(original) ? h('div', { class: 'banner' }, icon('alert', 18), h('div', null, matchedWarning(original))) : null,
      note.el),
    band, pad);
  shell.setFoot(foot.el);

  const cleared = () => { if (note.el.firstChild) note.show(null); };   // a refusal stays up until something is changed
  shell.body.addEventListener('input', cleared);
  shell.body.addEventListener('change', cleared);
  checkDate();
  sync();
  requestAnimationFrame(focusFirst);
  return undefined;
}
