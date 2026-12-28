// Calls to the local API, and the little shared state the pages need (the session and the current book).
//
//   import { api } from '/static/api.js';
//
//   api.get(path, params)          GET  /api/...               -> parsed JSON
//   api.post(path, body)           POST /api/...               -> parsed JSON (sends the session token)
//   api.bget(path, params)         GET  /api/books/<current book>/...       e.g. api.bget('/accounts', {type: 'Bank'})
//   api.bpost(path, body)          POST /api/books/<current book>/...       e.g. api.bpost('/accounts', {name, type, dry_run: true})
//   api.bfile(path, params)        GET a file for the current book          -> {blob, filename, info}
//   api.session()                  {product, firm, staff, today, data_home, hosted}
//   api.signOut()                  hosted only: end the session and go to the sign-in page
//   api.book()                     the current book {id, name, fiscal_year_start_month, closed_through, ...} or null
//   api.accounts({force})          the current book's active accounts (cached until api.changed('accounts'))
//   api.accountTypes()             [{name, classification, statement, normal_sign}] (cached)
//   api.changed(what)              drop a cache after a write: 'accounts', 'books'
//
// A refused call throws ApiError: its message is fit to show, .status is the HTTP status.
// Writes: every POST body may carry dry_run. The server treats a missing dry_run as true, so a save must send
// dry_run: false. A dry run answers {dry_run: true, saved: false, would_return}; a save {saved: true, result}.

export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

const state = { session: null, book: null, cache: {} };

function url(path, params) {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params || {})) {
    if (v !== undefined && v !== null && v !== '') q.set(k, v === true ? '1' : v === false ? '0' : String(v));
  }
  const s = q.toString();
  return s ? `${path}?${s}` : path;
}

async function call(method, path, { params, body } = {}) {
  const init = { method, headers: {}, credentials: 'same-origin' };
  if (method !== 'GET') {
    init.headers['Content-Type'] = 'application/json';
    init.headers['X-Ledger-Token'] = state.session ? state.session.token : '';
    init.body = JSON.stringify(body || {});
  }
  let res;
  try {
    res = await fetch(url(path, params), init);
  } catch (e) {
    throw new ApiError('The Ledger server did not answer. Is it still running?', 0);
  }
  if (!res.ok) {
    let message = `The server answered ${res.status}.`;
    try {
      const data = await res.json();
      if (data && data.error) message = data.error;
      // Hosted: this needs a code from an authenticator app (ledger/mfa.py). To the code page, and back here after.
      if (data && data.mfa_needed) location.assign(`/mfa?next=${encodeURIComponent(location.pathname + location.search + location.hash)}`);
      // Hosted: the session ended (signed out elsewhere, or idle too long). Back to the sign-in page.
      else if (res.status === 401 && data && data.signed_out) location.assign('/login');
    } catch (e) { /* not JSON: keep the plain message */ }
    throw new ApiError(message, res.status);
  }
  return res;
}

function bookPath(path) {
  if (!state.book) throw new ApiError('Choose a book first.', 0);
  return `/api/books/${state.book.id}${path}`;
}

export const api = {
  async start() {
    state.session = await (await call('GET', '/api/session')).json();
    return state.session;
  },
  session: () => state.session,
  // Hosted only: end the session on the server, then go where it says (the sign-in page).
  async signOut() {
    const res = await call('POST', '/logout');
    location.assign((await res.json()).next || '/login');
  },
  book: () => state.book,
  setBook(book) {
    state.book = book || null;
    state.cache = { accountTypes: state.cache.accountTypes };
  },

  async get(path, params) { return (await call('GET', path, { params })).json(); },
  async post(path, body) { return (await call('POST', path, { body })).json(); },
  bget(path, params) { return api.get(bookPath(path), params); },
  bpost(path, body) { return api.post(bookPath(path), body); },
  bpath: bookPath,

  async bfile(path, params) {
    const res = await call('GET', bookPath(path), { params });
    const name = /filename="([^"]+)"/.exec(res.headers.get('Content-Disposition') || '');
    let info = null;
    try { info = JSON.parse(res.headers.get('X-Package-Info') || 'null'); } catch (e) { /* no info */ }
    return { blob: await res.blob(), filename: name ? name[1] : 'download', info };
  },

  accounts({ force = false } = {}) {
    if (force || !state.cache.accounts) {
      state.cache.accounts = api.bget('/accounts').catch((e) => { delete state.cache.accounts; throw e; });
    }
    return state.cache.accounts;
  },
  accountTypes() {
    if (!state.cache.accountTypes) {
      state.cache.accountTypes = api.get('/api/account-types').catch((e) => { delete state.cache.accountTypes; throw e; });
    }
    return state.cache.accountTypes;
  },
  changed(what) { delete state.cache[what]; },
};
