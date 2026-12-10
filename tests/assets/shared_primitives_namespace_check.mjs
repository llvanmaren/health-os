// Task 8 seam contract: the frozen shared-primitives namespace.
//
// This harness loads the *shipped* app/static/shared-primitives.js as a classic
// script into a synthetic window and proves the properties app.js depends on:
//
//   * it is executable as a classic script (no module syntax, no bare imports);
//   * it leaks nothing into the global scope except the one namespace;
//   * the namespace is frozen and exports exactly the five moved primitives
//     plus the two public messages;
//   * constructor and function identities are stable across reads, so `x
//     instanceof ns.SessionExpiryPolicy` keeps working for every caller;
//   * both policy matrices, the dirty-form tracker, and the food-capture focus
//     ownership behave exactly as they did inline at accepted PWA v81.
//
// Run: node tests/assets/shared_primitives_namespace_check.mjs
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const source = fs.readFileSync(new URL('../../app/static/shared-primitives.js', import.meta.url), 'utf8');

let checks = 0;
const check = (fn) => { fn(); checks += 1; };

// The module runs in its own vm realm, so arrays and objects it returns do not
// share this file's prototypes. Compare their data, not their realm.
const plain = (value) => JSON.parse(JSON.stringify(value));

// --- load as a classic script ---------------------------------------------
const windowObject = {};
const context = vm.createContext({ console, window: windowObject });
// A classic <script> body. Module syntax would throw here, which is exactly the
// CSP/`script-src 'self'` compatible loading the shell relies on.
vm.runInContext(source, context, { filename: 'shared-primitives.js' });

const ns = windowObject.HealthOSSharedPrimitives;

// 1) The namespace exists on window and nothing else escaped into the global
//    scope. app.js is a sibling classic script sharing one global; a stray
//    binding here could silently shadow or collide with a domain renderer.
check(() => {
  assert.ok(ns, 'window.HealthOSSharedPrimitives must be published');
  const leaked = Object.keys(context).filter(key => !['console', 'window'].includes(key));
  assert.deepEqual(leaked, [], `shared-primitives.js leaked globals: ${leaked}`);
  assert.deepEqual(Object.keys(windowObject), ['HealthOSSharedPrimitives']);
});

// 2) Exactly the agreed exports, and the namespace is genuinely frozen: a later
//    script cannot swap a policy, a message, or the API client out from under
//    the app.
check(() => {
  assert.deepEqual(Object.keys(ns).sort(), [
    'DirtyFormTracker',
    'FoodCaptureFocusManager',
    'OfflineWriteError',
    'PwaUpdateState',
    'SESSION_EXPIRED_MESSAGE',
    'SessionExpiryPolicy',
    'UPDATE_READY_MESSAGE',
    'createApiClient',
    'describeErrorDetail',
  ]);
  assert.equal(Object.isFrozen(ns), true, 'the namespace must be frozen');
  assert.throws(() => { 'use strict'; ns.createApiClient = () => {}; }, TypeError);
  assert.throws(() => { 'use strict'; ns.SESSION_EXPIRED_MESSAGE = 'x'; }, TypeError);
  assert.throws(() => { 'use strict'; ns.injected = 1; }, TypeError);
  assert.throws(() => { 'use strict'; delete ns.SessionExpiryPolicy; }, TypeError);
  assert.deepEqual(Object.keys(ns).length, 9);
});

// 3) Identity stability. Callers use `instanceof` and compare constructors; a
//    getter that minted a fresh class per read would pass a shape check and
//    still break the app.
check(() => {
  assert.equal(ns.SessionExpiryPolicy, ns.SessionExpiryPolicy);
  assert.equal(ns.PwaUpdateState, ns.PwaUpdateState);
  assert.equal(ns.DirtyFormTracker, ns.DirtyFormTracker);
  assert.equal(ns.FoodCaptureFocusManager, ns.FoodCaptureFocusManager);
  assert.equal(ns.createApiClient, ns.createApiClient);
  assert.equal(typeof ns.createApiClient, 'function');
  for (const name of ['SessionExpiryPolicy', 'PwaUpdateState', 'DirtyFormTracker', 'FoodCaptureFocusManager']) {
    assert.equal(typeof ns[name], 'function', `${name} must be a constructor`);
    assert.equal(ns[name].name, name, 'the class name must survive extraction');
    assert.ok(new ns[name]({}) instanceof ns[name]);
  }
});

