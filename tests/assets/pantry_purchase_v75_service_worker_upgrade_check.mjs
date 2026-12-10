// Executable v74 -> v75 cold/offline shell upgrade contract.
import { SERVICE_WORKER_SOURCE as source } from './phase1_v93_old_client_fixture.mjs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const oldAssets = ['/', '/static/styles.css?v=74', '/static/label-capture.js?v=74', '/static/meal-photo.js?v=74',
  '/static/four-week-training-proposal.js?v=74', '/static/vision-review.js?v=74', '/static/manifest.webmanifest',
  '/static/icon.svg', '/static/scanner.js', '/static/vendor/zxing/zxing-0.21.3.min.js'];
const stores = new Map([['personal-health-os-v74', new Set(oldAssets)]]);
let installed = []; let skipped = false; let claimed = false;
const caches = {
  async open(name) { if (!stores.has(name)) stores.set(name, new Set()); return { async addAll(items) { installed = [...items]; items.forEach(x => stores.get(name).add(x)); } }; },
  async keys() { return [...stores.keys()]; },
  async delete(name) { return stores.delete(name); },
  async match(request) { const url = new URL(request.url); const key = url.pathname + url.search; for (const [cache, items] of stores) if (items.has(key)) return { cache, path: key }; },
};
const handlers = new Map();
const self = { location: { origin: 'https://health.test' }, clients: { claim() { claimed = true; } },
  skipWaiting() { skipped = true; }, addEventListener(type, fn) { handlers.set(type, fn); } };
vm.runInNewContext(source, { self, caches, URL, Promise, fetch: async () => { throw new Error('offline'); } });
async function lifecycle(type) { let pending; handlers.get(type)({ waitUntil(p) { pending = p; } }); await pending; }
async function fetchPath(path) { let pending; handlers.get('fetch')({ request: { method: 'GET', url: `https://health.test${path}` }, respondWith(p) { pending = p; } }); return pending; }

await lifecycle('install');
assert.equal(skipped, true);
const newAssets = oldAssets.map(path => path.includes('?v=74') ? path.replace('?v=74', '?v=93') : path);
newAssets.splice(6, 0, '/static/app.js?v=93');
// PWA v82 adds the shared-primitives module immediately before app.js.
newAssets.splice(newAssets.indexOf('/static/app.js?v=93'), 0, '/static/shared-primitives.js?v=93');
assert.deepEqual(installed, newAssets);
await lifecycle('activate');
assert.equal(claimed, true);
assert.deepEqual([...stores.keys()], ['personal-health-os-v93']);
for (const path of newAssets.filter(path => path !== '/static/manifest.webmanifest' && path !== '/static/icon.svg')) {
  assert.deepEqual(await fetchPath(path), { cache: 'personal-health-os-v93', path });
}
for (const path of oldAssets.filter(path => path.includes('?v=74'))) assert.equal(await fetchPath(path), undefined);
for (const path of ['/api/pantry', '/api/shopping/items/1/purchase-review', '/api/auth/status']) {
  let handled; handlers.get('fetch')({ request: { method: 'GET', url: `https://health.test${path}` }, respondWith(p) { handled = p; } });
  assert.equal(handled, undefined, `${path} must bypass cache`);
}
let mutation; handlers.get('fetch')({ request: { method: 'POST', url: 'https://health.test/api/shopping/items/1/purchase' }, respondWith(p) { mutation = p; } });
assert.equal(mutation, undefined);
console.log('old-v74 to new-v83 cold/offline service-worker upgrade passed');
