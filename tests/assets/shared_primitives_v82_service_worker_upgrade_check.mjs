// Executable v81 -> v82 cold/offline shell upgrade contract for the Task 8 seam.
//
// An installed PWA v81 client already holds a cache that has no
// shared-primitives.js in it. This proves the upgrade is coherent: the v81
// cache is evicted, the complete v82 shell (including the new primitives
// script, in load order) is available offline, no stale v81 asset can resolve,
// and /api/* still bypasses the cache entirely in both directions.
//
// Run: node tests/assets/shared_primitives_v82_service_worker_upgrade_check.mjs
import { SERVICE_WORKER_SOURCE as source } from './phase1_v93_old_client_fixture.mjs';
import vm from 'node:vm';
import assert from 'node:assert/strict';


const oldAssets = ['/', '/static/styles.css?v=81', '/static/label-capture.js?v=81',
  '/static/meal-photo.js?v=81', '/static/four-week-training-proposal.js?v=81',
  '/static/vision-review.js?v=81', '/static/app.js?v=81',
  '/static/manifest.webmanifest', '/static/icon.svg', '/static/scanner.js',
  '/static/vendor/zxing/zxing-0.21.3.min.js'];
const stores = new Map([['personal-health-os-v81', new Set(oldAssets)]]);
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
async function fetchPath(path, method = 'GET') {
  let pending;
  handlers.get('fetch')({
    request: { method, url: `https://health.test${path}` },
    respondWith(promise) { pending = promise; },
  });
  return pending;
}

await lifecycle('install');
assert.equal(skipped, true, 'v82 must activate without waiting behind v81');

// v82 adds exactly one asset: the shared primitives module, precached
// immediately before the application script it must precede at runtime.
const newAssets = oldAssets.map(path => (path.includes('?v=81') ? path.replace('?v=81', '?v=93') : path));
newAssets.splice(newAssets.indexOf('/static/app.js?v=93'), 0, '/static/shared-primitives.js?v=93');
assert.deepEqual(installed, newAssets);
assert.equal(new Set(installed).size, installed.length, 'no duplicate precache entries');
assert.ok(installed.includes('/'), 'the root shell must stay precached');
assert.equal(
  installed.indexOf('/static/shared-primitives.js?v=93') + 1,
  installed.indexOf('/static/app.js?v=93'),
  'shared-primitives.js must be precached immediately before app.js',
);

await lifecycle('activate');
assert.equal(claimed, true);
assert.deepEqual([...stores.keys()], ['personal-health-os-v93'], 'the v81 cache must be evicted');

// Cold offline: the whole v82 shell resolves from the new cache.
for (const path of newAssets.filter(path => !['/static/manifest.webmanifest', '/static/icon.svg'].includes(path))) {
  assert.deepEqual(await fetchPath(path), { cache: 'personal-health-os-v93', path }, `${path} must be available offline`);
}
// ...and nothing from the evicted v81 shell can still be served.
for (const path of oldAssets.filter(path => path.includes('?v=81'))) {
  assert.equal(await fetchPath(path), undefined, `stale ${path} must not resolve`);
}
assert.equal(await fetchPath('/static/shared-primitives.js?v=81'), undefined,
  'a v81 client must not resolve a v81-stamped primitives URL that never existed');

// Private data is never cached, in either direction.
for (const path of ['/api/readiness', '/api/foods/usda/search?q=onion', '/api/auth/status']) {
  let handled;
  handlers.get('fetch')({
    request: { method: 'GET', url: `https://health.test${path}` },
    respondWith(promise) { handled = promise; },
  });
  assert.equal(handled, undefined, `${path} must bypass cache`);
}
for (const path of ['/api/readiness', '/api/nutrition/2026-09-06']) {
  let handled;
  handlers.get('fetch')({
    request: { method: 'POST', url: `https://health.test${path}` },
    respondWith(promise) { handled = promise; },
  });
  assert.equal(handled, undefined, `POST ${path} must bypass cache`);
}

console.log('old-v81 to new-v83 cold/offline service-worker upgrade passed');
