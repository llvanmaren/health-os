// Proves a phone already running the shipped v66 shell upgrades cleanly to the
// v71 workout-weight-unit shell, gets meal-photo.js offline, drops the stale cache,
// and still never serves a private API response from the cache.
import { SERVICE_WORKER_SOURCE as source } from './phase1_v93_old_client_fixture.mjs';
import vm from 'node:vm';
import assert from 'node:assert/strict';


// A realistic v66 install: the previous shell's assets are already cached.
const STALE_V66 = new Set([
  '/',
  '/static/styles.css?v=66',
  '/static/label-capture.js?v=66',
  '/static/four-week-training-proposal.js?v=66',
]);
const cacheNames = new Map([['personal-health-os-v66', new Set(STALE_V66)]]);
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
    const url = new URL(request.url);
    const path = url.pathname + url.search;
    for (const [name, assets] of cacheNames.entries()) {
      if (assets.has(path)) return { cache: name, path };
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
const handlers = new Map();

const context = { self, caches, URL, Promise, fetch: async () => { throw new Error('offline'); } };
vm.createContext(context);
vm.runInContext(source, context);

async function dispatchLifecycle(type) {
  let pending;
  handlers.get(type)({ waitUntil(promise) { pending = promise; } });
  assert.ok(pending, `${type} must register lifetime work`);
  await pending;
}

async function fetchPath(path) {
  let responsePromise;
  handlers.get('fetch')({
    request: { method: 'GET', url: `https://health.test${path}` },
    respondWith(promise) { responsePromise = promise; },
  });
  return responsePromise;
}

// --- install: the new shell precaches the plate script ----------------------
await dispatchLifecycle('install');
assert.equal(skipped, true, 'the v71 worker must activate without waiting behind v66');
assert.ok(installedAssets.includes('/static/meal-photo.js?v=93'), 'meal-photo.js must be precached');
assert.ok(installedAssets.includes('/static/styles.css?v=93'));
assert.ok(installedAssets.includes('/static/label-capture.js?v=93'));
assert.ok(installedAssets.includes('/static/four-week-training-proposal.js?v=93'));
assert.ok(installedAssets.includes('/static/vision-review.js?v=93'));
assert.ok(installedAssets.includes('/'), 'the shell document must be re-cached so the new script tag is served');
assert.equal(new Set(installedAssets).size, installedAssets.length, 'no duplicate precache entries');

// --- activate: the stale v66 cache is evicted -------------------------------
await dispatchLifecycle('activate');
assert.equal(claimed, true, 'the v71 worker must claim existing clients');
assert.deepEqual([...cacheNames.keys()], ['personal-health-os-v93'], 'the v66 cache must be deleted');

// --- offline: the upgraded shell serves the new assets ----------------------
const offlineScript = await fetchPath('/static/meal-photo.js?v=93');
assert.deepEqual(offlineScript, { cache: 'personal-health-os-v93', path: '/static/meal-photo.js?v=93' });
const offlineShell = await fetchPath('/');
assert.deepEqual(offlineShell, { cache: 'personal-health-os-v93', path: '/' });

// A client asking for a stale v66 URL gets nothing rather than mixed versions.
assert.equal(await fetchPath('/static/label-capture.js?v=66'), undefined,
  'stale v66 asset URLs must not resolve after the upgrade');

// --- private data is never cached, before or after the upgrade --------------
for (const path of [
  '/api/nutrition/meal-photo-capability',
  '/api/nutrition-label/capabilities',
  '/api/nutrition/2026-08-30',
]) {
  let responsePromise;
  handlers.get('fetch')({
    request: { method: 'GET', url: `https://health.test${path}` },
    respondWith(promise) { responsePromise = promise; },
  });
  assert.equal(responsePromise, undefined, `${path} must never use the shell cache`);
}

// A POST is left entirely alone by the worker.
let postHandled;
handlers.get('fetch')({
  request: { method: 'POST', url: 'https://health.test/api/nutrition/2026-08-30' },
  respondWith(promise) { postHandled = promise; },
});
assert.equal(postHandled, undefined, 'mutations must never be served by the worker');

console.log('old-v66 to new-v83 offline service-worker upgrade passed');