// 4) The two public messages are byte-identical to the accepted copy and still
//    leak nothing private.
check(() => {
  assert.equal(ns.SESSION_EXPIRED_MESSAGE,
    'Your session ended for privacy, so Health OS signed you out. Sign in again to continue — everything you already saved is safe.');
  assert.equal(ns.UPDATE_READY_MESSAGE,
    'A new version of Health OS is ready. Finish what you are doing, then reload — anything you have already saved stays saved.');
  for (const message of [ns.SESSION_EXPIRED_MESSAGE, ns.UPDATE_READY_MESSAGE]) {
    const lowered = message.toLowerCase();
    for (const leak of ['token', 'csrf', 'cookie', 'kg', 'calorie', 'weight', '401', 'owner']) {
      assert.ok(!lowered.includes(leak), `public copy must not mention ${leak}`);
    }
  }
});

// --- SessionExpiryPolicy matrix -------------------------------------------

// 5) One teardown per expiry, whatever number of parallel private 401s land.
check(() => {
  const policy = new ns.SessionExpiryPolicy();
  assert.equal(policy.isExpired(), false);
  assert.equal(policy.shouldExpire(401, '/api/status?date=2026-09-06'), true);
  assert.equal(policy.isExpired(), true);
  assert.equal(policy.shouldExpire(401, '/api/nutrition/2026-09-06'), false);
  assert.equal(policy.shouldExpire(401, '/api/goals'), false);
});

// 6) Only 401 expires a session. A CSRF 403, a 409 replay, a 422, or a 500 must
//    leave the authenticated view exactly as it was.
check(() => {
  const policy = new ns.SessionExpiryPolicy();
  for (const status of [200, 204, 400, 403, 404, 409, 422, 500, 502]) {
    assert.equal(policy.shouldExpire(status, '/api/status'), false, `${status} must not expire`);
  }
  assert.equal(policy.isExpired(), false);
});

// 7) The three session-transition endpoints are exempt, query strings and
//    fragments included; a lookalike private path is not.
check(() => {
  const policy = new ns.SessionExpiryPolicy();
  for (const path of ['/api/auth/login', '/api/auth/logout', '/api/auth/change-password']) {
    assert.equal(policy.shouldExpire(401, path), false, `${path} must not expire a live session`);
    assert.equal(ns.SessionExpiryPolicy.isSessionTransition(path), true);
  }
  assert.equal(policy.isExpired(), false);
  assert.equal(policy.shouldExpire(401, '/api/auth/login?next=/'), false);
  assert.equal(ns.SessionExpiryPolicy.isSessionTransition('/api/auth/logout#x'), true);
  assert.equal(ns.SessionExpiryPolicy.isSessionTransition('/api/status'), false);
  assert.equal(ns.SessionExpiryPolicy.isSessionTransition(''), false);
  assert.equal(ns.SessionExpiryPolicy.isSessionTransition(null), false);
  assert.equal(policy.shouldExpire(401, '/api/auth/login-history'), true,
    'only the exact session-transition endpoints are exempt');
});

// 8) /api/auth/status is an ordinary private read.
check(() => {
  assert.equal(new ns.SessionExpiryPolicy().shouldExpire(401, '/api/auth/status'), true);
});

// 9) Epoch stamping: expiry, logout, and sign-in all keep late private payloads
//    off a screen that has already returned to login.
check(() => {
  const policy = new ns.SessionExpiryPolicy();
  const inFlight = policy.mark();
  assert.equal(policy.isStale(inFlight), false);
  policy.shouldExpire(401, '/api/status');
  assert.equal(policy.isStale(inFlight), true);
  assert.equal(policy.mark(), -1, 'requests issued while expired are pre-stamped stale');
  assert.equal(policy.isStale(policy.mark()), true);

  policy.restore();
  assert.equal(policy.isExpired(), false);
  const fresh = policy.mark();
  assert.equal(policy.isStale(fresh), false);
  assert.equal(policy.shouldExpire(401, '/api/status'), true, 'the next expiry must still fire');
  assert.equal(policy.isStale(fresh), true);

  const after = new ns.SessionExpiryPolicy();
  const beforeLogout = after.mark();
  after.invalidate();
  assert.equal(after.isStale(beforeLogout), true, 'a read issued before logout must not render');
  assert.equal(after.isExpired(), false, 'logout is not an expiry announcement');
  assert.equal(after.isStale(after.mark()), false);

  // restore() on a live policy is a no-op and must not bump the epoch.
  const live = new ns.SessionExpiryPolicy();
  const token = live.mark();
  live.restore();
  assert.equal(live.isStale(token), false);
});

