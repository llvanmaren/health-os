// S15 service-worker strategy: cache-first only for content-addressed URLs.
//
// A `sha256=` URL that this worker precached cannot change meaning, so the
// network must not be consulted for it at all. Everything else — the document,
// the unhashed helpers, the icons, the lazily loaded decoder — keeps the
// network-first strategy the offline cold start depends on, and /api/ is never
// answered from a cache under either strategy.
//
// Run: node tests/assets/cold_start_s15_worker_check.mjs
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const worker = fs.readFileSync(new URL('../../app/static/service-worker.js', import.meta.url), 'utf8');
const cacheName = worker.match(/const CACHE_NAME = '([^']+)'/)[1];
const assets = [...worker.matchAll(/^  '([^']+)',?$/gm)].map(match => match[1]);
const hashed = assets.filter(path => /[?&]sha256=[0-9a-f]{64}$/.test(path));
const unhashed = assets.filter(path => !hashed.includes(path));
assert.ok(hashed.length >= 2, 'the shell must pin at least the two content-addressed assets');
assert.ok(unhashed.includes('/'), 'the document stays network-first');

function runtime() {
  const stores = new Map();
  const handlers = new Map();
  const network = [];
  const caches = {
    open: async name => ({ addAll: async items => { stores.set(name, new Set(items)); } }),
    keys: async () => [...stores.keys()],
    delete: async key => stores.delete(key),
    match: async request => {
      const url = new URL(request.url);
      const key = url.pathname + url.search;
      for (const [cache, items] of stores) if (items.has(key)) return { from: 'cache', cache, key };
    },
  };
  const self = {
    location: { origin: 'https://health.test' },
    skipWaiting() {}, clients: { claim() {} },
    addEventListener: (name, handler) => handlers.set(name, handler),
  };
  vm.runInNewContext(worker, {
    self, caches, URL, Promise, Set, RegExp,
    fetch: async request => { network.push(new URL(request.url).pathname + new URL(request.url).search); return { from: 'network' }; },
  });
  return { stores, handlers, network };
}

const state = runtime();
let installed;
state.handlers.get('install')({ waitUntil: promise => { installed = promise; } });
await installed;
assert.deepEqual([...state.stores.keys()], [cacheName]);

async function request(path, method = 'GET') {
  let pending;
  const event = {
    request: { method, url: 'https://health.test' + path },
    respondWith: promise => { pending = promise; },
  };
  state.handlers.get('fetch')(event);
  return pending === undefined ? undefined : await pending;
}

// A matching content-addressed URL is answered from the cache, untouched network.
for (const path of hashed) {
  state.network.length = 0;
  assert.deepEqual(await request(path), { from: 'cache', cache: cacheName, key: path });
  assert.deepEqual(state.network, [], `${path} must not reach the network`);
}

// Every other precached shell URL still asks the network first.
for (const path of unhashed) {
  state.network.length = 0;
  assert.deepEqual(await request(path), { from: 'network' });
  assert.deepEqual(state.network, [path], `${path} must stay network-first`);
}

// A digest that does not match the precached bytes is not a shell URL at all:
// the worker declines it and the page gets ordinary browser fetching.
const stale = hashed[0].replace(/sha256=[0-9a-f]{64}/, 'sha256=' + '0'.repeat(64));
state.network.length = 0;
assert.equal(await request(stale), undefined);
assert.deepEqual(state.network, []);

// Private reads are never cached, and a write is never intercepted.
for (const path of ['/api/status?date=2026-11-02', '/api/auth/status', '/api/nutrition/2026-11-02/entries']) {
  assert.equal(await request(path), undefined);
}
assert.equal(await request(hashed[0], 'POST'), undefined);

console.log(`S15 worker strategy: ${hashed.length} cache-first and ${unhashed.length} network-first shell URLs passed`);
