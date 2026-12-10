import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import vm from 'node:vm';
import { execFileSync } from 'node:child_process';

// Published v106 worker: do not derive the old side from the candidate worker.
const COMMIT = '0a7c4ba8bd8d0c0f53cd690fe60a5cd4b8089a56';
const TREE = '3aa5e5fe9ab18d5e519f34526472dfcd7b29a109';
const FILE_SHA256 = 'f83b22e574df0e0ad855b92e7b2b5af42c7b2611ae6f3e77f41a925e85b59066';
const PUBLISHED_V107 = '7b4e320918834e5192127dbf70e45550a7fb95b0';
const V107_TREE = '10ac3536f32416e66e8a36b61195a80c219d8d5d';
const V107_WORKER_SHA256 = '4ac0a5404c60d46fc78003bfdb1f046e7878c2f10a611ef91d2fa96f9fec723f';
const V107_HTML_SHA256 = '7098bb0d82ff7971c0d0a5c2934682fde12a7d74e11456cad67542a7536132f3';
const oldCache = 'personal-health-os-v106';
const newCache = 'personal-health-os-v107';
const oldAssets = ['/', '/static/styles.css?v=106', '/static/label-capture.js?v=106', '/static/meal-photo.js?v=106', '/static/four-week-training-proposal.js?v=106', '/static/vision-review.js?v=106', '/static/shared-primitives.js?v=106', '/static/app.js?v=106', '/static/manifest.webmanifest', '/static/icon.svg', '/static/scanner.js', '/static/vendor/zxing/zxing-0.21.3.min.js'];
const newAssets = oldAssets.map(path => path.includes('?v=106') ? path.replace('?v=106', '?v=107') : path);
const git = (...args) => execFileSync('git', args, { cwd: new URL('../..', import.meta.url), encoding: null });
const sha = bytes => crypto.createHash('sha256').update(bytes).digest('hex');
const oldSource = git('show', `${COMMIT}:app/static/service-worker.js`);
const publishedWorker = git('show', `${PUBLISHED_V107}:app/static/service-worker.js`);
const publishedHtml = git('show', `${PUBLISHED_V107}:app/static/index.html`);
const source = publishedWorker.toString();
const html = publishedHtml.toString();

assert.equal(git('rev-parse', `${COMMIT}^{tree}`).toString().trim(), TREE);
assert.equal(git('rev-parse', `${PUBLISHED_V107}^{tree}`).toString().trim(), V107_TREE);
assert.equal(sha(publishedWorker), V107_WORKER_SHA256);
assert.equal(sha(publishedHtml), V107_HTML_SHA256);
assert.equal(sha(oldSource), FILE_SHA256);
assert.ok(oldSource.toString().includes(`const CACHE_NAME = '${oldCache}'`));
for (const path of oldAssets) assert.ok(oldSource.toString().includes(`'${path}'`), `published v106 precached ${path}`);
assert.match(source, /const CACHE_NAME = 'personal-health-os-v107'/);
assert.doesNotMatch(source, /personal-health-os-v106|\?v=106/);
for (const path of newAssets.filter(path => path.includes('?v=107'))) assert.ok(html.includes(`"${path}"`), `document loads ${path}`);
assert.doesNotMatch(html, /\?v=106/);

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
assert.deepEqual([...state.stores.keys()], [newCache], 'stale v106 cache is evicted');
for (const path of newAssets) assert.deepEqual(await request(state, path), { cache: newCache, path });
for (const path of ['/api/health', '/api/nutrition/2026-01-01/entries', '/api/workouts/242']) {
  assert.equal(await request(state, path), undefined, `${path} bypasses the worker`);
}
assert.equal(await request(state, '/api/workouts/242', 'PUT'), undefined);
assert.equal(await request(state, 'https://outside.test/static/app.js?v=107'), undefined);
for (const path of oldAssets.filter(path => path.includes('?v=106'))) assert.equal(await request(state, path), undefined, `old asset ${path} absent`);
const interrupted = runtime(true);
await assert.rejects(life(interrupted, 'install'), /interrupted/);
assert.deepEqual([...interrupted.stores.keys()], [oldCache], 'interrupted install keeps published v106 shell');
console.log(`immutable v106 to v107 upgrade: ${newAssets.length} shell assets passed`);
