// Task 8 seam contract: the injected API client, and app.js's `api` on top of it.
//
// The request implementation moved into shared-primitives.js behind
// `createApiClient`, but every accepted behavior must survive byte-for-byte.
// This harness pins the matrix that was observed against the inline PWA v81
// implementation before extraction:
//
//   credentials: 'same-origin' on every request;
//   Content-Type defaulted to application/json only when a body is present and
//     the caller did not set one;
//   X-CSRF-Token only for POST/PUT/PATCH/DELETE (case-insensitive) and only
//     when a token exists — and the client's token overrides a caller value;
//   caller headers merged, never dropped;
//   401 always reported to the app's teardown, including session transitions,
//     which the *policy* then exempts;
//   stale-session errors ("Signed out. Sign in again to continue.",
//     staleSession === true) thrown before any payload reaches a renderer;
//   error detail propagated from the JSON body, falling back to
//     `Request failed: <status>`; JSON parse failures on an OK response
//     propagate unchanged.
//
// The second half runs the *shipped* app.js API_CLIENT block against the real
// module, proving the wrapper app.js still declares is compatible and that
// mutable auth state stayed in app.js.
//
// Run: node tests/assets/shared_primitives_api_client_check.mjs
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const primitivesSource = fs.readFileSync(new URL('../../app/static/shared-primitives.js', import.meta.url), 'utf8');
const appSource = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');

function loadNamespace() {
  const windowObject = {};
  vm.runInNewContext(primitivesSource, { console, window: windowObject });
  return windowObject.HealthOSSharedPrimitives;
}

const ns = loadNamespace();

let checks = 0;
const check = async (fn) => { await fn(); checks += 1; };

// --- harness --------------------------------------------------------------
function makeClient({ csrfToken = null, expireForReal = true } = {}) {
  const state = {
    csrfToken,
    fetchCalls: [],
    unauthorized: [],
    respond: async () => ({ status: 200, ok: true, json: async () => ({}) }),
  };
  state.sessionExpiry = new ns.SessionExpiryPolicy();
  const api = ns.createApiClient({
    fetch: (path, init) => { state.fetchCalls.push({ path, init }); return state.respond(path, init); },
    sessionExpiry: state.sessionExpiry,
    getCsrfToken: () => state.csrfToken,
    onUnauthorized: (path) => {
      state.unauthorized.push(path);
      // Mirror app.js's expireSession: the policy, not the client, decides.
      if (expireForReal) state.sessionExpiry.shouldExpire(401, path);
    },
  });
  return { api, state };
}

const responds = (body, status = 200) => async () => ({
  status,
  ok: status >= 200 && status < 300,
  json: async () => body,
});

// The module runs in its own vm realm, so the request init it builds does not
// share this file's prototypes. Compare its data, not its realm.
const plain = (value) => JSON.parse(JSON.stringify(value));
const lastInit = (state) => plain(state.fetchCalls[state.fetchCalls.length - 1].init);

async function rejection(promise) {
  try { await promise; } catch (error) { return error; }
  assert.fail('expected the request to reject');
}

// 1) A plain GET: no Content-Type, no CSRF header, always same-origin
//    credentials, and the parsed JSON payload is returned as-is.
await check(async () => {
  const { api, state } = makeClient();
  state.respond = responds({ a: 1 });
  assert.deepEqual(await api('/api/status'), { a: 1 });
  assert.deepEqual(lastInit(state), { headers: {}, credentials: 'same-origin' });
  assert.equal(state.fetchCalls[0].path, '/api/status');
});

// 2) A mutation with a body gets both the JSON content type and the token, and
//    the caller's own options survive the spread.
await check(async () => {
  const { api, state } = makeClient({ csrfToken: 'tok' });
  state.respond = responds({ b: 2 });
  await api('/api/x', { method: 'POST', body: '{}' });
  assert.deepEqual(lastInit(state), {
    method: 'POST',
    body: '{}',
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': 'tok' },
    credentials: 'same-origin',
  });
});

