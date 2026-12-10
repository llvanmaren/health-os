import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import vm from 'node:vm';
import { execFileSync } from 'node:child_process';

const COMMIT = '8e8b97e981d14e0ddf2073e6a2b35cde3588aa4d';
const TREE = '30500fd2fcbca1c753b2d6330992147201032615';
const FILE_SHA256 = 'bc13a55bbf89ca09e3086c12226016f80b38371e56a76f4fc2de408f6a5d064f';
const oldCache = 'personal-health-os-v101';
const oldAssets = ['/', '/static/styles.css?v=101', '/static/label-capture.js?v=101', '/static/meal-photo.js?v=101', '/static/four-week-training-proposal.js?v=101', '/static/vision-review.js?v=101', '/static/shared-primitives.js?v=101', '/static/app.js?v=101', '/static/manifest.webmanifest', '/static/icon.svg', '/static/scanner.js', '/static/vendor/zxing/zxing-0.21.3.min.js'];
const newAssets = oldAssets.map(path => path.includes('?v=101') ? path.replace('?v=101', '?v=102') : path);

const git = (...args) => execFileSync('git', args, { cwd: new URL('../..', import.meta.url), encoding: null });
const sha = bytes => crypto.createHash('sha256').update(bytes).digest('hex');
const source = git('show', 'ab3719ac5f49240e226cdaea60475b998753a797:app/static/service-worker.js').toString();
assert.equal(sha(Buffer.from(source)), '88979dda618339b7e3106e5877b88fa966ccfcc0faf7b2310d77f6898d044738');
assert.equal(git('rev-parse', 'ab3719ac5f49240e226cdaea60475b998753a797^{tree}').toString().trim(), '5e810a7b906250d602579c57c62a9c000cf1a711');
const oldSource = git('show', `${COMMIT}:app/static/service-worker.js`);

assert.equal(git('rev-parse', `${COMMIT}^{tree}`).toString().trim(), TREE);
assert.equal(sha(oldSource), FILE_SHA256);
for (const path of oldAssets) assert.ok(oldSource.toString().includes(`'${path}'`), `accepted v101 precached ${path}`);
assert.match(source, /personal-health-os-v102/);
assert.doesNotMatch(source, /personal-health-os-v101|\?v=101/);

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
assert.deepEqual([...state.stores.keys()], ['personal-health-os-v102'], 'stale v101 cache is evicted');
for (const path of newAssets) assert.deepEqual(await request(state, path), { cache: 'personal-health-os-v102', path });
for (const path of ['/api/workouts/51/delete-review', '/api/workouts/51/restore-review']) {
  assert.equal(await request(state, path), undefined, `${path} bypasses the worker`);
}
assert.equal(await request(state, '/api/workouts/51/correction', 'POST'), undefined);
assert.equal(await request(state, 'https://outside.test/static/app.js?v=102'), undefined);
assert.equal(await request(state, '/static/app.js?v=101'), undefined);
const interrupted = runtime(true);
await assert.rejects(life(interrupted, 'install'), /interrupted/);
assert.deepEqual([...interrupted.stores.keys()], [oldCache], 'interrupted install keeps accepted v101 shell');
console.log(`immutable v101 to v102 upgrade: ${newAssets.length} shell assets passed`);
