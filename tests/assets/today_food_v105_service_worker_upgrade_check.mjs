import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import vm from 'node:vm';
import { execFileSync } from 'node:child_process';

const COMMIT = 'e9f0faef04a1361b4f82fe6ba31ea0a49149f355';
const TREE = '04f2cadf975f7bc5343640c7fda8053a7082e3c8';
const FILE_SHA256 = '33092a62663afa7ff419dc877272a75e20b73089662a6d358e89c1bc62254766';
const oldCache = 'personal-health-os-v105';
const oldAssets = ['/', '/static/styles.css?v=105', '/static/label-capture.js?v=105', '/static/meal-photo.js?v=105', '/static/four-week-training-proposal.js?v=105', '/static/vision-review.js?v=105', '/static/shared-primitives.js?v=105', '/static/app.js?v=105', '/static/manifest.webmanifest', '/static/icon.svg', '/static/scanner.js', '/static/vendor/zxing/zxing-0.21.3.min.js'];
const newAssets = oldAssets.map(path => path.includes('?v=105') ? path.replace('?v=105', '?v=106') : path);
// Historical v105→v106 evidence uses the published v106 worker, never the current shell.
const git = (...args) => execFileSync('git', args, { cwd: new URL('../..', import.meta.url), encoding: null });
const sha = bytes => crypto.createHash('sha256').update(bytes).digest('hex');
const oldSource = git('show', `${COMMIT}:app/static/service-worker.js`);
const V106_COMMIT = '0a7c4ba8bd8d0c0f53cd690fe60a5cd4b8089a56';
const sourceBytes = git('show', `${V106_COMMIT}:app/static/service-worker.js`);
assert.equal(git('rev-parse', `${V106_COMMIT}^{tree}`).toString().trim(), '3aa5e5fe9ab18d5e519f34526472dfcd7b29a109');
assert.equal(sha(sourceBytes), 'f83b22e574df0e0ad855b92e7b2b5af42c7b2611ae6f3e77f41a925e85b59066');
const source = sourceBytes.toString();

assert.equal(git('rev-parse', `${COMMIT}^{tree}`).toString().trim(), TREE);
assert.equal(sha(oldSource), FILE_SHA256);
for (const path of oldAssets) assert.ok(oldSource.toString().includes(`'${path}'`), `published v105 precached ${path}`);
assert.match(source, /personal-health-os-v106/);
assert.doesNotMatch(source, /personal-health-os-v105|\?v=105/);

function runtime(fail = false) {
  const stores = new Map([[oldCache, new Set(oldAssets)]]);
  const handlers = new Map();
  let installed = [];
  let claimed = false;
  let skippedWaiting = false;
  const caches = {
    open: async name => ({
      addAll: async items => {
        installed = [...items];
        if (fail) throw new Error('interrupted');
        stores.set(name, new Set(items));
      },
    }),
    keys: async () => [...stores.keys()],
    delete: async key => stores.delete(key),
    match: async request => {
      const url = new URL(request.url);
      const key = url.pathname + url.search;
      for (const [cache, items] of stores) if (items.has(key)) return { cache, path: key };
    },
  };
  const self = {
    location: { origin: 'https://health.test' },
    skipWaiting() { skippedWaiting = true; },
    clients: { claim() { claimed = true; } },
    addEventListener: (type, fn) => handlers.set(type, fn),
  };
  vm.runInNewContext(source, { self, caches, URL, Promise, Set, fetch: async () => { throw new Error('offline'); } });
  return { stores, handlers, get installed() { return installed; }, get claimed() { return claimed; }, get skippedWaiting() { return skippedWaiting; } };
}

async function life(state, type) {
  let pending;
  state.handlers.get(type)({ waitUntil: promise => { pending = promise; } });
  return pending;
}

async function request(state, path, method = 'GET') {
  let pending;
  const url = path.startsWith('http') ? path : `https://health.test${path}`;
  state.handlers.get('fetch')({
    request: { method, url },
    respondWith: promise => { pending = promise; },
  });
  return pending;
}

const state = runtime();
await life(state, 'install');
assert.deepEqual(state.installed, newAssets);
assert.equal(new Set(state.installed).size, newAssets.length, 'no duplicate precache entries');
assert.equal(state.skippedWaiting, true);
await life(state, 'activate');
assert.equal(state.claimed, true);
assert.deepEqual([...state.stores.keys()], ['personal-health-os-v106'], 'stale v105 cache is evicted');
for (const path of newAssets) assert.deepEqual(await request(state, path), { cache: 'personal-health-os-v106', path });
for (const path of ['/api/workouts/242', '/api/workout-templates', '/api/exercises']) {
  assert.equal(await request(state, path), undefined, `${path} bypasses the worker`);
}
assert.equal(await request(state, '/api/workouts/242', 'PUT'), undefined);
assert.equal(await request(state, 'https://outside.test/static/app.js?v=105'), undefined);
for (const path of oldAssets.filter(path => path.includes('?v=105'))) assert.equal(await request(state, path), undefined, `old asset ${path} absent`);
const interrupted = runtime(true);
await assert.rejects(life(interrupted, 'install'), /interrupted/);
assert.deepEqual([...interrupted.stores.keys()], [oldCache], 'interrupted install keeps published v105 shell');
console.log(`immutable v105 to v106 upgrade: ${newAssets.length} shell assets passed`);
