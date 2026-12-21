// One entry in a drawer: header, lines, history, and what can be done with it. Opened from search, the general
// ledger, the register and the transaction list.
//
//   import { showEntry, ENTRIES_CHANGED } from '/static/entry.js';
//   showEntry(entryIdOrNumber, {actions})     actions(entry, drawer) -> array of footer buttons, in place of the usual
//                                             ones. The usual ones, on an entry that is not void: Edit and Void.
//
// Edit opens the entry's own form filled in (#/expense, #/check, #/deposit, #/transfer, #/cc-credit or #/cc-payment
// for those, else #/journal, each with ?edit=<id>): saving there voids this entry and posts the
// corrected one (entries are never changed in place). Void asks for a reason, checks it with a dry run, asks once
// more, then voids. After a void the window gets an ENTRIES_CHANGED event, so the page underneath can reload.
//
// An entry that Banking added from a bank line is not voided or corrected here: voiding it would leave the bank line
// pointing at a void entry. Its drawer sends you to Banking: Edit opens the line there in the Categorize editor
// (saving voids this entry, posts the corrected one and keeps the line pointing at it), and Undo voids the entry and
// puts the line back in For review.
// An entry a bank line was matched to can be voided or corrected, with a warning to undo the match afterwards.

import { api } from '/static/api.js';
import { h, add, drawer, table, money, fmtDate, fmtDateTime, badge, button, load, go, toast, askText, confirmDialog, plural, leafName, icon } from '/static/ui.js';

export const ENTRIES_CHANGED = 'ledger:entries-changed';

const KIND = { journal: 'Journal entry', expense: 'Expense', check: 'Check', deposit: 'Deposit', transfer: 'Transfer',
  card_payment: 'Credit card payment', payroll: 'Payroll', opening: 'Opening balance', import: 'Imported' };

// The full-screen entry forms, by route. FORM_ROUTES tests a path ("expense?new=1") for being one of them.
export const FORM_PAGES = ['journal', 'expense', 'check', 'deposit', 'transfer', 'cc-credit', 'cc-payment'];
export const FORM_ROUTES = new RegExp(`^(${FORM_PAGES.join('|')})(?![\\w-])`);

// The route of the form that takes an entry's shape (entry.form.kind, as forms.shape names it).
export function formRoute(kind) {
  return { card_payment: 'cc-payment', card_credit: 'cc-credit' }[kind] || kind;
}

