// Deterministic v94 -> v95 install, privacy and recovery contract.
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
} from './phase1_v94_old_client_fixture.mjs';
import {
  COMMIT as v95Commit,
  SERVICE_WORKER_SHA256 as v95WorkerSha256,
} from './weekly_hunger_v95_old_client_fixture.mjs';

const newAssets = oldAssets.map(path => path.includes('?v=94') ? path.replace('?v=94', `?v=${TARGET_VERSION}`) : path);
const git = (...args) => execFileSync('git', args, { cwd: new URL('../..', import.meta.url), encoding: null });
const sha256 = bytes => crypto.createHash('sha256').update(bytes).digest('hex');
const repoPath = path => path === '/' ? 'app/static/index.html' : `app/static/${path.split('?', 1)[0].replace('/static/', '')}`;
const oldWorkerSource = git('show', `${oldCommit}:app/static/service-worker.js`).toString('utf8');
const source = git('show', `${v95Commit}:app/static/service-worker.js`).toString('utf8');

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
assert.match(oldWorkerSource, /personal-health-os-v94/);
assert.doesNotMatch(oldWorkerSource, /personal-health-os-v95/);
assert.deepEqual(Object.keys(oldShellSha256), oldAssets);
for (const path of oldAssets) {
  const immutableBytes = git('show', `${oldCommit}:${repoPath(path)}`);
  assert.equal(sha256(immutableBytes), oldShellSha256[path], `immutable v94 bytes drifted for ${path}`);
}

assert.match(source, /personal-health-os-v95/);
assert.doesNotMatch(source, /personal-health-os-v94/);
assert.equal(sha256(Buffer.from(source)), v95WorkerSha256);
const state = runtime();
await lifecycle(state, 'install');
assert.equal(state.skipped, true);
assert.deepEqual(state.installed, newAssets);
assert.equal(new Set(state.installed).size, state.installed.length);
assert.equal(state.installed.indexOf('/static/shared-primitives.js?v=95') + 1, state.installed.indexOf('/static/app.js?v=95'));
await lifecycle(state, 'activate');
assert.equal(state.claimed, true);
assert.deepEqual([...state.stores.keys()], ['personal-health-os-v95']);
state.online = false;
for (const path of newAssets) assert.deepEqual(await fetchPath(state, path), { cache: 'personal-health-os-v95', path });
assert.equal(await fetchPath(state, '/static/app.js?v=94'), undefined);
assert.equal(await fetchPath(state, '/private-draft.json'), undefined);
assert.equal(await fetchPath(state, '/api/body-metrics'), undefined);
assert.equal(await fetchPath(state, '/api/meal-templates/1/apply', 'POST', '{"idempotency_key":"private-op"}'), undefined);
assert.equal(state.networkRequests.length, newAssets.length, 'only explicit shell fetches attempted network');
const beforeReconnect = state.networkRequests.length;
state.online = true;
assert.equal(state.networkRequests.length, beforeReconnect, 'reconnect must initiate zero requests');
assert.ok(state.networkRequests.every(request => request.method === 'GET'));
for (const items of state.stores.values()) {
  for (const key of items) {
    assert.ok(newAssets.includes(key));
    assert.doesNotMatch(key, /api|operation|credential|private|health/i);
  }
}

const interrupted = runtime({ failAsset: '/static/app.js?v=95' });
await assert.rejects(lifecycle(interrupted, 'install'), /interrupted/);
assert.ok(interrupted.stores.has(oldCache), 'failed candidate install retains coherent old cache');
assert.equal(interrupted.handlers.has('activate'), true);
// Browser Cache.addAll is atomic. Model that guarantee before retrying this deterministic harness.
interrupted.stores.delete('personal-health-os-v95');
const recovered = runtime({ initial: interrupted.stores });
await lifecycle(recovered, 'install');
await lifecycle(recovered, 'activate');
assert.deepEqual([...recovered.stores.keys()], ['personal-health-os-v95']);
assert.deepEqual(recovered.installed, newAssets);

console.log('v94 to v95 coherent service-worker upgrade/privacy/interruption checks passed');
