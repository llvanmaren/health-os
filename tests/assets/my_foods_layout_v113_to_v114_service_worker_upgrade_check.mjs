// Immediate deployed predecessor: published v113 base; the candidate shell is the
// one on disk, read from the worker rather than written down here.
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import {execFileSync} from 'node:child_process';
import fs from 'node:fs';
import vm from 'node:vm';
const root = new URL('../..', import.meta.url);
const oldWorker = execFileSync('git', ['show', '3aaa413fc43ebe96090ea6a3c030d28194c6b85d:app/static/service-worker.js'], {cwd: root, encoding: 'utf8'});
assert.equal(crypto.createHash('sha256').update(oldWorker).digest('hex'), '98768217609bee636b278ca8f476bd00e468a5dcabad9fa40332e9a131df604e');
const worker = fs.readFileSync(new URL('../../app/static/service-worker.js', import.meta.url), 'utf8');
const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8');
const oldCache = 'personal-health-os-v113';
const newCache = worker.match(/const CACHE_NAME = '([^']+)'/)[1];
const newVersion = newCache.match(/-v(\d+)$/)[1];
const oldAssets = [...oldWorker.matchAll(/^  '([^']+)',?$/gm)].map(m => m[1]);
const assets = [...worker.matchAll(/^  '([^']+)',?$/gm)].map(m => m[1]);
assert.ok(oldWorker.includes(`const CACHE_NAME = '${oldCache}'`));
assert.ok(worker.includes(`const CACHE_NAME = '${newCache}'`));
// S51 declares the one shell asset added since v113: theme.js, precached
// content-addressed right after styles.css, in document order (it must work on
// an offline cold start).
assert.equal(assets.length, 13);
assert.equal(new Set(assets).size, assets.length);
const htmlRef = path => [...html.matchAll(/(?:href|src)="([^"]+)"/g)].map(m => m[1].replaceAll('&amp;', '&')).find(ref => ref.split('?')[0] === path);
const expectedAssets = oldAssets.map(path => {
  const next = path.replace('?v=113', `?v=${newVersion}`);
  if (!['/static/app.js', '/static/styles.css'].includes(next.split('?')[0])) return next;
  return htmlRef(next.split('?')[0]);
});
expectedAssets.splice(expectedAssets.findIndex(path => path.startsWith('/static/styles.css?')) + 1, 0, htmlRef('/static/theme.js'));
assert.deepEqual(assets, expectedAssets);
// Changed shell bytes retain exact content identities in both HTML and precache.
const changedAssets = ['/static/app.js', '/static/styles.css', '/static/theme.js'];
for (const path of assets.filter(path => path.includes(`?v=${newVersion}`) && !changedAssets.includes(path.split('?')[0]))) {
  assert.ok(html.includes(`"${path}"`));
}
const references = [...html.matchAll(/<(?:link|script)\b[^>]*?\b(?:href|src)="([^"]+)"/g)]
  .map(match => match[1].replaceAll('&amp;', '&'));
for (const path of changedAssets) {
  const matches = references.filter(ref => new URL(ref, 'https://health.test').pathname === path);
  assert.equal(matches.length, 1);
  const ref = matches[0], url = new URL(ref, 'https://health.test');
  const body = fs.readFileSync(new URL('../../app' + path, import.meta.url));
  const digest = crypto.createHash('sha256').update(body).digest('hex');
  assert.deepEqual([...url.searchParams], [['v', newVersion], ['sha256', digest]]);
  assert.equal(ref, `${path}?v=${newVersion}&sha256=${digest}`);
  assert.equal(url.hash, '');
}
assert.ok(!html.includes('?v=113') && !worker.includes('?v=113'));
function runtime(fail = false) {
  const stores = new Map([[oldCache, new Set(oldAssets)]]), handlers = new Map();
  const calls = {skipWaiting: 0, claim: 0, deleted: []};
  const caches = {
    open: async name => ({addAll: async items => {if (fail) throw new Error('interrupted'); stores.set(name, new Set(items));}}),
    keys: async () => [...stores.keys()], delete: async key => {calls.deleted.push(key); return stores.delete(key);},
    match: async request => {const key = new URL(request.url).pathname + new URL(request.url).search;
      for (const [cache, items] of stores) if (items.has(key)) return {cache, key};},
  };
  const self = {location: {origin: 'https://health.test'}, skipWaiting() {calls.skipWaiting++;}, clients: {claim() {calls.claim++;}}, addEventListener: (name, handler) => handlers.set(name, handler)};
  vm.runInNewContext(worker, {self, caches, URL, Promise, Set, fetch: async () => {throw new Error('offline');}});
  return {stores, handlers, calls};
}
async function lifecycle(state, name) {let pending; state.handlers.get(name)({waitUntil: promise => {pending = promise;}}); return pending;}
async function request(state, path) {let pending; state.handlers.get('fetch')({request: {method: 'GET', url: 'https://health.test' + path}, respondWith: promise => {pending = promise;}}); return pending;}
const state = runtime();
await lifecycle(state, 'install'); await lifecycle(state, 'activate');
assert.deepEqual([...state.stores.keys()], [newCache]);
assert.deepEqual([...state.stores.get(newCache)], assets);
assert.deepEqual(state.calls, {skipWaiting: 1, claim: 1, deleted: [oldCache]});
for (const path of assets) assert.deepEqual(await request(state, path), {cache: newCache, key: path});
for (const path of ['/api/coaching/weekly-review', '/api/foods/search', '/api/auth/session']) assert.equal(await request(state, path), undefined);
for (const path of oldAssets.filter(path => path.includes('?v=113'))) assert.equal(await request(state, path), undefined);
for (const [method, url] of [['POST', 'https://health.test/api/foods'], ['GET', 'https://other.test/']]) {
  let intercepted = false;
  state.handlers.get('fetch')({request: {method, url}, respondWith() {intercepted = true;}});
  assert.equal(intercepted, false);
}
const interrupted = runtime(true);
await assert.rejects(lifecycle(interrupted, 'install'), /interrupted/);
assert.deepEqual([...interrupted.stores.keys()], [oldCache]);
console.log(`v113 to v${newVersion} personal food upgrade: ${assets.length} shell assets passed`);
