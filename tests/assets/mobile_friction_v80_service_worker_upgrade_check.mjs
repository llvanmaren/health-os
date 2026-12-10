// Executable v79 -> v82 cold/offline shell upgrade contract.
import { SERVICE_WORKER_SOURCE as source } from './phase1_v93_old_client_fixture.mjs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const oldAssets = ['/', '/static/styles.css?v=79', '/static/label-capture.js?v=79',
  '/static/meal-photo.js?v=79', '/static/four-week-training-proposal.js?v=79',
  '/static/vision-review.js?v=79', '/static/app.js?v=79',
  '/static/manifest.webmanifest', '/static/icon.svg', '/static/scanner.js',
  '/static/vendor/zxing/zxing-0.21.3.min.js'];
const stores = new Map([['personal-health-os-v79', new Set(oldAssets)]]);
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

await lifecycle('install');
assert.equal(skipped, true, 'v79 must activate without waiting behind v79');
const newAssets = oldAssets.map(path => path.includes('?v=79') ? path.replace('?v=79', '?v=93') : path);
// PWA v82 adds the shared-primitives module immediately before app.js.
newAssets.splice(newAssets.indexOf('/static/app.js?v=93'), 0, '/static/shared-primitives.js?v=93');
assert.deepEqual(installed, newAssets);
assert.equal(new Set(installed).size, installed.length);
assert.ok(installed.includes('/'));

await lifecycle('activate');
assert.equal(claimed, true);
assert.deepEqual([...stores.keys()], ['personal-health-os-v93']);

for (const path of newAssets.filter(path => !['/static/manifest.webmanifest', '/static/icon.svg'].includes(path))) {
  assert.deepEqual(await fetchPath(path), { cache: 'personal-health-os-v93', path });
}
for (const path of oldAssets.filter(path => path.includes('?v=79'))) {
  assert.equal(await fetchPath(path), undefined, `stale ${path} must not resolve`);
}
for (const path of ['/api/readiness', '/api/foods/usda/search?q=onion', '/api/auth/status']) {
  let handled;
  handlers.get('fetch')({
    request: { method: 'GET', url: `https://health.test${path}` },
    respondWith(promise) { handled = promise; },
  });
  assert.equal(handled, undefined, `${path} must bypass cache`);
}
for (const path of ['/api/readiness', '/api/foods/usda/cache']) {
  let handled;
  handlers.get('fetch')({
    request: { method: 'POST', url: `https://health.test${path}` },
    respondWith(promise) { handled = promise; },
  });
  assert.equal(handled, undefined, `POST ${path} must bypass cache`);
}
console.log('old-v79 to new-v83 cold/offline service-worker upgrade passed');