// 3) A GET never carries the CSRF header even when a token exists, and a
//    bodiless mutation gets the token but no Content-Type.
await check(async () => {
  const { api, state } = makeClient({ csrfToken: 'tok' });
  state.respond = responds({});
  await api('/api/x', { method: 'GET' });
  assert.deepEqual(lastInit(state).headers, {});
  await api('/api/x', { method: 'HEAD' });
  assert.deepEqual(lastInit(state).headers, {});
  await api('/api/x', { method: 'DELETE' });
  assert.deepEqual(lastInit(state).headers, { 'X-CSRF-Token': 'tok' });
  // Method matching is case-insensitive: `delete` must still be protected.
  await api('/api/x', { method: 'delete' });
  assert.deepEqual(lastInit(state).headers, { 'X-CSRF-Token': 'tok' });
  await api('/api/x', { method: 'patch', body: '{}' });
  assert.deepEqual(lastInit(state).headers, { 'Content-Type': 'application/json', 'X-CSRF-Token': 'tok' });
  await api('/api/x', { method: 'put', body: '{}' });
  assert.deepEqual(lastInit(state).headers, { 'Content-Type': 'application/json', 'X-CSRF-Token': 'tok' });
});

// 4) Without a token no mutation header is invented — the app is simply not
//    authenticated yet, and the server will reject the call.
await check(async () => {
  const { api, state } = makeClient({ csrfToken: null });
  state.respond = responds({});
  await api('/api/x', { method: 'POST', body: '{}' });
  assert.deepEqual(lastInit(state).headers, { 'Content-Type': 'application/json' });
  assert.equal('X-CSRF-Token' in lastInit(state).headers, false);
});

// 5) Caller headers are merged, and an explicit Content-Type wins. The token,
//    however, is authoritative: a caller-supplied X-CSRF-Token is overwritten
//    with the live credential rather than trusted.
await check(async () => {
  const { api, state } = makeClient({ csrfToken: 'tok' });
  state.respond = responds({});
  await api('/api/x', { method: 'PUT', body: 'raw', headers: { 'Content-Type': 'text/plain', 'X-Extra': 'e' } });
  assert.deepEqual(lastInit(state).headers, {
    'Content-Type': 'text/plain',
    'X-Extra': 'e',
    'X-CSRF-Token': 'tok',
  });
  await api('/api/x', { method: 'POST', body: '{}', headers: { 'X-CSRF-Token': 'caller-supplied' } });
  assert.deepEqual(lastInit(state).headers, {
    'X-CSRF-Token': 'tok',
    'Content-Type': 'application/json',
  });
  // The caller's own headers object is not mutated in place.
  const supplied = { 'X-Extra': 'e' };
  await api('/api/x', { method: 'POST', body: '{}', headers: supplied });
  assert.deepEqual(supplied, { 'X-Extra': 'e' });
});

// 6) A GET with a body still gets the JSON content type (the accepted v81
//    behavior keys off the body, not the method).
await check(async () => {
  const { api, state } = makeClient();
  state.respond = responds({});
  await api('/api/x', { body: '{}' });
  assert.deepEqual(lastInit(state).headers, { 'Content-Type': 'application/json' });
});

// 7) Error propagation: the server's `detail` becomes the message, with a
//    status-bearing fallback when the body is absent or unparseable.
await check(async () => {
  const { api, state } = makeClient();
  state.respond = responds({ detail: 'Nope' }, 409);
  let error = await rejection(api('/api/x'));
  assert.equal(error.message, 'Nope');
  assert.equal(error.status, 409);
  assert.equal(error.staleSession, undefined);

  const structuredDetail = { code: 'media_too_large', message: 'Photo is too large.' };
  state.respond = responds({ detail: structuredDetail }, 413);
  error = await rejection(api('/api/photo', { method: 'POST', body: '{}' }));
  assert.deepEqual(plain(error.detail), structuredDetail);
  assert.equal(error.status, 413);

  state.respond = responds({}, 422);
  error = await rejection(api('/api/x'));
  assert.equal(error.message, 'Request failed: 422');
  assert.equal(error.status, 422);

  state.respond = async () => ({ status: 500, ok: false, json: async () => { throw new Error('bad json'); } });
  error = await rejection(api('/api/x'));
  assert.equal(error.message, 'Request failed: 500');
  assert.equal(error.status, 500);
});

// 8) A JSON parse failure on an OK response propagates unchanged — the client
//    must not disguise it as a request failure.
await check(async () => {
  const { api, state } = makeClient();
  state.respond = async () => ({
    status: 200, ok: true,
    json: async () => { throw new SyntaxError('Unexpected end of JSON input'); },
  });
  const error = await rejection(api('/api/x'));
  assert.equal(error.constructor.name, 'SyntaxError');
  assert.equal(error.message, 'Unexpected end of JSON input');
  assert.equal(error.status, undefined);
});

