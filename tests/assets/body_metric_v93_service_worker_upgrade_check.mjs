// Executable v92 -> v93 cold/offline shell upgrade contract for the explicit body metric edit candidate.
import { SERVICE_WORKER_SOURCE as source } from './phase1_v93_old_client_fixture.mjs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const oldAssets = ['/', '/static/styles.css?v=92', '/static/label-capture.js?v=92',
  '/static/meal-photo.js?v=92', '/static/four-week-training-proposal.js?v=92',
  '/static/vision-review.js?v=92', '/static/shared-primitives.js?v=92', '/static/app.js?v=92',
  '/static/manifest.webmanifest', '/static/icon.svg', '/static/scanner.js',
  '/static/vendor/zxing/zxing-0.21.3.min.js'];
const newAssets = oldAssets.map(path => path.includes('?v=92') ? path.replace('?v=92', '?v=93') : path);
const stores = new Map([['personal-health-os-v92', new Set(oldAssets)]]);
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
let online = false;
const networkRequests = [];
vm.runInNewContext(source, { self, caches, URL, Promise, fetch: async request => {
  networkRequests.push(request);
  if (!online) throw new Error('offline');
  return { network: true, url: request.url };
} });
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
assert.equal(await fetchPath('/static/app.js?v=92'), undefined);
assert.equal(await fetchPath('/api/foods/cnf/search?q=apple'), undefined);
assert.equal(await fetchPath('/api/nutrition/2026-01-15/batch', 'POST'), undefined);
const beforeReconnect = networkRequests.length;
online = true;
assert.equal(networkRequests.length, beforeReconnect, 'reconnect cannot initiate requests');
assert.deepEqual(await fetchPath('/'), { network: true, url: 'https://health.test/' });
assert.deepEqual(await fetchPath('/static/app.js?v=93'), { network: true, url: 'https://health.test/static/app.js?v=93' });
assert.equal(await fetchPath('/api/nutrition/2026-01-15/batch', 'POST'), undefined);
assert.ok(networkRequests.every(request => request.method === 'GET'));
console.log('old-v92 to new-v93 cold/offline/reconnect service-worker upgrade passed');
