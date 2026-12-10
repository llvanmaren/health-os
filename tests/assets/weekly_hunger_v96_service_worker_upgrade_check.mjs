// Deterministic v95 -> v96 install, privacy and recovery contract.
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import { execFileSync } from 'node:child_process';
import {
  APP_SHELL as oldAssets,
  CACHE_NAME as oldCache,
  COMMIT as oldCommit,
  SERVICE_WORKER_SHA256 as oldWorkerSha256,
  SHELL_SHA256 as oldShellSha256,
  TARGET_VERSION,
  TREE as oldTree,
} from './weekly_hunger_v95_old_client_fixture.mjs';

const newCommit = '1bca05bac0526350183a5616a0ff39004738e60a';
const git = (...args) => execFileSync('git', args, { cwd: new URL('../..', import.meta.url), encoding: null });
const source = git('show', `${newCommit}:app/static/service-worker.js`).toString('utf8');
const newAssets = oldAssets.map(path => path.includes('?v=95') ? path.replace('?v=95', `?v=${TARGET_VERSION}`) : path);
const sha256 = bytes => crypto.createHash('sha256').update(bytes).digest('hex');
const repoPath = path => path === '/' ? 'app/static/index.html' : `app/static/${path.split('?', 1)[0].replace('/static/', '')}`;
const oldWorkerSource = git('show', `${oldCommit}:app/static/service-worker.js`).toString('utf8');

function runtime({ failAsset = null, initial = new Map([[oldCache, new Set(oldAssets)]]) } = {}) {
  const stores = new Map([...initial].map(([key, value]) => [key, new Set(value)]));
  const handlers = new Map();
  const networkRequests = [];
  let online = true, skipped = false, claimed = false, installed = [];
  const caches = {
    async open(name) {
      if (!stores.has(name)) stores.set(name, new Set());
      return { async addAll(items) {
        installed = [...items];
        if (failAsset && items.includes(failAsset)) throw new Error(`interrupted ${failAsset}`);
        items.forEach(item => stores.get(name).add(item));
      } };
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
  const self = {
    location: { origin: 'https://health.test' },
    clients: { claim() { claimed = true; } },
    skipWaiting() { skipped = true; },
    addEventListener(type, handler) { handlers.set(type, handler); },
  };
  vm.runInNewContext(source, { self, caches, URL, Promise, Set, fetch: async request => {
    networkRequests.push({ method: request.method, url: request.url, body: request.body, headers: request.headers });
    if (!online) throw new Error('offline');
    return { network: true, url: request.url };
  } });
  return {
    stores, handlers, networkRequests,
    get installed() { return installed; }, get skipped() { return skipped; }, get claimed() { return claimed; },
    set online(value) { online = value; },
  };
}
async function lifecycle(state, type) {
  let pending;
  state.handlers.get(type)({ waitUntil(promise) { pending = promise; } });
  assert.ok(pending); return pending;
}
async function fetchPath(state, path, method = 'GET', body = undefined) {
  let pending;
  state.handlers.get('fetch')({ request: { method, url: `https://health.test${path}`, body, headers: { authorization: 'secret', 'x-operation-key': 'private-op' } }, respondWith(promise) { pending = promise; } });
  return pending;
}

assert.equal(git('rev-parse', `${oldCommit}^{tree}`).toString('utf8').trim(), oldTree);
assert.equal(sha256(Buffer.from(oldWorkerSource)), oldWorkerSha256);
assert.match(oldWorkerSource, /personal-health-os-v95/);
assert.doesNotMatch(oldWorkerSource, /personal-health-os-v96/);
assert.deepEqual(Object.keys(oldShellSha256), oldAssets);
for (const path of oldAssets) {
  const immutableBytes = git('show', `${oldCommit}:${repoPath(path)}`);
  assert.equal(sha256(immutableBytes), oldShellSha256[path], `immutable v95 bytes drifted for ${path}`);
}

assert.match(source, /personal-health-os-v96/);
assert.doesNotMatch(source, /personal-health-os-v95/);
const state = runtime();
await lifecycle(state, 'install');
assert.equal(state.skipped, true);
assert.deepEqual(state.installed, newAssets);
assert.equal(new Set(state.installed).size, state.installed.length);
assert.equal(state.installed.indexOf('/static/shared-primitives.js?v=96') + 1, state.installed.indexOf('/static/app.js?v=96'));
await lifecycle(state, 'activate');
assert.equal(state.claimed, true);
assert.deepEqual([...state.stores.keys()], ['personal-health-os-v96']);
state.online = false;
for (const path of newAssets) assert.deepEqual(await fetchPath(state, path), { cache: 'personal-health-os-v96', path });
assert.equal(await fetchPath(state, '/static/app.js?v=95'), undefined);
assert.equal(await fetchPath(state, '/private-weekly-review.json'), undefined);
assert.equal(await fetchPath(state, '/api/coaching/weekly-review?date=2026-08-29'), undefined);
assert.equal(await fetchPath(state, '/api/readiness', 'PUT', '{"hunger":3}'), undefined);
assert.equal(state.networkRequests.length, newAssets.length, 'only explicit shell fetches attempted network');
const beforeReconnect = state.networkRequests.length;
state.online = true;
assert.equal(state.networkRequests.length, beforeReconnect, 'reconnect must initiate zero requests');
assert.ok(state.networkRequests.every(request => request.method === 'GET'));
for (const items of state.stores.values()) {
  for (const key of items) {
    assert.ok(newAssets.includes(key));
    assert.doesNotMatch(key, /api|operation|credential|private|health|hunger|readiness/i);
  }
}

const interrupted = runtime({ failAsset: '/static/app.js?v=96' });
await assert.rejects(lifecycle(interrupted, 'install'), /interrupted/);
assert.ok(interrupted.stores.has(oldCache), 'failed candidate install retains coherent old cache');
assert.equal(interrupted.handlers.has('activate'), true);
interrupted.stores.delete('personal-health-os-v96');
const recovered = runtime({ initial: interrupted.stores });
await lifecycle(recovered, 'install');
await lifecycle(recovered, 'activate');
assert.deepEqual([...recovered.stores.keys()], ['personal-health-os-v96']);
assert.deepEqual(recovered.installed, newAssets);

console.log('v95 to v96 upgrade passed: coherent service-worker privacy/interruption checks');
