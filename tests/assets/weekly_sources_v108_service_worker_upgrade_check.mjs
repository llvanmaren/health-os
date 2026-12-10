import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import vm from 'node:vm';

const root = new URL('../..', import.meta.url);
const oldWorker = execFileSync('git', ['show', '0859f5dcc77ce98305fac166bd6f7fea85ff79f9:app/static/service-worker.js'], {cwd: root, encoding: 'utf8'});
assert.equal(crypto.createHash('sha256').update(oldWorker).digest('hex'), 'fdf2bf5038d808ae059c948403e7e23eaa2b4ab61cfd19f84a3b4fc0416d9b44');
// Pin both sides of the historical transition; current shell is now v110.
const worker = execFileSync('git', ['show', 'a920fa1:app/static/service-worker.js'], {cwd: root, encoding: 'utf8'});
const html = execFileSync('git', ['show', 'a920fa1:app/static/index.html'], {cwd: root, encoding: 'utf8'});
const oldCache = 'personal-health-os-v108';
const newCache = 'personal-health-os-v109';
const oldAssets = [...oldWorker.matchAll(/^  '([^']+)',?$/gm)].map(match => match[1]);
const assets = [...worker.matchAll(/^  '([^']+)',?$/gm)].map(match => match[1]);
assert.ok(oldWorker.includes(`const CACHE_NAME = '${oldCache}'`));
assert.ok(worker.includes(`const CACHE_NAME = '${newCache}'`));
assert.equal(assets.length, oldAssets.length);
assert.deepEqual(assets, oldAssets.map(path => path.replace('?v=108', '?v=109')));
for (const path of assets.filter(path => path.includes('?v=109'))) assert.ok(html.includes(`"${path}"`));
assert.ok(!html.includes('?v=108') && !worker.includes('?v=108'));

function runtime(fail = false) {
  const stores = new Map([[oldCache, new Set(oldAssets)]]);
  const handlers = new Map();
  const caches = {
    open: async name => ({addAll: async items => {
      if (fail) throw new Error('interrupted');
      stores.set(name, new Set(items));
    }}),
    keys: async () => [...stores.keys()],
    delete: async key => stores.delete(key),
    match: async request => {
      const key = new URL(request.url).pathname + new URL(request.url).search;
      for (const [cache, items] of stores) if (items.has(key)) return {cache, key};
    },
  };
  const self = {
    location: {origin: 'https://health.test'},
    skipWaiting() {}, clients: {claim() {}},
    addEventListener: (name, handler) => handlers.set(name, handler),
  };
  vm.runInNewContext(worker, {self, caches, URL, Promise, Set, fetch: async () => { throw new Error('offline'); }});
  return {stores, handlers};
}
async function lifecycle(state, name) {
  let pending;
  state.handlers.get(name)({waitUntil: promise => { pending = promise; }});
  return pending;
}
async function request(state, path) {
  let pending;
  state.handlers.get('fetch')({request: {method: 'GET', url: 'https://health.test' + path}, respondWith: promise => { pending = promise; }});
  return pending;
}
const state = runtime();
await lifecycle(state, 'install');
await lifecycle(state, 'activate');
assert.deepEqual([...state.stores.keys()], [newCache]);
for (const path of assets) assert.deepEqual(await request(state, path), {cache: newCache, key: path});
assert.equal(await request(state, '/api/coaching/weekly-review'), undefined);
assert.equal(await request(state, '/static/app.js?v=108'), undefined);
const interrupted = runtime(true);
await assert.rejects(lifecycle(interrupted, 'install'), /interrupted/);
assert.deepEqual([...interrupted.stores.keys()], [oldCache]);
console.log(`v108 to v109 weekly sources upgrade: ${assets.length} shell assets passed`);
