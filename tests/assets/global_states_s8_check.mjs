// Executable harness for shipped S8 connectivity and shared tab-state JS.
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const tabBlock = html.split('// >>> TAB_STATE', 2)[1].split('// <<< TAB_STATE', 1)[0];
const connectivityBlock = html.split('// >>> CONNECTIVITY_BANNER', 2)[1].split('// <<< CONNECTIVITY_BANNER', 1)[0];
// S21/B12: both blocks now write their copy through the shared formatter, and
// the offline sentence is a constant they share, so the harness loads it too —
// which also puts the tab state's own formatting under these checks.
const dateBlock = html.split('// >>> TODAY_DATE_HELPERS', 2)[1].split('// <<< TODAY_DATE_HELPERS', 1)[0];
const copyBlock = html.split('// >>> FRIENDLY_COPY', 2)[1].split('// <<< FRIENDLY_COPY', 1)[0];
const primitivesWindow = {};
vm.runInContext(
  fs.readFileSync(new URL('../../app/static/shared-primitives.js', import.meta.url), 'utf8'),
  vm.createContext({ console, window: primitivesWindow }),
);

function element() {
  const attrs = new Map();
  const listeners = new Map();
  return {
    className: '', textContent: '', innerHTML: '',
    setAttribute(name, value) { attrs.set(name, String(value)); },
    removeAttribute(name) { attrs.delete(name); },
    getAttribute(name) { return attrs.get(name) ?? null; },
    addEventListener(name, fn) { listeners.set(name, fn); },
    fire(name) { listeners.get(name)?.(); },
  };
}

const banner = element();
const state = element();
const retry = element();
const elements = {
  '#connectivity-banner': banner,
  '#state': state,
  '#state-retry': retry,
};
const windowListeners = new Map();
let timerCallback = null;
const context = {
  console,
  navigator: { onLine: true },
  window: { addEventListener(name, fn) { windowListeners.set(name, fn); } },
  setTimeout(fn) { timerCallback = fn; return 1; },
  clearTimeout() { timerCallback = null; },
  $: selector => elements[selector] || null,
  escapeHtml: value => String(value ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])),
};
vm.createContext(context);
context.describeErrorDetail = primitivesWindow.HealthOSSharedPrimitives.describeErrorDetail;
vm.runInContext(dateBlock, context);
vm.runInContext(copyBlock, context);
vm.runInContext(tabBlock, context);
vm.runInContext(connectivityBlock, context);

let checks = 0;
function check(name, fn) { fn(); checks += 1; console.log(`ok - ${name}`); }

check('healthy initialization registers lifecycle listeners without occupying the banner', () => {
  context.initConnectivityBanner();
  assert.equal(banner.textContent, '');
  assert.ok(windowListeners.has('offline'));
  assert.ok(windowListeners.has('online'));
});

check('offline is explicit and never claims private data is readable', () => {
  windowListeners.get('offline')();
  assert.equal(banner.textContent, 'Offline. Reconnect to load or save.');
  assert.match(banner.className, /connectivity-banner-offline/);
  assert.doesNotMatch(banner.textContent, /cached|available offline/i);
});

check('restored connection is announced and then clears', () => {
  windowListeners.get('online')();
  assert.equal(banner.textContent, 'Back online.');
  assert.match(banner.className, /connectivity-banner-online/);
  assert.equal(typeof timerCallback, 'function');
  timerCallback();
  assert.equal(banner.textContent, '');
  assert.equal(banner.className, 'connectivity-banner');
});

check('shared error state escapes copy and exposes a real retry button', () => {
  let retried = 0;
  context.renderTabState('#state', 'error', '<private failure>', {
    retryId: 'state-retry',
    retryLabel: 'Try again',
    onRetry: () => { retried += 1; },
  });
  assert.equal(state.getAttribute('role'), 'alert');
  assert.match(state.innerHTML, /&lt;private failure&gt;/);
  assert.doesNotMatch(state.innerHTML, /<private failure>/);
  retry.fire('click');
  assert.equal(retried, 1);
});

check('a tab state names the day in words and never prints "Failed to fetch"', () => {
  // S21/B12, visual review p86: the Nutrition tab's error read
  // "Could not load Nutrition for 2026-11-04." above Chromium's own
  // "Failed to fetch". Both now pass through the shared formatter.
  context.renderTabState('#state', 'error', 'Could not load Nutrition for 2026-11-04.', { retryId: 'state-retry', onRetry: () => {} });
  assert.doesNotMatch(state.innerHTML, /\b\d{4}-\d{2}-\d{2}\b/);
  assert.match(state.innerHTML, /Could not load Nutrition for /);
  context.renderTabState('#state', 'error', 'Failed to fetch');
  assert.match(state.innerHTML, /Offline\. Reconnect to load or save\./);
});

check('clearing a shared state removes prior error markup and semantics', () => {
  context.clearTabState('#state');
  assert.equal(state.innerHTML, '');
  assert.equal(state.className, 'tab-state');
  assert.equal(state.getAttribute('role'), null);
});

console.log(`S8 global states harness: ${checks} checks passed`);
