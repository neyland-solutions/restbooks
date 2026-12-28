// Bank connections: connect a book's banks through Plaid so their activity reaches Bank transactions by itself.
//
//   #/banking/feeds     GET /api/books/<book>/bank/feeds (the list_bank_feeds tool)
//
// Connect a bank makes a link (start_bank_link) and opens it: only then is there a Plaid page, made for the person who
// opens it and good for 30 minutes. A link an agent or a colleague made waits here with an Open button. The bank login
// happens on Plaid's page, never here. "Check for finished links" saves the connection
// (check_bank_links). Then each bank account is linked to its ledger account from a start date
// (link_bank_feed_account). A bank that wants a new login is logged in again with Reconnect (reconnect_bank_feed),
// a link of the same kind that keeps the accounts and what they feed. Sync now pulls new lines in (sync_bank_feeds; the host also runs it daily).

import { api } from '/static/api.js';
import { h, add, fill, button, badge, card, field, dateInput, accountPicker, money, fmtDate, fmtDateTime, href, load, toast,
  confirmDialog, emptyState, plural } from '/static/ui.js';

export const title = 'Bank connections';

const save = (path, body = {}) => api.bpost(path, { ...body, dry_run: false });

const STATUS = { active: ['Connected', 'ok'], needs_attention: ['Needs attention', 'warn'] };

function linkRow(l, open) {
  return h('div', { class: 'bf-link' },
    h('span', null, h('strong', null, l.feed_id ? `Reconnect ${l.reconnects || 'the bank'}` : 'Connect a bank'), `. Made ${fmtDateTime(l.created_at)}, open until ${fmtDateTime(l.expires_at)}`),
    h('span', { class: 'grow' }),
    button('Open', { small: true, onClick: () => open(l.id) }));
}

function syncSummary(feedsOut) {
  const parts = [];
  for (const f of feedsOut) {
    if (f.error) { parts.push(`${f.institution || 'A bank'}: ${f.error}`); continue; }
    const added = (f.imported || []).reduce((n, i) => n + i.added, 0);
    parts.push(`${f.institution || 'Bank'}: ${plural(added, 'new line')}`
      + (f.look_at && f.look_at.length ? `, ${plural(f.look_at.length, 'line')} to look at` : '')
      + (f.not_linked ? `, ${plural(f.not_linked, 'line')} for accounts not linked` : ''));
  }
  return parts.join('. ') || 'No bank connections to sync.';
}

function accountRow(fa, accounts, redraw) {
  const name = h('div', null, h('strong', null, fa.name || 'Account'), fa.mask ? ` ...${fa.mask}` : '',
    h('div', { class: 'muted' }, [fa.subtype || fa.type, fa.balance_cents != null ? `bank balance ${money(fa.balance_cents)}` : null].filter(Boolean).join(', ')),
    fa.not_shared_since ? h('div', { class: 'bf-warn' }, `Not shared when the bank was reconnected (${fmtDate(fa.not_shared_since.slice(0, 10))}), so nothing arrives for it. Use Reconnect and tick this account.`) : null);
  if (fa.account_id) {
    return h('div', { class: 'bf-acct' }, name, h('span', { class: 'grow' }),
      h('div', null, `Feeds ${fa.account}`, h('div', { class: 'muted' }, fa.start_date ? `from ${fmtDate(fa.start_date)}` : 'all history')),
      button('Unlink', { small: true, onClick: async () => {
        if (!await confirmDialog({ title: `Unlink ${fa.name}?`, message: `New activity stops going to ${fa.account}. Lines already in Bank transactions stay.`, confirmLabel: 'Unlink' })) return;
        try { await save(`/bank/feeds/accounts/${fa.id}/unlink`); toast('Unlinked.'); redraw(); } catch (e) { toast(e.message, { kind: 'error' }); }
      } }));
  }
  const want = fa.type === 'credit' ? 'Credit Card' : fa.type === 'depository' ? 'Bank' : null;
  const picker = accountPicker({ accounts, placeholder: 'Choose the ledger account', allowEmpty: false,
    filter: (a) => (want ? a.type === want : a.type === 'Bank' || a.type === 'Credit Card') });
  const start = dateInput('', { 'aria-label': 'Start date' });
  return h('div', { class: 'bf-acct' }, name, h('span', { class: 'grow' }),
    field('Ledger account', picker.el), field('Start from', start, { hint: 'Blank: the day after the newest line already in that account' }),
    button('Link', { kind: 'primary', small: true, onClick: async () => {
      if (!picker.value) { toast('Choose the ledger account first.', { kind: 'error' }); return; }
      try {
        const r = (await save(`/bank/feeds/accounts/${fa.id}/link`, { account: picker.value, start_date: start.value })).result;
        toast(`${fa.name} feeds ${r.account}${r.start_date ? ` from ${fmtDate(r.start_date)}` : ''}. Sync to bring the lines in.`);
        redraw();
      } catch (e) { toast(e.message, { kind: 'error' }); }
    } }));
}

