import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import vm from 'node:vm';
import { execFileSync } from 'node:child_process';

// Immutable published v107 -> v108 transition; candidate v109 is tested separately.
const COMMIT = '7b4e320918834e5192127dbf70e45550a7fb95b0';
const TREE = '10ac3536f32416e66e8a36b61195a80c219d8d5d';
const FILE_SHA256 = '4ac0a5404c60d46fc78003bfdb1f046e7878c2f10a611ef91d2fa96f9fec723f';
const HTML_SHA256 = '7098bb0d82ff7971c0d0a5c2934682fde12a7d74e11456cad67542a7536132f3';
const oldCache = 'personal-health-os-v107';
const newCache = 'personal-health-os-v108';
const oldAssets = ['/', '/static/styles.css?v=107', '/static/label-capture.js?v=107', '/static/meal-photo.js?v=107', '/static/four-week-training-proposal.js?v=107', '/static/vision-review.js?v=107', '/static/shared-primitives.js?v=107', '/static/app.js?v=107', '/static/manifest.webmanifest', '/static/icon.svg', '/static/scanner.js', '/static/vendor/zxing/zxing-0.21.3.min.js'];
const newAssets = oldAssets.map(path => path.includes('?v=107') ? path.replace('?v=107', '?v=108') : path);
const git = (...args) => execFileSync('git', args, { cwd: new URL('../..', import.meta.url), encoding: null });
const sha = bytes => crypto.createHash('sha256').update(bytes).digest('hex');
const oldSource = git('show', `${COMMIT}:app/static/service-worker.js`);
const oldHtml = git('show', `${COMMIT}:app/static/index.html`);
// Both historical sides are pinned; candidate v109 has its own checks.
const V108_COMMIT = '0859f5dcc77ce98305fac166bd6f7fea85ff79f9';
const v108Source = git('show', `${V108_COMMIT}:app/static/service-worker.js`);
const v108Html = git('show', `${V108_COMMIT}:app/static/index.html`);
assert.equal(sha(v108Source), 'fdf2bf5038d808ae059c948403e7e23eaa2b4ab61cfd19f84a3b4fc0416d9b44');
assert.equal(sha(v108Html), 'de2d9c738aa6edd4c645599f3d1c511454fe84aaab859bac91a6755b3a15c710');
const source = v108Source.toString();
const html = v108Html.toString();

assert.equal(git('rev-parse', `${COMMIT}^{tree}`).toString().trim(), TREE);
assert.equal(sha(oldSource), FILE_SHA256);
assert.equal(sha(oldHtml), HTML_SHA256);
assert.ok(oldSource.toString().includes(`const CACHE_NAME = '${oldCache}'`));
for (const path of oldAssets) assert.ok(oldSource.toString().includes(`'${path}'`), `published v107 precached ${path}`);
for (const path of oldAssets.filter(path => path.includes('?v=107'))) assert.ok(oldHtml.toString().includes(`"${path}"`), `published document loads ${path}`);
assert.match(source, /const CACHE_NAME = 'personal-health-os-v108'/);
assert.doesNotMatch(source, /personal-health-os-v107|\?v=107/);
for (const path of newAssets.filter(path => path.includes('?v=108'))) assert.ok(html.includes(`"${path}"`), `document loads ${path}`);
assert.doesNotMatch(html, /\?v=107/);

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
assert.deepEqual([...state.stores.keys()], [newCache], 'stale v107 cache is evicted');
for (const path of newAssets) assert.deepEqual(await request(state, path), { cache: newCache, path });
for (const path of ['/api/health', '/api/nutrition/2026-01-01/entries', '/api/workouts/242']) {
  assert.equal(await request(state, path), undefined, `${path} bypasses the worker`);
}
assert.equal(await request(state, '/api/workouts/242', 'PUT'), undefined);
assert.equal(await request(state, 'https://outside.test/static/app.js?v=108'), undefined);
for (const path of oldAssets.filter(path => path.includes('?v=107'))) assert.equal(await request(state, path), undefined, `old asset ${path} absent`);
const interrupted = runtime(true);
await assert.rejects(life(interrupted, 'install'), /interrupted/);
assert.deepEqual([...interrupted.stores.keys()], [oldCache], 'interrupted install keeps published v107 shell');
console.log(`immutable v107 to v108 upgrade: ${newAssets.length} shell assets passed`);
