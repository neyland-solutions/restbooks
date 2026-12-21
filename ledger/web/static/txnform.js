// What the full-screen entry forms share: journal entry (pages/journal.js) and expense, check, bank deposit, transfer,
// credit card credit and pay down credit card (pages/moneyform.js).
//
//   export const fullScreen = true         in the page: the shell (rail, menu, top bar) steps aside while it is open
//   frame(el, {title, book, tools, onClose}) -> {body, setTitle(text), setFoot(node)}
//       turns el into the full-screen frame: a title bar with the client's name and an X, a scrolling body, a footer
//   footer({onCancel, onSave}) -> {el, setState({ok, msg}), setBusy(on)}
//       Cancel on the left; on the right what stops the save ("Out of balance by $5.00"), Save (outlined) and the
//       primary split "Save and new" with "Save and close" under its arrow. onSave(how): 'stay' | 'new' | 'close'
//   saveForm({how, collect, send, original, noun, foot, showError, onNew, onStay, leave})
//       One save: collect() -> {body}, send(body, true) (the dry run: the whole write, rolled back), then
//       send(body, false). A correction (original) asks once more before it voids. Nothing is saved when the dry run
//       is refused; what the server said goes to showError.
//   lineTools(r, {dup, remove}) -> [td...]   the duplicate and delete cells of a grid line
//   grip() -> td                             the drag handle cell; dragRows(tbody, rows, after) makes the handles work
//   ticon(name, size)                        the icons only these screens use: copy, trash, grip, clock

import { api } from '/static/api.js';
import { h, svg, icon, menu, toast, confirmDialog } from '/static/ui.js';

const TICONS = {
  copy: 'M9 9h10v11H9zM5 15V4h10',
  trash: 'M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13M10 11v6M14 11v6',
  clock: 'M3 12a9 9 0 1 0 18 0a9 9 0 1 0-18 0M12 7v5l3 2',
};

export function ticon(name, size = 17) {
  if (name === 'grip') {
    return svg('svg', { viewBox: '0 0 24 24', width: size, height: size, class: 'icon tf-grip-ic', 'aria-hidden': 'true' },
      [[9, 6], [15, 6], [9, 12], [15, 12], [9, 18], [15, 18]].map(([cx, cy]) => svg('circle', { cx, cy, r: 1.6 })));
  }
  return svg('svg', { viewBox: '0 0 24 24', width: size, height: size, class: 'icon', 'aria-hidden': 'true' }, svg('path', { d: TICONS[name] }));
}

export function frame(el, { title, book, tools, onClose }) {
  el.className = 'full';
  const titleEl = h('h1', null, title);
  const body = h('div', { class: 'full-body' });
  const foot = h('div', { class: 'full-foot-slot' });
  el.replaceChildren(
    h('header', { class: 'full-head' }, tools || null, titleEl, h('span', { class: 'full-tag', title: 'Client' }, book.name), h('span', { class: 'grow' }),
      h('button', { class: 'icon-btn', type: 'button', 'aria-label': 'Close', title: 'Close', onClick: onClose }, icon('x', 22))),
    body, foot);
  return { body, setTitle: (text) => { titleEl.textContent = text; }, setFoot: (node) => foot.replaceChildren(node) };
}

export function footer({ onCancel, onSave }) {
  const msg = h('span', { class: 'full-oob', role: 'status' });
  const save = h('button', { type: 'button', class: 'btn btn-out', title: 'Save and stay on this transaction', onClick: () => onSave('stay') }, 'Save');
  const saveNew = h('button', { type: 'button', class: 'btn btn-primary', title: 'Save, then start another', onClick: () => onSave('new') }, 'Save and new');
  const more = h('button', { type: 'button', class: 'btn btn-primary', 'aria-haspopup': 'menu', 'aria-expanded': 'false', 'aria-label': 'More save options', title: 'More save options' }, icon('down', 16));
  more.addEventListener('click', () => {
    if (more.getAttribute('aria-expanded') === 'true') return;
    menu(more, [{ label: 'Save and close', onClick: () => onSave('close') }], { align: 'right' });
    const list = document.querySelector('#overlays .menu:last-child');      // the footer is at the bottom: open upward
    if (list) list.style.top = `${Math.max(8, more.getBoundingClientRect().top - list.offsetHeight - 4)}px`;
  });
  const buttons = [save, saveNew, more];
  let ok = true;
  let busy = false;
  const sync = () => { for (const b of buttons) b.disabled = busy || !ok; };
  const el = h('footer', { class: 'full-foot' },
    h('button', { type: 'button', class: 'btn btn-out', onClick: onCancel }, 'Cancel'), h('span', { class: 'grow' }), msg, save,
    h('div', { class: 'split-btn' }, saveNew, more));
  return {
    el,
    setState({ ok: fine, msg: text }) { ok = !!fine; msg.textContent = text || ''; sync(); },
    setBusy(on) { busy = !!on; sync(); },
    get busy() { return busy; },
  };
}

