import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import vm from 'node:vm';
import { execFileSync } from 'node:child_process';

const COMMIT = 'b188f8af1d370cfb4276e25901739976d64c6aa3';
const TREE = '5b22e40a6916ebce1c0e900dbed311ce8c26d432';
const FILE_SHA256 = 'c346771d195371caa3ec531848870ac2d55c32cd7e59a7499525d26b6b3f9d6f';
const oldCache = 'personal-health-os-v104';
const oldAssets = ['/', '/static/styles.css?v=104', '/static/label-capture.js?v=104', '/static/meal-photo.js?v=104', '/static/four-week-training-proposal.js?v=104', '/static/vision-review.js?v=104', '/static/shared-primitives.js?v=104', '/static/app.js?v=104', '/static/manifest.webmanifest', '/static/icon.svg', '/static/scanner.js', '/static/vendor/zxing/zxing-0.21.3.min.js'];
const newAssets = oldAssets.map(path => path.includes('?v=104') ? path.replace('?v=104', '?v=105') : path);
const git = (...args) => execFileSync('git', args, { cwd: new URL('../..', import.meta.url), encoding: null });
const sha = bytes => crypto.createHash('sha256').update(bytes).digest('hex');
const oldSource = git('show', `${COMMIT}:app/static/service-worker.js`);
// Freeze the published v105 worker; the current worker now tests v105→v106 separately.
const sourceBytes = git('show', 'e9f0faef04a1361b4f82fe6ba31ea0a49149f355:app/static/service-worker.js');
const source = sourceBytes.toString();

assert.equal(git('rev-parse', `${COMMIT}^{tree}`).toString().trim(), TREE);
assert.equal(sha(oldSource), FILE_SHA256);
assert.equal(sha(sourceBytes), '33092a62663afa7ff419dc877272a75e20b73089662a6d358e89c1bc62254766');
for (const path of oldAssets) assert.ok(oldSource.toString().includes(`'${path}'`), `published v104 precached ${path}`);
assert.match(source, /personal-health-os-v105/);
assert.doesNotMatch(source, /personal-health-os-v104|\?v=104/);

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
assert.deepEqual([...state.stores.keys()], ['personal-health-os-v105'], 'stale v104 cache is evicted');
for (const path of newAssets) assert.deepEqual(await request(state, path), { cache: 'personal-health-os-v105', path });
for (const path of ['/api/workouts/242', '/api/workout-templates', '/api/exercises']) {
  assert.equal(await request(state, path), undefined, `${path} bypasses the worker`);
}
assert.equal(await request(state, '/api/workouts/242', 'PUT'), undefined);
assert.equal(await request(state, 'https://outside.test/static/app.js?v=105'), undefined);
for (const path of oldAssets.filter(path => path.includes('?v=104'))) assert.equal(await request(state, path), undefined, `old asset ${path} absent`);
const interrupted = runtime(true);
await assert.rejects(life(interrupted, 'install'), /interrupted/);
assert.deepEqual([...interrupted.stores.keys()], [oldCache], 'interrupted install keeps published v104 shell');
console.log(`immutable v104 to v105 upgrade: ${newAssets.length} shell assets passed`);
