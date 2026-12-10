// Executable overlapping app-Retry ownership contract (issue #196).
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const app = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const start = 'function retryAppInitialHydration() {';
assert.ok(app.includes(start), 'app Retry ownership helper must exist');
const src = app.split(start, 2)[1].split('\n    function beginAppInitialHydration', 1)[0];

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}

const requests = [deferred(), deferred()];
let loadIndex = 0;
let finishCount = 0;
let focused = '';
const elements = {
  '#app-hydration-message': { textContent: '', focus() { focused = 'status'; } },
  '#app-hydration-retry': { hidden: false, focus() { focused = 'retry'; } },
};
const context = {
  statusRequestId: 0,
  authViewGeneration: 4,
  logoutPending: false,
  appHydrationRetryFocusPending: false,
  $: selector => elements[selector],
  focusHydrationRetryStatus() { context.appHydrationRetryFocusPending = true; focused = 'status'; },
  finishAppInitialHydration() { finishCount += 1; },
  loadStatus() { context.statusRequestId += 1; return requests[loadIndex++].promise; },
};
vm.createContext(context);
vm.runInContext(`${start}${src}\nthis.retryAppInitialHydration = retryAppInitialHydration;`, context);

const oldRetry = context.retryAppInitialHydration();
const newRetry = context.retryAppInitialHydration();
requests[0].resolve();
await oldRetry;
assert.equal(finishCount, 0, 'superseded Retry must not finish the newer request');
assert.equal(elements['#app-hydration-retry'].hidden, true, 'superseded Retry must not expose an error action');
requests[1].resolve();
await newRetry;
assert.equal(finishCount, 1, 'latest Retry alone may finish hydration');

console.log('PWA v83 overlapping app-Retry ownership contract passed');