export async function saveForm({ how, collect, send, original, noun, foot, showError, onNew, onStay, leave }) {
  if (foot.busy) return;
  showError(null);
  let payload;
  try { payload = collect(); } catch (e) { showError(e.message); return; }
  foot.setBusy(true);
  try {
    await send(payload.body, true);
    if (original && !(await confirmDialog({ title: `Void #${original.number} and post the correction?`, confirmLabel: 'Void and repost',
      message: `Checked: it can be saved. #${original.number} stays in the book marked void, with the reason "${payload.body.reason}". What is on the screen posts as a new ${noun} linked to it.` }))) return;
    const saved = (await send(payload.body, false)).result;
    api.changed('accounts');
    toast(original ? `#${original.number} is void. The corrected ${noun} is #${saved.number}.` : `${noun.charAt(0).toUpperCase()}${noun.slice(1)} #${saved.number} saved.`);
    if (how === 'new') onNew(payload, saved);
    else if (how === 'close') leave();
    else onStay(saved, payload);
  } catch (e) {
    showError(e.message);
  } finally {
    foot.setBusy(false);
  }
}

export function grip() {
  return h('td', { class: 'c-grip', title: 'Drag to reorder', draggable: 'true' }, ticon('grip', 16));
}

export function lineTools({ dup, remove }) {
  const tool = (name, label, onClick) => h('td', { class: 'c-ic' }, h('button', { type: 'button', class: 'line-btn', tabindex: '-1', title: label, 'aria-label': label, onClick }, ticon(name)));
  return [dup ? tool('copy', 'Duplicate line', dup) : null, tool('trash', 'Delete line', remove)];
}

// Drag a line by its handle to another place. rows is the page's list of line objects ({tr, ...}), kept in step
// with the table; after() is called once the order changed.
export function dragRows(tbody, rows, after) {
  let moving = null;
  tbody.addEventListener('dragstart', (e) => {
    const handle = e.target.closest && e.target.closest('.c-grip');
    if (!handle) { e.preventDefault(); return; }
    moving = handle.parentElement;
    moving.classList.add('dragging');
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', '');
    if (e.dataTransfer.setDragImage) e.dataTransfer.setDragImage(moving, 12, 18);
  });
  tbody.addEventListener('dragover', (e) => {
    if (!moving) return;
    e.preventDefault();
    const over = e.target.closest('tr');
    if (!over || over === moving || over.parentElement !== tbody) return;
    const r = over.getBoundingClientRect();
    tbody.insertBefore(moving, e.clientY < r.top + r.height / 2 ? over : over.nextSibling);
  });
  tbody.addEventListener('drop', (e) => { if (moving) e.preventDefault(); });
  tbody.addEventListener('dragend', () => {
    if (!moving) return;
    moving.classList.remove('dragging');
    moving = null;
    const order = [...tbody.children];
    rows.sort((a, b) => order.indexOf(a.tr) - order.indexOf(b.tr));
    after();
  });
}

// "Not saved" above the form. Returns show(message | null).
export function errorNote() {
  const el = h('div', { class: 'je-note', role: 'alert' });
  const show = (message) => {
    el.replaceChildren(...(message ? [h('div', { class: 'banner banner-danger' }, h('div', null, h('strong', null, 'Not saved. '), message))] : []));
    if (message) el.scrollIntoView({ block: 'nearest' });
  };
  return { el, show };
}
