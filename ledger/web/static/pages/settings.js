// Settings, kept small: the book's facts, closing the books, who you are, and the audit log.

import { api } from '/static/api.js';
import { h, add, card, pageHeader, button, field, input, dateInput, formDrawer, toast, table, load, fmtDate, fmtDateTime, presetRange } from '/static/ui.js';
import { refreshBooks } from '/static/app.js';

export const title = 'Settings';

const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];

function closeBooks(book, onSaved) {
  const through = dateInput(presetRange('last_month').end);
  const reason = input({ placeholder: 'Needed only when reopening a period' });
  formDrawer({
    title: 'Close the books',
    subtitle: book.closed_through ? `Closed through ${fmtDate(book.closed_through)} now` : 'Not closed now',
    body: [
      field('Close through', through, { required: true, hint: 'Nothing dated on or before this day can be posted or voided afterwards.' }),
      field('Reason', reason, { hint: 'An earlier date than the current one reopens a period and needs a reason.' }),
    ],
    saveLabel: 'Close the books',
    collect() {
      if (!through.value) throw new Error('Pick the date to close through.');
      return { through: through.value, reason: reason.value.trim() };
    },
    submit: (p, dryRun) => api.bpost('/close', { ...p, dry_run: dryRun }),
    preview: (r, p) => (book.closed_through && p.through < book.closed_through
      ? `This reopens the books from ${fmtDate(p.through)} to ${fmtDate(book.closed_through)}.`
      : `The books will be closed through ${fmtDate(p.through)}.`),
    onSaved: (r, p) => { toast(`Books closed through ${fmtDate(p.through)}.`); onSaved(); },
  });
}

export async function render(el, ctx) {
  const bookCard = h('div');
  const log = h('div');
  const s = ctx.session;
  const facts = (rows) => h('dl', { class: 'kv' }, rows.map(([k, v]) => [h('dt', null, k), h('dd', null, v || h('span', { class: 'muted' }, 'None'))]));

  function drawBook() {
    return load(bookCard, () => api.bget(''), (b) => {
      add(bookCard, facts([
        ['Name', b.name],
        ['Legal name', b.legal_name],
        ['Fiscal year starts', MONTHS[(b.fiscal_year_start_month || 1) - 1]],
        ['Closed through', b.closed_through ? fmtDate(b.closed_through) : 'Not closed'],
        ['Came from', b.source],
        ['Entries', `${b.entries} posted, ${b.voided_entries} void`],
        ['Accounts, classes, names', `${b.accounts}, ${b.classes}, ${b.contacts}`],
      ]), h('div', { style: { marginTop: '14px' } }, button('Close the books', { onClick: () => closeBooks(b, async () => { await refreshBooks(); drawBook(); drawLog(); }) })));
    });
  }

  function drawLog() {
    return load(log, () => api.bget('/audit', { limit: 100 }), (rows) => {
      log.append(table({
        rows, empty: 'Nothing has been written to this book yet.', maxHeight: '420px',
        columns: [
          { key: 'at', label: 'When', value: (x) => x.at, render: (x) => fmtDateTime(x.at) },
          { key: 'actor', label: 'Who' },
          { key: 'actor_kind', label: 'Kind' },
          { key: 'action', label: 'Did' },
          { key: 'table_name', label: 'To', value: (x) => x.table_name.replace(/_/g, ' ') },
          { key: 'via', label: 'Through' },
        ],
      }).el);
    });
  }

  add(el, pageHeader({ title: 'Settings', subtitle: ctx.book.name }),
    h('div', { class: 'dash' },
      card('This book', bookCard, { class: 'span-8' }),
      card('This session', facts([
        ['Firm', s.firm],
        ['Signed in as', s.staff],
        ['Data', s.data_home],
        ['Reach', 'This computer only (127.0.0.1)'],
      ]), { class: 'span-4' }),
      card('Audit log', log, { class: 'span-12 card-flush' })));
  drawBook();
  drawLog();
}
