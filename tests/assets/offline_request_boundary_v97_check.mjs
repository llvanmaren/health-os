import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const source = fs.readFileSync(new URL('../../app/static/shared-primitives.js', import.meta.url), 'utf8');
const windowObject = {};
vm.runInNewContext(source, { window: windowObject });
const ns = windowObject.HealthOSSharedPrimitives;
let checks = 0;
const check = async fn => { await fn(); checks += 1; };
const response = { status: 200, ok: true, json: async () => ({ ok: true }) };
function client(online) {
  const calls = [];
  const expiry = new ns.SessionExpiryPolicy();
  return {
    calls,
    api: ns.createApiClient({
      fetch: async (...args) => { calls.push(args); return response; },
      sessionExpiry: expiry,
      getCsrfToken: () => 'token',
      onUnauthorized: () => {},
      isOnline: () => online.value,
    }),
  };
}
async function rejected(promise) { try { await promise; } catch (error) { return error; } assert.fail('expected rejection'); }

for (const method of ['POST', 'put', 'PATCH', 'DELETE', 'OPTIONS']) {
  await check(async () => {
    const online = { value: false };
    const { api, calls } = client(online);
    const error = await rejected(api('/api/write', { method, body: '{}' }));
    assert.equal(error.name, 'OfflineWriteError');
    assert.equal(error.code, 'OFFLINE_WRITE_BLOCKED');
    assert.equal(error.offline, true);
    assert.equal(error.method, method.toUpperCase());
    assert.equal(calls.length, 0, 'offline write must stop before fetch');
  });
}
await check(async () => {
  const online = { value: false }; const { api, calls } = client(online);
  assert.deepEqual(await api('/api/read'), { ok: true });
  assert.equal(calls.length, 1);
});
await check(async () => {
  const online = { value: false }; const { api, calls } = client(online);
  assert.deepEqual(await api('/api/read', { method: 'HEAD' }), { ok: true });
  assert.equal(calls.length, 1);
});
await check(async () => {
  const online = { value: true }; const { api, calls } = client(online);
  const pending = api('/api/write', { method: 'POST', body: '{}' });
  online.value = false;
  assert.deepEqual(await pending, { ok: true });
  assert.equal(calls.length, 1, 'already-transmitted write semantics stay transport-owned');
});
assert.equal(checks, 8);
console.log(`offline request boundary: ${checks} checks passed`);
