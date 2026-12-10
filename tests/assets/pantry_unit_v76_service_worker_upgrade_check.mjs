// Executable v75 -> v76 cold/offline shell upgrade contract (issue #169).
//
// A phone already running the shipped v75 purchase-review shell must pick up the
// v76 unit vocabulary offline, drop the stale v75 cache entirely rather than
// serving a mixed shell, and still never cache a private API response.
import { SERVICE_WORKER_SOURCE as source } from './phase1_v93_old_client_fixture.mjs';
import vm from 'node:vm';
import assert from 'node:assert/strict';


// A realistic v75 install: the previous shell's assets are already cached.
const oldAssets = ['/', '/static/styles.css?v=75', '/static/label-capture.js?v=75',
  '/static/meal-photo.js?v=75', '/static/four-week-training-proposal.js?v=75',
  '/static/vision-review.js?v=75', '/static/manifest.webmanifest', '/static/icon.svg',
  '/static/scanner.js', '/static/vendor/zxing/zxing-0.21.3.min.js'];
const stores = new Map([['personal-health-os-v75', new Set(oldAssets)]]);
let installed = [];
let skipped = false;
let claimed = false;

const caches = {
  async open(name) {
    if (!stores.has(name)) stores.set(name, new Set());
    return { async addAll(items) { installed = [...items]; items.forEach(item => stores.get(name).add(item)); } };
  },
  async keys() { return [...stores.keys()]; },
  async delete(name) { return stores.delete(name); },
  async match(request) {
    const url = new URL(request.url);
    const key = url.pathname + url.search;
    for (const [cache, items] of stores) if (items.has(key)) return { cache, path: key };
    return undefined;
  },
};
const handlers = new Map();
const self = {
  location: { origin: 'https://health.test' },
  clients: { claim() { claimed = true; } },
  skipWaiting() { skipped = true; },
  addEventListener(type, handler) { handlers.set(type, handler); },
};
vm.runInNewContext(source, { self, caches, URL, Promise, fetch: async () => { throw new Error('offline'); } });

async function lifecycle(type) {
  let pending;
  handlers.get(type)({ waitUntil(promise) { pending = promise; } });
  assert.ok(pending, `${type} must register lifetime work`);
  await pending;
}
async function fetchPath(path) {
  let pending;
  handlers.get('fetch')({
    request: { method: 'GET', url: `https://health.test${path}` },
    respondWith(promise) { pending = promise; },
  });
  return pending;
}

// --- install: the v78 shell precaches every versioned asset ------------------
await lifecycle('install');
assert.equal(skipped, true, 'the v78 worker must activate without waiting behind v75');
const newAssets = oldAssets.map(path => (path.includes('?v=75') ? path.replace('?v=75', '?v=93') : path));
newAssets.splice(6, 0, '/static/app.js?v=93');
// PWA v82 adds the shared-primitives module immediately before app.js.
newAssets.splice(newAssets.indexOf('/static/app.js?v=93'), 0, '/static/shared-primitives.js?v=93');
assert.deepEqual(installed, newAssets);
assert.equal(new Set(installed).size, installed.length, 'no duplicate precache entries');
assert.ok(installed.includes('/'), 'the shell document must be re-cached so the new unit markup is served');

// --- activate: the stale v75 cache is evicted --------------------------------
await lifecycle('activate');
assert.equal(claimed, true, 'the v78 worker must claim existing clients');
assert.deepEqual([...stores.keys()], ['personal-health-os-v93'], 'the v75 cache must be deleted');

// --- offline: the upgraded shell serves only v78 assets ----------------------
for (const path of newAssets.filter(path => path !== '/static/manifest.webmanifest' && path !== '/static/icon.svg')) {
  assert.deepEqual(await fetchPath(path), { cache: 'personal-health-os-v93', path });
}
for (const path of oldAssets.filter(path => path.includes('?v=75'))) {
  assert.equal(await fetchPath(path), undefined, `stale ${path} must not resolve after the upgrade`);
}

// --- private pantry data is never cached, before or after the upgrade --------
for (const path of ['/api/pantry', '/api/shopping/items/1/purchase-review', '/api/auth/status']) {
  let handled;
  handlers.get('fetch')({
    request: { method: 'GET', url: `https://health.test${path}` },
    respondWith(promise) { handled = promise; },
  });
  assert.equal(handled, undefined, `${path} must bypass cache`);
}
for (const path of ['/api/shopping/items/1/purchase', '/api/pantry/items']) {
  let mutation;
  handlers.get('fetch')({
    request: { method: 'POST', url: `https://health.test${path}` },
    respondWith(promise) { mutation = promise; },
  });
  assert.equal(mutation, undefined, `POST ${path} must never be served by the worker`);
}

console.log('old-v75 to new-v83 cold/offline service-worker upgrade passed');
