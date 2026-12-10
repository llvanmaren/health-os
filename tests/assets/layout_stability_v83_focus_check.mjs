// Executable focus contract for hydration Retry controls (issue #196).
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const app = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const start = app.indexOf('function focusHydrationRetryStatus(');
const end = app.indexOf('\n    function beginAppInitialHydration', start);
assert.ok(start >= 0 && end > start, 'hydration retry focus helpers must exist');
const src = app.slice(start, end);

let focused = null;
const elements = {
  '#app-hydration-message': { focus() { focused = 'app-status'; } },
  '#nutrition-hydration-message': { focus() { focused = 'nutrition-status'; } },
};
const tabs = {
  active: { focus() { focused = 'active-tab'; } },
  'nutrition-panel': { focus() { focused = 'nutrition-tab'; } },
};
const context = {
  appHydrationRetryFocusPending: false,
  nutritionHydrationRetryFocusPending: false,
  $: selector => elements[selector],
  document: { querySelector: selector => {
    if (selector === '.tab-button.active') return tabs.active;
    const match = selector.match(/data-target="([^"]+)"/);
    return match ? tabs[match[1]] : null;
  } },
};
vm.createContext(context);
vm.runInContext(src, context);

context.focusHydrationRetryStatus('app');
assert.equal(focused, 'app-status');
assert.equal(context.appHydrationRetryFocusPending, true);
context.restoreHydrationRetryFocus('app');
assert.equal(focused, 'active-tab');
assert.equal(context.appHydrationRetryFocusPending, false);

context.focusHydrationRetryStatus('nutrition');
assert.equal(focused, 'nutrition-status');
assert.equal(context.nutritionHydrationRetryFocusPending, true);
context.restoreHydrationRetryFocus('nutrition');
assert.equal(focused, 'nutrition-tab');
assert.equal(context.nutritionHydrationRetryFocusPending, false);

focused = null;
context.restoreHydrationRetryFocus('app');
assert.equal(focused, null, 'ordinary hydration completion must not steal focus');
assert.match(app, /#app-hydration-retry'[\s\S]*focusHydrationRetryStatus\('app'\)/);
assert.match(app, /#nutrition-hydration-retry'[\s\S]*focusHydrationRetryStatus\('nutrition'\)/);
console.log('PWA v83 hydration retry focus contract passed');