function feedCard(f, accounts, redraw, reconnectBank) {
  const [label, kind] = f.reconnect_soon ? ['Reconnect soon', 'warn'] : STATUS[f.status] || [f.status, 'neutral'];
  const sync = button('Sync now', { onClick: async () => {
    try { toast(syncSummary((await save('/bank/feeds/sync', { feed: f.id })).result.feeds), { ms: 8000 }); redraw(); }
    catch (e) { toast(e.message, { kind: 'error' }); }
  } });
  const attention = f.status === 'needs_attention' || f.reconnect_soon;
  const again = button('Reconnect', { kind: attention ? 'primary' : 'default', onClick: () => reconnectBank(f),
    title: 'Log in to this bank again on Plaid\'s page. The accounts keep feeding the same ledger accounts.' });
  const remove = button('Remove', { onClick: async () => {
    if (!await confirmDialog({ title: `Remove ${f.institution || 'this bank'}?`, danger: true, confirmLabel: 'Remove',
      message: 'The connection ends at Plaid and its accounts stop feeding. Lines already in Bank transactions stay. To connect it again, start a new link.' })) return;
    try { await save(`/bank/feeds/${f.id}/remove`); toast('Connection removed.'); redraw(); } catch (e) { toast(e.message, { kind: 'error' }); }
  } });
  return card(f.institution || 'Bank', [
    h('div', { class: 'bf-status' }, badge(label, kind),
      h('span', { class: 'muted' }, f.last_sync_at ? ` Last synced ${fmtDateTime(f.last_sync_at)}` : ' Not synced yet')),
    f.reconnect_soon ? h('p', { class: 'bf-warn' }, `The bank's permission runs out ${fmtDateTime(f.access_ends_at)}, and new activity stops then. Use Reconnect before that.`)
      : attention ? h('p', { class: 'bf-warn' }, (f.last_error || 'The bank needs the client to log in again.')
      + ' Use Reconnect.') : null,
    ...f.accounts.map((fa) => accountRow(fa, accounts, redraw)),
  ], { actions: attention ? [again, sync, remove] : [sync, again, remove] });
}

export async function render(el, ctx) {
  const holder = h('div', { class: 'bf' });
  let accounts = [];

  const draw = () => load(holder, async () => {
    accounts = await api.accounts();
    return api.bget('/bank/feeds');
  }, (data) => {
    if (!data.set_up) {
      add(holder, emptyState('Bank feeds are not set up',
        'This server has no Plaid keys. The firm\'s own Plaid keys go in PLAID_CLIENT_ID and PLAID_SECRET, and LEDGER_FEED_KEY '
        + 'holds the key that encrypts bank connections. Until then, upload bank files on Bank transactions.'));
      return;
    }
    if (data.open_links.length) {
      add(holder, card('Links waiting to be finished', [
        h('p', { class: 'muted' }, 'A finished link is normally saved by itself within minutes; reload this page to see it. If it is not here, check for finished links the same day: Plaid keeps one for six hours.'),
        ...data.open_links.map((l) => linkRow(l, openPlaid)),
      ], { actions: [button('Check for finished links', { kind: 'primary', onClick: check })] }));
    }
    if (!data.feeds.length && !data.open_links.length) {
      add(holder, emptyState('No banks connected',
        'Connect a bank to bring its activity into Bank transactions every day. You log in to the bank on Plaid\'s page.'));
    }
    for (const f of data.feeds) add(holder, feedCard(f, accounts, draw, (feed) => openLink(`/bank/feeds/${feed.id}/reconnect`)));
  });

  // The tab is opened first, while the click still counts, so the browser does not block it.
  async function openPlaid(id, tab = window.open('about:blank', '_blank')) {
    if (tab) tab.opener = null;
    try {
      const r = (await save(`/bank/feeds/links/${id}/open`)).result;
      if (r.finished) {
        if (tab) tab.close();
        toast('This link was finished already, and is saved now.');
      } else if (tab) {
        tab.location.replace(r.url);
        toast('Plaid opened in a new tab. It stays open for 30 minutes.', { ms: 8000 });
      } else location.assign(r.url);
      draw();
    } catch (e) { if (tab) tab.close(); toast(e.message, { kind: 'error' }); draw(); }
  }

  async function openLink(path) {
    const tab = window.open('about:blank', '_blank');
    try { await openPlaid((await save(path)).result.link_id, tab); }
    catch (e) { if (tab) tab.close(); toast(e.message, { kind: 'error' }); }
  }

  async function check() {
    try {
      const r = (await save('/bank/feeds/check')).result;
      const fresh = r.linked.filter((l) => !l.reconnected), back = r.linked.filter((l) => l.reconnected);
      const said = [fresh.length ? `${plural(fresh.length, 'bank')} connected. Link each account to its ledger account.` : null,
        ...back.map((l) => `${l.institution || 'The bank'} is reconnected. Sync to bring in what was missed.`
          + (l.no_longer_shared.length ? ` Not shared this time: ${l.no_longer_shared.join(', ')}.` : ''))].filter(Boolean);
      toast(said.join(' ') || r.note || r.next || 'Nobody has finished a link yet.', { ms: 8000 });
      draw();
    } catch (e) { toast(e.message, { kind: 'error' }); }
  }

  add(el,
    h('nav', { class: 'bt-crumb no-print', 'aria-label': 'Breadcrumb' }, h('a', { href: href('overview') }, 'Accounting'), h('span', null, '/'),
      h('a', { href: href('banking') }, 'Bank transactions'), h('span', null, '/'), 'Bank connections'),
    h('div', { class: 'page-header' }, h('div', { class: 'page-header-text' }, h('h1', null, 'Bank connections')),
      h('div', { class: 'page-actions' }, button('Check for finished links', { onClick: check }), button('Connect a bank', { kind: 'primary', onClick: () => openLink('/bank/feeds/link') }))),
    holder);
  await draw();
}
