// Deterministic harness for the explicit PWA update state machine (Task 5).
//
// The shipped v69 shell reloaded the page unconditionally on `controllerchange`.
// A deployment landing at the wrong moment could therefore throw away an open
// review sheet, a half-typed form, or an in-progress workout. Reloading is now a
// decision with four outcomes, and this harness extracts the pure PWA_UPDATE
// block straight out of app/static/index.html and drives every one of them.
//
// Run: node tests/assets/pwa_update_state_check.mjs
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/shared-primitives.js', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const match = html.match(/\/\/ >>> PWA_UPDATE\n([\s\S]*?)\/\/ <<< PWA_UPDATE/);
assert.ok(match, 'PWA_UPDATE marker block not found in index.html');

const context = vm.createContext({ console });
vm.runInContext(`${match[1]}\nthis.PwaUpdateState = PwaUpdateState;\nthis.UPDATE_READY_MESSAGE = UPDATE_READY_MESSAGE;`, context);
const { PwaUpdateState, UPDATE_READY_MESSAGE } = context;

const replacing = () => new PwaUpdateState({ hadControllerAtLoad: true });
let checks = 0;
const check = (fn) => { fn(); checks += 1; };

// 1) Idle app: nothing is open, nothing is typed, no workout is running. A
//    reload loses nothing, so the new version may be applied immediately.
check(() => {
  const state = replacing();
  assert.equal(state.status, 'idle');
  assert.equal(state.noteUpdateReady([]), 'reload', 'an idle app may take the update immediately');
  assert.equal(state.status, 'applied');
  assert.equal(state.updateVisible, false, 'an applied update needs no affordance');
});

// 2) First installation: there is no old shell to replace, so a reload would be
//    a pointless double-load and there is nothing to announce.
check(() => {
  const first = new PwaUpdateState({ hadControllerAtLoad: false });
  assert.equal(first.noteUpdateReady([]), 'ignore', 'first install must not reload');
  assert.equal(first.noteUpdateReady(['dialog:food-review']), 'ignore');
  assert.equal(first.status, 'idle');
  assert.equal(first.updateVisible, false, 'first install must not show an Update ready affordance');
});

// 3) An open dialog or a dirty form defers: never reload, always surface the
//    accessible "Update ready" affordance instead.
for (const blocker of [
  'dialog:food-review', 'dialog:food-finder', 'dialog:readiness', 'dialog:sleep',
  'dialog:exercise-picker', 'dialog:repeat-review',
  'form:readiness', 'form:coaching-profile', 'form:body-form',
]) {
  check(() => {
    const state = replacing();
    assert.equal(state.noteUpdateReady([blocker]), 'defer', `${blocker} must defer the reload`);
    assert.equal(state.status, 'pending');
    assert.equal(state.updateVisible, true, `${blocker} must surface the Update ready affordance`);
    // Spread across the vm realm boundary before the strict deep comparison.
    assert.deepEqual([...state.blockers], [blocker], 'the reason for deferring is recorded');
  });
}

// 4) An active workout or a persisted local draft defers too. These are the
//    cases where an unconditional reload was most destructive.
check(() => {
  for (const blocker of ['workout:active', 'workout:draft']) {
    const state = replacing();
    assert.equal(state.noteUpdateReady([blocker]), 'defer', `${blocker} must never reload`);
    assert.equal(state.status, 'pending');
    assert.equal(state.updateVisible, true);
  }
});

// 5) Repeated controllerchange/update signals collapse: one pending state, one
//    announcement, and never a second reload.
check(() => {
  const state = replacing();
  assert.equal(state.noteUpdateReady(['workout:active']), 'defer');
  assert.equal(state.noteUpdateReady(['workout:active']), 'defer-again',
    'a repeated signal must not re-announce the affordance');
  assert.equal(state.noteUpdateReady([]), 'defer-again',
    'a deferred update never becomes an automatic reload behind the user');
  assert.equal(state.status, 'pending', 'the deferred update stays deferred');

  const idle = replacing();
  assert.equal(idle.noteUpdateReady([]), 'reload');
  assert.equal(idle.noteUpdateReady([]), 'ignore', 'an applied update must never reload twice');
  assert.equal(idle.noteUpdateReady(['dialog:food-review']), 'ignore');
  assert.equal(idle.applyNow(), 'ignore', 'applying twice must be impossible');
});

// 6) The user chooses the moment: pressing the affordance reloads even while a
//    blocker is present, because the user explicitly asked for it.
check(() => {
  const state = replacing();
  state.noteUpdateReady(['dialog:food-review', 'form:readiness']);
  assert.equal(state.applyNow(), 'reload', 'an explicit press must apply the update');
  assert.equal(state.status, 'applied');
  assert.equal(state.updateVisible, false, 'the affordance disappears once applied');
});

// 7) "Later" hides the affordance without applying or discarding the update:
//    the new shell is still installed and takes effect on the next natural load.
check(() => {
  const state = replacing();
  state.noteUpdateReady(['workout:active']);
  assert.equal(state.dismiss(), 'dismissed');
  assert.equal(state.updateVisible, false, 'Later hides the affordance');
  assert.equal(state.status, 'pending', 'Later does not apply and does not cancel the update');
  assert.equal(state.noteUpdateReady(['workout:active']), 'defer-again',
    'a dismissed affordance must not pop back up on the next signal');
  assert.equal(state.updateVisible, false);
  assert.equal(state.applyNow(), 'reload', 'the update can still be applied later');
});

// 8) applyNow() before any update signal is meaningless and must do nothing.
check(() => {
  const state = replacing();
  assert.equal(state.applyNow(), 'ignore');
  assert.equal(state.dismiss(), 'ignore');
  assert.equal(state.status, 'idle');
});

// 9) An authenticated teardown must be independent of the update state: whether
//    an update is idle, pending, dismissed, or applied, logout/expiry still
//    clears private state. The machine records that and never blocks it.
check(() => {
  for (const setup of [
    state => state,
    state => { state.noteUpdateReady(['workout:active']); return state; },
    state => { state.noteUpdateReady(['workout:active']); state.dismiss(); return state; },
    state => { state.noteUpdateReady([]); return state; },
  ]) {
    const state = setup(replacing());
    const before = state.status;
    assert.equal(state.clearsPrivateStateOnSignOut(), true,
      'private state must be cleared on sign-out regardless of update state');
    assert.equal(state.status, before, 'sign-out must not silently change the update state');
  }
});

// 10) The affordance copy must be useful and must never leak private detail.
check(() => {
  assert.equal(typeof UPDATE_READY_MESSAGE, 'string');
  assert.ok(UPDATE_READY_MESSAGE.length >= 30, 'the update copy must explain what is waiting');
  const lowered = UPDATE_READY_MESSAGE.toLowerCase();
  assert.ok(/update|new version/.test(lowered), 'the copy must say an update is ready');
  for (const leak of ['token', 'csrf', 'cookie', 'kg', 'calorie', 'weight', 'owner']) {
    assert.ok(!lowered.includes(leak), `update copy must not mention ${leak}`);
  }
});

console.log(`pwa update state machine: ${checks} scenario groups passed`);
