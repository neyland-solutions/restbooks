// The arithmetic behind the Better pages. No page and no server here, so tests/better_figures.mjs can run it in Node.
// Money is integer cents. Totals always come from the server; nothing here adds up a statement again, except a parent
// account with its sub-accounts (tree).

export function addMonths(ym, n) {
  const [y, m] = ym.split('-').map(Number);
  const k = y * 12 + (m - 1) + n;
  return `${String(Math.floor(k / 12)).padStart(4, '0')}-${String((k % 12) + 1).padStart(2, '0')}`;
}

export function monthName(ym, year = true) {
  const [y, m] = ym.split('-').map(Number);
  return new Date(y, m - 1, 1).toLocaleDateString('en-US', year ? { month: 'long', year: 'numeric' } : { month: 'long' });
}

// The month to show: the one asked for when it is a real month that is not in the future, else the one kept, else the last to end.
export function chooseMonth(asked, kept, todayIso) {
  const now = todayIso.slice(0, 7);
  const fits = (m) => /^\d{4}-(0[1-9]|1[0-2])$/.test(m || '') && m >= '1900-01' && m <= now;
  return fits(asked) ? asked : fits(kept) ? kept : addMonths(now, -1);
}

export function whole(cents) {
  const d = Math.round(Math.abs(cents) / 100);
  return `${cents < 0 && d ? '-' : ''}$${d.toLocaleString('en-US')}`;
}

// How a figure moved: {dir: 1 | 0 | -1, text}. A percentage only when it can be read as one: from an amount above zero, to
// one not below it, and not a jump of ten times or more. Otherwise the change in dollars.
export function change(now, was) {
  const d = now - was;
  if (!d) return { dir: 0, text: 'No change' };
  const dir = Math.sign(d);
  const dollars = Math.abs(d) < 100 ? 'under $1' : whole(Math.abs(d));
  if (was <= 0 || now < 0) return { dir, text: dollars };
  const p = (Math.abs(d) / was) * 100;
  return { dir, text: p < 1 ? 'under 1%' : p < 1000 ? `${Math.round(p)}%` : dollars };
}

// Round gridlines for a chart: {top, bottom, step} around zero, or null when there is nothing to draw.
export function scale(values) {
  const max = Math.max(0, ...values);
  const min = Math.min(0, ...values);
  if (max === min) return null;
  const raw = (max - min) / 4;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = Math.max(100, [1, 2, 2.5, 5, 10].map((x) => x * mag).find((x) => x >= raw * 0.999999));
  return { top: Math.ceil(max / step) * step, bottom: Math.floor(min / step) * step, step };
}

export function axisLabel(cents, step) {
  const d = Math.abs(cents) / 100;
  const s = step / 100;
  const short = (n) => String(Number(n.toFixed(2)));
  const text = !d ? '0' : s >= 250000 ? `${short(d / 1e6)}M` : s >= 1000 ? `${short(d / 1000)}K` : d.toLocaleString('en-US');
  return `${cents < 0 ? '-' : ''}$${text}`;
}

// Report rows ({account: 'Parent:Child', account_id, cents: [...]}) as a tree. Each node: {label, name, id, own, cents,
// children}. cents is the node with everything under it; own is what posted to the account itself (null: nothing did).
export function tree(rows) {
  const top = [];
  const seen = new Map();
  for (const r of rows) {
    const parts = r.account.split(':');
    let list = top;
    let node = null;
    parts.forEach((label, i) => {
      const name = parts.slice(0, i + 1).join(':');
      node = seen.get(name);
      if (!node) {
        node = { label, name, id: null, own: null, cents: r.cents.map(() => 0), children: [] };
        seen.set(name, node);
        list.push(node);
      }
      r.cents.forEach((c, k) => { node.cents[k] += c; });
      list = node.children;
    });
    node.id = r.account_id;
    node.own = node.own ? node.own.map((c, k) => c + r.cents[k]) : [...r.cents];
  }
  return top;
}
