import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import vm from 'node:vm';
import { execFileSync } from 'node:child_process';

const COMMIT = '8cebcf4dc2740389cb0a73e9c111c2b4074a252b';
const TREE = '497382ac0d88d3cd2185c74abe39ebef5a37d556';
const FILE_SHA256 = 'ade50a006b66c055d2f6f8fcb299c2476d30096a02329bd380f72f8078eccc59';
const NEW_COMMIT = 'd60ede08d4c521943f348d75e5af874e32c53dce';
const NEW_TREE = 'c6d638287193018b4b13070e6a6b11b27ce651b2';
const NEW_FILE_SHA256 = '0f05cb6cbfd3e660ba17317512303834d6f01fc33581f6ad3b1e7daff43058fc';
const oldCache = 'personal-health-os-v99';
const oldAssets = ['/', '/static/styles.css?v=99', '/static/label-capture.js?v=99', '/static/meal-photo.js?v=99', '/static/four-week-training-proposal.js?v=99', '/static/vision-review.js?v=99', '/static/shared-primitives.js?v=99', '/static/app.js?v=99', '/static/manifest.webmanifest', '/static/icon.svg', '/static/scanner.js', '/static/vendor/zxing/zxing-0.21.3.min.js'];
const newAssets = oldAssets.map(path => path.includes('?v=99') ? path.replace('?v=99', '?v=100') : path);
const git = (...args) => execFileSync('git', args, { cwd: new URL('../..', import.meta.url), encoding: null });
const sha = bytes => crypto.createHash('sha256').update(bytes).digest('hex');
const sourceBytes = git('show', `${NEW_COMMIT}:app/static/service-worker.js`);
const source = sourceBytes.toString();

assert.equal(git('rev-parse', `${COMMIT}^{tree}`).toString().trim(), TREE);
assert.equal(sha(git('show', `${COMMIT}:app/static/service-worker.js`)), FILE_SHA256);
assert.equal(git('rev-parse', `${NEW_COMMIT}^{tree}`).toString().trim(), NEW_TREE);
assert.equal(sha(sourceBytes), NEW_FILE_SHA256);
assert.match(source, /personal-health-os-v100/);
assert.doesNotMatch(source, /personal-health-os-v99/);

function runtime(fail = false) {
  const stores = new Map([[oldCache, new Set(oldAssets)]]);
  const handlers = new Map();
  let installed = [];
  let claimed = false;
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
    skipWaiting() {},
    clients: { claim() { claimed = true; } },
    addEventListener: (type, fn) => handlers.set(type, fn),
  };
  vm.runInNewContext(source, { self, caches, URL, Promise, Set, fetch: async () => { throw new Error('offline'); } });
  return { stores, handlers, get installed() { return installed; }, get claimed() { return claimed; } };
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
await life(state, 'activate');
assert.equal(state.claimed, true);
assert.deepEqual([...state.stores.keys()], ['personal-health-os-v100']);
for (const path of newAssets) assert.deepEqual(await request(state, path), { cache: 'personal-health-os-v100', path });
assert.equal(await request(state, '/api/nutrition/2060-01-10/batch'), undefined);
assert.equal(await request(state, '/api/nutrition/2060-01-10/batch', 'POST'), undefined);
assert.equal(await request(state, 'https://outside.test/static/app.js?v=100'), undefined);
assert.equal(await request(state, '/static/app.js?v=99'), undefined);
const interrupted = runtime(true);
await assert.rejects(life(interrupted, 'install'), /interrupted/);
assert.ok(interrupted.stores.has(oldCache));
console.log(`immutable v99 to v100 upgrade: ${newAssets.length} shell assets passed`);
