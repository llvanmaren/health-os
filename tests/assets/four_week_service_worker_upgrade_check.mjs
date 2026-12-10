import { SERVICE_WORKER_SOURCE as source } from './phase1_v93_old_client_fixture.mjs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const handlers = new Map();
const cacheNames = new Map([['personal-health-os-v65', new Set(['/'])]]);
let installedAssets = [];
let skipped = false;
let claimed = false;

const caches = {
  async open(name) {
    if (!cacheNames.has(name)) cacheNames.set(name, new Set());
    return {
      async addAll(assets) {
        installedAssets = [...assets];
        assets.forEach(asset => cacheNames.get(name).add(asset));
      },
    };
  },
  async keys() { return [...cacheNames.keys()]; },
  async delete(name) { return cacheNames.delete(name); },
  async match(request) {
    const path = new URL(request.url).pathname + new URL(request.url).search;
    for (const assets of cacheNames.values()) {
      if (assets.has(path)) return { source: 'v78-cache', path };
    }
    return undefined;
  },
};

const self = {
  location: { origin: 'https://health.test' },
  clients: { claim() { claimed = true; } },
  skipWaiting() { skipped = true; },
  addEventListener(type, handler) { handlers.set(type, handler); },
};

const context = {
  self,
  caches,
  URL,
  Promise,
  fetch: async () => { throw new Error('offline'); },
};
vm.createContext(context);
vm.runInContext(source, context);

async function dispatchLifecycle(type) {
  let pending;
  handlers.get(type)({ waitUntil(promise) { pending = promise; } });
  assert.ok(pending, `${type} must register lifetime work`);
  await pending;
}

await dispatchLifecycle('install');
assert.equal(skipped, true, 'v71 worker must activate without waiting behind v65');
assert.ok(installedAssets.includes('/static/four-week-training-proposal.js?v=93'));
assert.ok(installedAssets.includes('/static/styles.css?v=93'));
assert.ok(installedAssets.includes('/static/label-capture.js?v=93'));

await dispatchLifecycle('activate');
assert.equal(claimed, true, 'v71 worker must claim existing clients');
assert.deepEqual([...cacheNames.keys()], ['personal-health-os-v93']);

let responsePromise;
handlers.get('fetch')({
  request: { method: 'GET', url: 'https://health.test/static/four-week-training-proposal.js?v=93' },
  respondWith(promise) { responsePromise = promise; },
});
assert.deepEqual(await responsePromise, {
  source: 'v78-cache', path: '/static/four-week-training-proposal.js?v=93',
});

responsePromise = undefined;
handlers.get('fetch')({
  request: { method: 'GET', url: 'https://health.test/api/coaching/four-week-training-proposal?date=2026-08-30' },
  respondWith(promise) { responsePromise = promise; },
});
assert.equal(responsePromise, undefined, 'private API requests must never use the shell cache');

console.log('old-v65 to new-v83 offline service-worker upgrade passed');