// 9) A private 401 reports to the app's teardown and then throws the
//    stale-session error, so an expired payload never reaches a renderer.
await check(async () => {
  const { api, state } = makeClient();
  state.respond = responds({ detail: 'Unauthorized' }, 401);
  const error = await rejection(api('/api/status'));
  assert.deepEqual(state.unauthorized, ['/api/status']);
  assert.equal(state.sessionExpiry.isExpired(), true);
  assert.equal(error.message, 'Signed out. Sign in again to continue.');
  assert.equal(error.status, 401);
  assert.equal(error.staleSession, true);
});

// 10) Every later private request is stale on arrival, whatever its status: a
//     200 that resolves into an expired session must not render.
await check(async () => {
  const { api, state } = makeClient();
  state.respond = responds({ detail: 'Unauthorized' }, 401);
  await rejection(api('/api/status'));
  state.respond = responds({ secret: 'private' }, 200);
  const error = await rejection(api('/api/goals'));
  assert.equal(error.message, 'Signed out. Sign in again to continue.');
  assert.equal(error.status, 200);
  assert.equal(error.staleSession, true);
});

// 11) A 401 on a session-transition path is still handed to the app (which
//     exempts it), and the caller receives the *server's* message, not the
//     stale-session copy: a wrong password is not an expired session.
await check(async () => {
  const { api, state } = makeClient();
  state.respond = responds({ detail: 'Invalid username or password' }, 401);
  const error = await rejection(api('/api/auth/login', { method: 'POST', body: '{}' }));
  assert.deepEqual(state.unauthorized, ['/api/auth/login']);
  assert.equal(state.sessionExpiry.isExpired(), false, 'the policy exempts the transition');
  assert.equal(error.message, 'Invalid username or password');
  assert.equal(error.status, 401);
  assert.equal(error.staleSession, undefined);
});

// 12) A sign-out that lands while a private read is in flight invalidates the
//     epoch; the resolved 200 is dropped rather than rendered.
await check(async () => {
  const { api, state } = makeClient();
  state.respond = async () => {
    state.sessionExpiry.invalidate();
    return { status: 200, ok: true, json: async () => ({ private: true }) };
  };
  const error = await rejection(api('/api/status'));
  assert.equal(error.message, 'Signed out. Sign in again to continue.');
  assert.equal(error.staleSession, true);
  assert.equal(error.status, 200);
});

// 13) The client never caches the credential: it reads the app's live auth
//     state per request, so there is no second source of truth to go stale.
await check(async () => {
  const { api, state } = makeClient({ csrfToken: 'first' });
  state.respond = responds({});
  await api('/api/x', { method: 'POST', body: '{}' });
  assert.equal(lastInit(state).headers['X-CSRF-Token'], 'first');
  state.csrfToken = 'rotated';
  await api('/api/x', { method: 'POST', body: '{}' });
  assert.equal(lastInit(state).headers['X-CSRF-Token'], 'rotated');
  state.csrfToken = null;
  await api('/api/x', { method: 'POST', body: '{}' });
  assert.equal('X-CSRF-Token' in lastInit(state).headers, false);
});

