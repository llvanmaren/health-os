// Executable v82 -> v83 cold/offline shell upgrade contract for issue #196.
import { SERVICE_WORKER_SOURCE as source } from './phase1_v93_old_client_fixture.mjs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const oldAssets = ['/', '/static/styles.css?v=82', '/static/label-capture.js?v=82',
  '/static/meal-photo.js?v=82', '/static/four-week-training-proposal.js?v=82',
  '/static/vision-review.js?v=82', '/static/shared-primitives.js?v=82', '/static/app.js?v=82',
  '/static/manifest.webmanifest', '/static/icon.svg', '/static/scanner.js',
  '/static/vendor/zxing/zxing-0.21.3.min.js'];
const newAssets = oldAssets.map(path => path.includes('?v=82') ? path.replace('?v=82', '?v=93') : path);
const stores = new Map([['personal-health-os-v82', new Set(oldAssets)]]);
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
  assert.ok(pending);
  await pending;
}
async function fetchPath(path, method = 'GET') {
  let pending;
  handlers.get('fetch')({ request: { method, url: `https://health.test${path}` }, respondWith(promise) { pending = promise; } });
  return pending;
}
await lifecycle('install');
assert.equal(skipped, true);
assert.deepEqual(installed, newAssets);
assert.equal(new Set(installed).size, installed.length);
assert.equal(installed.indexOf('/static/shared-primitives.js?v=93') + 1, installed.indexOf('/static/app.js?v=93'));
await lifecycle('activate');
assert.equal(claimed, true);
assert.deepEqual([...stores.keys()], ['personal-health-os-v93']);
for (const path of newAssets.filter(path => !['/static/manifest.webmanifest', '/static/icon.svg'].includes(path))) {
  assert.deepEqual(await fetchPath(path), { cache: 'personal-health-os-v93', path });
}
for (const path of oldAssets.filter(path => path.includes('?v=82'))) assert.equal(await fetchPath(path), undefined);
for (const path of ['/api/status', '/api/history', '/api/auth/status']) {
  let handled;
  handlers.get('fetch')({ request: { method: 'GET', url: `https://health.test${path}` }, respondWith(promise) { handled = promise; } });
  assert.equal(handled, undefined);
}
console.log('old-v82 to new-v83 cold/offline service-worker upgrade passed');
