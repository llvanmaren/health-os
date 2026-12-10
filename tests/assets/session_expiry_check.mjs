// Deterministic harness for the central session-expiry policy (Task 5).
//
// It extracts the pure, DOM-free SESSION_EXPIRY block straight out of the
// shipped app/static/index.html and proves the decisions that keep an expired
// session from stranding the user or leaving private state behind:
//
//   * exactly one teardown per expiry, however many parallel 401s land;
//   * a 401 from a session-transition endpoint (sign-in, change-password,
//     logout) is never a reason to tear down a live session;
//   * responses that resolve after expiry or logout are recognisable as stale;
//   * a successful sign-in restores the policy so the next expiry still fires.
//
// Run: node tests/assets/session_expiry_check.mjs
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/shared-primitives.js', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const match = html.match(/\/\/ >>> SESSION_EXPIRY\n([\s\S]*?)\/\/ <<< SESSION_EXPIRY/);
assert.ok(match, 'SESSION_EXPIRY marker block not found in index.html');

const context = vm.createContext({ console });
vm.runInContext(`${match[1]}\nthis.SessionExpiryPolicy = SessionExpiryPolicy;\nthis.SESSION_EXPIRED_MESSAGE = SESSION_EXPIRED_MESSAGE;`, context);
const { SessionExpiryPolicy, SESSION_EXPIRED_MESSAGE } = context;

let checks = 0;
const check = (fn) => { fn(); checks += 1; };

// 1) A private 401 expires the session exactly once, no matter how many
//    in-flight requests fail together. Repeated teardown would otherwise bump
//    the auth generation over and over and re-announce the login message.
check(() => {
  const policy = new SessionExpiryPolicy();
  assert.equal(policy.isExpired(), false, 'a fresh policy is not expired');
  assert.equal(policy.shouldExpire(401, '/api/status?date=2026-09-02'), true,
    'the first private 401 must expire the session');
  assert.equal(policy.isExpired(), true, 'expiry is observable synchronously');
  assert.equal(policy.shouldExpire(401, '/api/nutrition/2026-09-02'), false,
    'a second parallel 401 must not tear the app down again');
  assert.equal(policy.shouldExpire(401, '/api/goals'), false,
    'a third parallel 401 must not tear the app down again');
});

// 2) Non-401 statuses never expire a session: a 403 CSRF failure, a 404, a 409
//    replay, or a 500 must leave the authenticated view exactly as it was.
check(() => {
  const policy = new SessionExpiryPolicy();
  for (const status of [200, 204, 400, 403, 404, 409, 422, 500, 502]) {
    assert.equal(policy.shouldExpire(status, '/api/status'), false, `${status} must not expire the session`);
  }
  assert.equal(policy.isExpired(), false);
});

// 3) Sign-in and change-password reject credentials with 401 while the current
//    session is still valid, and logout is already ending the session. None of
//    the three session-transition endpoints may trigger expiry teardown.
check(() => {
  const policy = new SessionExpiryPolicy();
  assert.equal(policy.shouldExpire(401, '/api/auth/login'), false,
    'a wrong password at sign-in is not an expired session');
  assert.equal(policy.shouldExpire(401, '/api/auth/change-password'), false,
    'a wrong current password must not destroy the live session');
  assert.equal(policy.shouldExpire(401, '/api/auth/logout'), false,
    'logging out is not a session expiry announcement');
  assert.equal(policy.isExpired(), false, 'the transition flows leave the session intact');
  // A query string or fragment must not defeat the exemption.
  assert.equal(policy.shouldExpire(401, '/api/auth/login?next=/'), false);
  assert.equal(policy.isExpired(), false);
  assert.equal(SessionExpiryPolicy.isSessionTransition('/api/auth/logout#x'), true);
  assert.equal(SessionExpiryPolicy.isSessionTransition('/api/status'), false);
  // ...but a lookalike private path is not exempt.
  assert.equal(policy.shouldExpire(401, '/api/auth/login-history'), true,
    'only the exact session-transition endpoints are exempt');
});

// 4) /api/auth/status is a private read: its 401 is the ordinary expiry signal.
check(() => {
  const policy = new SessionExpiryPolicy();
  assert.equal(policy.shouldExpire(401, '/api/auth/status'), true);
});

// 5) Requests that started before expiry must be recognisable as stale when
//    they resolve afterwards, so a late private payload can never be rendered
//    into a screen that has already returned to login.
check(() => {
  const policy = new SessionExpiryPolicy();
  const inFlight = policy.mark();
  assert.equal(policy.isStale(inFlight), false, 'a live request is not stale');
  policy.shouldExpire(401, '/api/status');
  assert.equal(policy.isStale(inFlight), true, 'a request that predates expiry is stale');
  const afterExpiry = policy.mark();
  assert.equal(policy.isStale(afterExpiry), true, 'nothing started while expired may render');
});

// 6) Signing back in restores the policy: the next genuine expiry must fire,
//    and requests issued by the new session must not be treated as stale.
check(() => {
  const policy = new SessionExpiryPolicy();
  policy.shouldExpire(401, '/api/status');
  policy.restore();
  assert.equal(policy.isExpired(), false, 'a fresh session is not expired');
  const fresh = policy.mark();
  assert.equal(policy.isStale(fresh), false, 'the new session may render its own responses');
  assert.equal(policy.shouldExpire(401, '/api/status'), true, 'the next expiry must still fire');
  assert.equal(policy.isStale(fresh), true);
});

// 7) An explicit logout ends the session epoch too, so a private read that was
//    already in flight when the user pressed Sign out can never render.
check(() => {
  const policy = new SessionExpiryPolicy();
  const inFlight = policy.mark();
  policy.invalidate();
  assert.equal(policy.isStale(inFlight), true, 'a read issued before logout must not render');
  assert.equal(policy.isExpired(), false, 'logout is not an expiry announcement');
  const afterLogout = policy.mark();
  assert.equal(policy.isStale(afterLogout), false, 'the post-logout epoch is internally consistent');
});

// 8) The user-facing copy must be useful and must never leak private detail.
check(() => {
  assert.equal(typeof SESSION_EXPIRED_MESSAGE, 'string');
  assert.ok(SESSION_EXPIRED_MESSAGE.length >= 30, 'the expiry message must actually explain what happened');
  const lowered = SESSION_EXPIRED_MESSAGE.toLowerCase();
  assert.ok(lowered.includes('sign in'), 'the message must tell the user what to do next');
  assert.ok(/session|signed out/.test(lowered), 'the message must say why the app returned to login');
  for (const leak of ['token', 'csrf', 'cookie', 'kg', 'calorie', 'weight', '401', 'owner']) {
    assert.ok(!lowered.includes(leak), `expiry copy must not mention ${leak}`);
  }
});

console.log(`session expiry policy: ${checks} scenario groups passed`);