// --- app.js compatibility --------------------------------------------------
//
// 14) The shipped app.js seam still declares `api` and composes it from the
//     injected client. Running the real block against the real module proves
//     the wrapper is transparent and that `csrfToken` / `expireSession` stayed
//     in app.js.
await check(async () => {
  const block = appSource.match(/\/\/ >>> API_CLIENT\n([\s\S]*?)\/\/ <<< API_CLIENT/);
  assert.ok(block, 'app.js must keep a marked API_CLIENT seam');
  assert.ok(/async function api\(path, options = \{\}\) \{/.test(block[1]),
    'app.js must keep the api function declaration');

  const calls = { fetches: [], expired: [] };
  const context = vm.createContext({ console, createApiClient: ns.createApiClient });
  vm.runInContext(`
    let csrfToken = null;
    const sessionExpiry = new SessionExpiryPolicyStub();
    let respond = null;
    async function fetch(path, init) { record.fetches.push({ path, init }); return respond(path, init); }
    function expireSession(path) {
      record.expired.push(path);
      return sessionExpiry.shouldExpire(401, path);
    }
${block[1]}
    this.api = api;
    this.setToken = value => { csrfToken = value; };
    this.setRespond = value => { respond = value; };
    this.sessionExpiry = sessionExpiry;
  `, Object.assign(context, {
    SessionExpiryPolicyStub: ns.SessionExpiryPolicy,
    record: calls,
  }));

  context.setRespond(responds({ ok: true }));
  assert.deepEqual(await context.api('/api/status'), { ok: true });
  assert.deepEqual(plain(calls.fetches[0].init), { headers: {}, credentials: 'same-origin' });

  // Mutable auth state lives in app.js: setting it there changes the next
  // request, which is only possible if the client reads it back by injection.
  context.setToken('app-owned');
  await context.api('/api/x', { method: 'POST', body: '{}' });
  assert.deepEqual(plain(calls.fetches[1].init.headers), {
    'Content-Type': 'application/json',
    'X-CSRF-Token': 'app-owned',
  });

  // app.js still owns the 401 teardown decision.
  context.setRespond(responds({ detail: 'Unauthorized' }, 401));
  const error = await rejection(context.api('/api/goals'));
  assert.deepEqual(calls.expired, ['/api/goals']);
  assert.equal(context.sessionExpiry.isExpired(), true);
  assert.equal(error.staleSession, true);
  assert.equal(error.message, 'Signed out. Sign in again to continue.');
});

// --- app.js single-flight reads --------------------------------------------
//
// 15) app.js's seam collapses two owners asking for the same read in the same
//     instant into one request, and never lets a read issued after a write join
//     a flight that started before it.
await check(async () => {
  const block = appSource.match(/\/\/ >>> API_CLIENT\n([\s\S]*?)\/\/ <<< API_CLIENT/);
  const calls = { fetches: [] };
  const context = vm.createContext({ console, createApiClient: ns.createApiClient });
  vm.runInContext(`
    let csrfToken = 'token';
    const sessionExpiry = new SessionExpiryPolicyStub();
    const pending = [];
    async function fetch(path, init) {
      record.fetches.push({ path, init });
      return new Promise(resolve => pending.push(() => resolve({ status: 200, ok: true, json: async () => ({ path }) })));
    }
    function expireSession() { return false; }
${block[1]}
    this.api = api;
    this.prefetchRead = prefetchRead;
    this.dropPrefetchedRead = dropPrefetchedRead;
    this.release = () => pending.splice(0).forEach(resolve => resolve());
  `, Object.assign(context, { SessionExpiryPolicyStub: ns.SessionExpiryPolicy, record: calls }));

  // Two concurrent identical reads: one request, both payloads.
  const first = context.api('/api/status?date=2026-11-02');
  const second = context.api('/api/status?date=2026-11-02');
  context.release();
  assert.equal((await first).path, '/api/status?date=2026-11-02');
  assert.equal((await second).path, '/api/status?date=2026-11-02');
  assert.equal(calls.fetches.length, 1, 'an identical in-flight read must be joined, not repeated');

  // A settled read is not a cache: the next owner asks again.
  const third = context.api('/api/status?date=2026-11-02');
  context.release();
  await third;
  assert.equal(calls.fetches.length, 2);

  // A read issued ahead of its owner is kept until that owner consumes it.
  calls.fetches.length = 0;
  context.prefetchRead('/api/status?date=2026-11-03');
  context.release();
  assert.equal(calls.fetches.length, 1);
  assert.equal((await context.api('/api/status?date=2026-11-03')).path, '/api/status?date=2026-11-03');
  assert.equal(calls.fetches.length, 1, 'the consumer must join the read issued for it');

  // Dropped, it is not consumed by anybody: the owner that did not want it
  // releases it, and the next owner asks the server itself.
  const settle = () => new Promise(resolve => setImmediate(resolve));
  calls.fetches.length = 0;
  context.prefetchRead('/api/status?date=2026-11-04');
  context.release();
  await settle();
  context.dropPrefetchedRead('/api/status?date=2026-11-04');
  const afterDrop = context.api('/api/status?date=2026-11-04');
  context.release();
  await afterDrop;
  assert.equal(calls.fetches.length, 2);

  // Only the day's snapshot is shareable: every other read is asked again.
  calls.fetches.length = 0;
  const otherFirst = context.api('/api/coaching/weekly-review?date=2026-11-02');
  const otherSecond = context.api('/api/coaching/weekly-review?date=2026-11-02');
  context.release();
  context.release();
  await Promise.all([otherFirst, otherSecond]);
  assert.equal(calls.fetches.length, 2, 'only /api/status may be shared between owners');

  // A write invalidates it: the snapshot it holds predates the change.
  calls.fetches.length = 0;
  context.prefetchRead('/api/status?date=2026-11-05');
  context.release();
  await settle();
  const write = context.api('/api/nutrition/entries', { method: 'POST', body: '{}' });
  context.release();
  await write;
  const afterWrite = context.api('/api/status?date=2026-11-05');
  context.release();
  await afterWrite;
  assert.equal(calls.fetches.length, 3, 'a read after a write must not reuse a pre-write flight');
});

console.log(`shared primitives api client: ${checks} scenario groups passed`);