// --- PwaUpdateState matrix -------------------------------------------------

// 10) A first install has no old shell to replace, so it is never an update.
check(() => {
  const state = new ns.PwaUpdateState();
  assert.equal(state.hadControllerAtLoad, false);
  assert.equal(state.noteUpdateReady([]), 'ignore');
  assert.equal(state.noteUpdateReady(['dialog']), 'ignore');
  assert.equal(state.status, 'idle');
  assert.equal(state.updateVisible, false);
});

// 11) An idle app reloads immediately; nothing is lost.
check(() => {
  const state = new ns.PwaUpdateState({ hadControllerAtLoad: true });
  assert.equal(state.noteUpdateReady([]), 'reload');
  assert.equal(state.status, 'applied');
  assert.equal(state.noteUpdateReady([]), 'ignore', 'an applied update never fires twice');
  assert.equal(state.noteUpdateReady(['dialog']), 'ignore');
});

// 12) Blockers defer, and repeated controllerchange signals collapse into one
//     pending state so the affordance is announced exactly once.
check(() => {
  const state = new ns.PwaUpdateState({ hadControllerAtLoad: true });
  assert.equal(state.noteUpdateReady(['open-dialog', 'dirty-form']), 'defer');
  assert.equal(state.status, 'pending');
  assert.deepEqual(plain(state.blockers), ['open-dialog', 'dirty-form']);
  assert.equal(state.updateVisible, true);
  assert.equal(state.noteUpdateReady(['workout']), 'defer-again');
  assert.deepEqual(plain(state.blockers), ['open-dialog', 'dirty-form'], 'the first blocker set is retained');
  // The stored blockers are a copy; a caller mutating its own array afterwards
  // must not rewrite the recorded reason.
  const supplied = ['open-dialog'];
  const copied = new ns.PwaUpdateState({ hadControllerAtLoad: true });
  copied.noteUpdateReady(supplied);
  supplied.push('mutated');
  assert.deepEqual(plain(copied.blockers), ['open-dialog']);
});

// 13) Explicit consent outranks any blocker; "Later" hides the affordance
//     without applying anything.
check(() => {
  const state = new ns.PwaUpdateState({ hadControllerAtLoad: true });
  assert.equal(state.applyNow(), 'ignore', 'nothing to apply while idle');
  state.noteUpdateReady(['dirty-form']);
  assert.equal(state.applyNow(), 'reload');
  assert.equal(state.status, 'applied');
  assert.deepEqual(plain(state.blockers), []);
  assert.equal(state.applyNow(), 'ignore');

  const later = new ns.PwaUpdateState({ hadControllerAtLoad: true });
  assert.equal(later.dismiss(), 'ignore', 'nothing to dismiss while idle');
  later.noteUpdateReady(['dirty-form']);
  assert.equal(later.dismiss(), 'dismissed');
  assert.equal(later.updateVisible, false);
  assert.equal(later.status, 'pending', 'the installed shell is still waiting, just not announced');
  assert.equal(later.dismiss(), 'ignore');
  assert.equal(later.applyNow(), 'reload', 'a dismissed update can still be applied deliberately');
});

// 14) Update bookkeeping is not private state and must never gate sign-out
//     teardown.
check(() => {
  assert.equal(new ns.PwaUpdateState().clearsPrivateStateOnSignOut(), true);
  const pending = new ns.PwaUpdateState({ hadControllerAtLoad: true });
  pending.noteUpdateReady(['dialog']);
  assert.equal(pending.clearsPrivateStateOnSignOut(), true);
});

// --- DirtyFormTracker ------------------------------------------------------

// 15) It stores form ids only — never field values — and reports them sorted.
check(() => {
  const forms = new ns.DirtyFormTracker();
  assert.equal(forms.size, 0);
  assert.deepEqual(plain(forms.list()), []);
  forms.note('nutrition-form');
  forms.note('body-form');
  assert.equal(forms.isDirty('nutrition-form'), true);
  assert.equal(forms.isDirty('missing-form'), false);
  assert.deepEqual(plain(forms.list()), ['body-form', 'nutrition-form']);
  assert.equal(forms.size, 2);
  forms.note(null);
  forms.note('');
  assert.equal(forms.size, 2, 'a falsy form id is ignored');
  assert.deepEqual(plain(forms.list()), ['body-form', 'nutrition-form']);
});

