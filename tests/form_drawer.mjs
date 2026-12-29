// Run with pytest tests/test_form_drawer.py. Only the DOM methods used by the drawer are needed.
import assert from 'node:assert/strict';
import test from 'node:test';
import { setImmediate as tick } from 'node:timers/promises';

class Element extends EventTarget {
  children = [];
  style = {};
  classList = { add() {}, remove() {} };
  setAttribute() {}
  scrollIntoView() {}
  remove() {}
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.children = items; }
  querySelector(selector) { return selector === 'span' ? this.children[0] : null; }
  get textContent() { return this.children.map(c => c.textContent ?? c).join(''); }
  set textContent(text) { this.replaceChildren(text); }
  focus() {
    if (document.activeElement === this) return;
    document.activeElement?.dispatchEvent(new Event('blur'));
    document.activeElement = this;
  }
}

globalThis.Node = Element;
globalThis.document = Object.assign(new EventTarget(), {
  createElement: () => new Element(),
  createElementNS: () => new Element(),
  getElementById: () => new Element(),
  contains: () => true,
});
globalThis.requestAnimationFrame = callback => callback();
const { formDrawer } = await import('./ui.mjs');

function form(options = {}) {
  const field = new Element();
  field.value = 'First';
  const sent = [];
  let resolve, reject;
  const pending = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  const drawer = formDrawer({
    body: field,
    collect: () => ({ name: field.value }),
    submit(payload, dryRun) {
      sent.push([payload.name, dryRun]);
      if (sent.length === 1) return pending;
    },
    preview: (_, payload) => payload.name,
    ...options,
  });
  const [cancel, main] = drawer.footer.children;
  const note = drawer.body.children.at(-1);
  const click = () => main.dispatchEvent(new Event('click'));
  const edit = (name, type = 'input') => {
    field.value = name;
    drawer.body.dispatchEvent(new Event(type));
  };
  return { field, drawer, sent, resolve, reject, cancel, main, note, click, edit };
}

for (const event of ['input', 'change', 'custom']) {
  test(`a pending review cannot authorize a save after edits (${event})`, async () => {
    const f = form();
    f.click();
    await tick();
    assert.equal(f.main.disabled, true);
    if (event === 'custom') {
      f.field.value = 'Second';
      f.drawer.edited();
    } else f.edit('Second', event);
    f.resolve();
    await tick();
    assert.equal(f.main.disabled, false);
    assert.equal(f.main.textContent, 'Review');
    assert.equal(f.note.textContent, '');
    f.click();
    await tick();
    assert.match(f.note.textContent, /Second/);
    assert.equal(f.main.textContent, 'Save');
    f.edit('Final');
    assert.equal(f.main.textContent, 'Review');
    f.click();
    await tick();
    assert.match(f.note.textContent, /Final/);
    f.click();
    await tick();
    assert.deepEqual(f.sent, [['First', true], ['Second', true], ['Final', true], ['Final', false]]);
  });
}

test('an edit during collection cancels the dry run', async () => {
  const f = form();
  f.click();
  f.edit('Second');
  await tick();
  assert.deepEqual(f.sent, []);
  assert.equal(f.main.disabled, false);
});

test('a cancelled review cannot display its preview or take focus back', async () => {
  const f = form();
  f.click();
  await tick();
  f.cancel.dispatchEvent(new Event('click'));
  f.resolve();
  await tick();
  assert.equal(f.note.textContent, '');
  assert.notEqual(document.activeElement, f.main);
  assert.deepEqual(f.sent, [['First', true]]);
});

for (const edited of [false, true]) {
  test(`review errors are shown only for current values (edited: ${edited})`, async () => {
    const f = form();
    f.click();
    await tick();
    if (edited) f.edit('Second');
    f.reject(new Error('Invalid name'));
    await tick();
    assert.equal(f.note.textContent.includes('Invalid name'), !edited);
    assert.equal(f.main.disabled, false);
    assert.equal(f.main.textContent, 'Review');
  });
}

test('Enter during review cannot submit twice and a blur change leaves the preview intact', async () => {
  const f = form();
  // EventTarget has no bubbling. Dispatch at the listener with a text input as the target.
  const enter = () => {
    const event = Object.assign(new Event('keydown'), { key: 'Enter' });
    f.drawer.el.matches = selector => selector.startsWith('input');
    f.drawer.el.dispatchEvent(event);
  };
  enter();
  await tick();
  enter();
  f.drawer.body.matches = selector => selector.startsWith('input');
  f.drawer.body.dispatchEvent(new Event('change'));
  f.resolve();
  await tick();
  assert.equal(f.main.textContent, 'Save');
  assert.equal(document.activeElement, f.main);
  enter();
  await tick();
  assert.deepEqual(f.sent, [['First', true], ['First', false]]);
});

test('single-step forms still save directly', async () => {
  const f = form({ oneStep: true });
  f.click();
  await tick();
  f.resolve();
  await tick();
  assert.deepEqual(f.sent, [['First', false]]);
});

test('a picker clearing its selection on blur invalidates the review when Save takes focus', async () => {
  const f = form();
  f.click();
  await tick();
  f.field.focus();
  // The picker keeps typed text private and announces the new selection only on blur.
  f.field.addEventListener('blur', () => f.edit('', 'change'), { once: true });
  f.resolve();
  await tick();
  assert.equal(f.main.textContent, 'Review');
  assert.equal(f.note.textContent, '');
  f.click();
  await tick();
  assert.equal(f.main.textContent, 'Save');
  f.click();
  await tick();
  assert.deepEqual(f.sent, [['First', true], ['', true], ['', false]]);
});

test('a failed save cannot pull focus back to a closing drawer', async () => {
  const previous = new Element();
  previous.focus();
  let failSave;
  const f = form({
    submit(_, dryRun) {
      if (!dryRun) return new Promise((resolve, reject) => { failSave = reject; });
    },
  });
  f.click();
  await tick();
  assert.equal(document.activeElement, f.main);
  f.click();
  f.cancel.dispatchEvent(new Event('click'));
  assert.equal(document.activeElement, previous);
  failSave(new Error('Write failed'));
  await tick();
  assert.equal(document.activeElement, previous);
});
