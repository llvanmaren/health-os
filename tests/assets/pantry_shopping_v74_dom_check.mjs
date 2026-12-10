// Executable contract for the v74 manual shopping-list capture flow.
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');

function extractFunction(name) {
  const start = html.indexOf(`async function ${name}(`);
  assert.notEqual(start, -1, `${name} must exist`);
  const open = html.indexOf('{', start);
  let depth = 0;
  let quote = null;
  let escaped = false;
  for (let i = open; i < html.length; i += 1) {
    const char = html[i];
    if (escaped) { escaped = false; continue; }
    if (char === '\\') { escaped = true; continue; }
    if (quote) { if (char === quote) quote = null; continue; }
    // Comments are skipped before quotes are considered: an apostrophe in a
    // prose comment ("the owner's day") is not a string delimiter, and treating
    // it as one used to swallow the rest of the function and break extraction.
    if (char === '/' && html[i + 1] === '/') {
      const newline = html.indexOf('\n', i);
      assert.ok(newline >= 0, `unterminated line comment in ${name}`);
      i = newline;
      continue;
    }
    if (char === '/' && html[i + 1] === '*') {
      const end = html.indexOf('*/', i + 2);
      assert.ok(end >= 0, `unterminated block comment in ${name}`);
      i = end + 1;
      continue;
    }
    if (char === "'" || char === '"' || char === '`') { quote = char; continue; }
    if (char === '{') depth += 1;
    if (char === '}') {
      depth -= 1;
      if (depth === 0) return html.slice(start, i + 1);
    }
  }
  throw new Error(`unterminated ${name}`);
}

function scenario({ reject = false, refreshReject = false } = {}) {
  const events = [];
  const elements = {
    '#shopping-item-name': { value: 'Greek yogurt' },
    '#shopping-item-quantity': { value: '2' },
    '#shopping-item-unit': { value: 'package' },
    '#shopping-item-custom-unit': { value: '' },
    '#shopping-item-notes': { value: 'plain' },
    '#shopping-item-add-btn': {
      disabled: false,
      attrs: new Set(),
      setAttribute(name) { this.attrs.add(name); },
      removeAttribute(name) { this.attrs.delete(name); },
    },
    '#shopping-item-add-details': { open: true },
    '#shopping-list': {
      html: '',
      querySelector(selector) { return selector.includes('42') && this.html ? row : null; },
      insertAdjacentHTML(position, markup) { assert.equal(position, 'afterbegin'); this.html = markup + this.html; },
    },
  };
  const row = {
    focused: false,
    scrolled: false,
    scrollIntoView(options) { assert.equal(options.block, 'nearest'); this.scrolled = true; },
    focus(options) { assert.equal(options.preventScroll, true); this.focused = true; },
  };
  let apiCalls = 0;
  let resolveApi;
  const pendingApi = new Promise((resolve, rejectPromise) => {
    resolveApi = () => reject ? rejectPromise(new Error('Save failed')) : resolve({ item: { id: 42 } });
  });
  const context = {
    console,
    Number,
    JSON,
    Promise,
    textOrEmpty: value => String(value || '').trim(),
    numberOrNull: value => Number(value),
    selectedUnitValue: (select, custom) => select.value === '__custom__' ? `custom:${custom.value}` : select.value,
    applyCustomUnitControlState: () => {},
    $: selector => selector.startsWith('#shopping-list .pantry-item-row') ? row : elements[selector],
    setValue: (selector, value) => { elements[selector].value = String(value); },
    setMessage: (selector, message, kind) => events.push({ selector, message, kind }),
    api: async () => { apiCalls += 1; return pendingApi; },
    renderCanonicalShoppingItem: item => {
      elements['#shopping-list'].html = String(item.id);
      return row;
    },
    loadPantry: async () => {
      events.push({ type: 'loaded' });
      if (refreshReject) throw new Error('Refresh failed');
    },
  };
  vm.createContext(context);
  vm.runInContext(`let shoppingItemAddPending = false; ${extractFunction('addShoppingItem')}; this.run = addShoppingItem;`, context);
  return { context, elements, row, events, resolveApi, apiCalls: () => apiCalls };
}

const ok = scenario();
const first = ok.context.run();
const duplicate = ok.context.run();
assert.equal(ok.apiCalls(), 1, 'a pending add must suppress duplicate taps');
assert.equal(ok.elements['#shopping-item-add-btn'].disabled, true);
assert.equal(ok.elements['#shopping-item-add-btn'].attrs.has('aria-busy'), true);
ok.resolveApi();
await Promise.all([first, duplicate]);
assert.equal(ok.elements['#shopping-item-add-btn'].disabled, false);
assert.equal(ok.elements['#shopping-item-add-btn'].attrs.has('aria-busy'), false);
assert.equal(ok.elements['#shopping-item-add-details'].open, false);
assert.equal(ok.elements['#shopping-item-name'].value, '');
assert.equal(ok.elements['#shopping-item-quantity'].value, '1');
assert.equal(ok.elements['#shopping-item-unit'].value, '');
assert.equal(ok.elements['#shopping-item-notes'].value, '');
assert.equal(ok.row.scrolled, true);
assert.equal(ok.row.focused, true);
assert.ok(ok.events.some(event => event.kind === 'ok' && event.message.includes('Greek yogurt')));

const refreshFailed = scenario({ refreshReject: true });
const refreshFailedRun = refreshFailed.context.run();
refreshFailed.resolveApi();
await refreshFailedRun;
assert.equal(refreshFailed.elements['#shopping-item-add-details'].open, false);
assert.equal(refreshFailed.elements['#shopping-item-name'].value, '');
assert.equal(refreshFailed.row.focused, true);
assert.ok(refreshFailed.events.some(event => event.kind === 'ok'
  && event.message.includes('Saved')
  && event.message.includes('reload before adding it again')));

const failed = scenario({ reject: true });
const failedRun = failed.context.run();
failed.resolveApi();
await failedRun;
assert.equal(failed.elements['#shopping-item-add-details'].open, true);
assert.equal(failed.elements['#shopping-item-name'].value, 'Greek yogurt');
assert.equal(failed.elements['#shopping-item-add-btn'].disabled, false);
assert.ok(failed.events.some(event => event.kind === 'error' && event.message === 'Save failed'));

console.log('v74 pantry shopping DOM contract passed');
