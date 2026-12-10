import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');

const helperStart = html.indexOf('// >>> WORKOUT_VIEWPORT_LIFECYCLE_HELPERS');
const helperEnd = html.indexOf('// <<< WORKOUT_VIEWPORT_LIFECYCLE_HELPERS', helperStart);
assert.ok(helperStart !== -1 && helperEnd !== -1,
  'workout viewport lifecycle helpers must exist so app switching cannot retain stale fixed-keypad state');
const helperBlock = html.slice(helperStart, helperEnd);

const lifecycleStart = html.indexOf('// >>> WORKOUT_APP_LIFECYCLE');
const lifecycleEnd = html.indexOf('// <<< WORKOUT_APP_LIFECYCLE', lifecycleStart);
assert.ok(lifecycleStart !== -1 && lifecycleEnd !== -1,
  'workout app lifecycle wiring must exist for visibilitychange plus pagehide/pageshow');
const lifecycleBlock = html.slice(lifecycleStart, lifecycleEnd);

function eventTarget() {
  const handlers = new Map();
  return {
    handlers,
    addEventListener(type, handler) {
      if (!handlers.has(type)) handlers.set(type, []);
      handlers.get(type).push(handler);
    },
    dispatch(type) {
      const registered = handlers.get(type) || [];
      assert.ok(registered.length, `expected ${type} handler`);
      registered.forEach(handler => handler({ type }));
    },
  };
}

const documentTarget = eventTarget();
let platesStrip = { hidden: false };
const windowTarget = eventTarget();
let keypadHidden = false;
let bodyKeypadOpen = true;
let blurCount = 0;
let readinessRefreshes = 0;
let coachRefreshes = 0;
let planRefreshes = 0;
let auditRefreshes = 0;
let proposalRefreshes = 0;
let readinessClears = 0;
let trendsActive = false;
const activeInput = { blur() { blurCount += 1; } };

const context = {
  activeWorkoutInput: activeInput,
  workoutInputFullySelected: true,
  authViewGeneration: 7,
  logoutPending: false,
  updateTodayActionLabels() {},
  document: Object.assign(documentTarget, {
    visibilityState: 'visible',
    body: { classList: {
      add(name) { if (name === 'keypad-open') bodyKeypadOpen = true; },
      remove(name) { if (name === 'keypad-open') bodyKeypadOpen = false; },
    } },
  }),
  window: windowTarget,
  $(selector) {
    if (selector === '#workout-keypad') {
      return { classList: { add(name) { if (name === 'hidden') keypadHidden = true; } } };
    }
    if (selector === '#trends-panel') {
      return { classList: { contains(name) { return name === 'hidden' ? !trendsActive : false; } } };
    }
    if (selector === '#app-card') {
      return { classList: { contains() { return false; } } };
    }
    // Ledger slice 4: dismissing the keypad also closes the plates strip,
    // because the strip describes the field that just lost focus.
    if (selector === '#plates-strip') {
      return platesStrip;
    }
    throw new Error(`unexpected selector ${selector}`);
  },
  loadReadiness() { readinessRefreshes += 1; },
  refreshCoachNoteForVisibleToday() { coachRefreshes += 1; },
  refreshTodayPlanForVisibleToday() { planRefreshes += 1; },
  // S19: the daily checklist is its own read inside the Today tab load.
  loadChecklist: () => Promise.resolve(),
  loadCurrentSplitAudit() { auditRefreshes += 1; },
  loadFourWeekTrainingProposal() { proposalRefreshes += 1; },
  clearLocalLabelMedia() {},
  handleLabelPageHide() {},
  clearLocalMealPhoto() {},
  clearReadiness() { readinessClears += 1; },
  clearBodyCorrection() {},
  clearWorkoutCorrection() {},
  clearNutritionSummaryCorrection() {},
};
// Unrelated extracted legacy seam: real explorer integration has its own harness.
context.weightExplorer = { clear() {}, load() {} };
// Explicit synthetic extraction dependency, not a native API response.
const trendsLifecycle = { loads: 0, clears: 0 };
context.trendsExploration = { load() { trendsLifecycle.loads++; }, clear() { trendsLifecycle.clears++; } };
vm.createContext(context);
vm.runInContext(`${helperBlock}\n${lifecycleBlock}`, context);

function rearmStaleState() {
  keypadHidden = false;
  bodyKeypadOpen = true;
  context.activeWorkoutInput = activeInput;
  context.workoutInputFullySelected = true;
}

function assertDismissed(label) {
  assert.equal(keypadHidden, true, `${label}: keypad must be hidden`);
  assert.equal(bodyKeypadOpen, false, `${label}: body keypad-open must be removed`);
  assert.equal(context.activeWorkoutInput, null, `${label}: active input must be released`);
  assert.equal(context.workoutInputFullySelected, false, `${label}: selection state must be cleared`);
}

// Backgrounding must tear down fixed/focused transient state before another app
// opens its native keyboard and changes iOS visual-viewport geometry.
documentTarget.visibilityState = 'hidden';
documentTarget.dispatch('visibilitychange');
assertDismissed('visibility hidden');
assert.equal(blurCount, 1, 'visibility hidden must blur the workout input once');
assert.equal(readinessRefreshes, 0, 'hidden transition must not refresh private data');

// pagehide is the iOS/BFCache fallback and must be idempotent.
rearmStaleState();
windowTarget.dispatch('pagehide');
assertDismissed('pagehide');
assert.equal(blurCount, 2, 'pagehide must blur the rearmed workout input');
assert.equal(readinessClears, 1, 'pagehide must clear the page-memory readiness draft');

// Returning visible must fail closed even when a hidden/pagehide event was lost,
// then preserve the existing visible-data refresh behavior.
rearmStaleState();
documentTarget.visibilityState = 'visible';
documentTarget.dispatch('visibilitychange');
assertDismissed('visibility visible');
assert.equal(blurCount, 3, 'visible recovery must blur stale focus');
assert.equal(readinessRefreshes, 1);
assert.equal(coachRefreshes, 1);
assert.equal(planRefreshes, 1);
assert.equal(auditRefreshes, 0, 'foreground outside Trends must not fetch the split audit');
assert.equal(proposalRefreshes, 0, 'foreground outside Trends must not fetch the proposal');

// A completed private audit can span midnight while the PWA is backgrounded.
// Foregrounding on active Trends must invoke the loader synchronously; its own
// pending lifecycle conceals the old-date markup before awaiting the new GET.
trendsActive = true;
documentTarget.dispatch('visibilitychange');
assert.equal(auditRefreshes, 1, 'foreground on Trends must refresh and conceal the split audit');
assert.equal(proposalRefreshes, 1, 'foreground on Trends must refresh and conceal the proposal');

// pageshow is the restore fallback. It must clean stale state but must not issue
// duplicate network refreshes; visibilitychange remains the refresh owner.
rearmStaleState();
windowTarget.dispatch('pageshow');
assertDismissed('pageshow');
assert.equal(blurCount, 4, 'pageshow must blur the rearmed workout input');
assert.equal(readinessClears, 1, 'pageshow must not clear a newly restored readiness draft');
assert.equal(readinessRefreshes, 2);
assert.equal(coachRefreshes, 2);
assert.equal(planRefreshes, 2);
assert.equal(auditRefreshes, 1);
assert.equal(proposalRefreshes, 1);

console.log('workout_keypad_resume_viewport_check.mjs: all assertions passed');

assert.ok(trendsLifecycle.clears > 0, "shipped lifecycle clears the explicit Trends dependency");
assert.equal(platesStrip.hidden, true, 'dismissing the keypad closes the plates strip');
