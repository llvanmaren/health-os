import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const app = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const block = app.split('// >>> BODY_ENTRY_NAV', 2)[1]?.split('// <<< BODY_ENTRY_NAV', 1)[0];
assert.ok(block, 'shipped BODY_ENTRY_NAV block must exist');

function freshContext({ hash = '', navigationType = 'navigate', logoutPending = false, appHidden = false, appHydrating = false } = {}) {
  const calls = { switchTab: [], replaceState: [], scroll: [], focus: [] };
  const entry = {
    open: false,
    scrollIntoView(options) { calls.scroll.push(options); },
  };
  const weight = { focus(options) { calls.focus.push(options); } };
  let hydrating = appHydrating;
  const appCard = { classList: { contains(name) {
    return (name === 'hidden' && appHidden) || (name === 'is-initial-hydrating' && hydrating);
  } } };
  const elements = {
    '#body-metric-entry': entry,
    '#weight-kg': weight,
    '#app-card': appCard,
  };
  const context = {
    console,
    calls,
    entry,
    weight,
    logoutPending,
    location: { hash, pathname: '/', search: '?test=explicit' },
    history: { state: { preserved: true }, replaceState(...args) { calls.replaceState.push(args); context.location.hash = args[2].startsWith('#') ? args[2] : ''; } },
    window: { addEventListener() {}, performance: { getEntriesByType() { return [{ type: navigationType }]; } } },
    switchTab(target) { calls.switchTab.push(target); return Promise.resolve(); },
    $: selector => elements[selector] || null,
    finishHydration() { hydrating = false; },
  };
  context.window.history = context.history;
  vm.createContext(context);
  vm.runInContext(`${block}\nthis.openBodyMetricEntry = openBodyMetricEntry;\nthis.openBodyMetricEntryFromHash = openBodyMetricEntryFromHash;`, context);
  return context;
}

{
  const context = freshContext({ hash: '#body-metric-entry', appHydrating: true });
  assert.equal(context.openBodyMetricEntryFromHash(), false, 'cold deep link must wait until the concealed shell is focusable');
  assert.equal(context.calls.focus.length, 0);
  context.finishHydration();
  assert.equal(context.openBodyMetricEntryFromHash(), true, 'hydration completion must replay the deep link once');
  assert.equal(context.calls.focus.length, 1);
}

{
  const context = freshContext();
  assert.equal(context.openBodyMetricEntry(), true);
  assert.deepEqual(context.calls.switchTab, ['trends-panel']);
  assert.equal(context.entry.open, true);
  assert.equal(context.calls.scroll.length, 1);
  assert.equal(context.calls.replaceState.length, 0, 'owner repair: internal Weigh must not persist a startup route');
  assert.equal(context.calls.focus.length, 1);
}

{
  const context = freshContext({ hash: '#body-metric-entry' });
  assert.equal(context.openBodyMetricEntryFromHash(), true);
  assert.deepEqual(context.calls.switchTab, ['trends-panel']);
  assert.equal(context.entry.open, true);
  assert.equal(context.calls.replaceState.length, 0, 'hash route must not rewrite the current URL');
  assert.equal(context.calls.focus.length, 1);
}

for (const options of [
  { hash: '#other' },
  { hash: '#body-metric-entry', logoutPending: true },
  { hash: '#body-metric-entry', appHidden: true },
]) {
  const context = freshContext(options);
  assert.equal(context.openBodyMetricEntryFromHash(), false);
  assert.equal(context.calls.switchTab.length, 0);
  assert.equal(context.calls.focus.length, 0);
}

{
  const context = freshContext({ hash: '#body-metric-entry', navigationType: 'reload' });
  assert.equal(context.location.hash, '', 'reload retires stale body-entry intent');
  assert.deepEqual(context.calls.replaceState[0], [{ preserved: true }, '', '/?test=explicit']);
  assert.equal(context.openBodyMetricEntryFromHash(), false);
  assert.equal(context.calls.focus.length, 0);
}
for (const navigationType of ['navigate', 'back_forward']) {
  const context = freshContext({ hash: '#body-metric-entry', navigationType });
  assert.equal(context.openBodyMetricEntryFromHash(), true, 'deliberate entry/history keeps explicit intent');
  assert.equal(context.calls.replaceState.length, 0);
}
{
  const context = freshContext({ hash: '#other', navigationType: 'reload' });
  assert.equal(context.location.hash, '#other', 'unrelated routes are untouched');
  assert.equal(context.calls.replaceState.length, 0);
}
console.log('Body-entry navigation checks passed');

// New login versus an already-visible status refresh: only the former selects
// Today. Deliberate explicit links are resolved afterward by hydration.
{
  const showApp = app.split('function showApp(username) {', 2)[1].split('\n    }', 1)[0];
  let hidden = true;
  const tabs = [];
  const context = {
    logoutPending: false, sessionExpiry: { restore() {} },
    $: () => ({ value: '2026-10-10' }),
    loginCard: { classList: { add() {} } },
    appCard: { classList: { contains() { return hidden; }, remove() { hidden = false; } } },
    document: { body: { classList: { add() {} } } },
    signedInAs: {}, switchTab(id) { tabs.push(id); },
  };
  // Synthetic extraction dependency: tab persistence lives outside the extracted region.
  context.rememberedActiveTab = () => null;
  vm.createContext(context);
  vm.runInContext(`function showApp(username) {${showApp}\n}\nshowApp('synthetic-owner');`, context);
  assert.deepEqual(tabs, ['overview-panel']);
  vm.runInContext("showApp('synthetic-owner');", context);
  assert.deepEqual(tabs, ['overview-panel'], 'status refresh must not replace deliberate navigation');
  context.logoutPending = true;
  hidden = true;
  vm.runInContext("showApp('synthetic-owner');", context);
  assert.deepEqual(tabs, ['overview-panel'], 'logout guard remains effective');
}
console.log('Default-entry login routing checks passed');