// 16) Revision fencing: an in-flight save may only clear the exact revision it
//     submitted, so typing during a save is never silently discarded.
check(() => {
  const forms = new ns.DirtyFormTracker();
  forms.note('goal-form');
  const revision = forms.revision('goal-form');
  assert.ok(revision > 0);
  forms.note('goal-form');                       // the user typed again
  assert.equal(forms.clearIfUnchanged('goal-form', revision), false, 'a stale save may not clear');
  assert.equal(forms.isDirty('goal-form'), true);
  assert.equal(forms.clearIfUnchanged('goal-form', forms.revision('goal-form')), true);
  assert.equal(forms.isDirty('goal-form'), false);
  assert.equal(forms.clearIfUnchanged('', 0), false);
  assert.equal(forms.revision('never-touched'), 0);
});

// 17) Explicit clear bumps the revision so a save already in flight cannot
//     resurrect the entry; clearAll is the sign-out teardown.
check(() => {
  const forms = new ns.DirtyFormTracker();
  forms.note('readiness-form');
  const stale = forms.revision('readiness-form');
  forms.clear('readiness-form');
  assert.equal(forms.isDirty('readiness-form'), false);
  assert.notEqual(forms.revision('readiness-form'), stale);
  forms.clear(null);

  forms.note('a');
  forms.note('b');
  forms.clearAll();
  assert.equal(forms.size, 0);
  assert.deepEqual(plain(forms.list()), []);
  assert.equal(forms.revision('a'), 0, 'sign-out forgets revisions too');
  // Ids are compared as strings, exactly as the DOM supplies them.
  forms.note(42);
  assert.equal(forms.isDirty('42'), true);
  assert.equal(forms.isDirty(42), true);
});

// --- FoodCaptureFocusManager ----------------------------------------------

// 18) Opening the Finder records one opener for both sheets; closing returns it
//     so focus goes back where the user came from.
check(() => {
  const focus = new ns.FoodCaptureFocusManager();
  assert.equal(focus.closeFinder(), null);
  const opener = { focus() {} };
  focus.openFinder(opener);
  assert.equal(focus.finderOpener, opener);
  assert.equal(focus.reviewOpener, opener);
  assert.equal(focus.closeFinder(), opener);
  assert.equal(focus.finderOpener, null);
  assert.equal(focus.reviewOpener, null);
});

// 19) Only a genuinely focusable element is retained. A null, a detached
//     lookalike, or a plain object must not become a focus target.
check(() => {
  const focus = new ns.FoodCaptureFocusManager();
  assert.equal(focus.focusable(null), null);
  assert.equal(focus.focusable(undefined), null);
  assert.equal(focus.focusable({}), null, 'an element without focus() is not focusable');
  assert.equal(focus.focusable({ focus: 'not-a-function' }), null);
  const real = { focus() {} };
  assert.equal(focus.focusable(real), real);
  focus.openFinder(null);
  assert.equal(focus.finderOpener, null);
  assert.equal(focus.closeFinder(), null);
});

// 20) Finder -> Review transfers ownership: exactly one sheet owns the opener at
//     a time, so closing Review restores focus once and never twice.
check(() => {
  const focus = new ns.FoodCaptureFocusManager();
  const opener = { focus() {} };
  focus.openFinder(opener);
  assert.equal(focus.transitionToReview(), opener, 'the Finder opener is inherited');
  assert.equal(focus.finderOpener, null, 'the Finder no longer owns focus restoration');
  assert.equal(focus.reviewOpener, opener);
  assert.equal(focus.closeReview(), opener);
  assert.equal(focus.reviewOpener, null);
  assert.equal(focus.closeReview(), null, 'a second close restores nothing');

  // An explicit focusable opener wins over the inherited one.
  const direct = { focus() {} };
  focus.openFinder(opener);
  assert.equal(focus.transitionToReview(direct), direct);
  assert.equal(focus.reviewOpener, direct);

  // Review opened without a Finder still restores to its own opener.
  const solo = new ns.FoodCaptureFocusManager();
  assert.equal(solo.transitionToReview(direct), direct);
  assert.equal(solo.closeReview(), direct);
  // Closing the Finder clears the Review pointer too: sign-out and modal
  // teardown must never leave a stale element behind.
  const both = new ns.FoodCaptureFocusManager();
  both.openFinder(opener);
  both.transitionToReview(direct);
  both.openFinder(opener);
  assert.equal(both.closeFinder(), opener);
  assert.equal(both.reviewOpener, null);
});

console.log(`shared primitives namespace: ${checks} scenario groups passed`);