// Where the person was before a form opened: the last page shown that is not a form. Close, Cancel and "Save and
// close" go back there. null when the app was opened straight on a form.
let lastPlace = null;
function notePlace() {
  const here = (location.hash || '').replace(/^#\/?/, '');
  if (here && !FORM_ROUTES.test(here)) lastPlace = here;
}
notePlace();
window.addEventListener('hashchange', notePlace);
export function cameFrom() {
  return lastPlace;
}

export function kindLabel(kind) {
  return KIND[kind] || kind || '';
}

// The bank lines Banking decided into an entry: posted (Banking added the entry from the line) and matched (the
// entry was already in the books and the line was matched to it).
export function bankLinks(entry) {
  const lines = (entry && entry.bank_lines) || [];
  return { all: lines, posted: lines.filter((x) => x.status === 'posted'), matched: lines.filter((x) => x.status === 'matched') };
}

// Banking, on the tab where a decided bank line is listed. edit: with that line open, ready to change its category.
export function openInBanking(line, { edit = false } = {}) {
  go('banking', { account: line.account_id, tab: 'done', line: edit ? line.id : undefined });
}

// What to do in Banking after an entry with matched bank lines is voided or corrected.
export function matchedWarning(entry) {
  const n = bankLinks(entry).matched.length;
  return n ? `${plural(n, 'bank line is', 'bank lines are')} matched to this entry and will still point at it once it is void. `
    + 'Afterwards, open Banking, find the line under Categorized and press Undo, so it goes back to For review.' : '';
}

// Open the form to correct an entry, coming back to the page that is showing now: the Expense, Check, Bank deposit,
// Transfer, Credit card credit or Pay down credit card screen when the entry fits one (entry.form says so), the
// journal entry screen for everything else.
export function editEntry(entry) {
  const here = (location.hash || '').replace(/^#\/?/, '');
  go(entry.form ? formRoute(entry.form.kind) : 'journal', { edit: entry.id, back: FORM_ROUTES.test(here) ? null : here });
}

// Void an entry: reason, dry run, one more question, save. Resolves true when it was voided.
export async function voidEntry(entry) {
  const name = `${kindLabel(entry.kind)} #${entry.number}`;
  const reason = await askText({ title: `Void ${name}?`, label: 'Reason',
    message: `A void entry stays in the book, marked void, and stops counting. This cannot be taken back. ${matchedWarning(entry)}`.trim(),
    placeholder: 'Why is it being voided?', confirmLabel: 'Check', danger: true });
  if (!reason) return false;
  try {
    await api.bpost(`/entries/${entry.id}/void`, { reason, dry_run: true });
  } catch (e) {
    toast(e.message, { kind: 'error', ms: 9000 });
    return false;
  }
  const yes = await confirmDialog({ title: `Void ${name}`, confirmLabel: 'Void it', danger: true,
    message: `Checked: it can be voided. ${name}, dated ${fmtDate(entry.txn_date)}, for ${money(entry.total_cents)} will be marked void with the reason "${reason}". ${matchedWarning(entry)}`.trim() });
  if (!yes) return false;
  try {
    await api.bpost(`/entries/${entry.id}/void`, { reason, dry_run: false });
  } catch (e) {
    toast(e.message, { kind: 'error', ms: 9000 });
    return false;
  }
  api.changed('accounts');
  if (bankLinks(entry).matched.length) toast(`${name} is void. Undo its bank match in Banking, under Categorized.`, { kind: 'info', ms: 12000 });
  else toast(`${name} is void.`);
  window.dispatchEvent(new CustomEvent(ENTRIES_CHANGED, { detail: { entry_id: entry.id } }));
  return true;
}

export function showEntry(ref, { actions } = {}) {
  const body = h('div');
  const d = drawer({ title: 'Transaction', body, width: 760, footer: [button('Close', { onClick: () => d.close() })] });
  load(body, () => api.bget(`/entries/${encodeURIComponent(ref)}`), (e) => {
    d.setTitle(`${kindLabel(e.kind)} #${e.number}`);
    const meta = (label, value) => h('div', null, h('span', { class: 'meta-label' }, label), value || h('span', { class: 'muted' }, 'None'));
    const debit = e.lines.filter((l) => l.amount_cents > 0).reduce((s, l) => s + l.amount_cents, 0);
    const credit = e.lines.filter((l) => l.amount_cents < 0).reduce((s, l) => s - l.amount_cents, 0);
    const lines = table({
      rows: e.lines,
      columns: [
        { key: 'line_no', label: '#', sortable: false, width: '36px' },
        { key: 'account', label: 'Account', sortable: false, class: 'wrap' },
        { key: 'description', label: 'Description', sortable: false, class: 'wrap' },
        { key: 'contact', label: 'Name', sortable: false },
        { key: 'class', label: 'Class', sortable: false },
        { key: 'debit', label: 'Debit', type: 'money', sortable: false, value: (l) => (l.amount_cents > 0 ? l.amount_cents : null) },
        { key: 'credit', label: 'Credit', type: 'money', sortable: false, value: (l) => (l.amount_cents < 0 ? -l.amount_cents : null) },
      ],
      footer: () => ['', 'Total', '', '', '', money(debit), money(credit)],
    });
    const bank = bankLinks(e);
    const lineText = (x) => `${fmtDate(x.txn_date)} ${x.description || ''} ${money(Math.abs(x.amount_cents))} ${x.amount_cents < 0 ? 'out of' : 'into'} ${leafName(x.account)}`;
    const toBanking = (x, label) => button(label, { kind: 'link', onClick: () => { d.close(); openInBanking(x); } });
    let bankNote = null;
    if (bank.all.length && e.voided_at) {
      bankNote = h('div', { class: 'banner banner-danger' }, icon('alert', 18), h('div', null,
        h('strong', null, `${plural(bank.all.length, 'bank line still points', 'bank lines still point')} at this void entry. `),
        'In Banking the line shows under Categorized, marked as pointing at a void entry. ', toBanking(bank.all[0], 'Open Banking'),
        h('ul', { class: 'change-list' }, bank.all.map((x) => h('li', null, lineText(x))))));
    } else if (bank.posted.length) {
      bankNote = h('div', { class: 'banner' }, icon('bank', 18), h('div', null,
        h('strong', null, 'Added from Banking. '),
        'Edit opens its bank line in Banking, where the category, payee, class, memo or split can be changed: this entry is then voided and the corrected one posted in its place. To take it out of the books, undo the line in Banking: that voids this entry and puts the line back in For review. ',
        h('ul', { class: 'change-list' }, bank.posted.map((x) => h('li', null, lineText(x))))));
    } else if (bank.matched.length) {
      bankNote = h('div', { class: 'banner' }, icon('bank', 18), h('div', null,
        h('strong', null, `${plural(bank.matched.length, 'bank line is', 'bank lines are')} matched to this entry. `),
        'If you void or correct it, undo the match in Banking afterwards so the line goes back to For review. ', toBanking(bank.matched[0], 'Open Banking'),
        h('ul', { class: 'change-list' }, bank.matched.map((x) => h('li', null, lineText(x))))));
    }
    add(body,
      e.voided_at ? h('div', { class: 'banner banner-danger' }, h('div', null, h('strong', null, `Void since ${fmtDate(e.voided_at)}. `), e.void_reason || '')) : null,
      bankNote,
      e.replaces_id ? h('div', { class: 'entry-link' }, 'This entry corrects an earlier one, which is kept void. ',
        button('Open the original', { kind: 'link', onClick: () => { d.close(); showEntry(e.replaces_id, { actions }); } })) : null,
      h('div', { class: 'entry-meta' },
        meta('Date', fmtDate(e.txn_date)), meta('Type', kindLabel(e.kind)), meta('Number in book', `#${e.number}`),
        meta('Name', e.contact), meta('Ref no.', e.doc_number), meta('Entered by', e.created_by),
        meta('Memo', e.memo), meta('Source', e.source), meta('Status', e.voided_at ? badge('Void', 'danger') : badge('Posted', 'ok'))),
      h('div', { class: 'entry-lines' }, lines.el),
      h('div', { class: 'section-title' }, 'History'),
      h('ul', { class: 'history' }, (e.history || []).map((x) => h('li', null,
        h('strong', null, x.action), ` by ${x.actor_name} (${x.actor_kind})${x.via ? ` via ${x.via}` : ''}, ${fmtDateTime(x.at)}`,
        x.after && x.after.reason ? `: ${x.after.reason}` : ''))));
    const close = button('Close', { onClick: () => d.close() });
    if (actions) d.setFooter(...actions(e, d), close);
    else if (!e.voided_at && bank.posted.length) {
      d.setFooter(
        h('div', { class: 'foot-left' },
          button('Undo in Banking', { icon: 'bank', title: 'Open Banking, where Undo voids this entry and puts its bank line back in For review',
            onClick: () => { d.close(); openInBanking(bank.posted[0]); } })),
        close,
        button('Edit', { kind: 'primary', icon: 'edit', title: 'Open its bank line in Banking to change the category, payee, class, memo or split',
          onClick: () => { d.close(); openInBanking(bank.posted[0], { edit: true }); } }));
    } else if (!e.voided_at) {
      d.setFooter(
        h('div', { class: 'foot-left' },
          button('Void', { kind: 'danger', title: 'Mark this entry void. It stays in the book.',
            onClick: async () => { if (await voidEntry(e)) { d.close(); showEntry(e.id); } } })),
        close,
        button('Edit', { kind: 'primary', icon: 'edit', title: 'Correct this entry: it is voided and a corrected one is posted',
          onClick: () => { d.close(); editEntry(e); } }));
    }
  });
  return d;
}
