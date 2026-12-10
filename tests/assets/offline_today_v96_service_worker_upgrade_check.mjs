import vm from 'node:vm';
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { APP_SHELL as oldAssets, CACHE_NAME as oldCache, COMMIT, SERVICE_WORKER_SHA256, SHELL_SHA256, TARGET_VERSION, TREE } from './offline_today_v96_old_client_fixture.mjs';
import { APP_SHELL as newAssets, CACHE_NAME as newCache, COMMIT as NEW_COMMIT } from './readiness_v98_fixture.mjs';

const git = (...args) => execFileSync('git', args, { cwd: new URL('../..', import.meta.url), encoding: null });
const sha = bytes => crypto.createHash('sha256').update(bytes).digest('hex');
const repoPath = path => path === '/' ? 'app/static/index.html' : `app/static/${path.split('?', 1)[0].replace('/static/', '')}`;
const source = git('show', `${NEW_COMMIT}:app/static/service-worker.js`).toString();
assert.equal(git('rev-parse', `${COMMIT}^{tree}`).toString().trim(), TREE);
assert.equal(sha(git('show', `${COMMIT}:app/static/service-worker.js`)), SERVICE_WORKER_SHA256);
for (const path of oldAssets) assert.equal(sha(git('show', `${COMMIT}:${repoPath(path)}`)), SHELL_SHA256[path]);
assert.equal(TARGET_VERSION, 97, 'the immutable fixture still describes the shipped v96 -> v97 target');
assert.deepEqual(newAssets, oldAssets.map(path => path.includes('?v=96') ? path.replace('?v=96', '?v=98') : path));
assert.match(source, /personal-health-os-v98/);
assert.doesNotMatch(source, /personal-health-os-v96/);

function runtime(fail = null) {
  const stores = new Map([[oldCache, new Set(oldAssets)]]), handlers = new Map(), requests = [];
  let installed = [], claimed = false;
  const caches = {
    open: async name => ({ addAll: async items => { installed = [...items]; if (fail) throw new Error('interrupted'); stores.set(name, new Set(items)); } }),
    keys: async () => [...stores.keys()], delete: async key => stores.delete(key),
    match: async request => { const key = new URL(request.url).pathname + new URL(request.url).search; for (const [cache, items] of stores) if (items.has(key)) return { cache, path: key }; },
  };
  const self = { location: { origin: 'https://health.test' }, skipWaiting() {}, clients: { claim() { claimed = true; } }, addEventListener: (type, fn) => handlers.set(type, fn) };
  vm.runInNewContext(source, { self, caches, URL, Promise, Set, fetch: async request => { requests.push(request); throw new Error('offline'); } });
  return { stores, handlers, requests, get installed() { return installed; }, get claimed() { return claimed; } };
}
async function life(state, type) { let pending; state.handlers.get(type)({ waitUntil: p => { pending = p; } }); return pending; }
async function request(state, path, method = 'GET') { let pending; state.handlers.get('fetch')({ request: { method, url: `https://health.test${path}` }, respondWith: p => { pending = p; } }); return pending; }
const state = runtime();
await life(state, 'install');
assert.deepEqual(state.installed, newAssets);
await life(state, 'activate');
assert.equal(state.claimed, true);
assert.deepEqual([...state.stores.keys()], [newCache]);
for (const path of newAssets) assert.deepEqual(await request(state, path), { cache: newCache, path });
assert.equal(await request(state, '/api/private', 'POST'), undefined);
assert.equal(await request(state, '/static/app.js?v=96'), undefined);
const before = state.requests.length;
assert.equal(state.requests.length, before, 'reconnect event queues no worker request');
const interrupted = runtime(true);
await assert.rejects(life(interrupted, 'install'), /interrupted/);
assert.ok(interrupted.stores.has(oldCache));
console.log('v96 fixture to v98 upgrade passed');
