import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

// Extracts the real shipped functions governing custom-keypad numeric entry
// (selectWorkoutInput / showWorkoutKeypad / hideWorkoutKeypadIfOutside / the
// WORKOUT_FOCUS_HELPERS block / setWorkoutInputValue / keypadStep /
// focusNextWorkoutInput / handleWorkoutKeypad) and drives them with a
// minimal fake DOM, so this harness fails genuinely if the shipped source
// still appends instead of honoring a full selection.
const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const START = 'function selectWorkoutInput(input) {';
const END = 'function updateExerciseNameInDom(oldName, newName) {';
const startIdx = html.indexOf(START);
const endIdx = html.indexOf(END, startIdx);
assert.ok(startIdx !== -1 && endIdx !== -1, 'expected the workout keypad function block to be present');
const block = html.slice(startIdx, endIdx);

function makeInput(value, { reps = false } = {}) {
  return {
    value,
    reps,
    classList: {
      contains(cls) {
        if (cls === 'set-reps') return reps;
        if (cls === 'set-weight') return !reps;
        return false;
      },
    },
    select() {},
    setSelectionRange() {},
    scrollIntoView() {},
    // S30: the dock parks the row in the readable band, so the harness has to
    // model a row with a height and a (missing) .set-row ancestor.
    closest() { return null; },
    getBoundingClientRect() { return {top:100,bottom:144,height:44}; },
    dispatchEvent() {},
    focus() { context.showWorkoutKeypad(this); },
    blur() {},
  };
}

let allInputs = [];

const context = {
  usesTouchWorkoutKeypad: () => true,
  configureWorkoutInput() {},
  activeWorkoutInput: null,
  workoutInputFullySelected: false,
  historicalWorkoutSavePending: () => false,
  Event,
  setTimeout: (fn) => fn(),
  // S32: the readable band a row is parked in ends at the highest band docked
  // to the bottom of the screen, so the shipped function reads the viewport.
  // This fixture has neither a dock nor a session strip, which leaves the
  // whole screen as band -- the same answer it gave before the strip existed.
  window: { innerHeight: 800, scrollY: 0, scrollTo() {} },
  document: {
    querySelectorAll(selector) {
      if (selector === '.workout-number') return allInputs;
      return [];
    },
    // No sticky band and no rest pill in this fixture: the headroom is zero.
    querySelector() { return null; },
    documentElement: { style: { setProperty() {} } },
  },
  $(selector) {
    if (selector === '#workout-keypad') return { getBoundingClientRect() { return {top:600,height:332}; }, classList: { remove() {}, add() {}, contains() { return false; } } };
    return null;
  },
};
context.document.body = { classList: { add() {}, remove() {} } };
vm.createContext(context);
vm.runInContext(block, context);

// --- 1. First valid key on a fully-selected kg field replaces, not appends ---
{
  const weight = makeInput('100');
  allInputs = [weight];
  context.showWorkoutKeypad(weight);
  assert.equal(context.workoutInputFullySelected, true, 'focusing a prefilled field must arm full-selection replace');
  context.handleWorkoutKeypad('9');
  assert.equal(weight.value, '9', `first digit must replace the selected "100", got ${JSON.stringify(weight.value)}`);
  context.handleWorkoutKeypad('0');
  assert.equal(weight.value, '90', 'subsequent digits must append normally after replacement');
}

// --- 2. Same contract for reps ---
{
  const reps = makeInput('10', { reps: true });
  allInputs = [reps];
  context.showWorkoutKeypad(reps);
  context.handleWorkoutKeypad('8');
  assert.equal(reps.value, '8', `first digit must replace the selected "10", got ${JSON.stringify(reps.value)}`);
}

// --- 3. Reps still reject decimal, and rejection does not silently consume the armed replace ---
{
  const reps = makeInput('10', { reps: true });
  allInputs = [reps];
  context.showWorkoutKeypad(reps);
  context.handleWorkoutKeypad('.');
  assert.equal(reps.value, '10', 'decimal must still be rejected for reps');
  context.handleWorkoutKeypad('8');
  assert.equal(reps.value, '8', 'a rejected decimal must not burn the armed full-selection replace');
}

// --- 4. Decimal handling for kg stays valid and cannot produce multi-decimal state ---
{
  const weight = makeInput('100');
  allInputs = [weight];
  context.showWorkoutKeypad(weight);
  context.handleWorkoutKeypad('.');
  assert.equal(weight.value, '0.', 'first key "." on a fully selected kg field must replace to a valid transient "0.", not a bare "."');
  context.handleWorkoutKeypad('5');
  assert.equal(weight.value, '0.5', 'digits after a replacing decimal must append normally, preserving the .5 entry');
  context.handleWorkoutKeypad('.');
  assert.equal(weight.value, '0.5', 'a second decimal point must still be rejected once not fully selected');
}

// --- 5. Backspace on a fully selected value clears it; then reverts to character deletion ---
{
  const weight = makeInput('100');
  allInputs = [weight];
  context.showWorkoutKeypad(weight);
  context.handleWorkoutKeypad('backspace');
  assert.equal(weight.value, '', 'backspace on a fully selected value must clear it entirely, not drop one char');
  context.handleWorkoutKeypad('backspace');
  assert.equal(weight.value, '', 'backspace on an empty value stays empty');
  context.handleWorkoutKeypad('7');
  context.handleWorkoutKeypad('5');
  assert.equal(weight.value, '75', 'typing after a clear appends normally');
  context.handleWorkoutKeypad('backspace');
  assert.equal(weight.value, '7', 'backspace after normal typing deletes one character, not the whole value');
}

// --- 6. Plus/minus adjust by step and keep the result selected; they are never replacement digits ---
{
  const weight = makeInput('100');
  allInputs = [weight];
  context.showWorkoutKeypad(weight);
  context.handleWorkoutKeypad('plus');
  assert.equal(weight.value, '102.5', 'plus must step by 2.5 for kg');
  assert.equal(context.workoutInputFullySelected, true, 'plus must leave the resulting value fully selected');
  context.handleWorkoutKeypad('9');
  assert.equal(weight.value, '9', 'a digit after plus must replace (plus re-arms selection), not append to 102.5');

  const reps = makeInput('10', { reps: true });
  allInputs = [reps];
  context.showWorkoutKeypad(reps);
  context.handleWorkoutKeypad('minus');
  assert.equal(reps.value, '9', 'minus must step by 1 for reps');
  context.handleWorkoutKeypad('8');
  assert.equal(reps.value, '8', 'a digit after minus must replace, not append to 9');
}

// --- 7. Next preserves the current value and arms full-selection on the next field ---
{
  const weight = makeInput('100');
  const reps = makeInput('10', { reps: true });
  allInputs = [weight, reps];
  context.showWorkoutKeypad(weight);
  context.handleWorkoutKeypad('9');
  context.handleWorkoutKeypad('0');
  assert.equal(weight.value, '90', 'value entered before Next must be preserved');
  context.handleWorkoutKeypad('next');
  assert.equal(context.activeWorkoutInput, reps, 'Next must move the active field forward');
  assert.equal(context.workoutInputFullySelected, true, 'Next must arm full-selection on the field it lands on');
  context.handleWorkoutKeypad('8');
  assert.equal(reps.value, '8', 'first digit after Next must replace the selected reps value');
  assert.equal(weight.value, '90', 'moving to reps and typing must not mutate the weight field');
}

// --- 8. Tapping a different field directly (not via Next) replaces on the new field, not the old ---
{
  const weight = makeInput('100');
  const reps = makeInput('10', { reps: true });
  allInputs = [weight, reps];
  context.showWorkoutKeypad(weight);
  context.handleWorkoutKeypad('9');
  reps.focus();
  context.handleWorkoutKeypad('8');
  assert.equal(reps.value, '8', 'tapping a different field must arm replace on it');
  assert.equal(weight.value, '9', 'switching fields must not retroactively change the weight field');
}

// --- 9. Deterministic tap-count evidence for the representative 100x10 -> 90x8 scenario ---
// Two interaction taps are common to both the legacy and fixed paths and are
// not part of the keypad-digit contract under test: (a) the tap that focuses
// the weight field and opens the keypad, and (b) the final Done tap that
// commits the set. Both are counted identically on both sides so the
// end-to-end comparison isn't inflated by the fix.
const COMMON_INTERACTION_TAPS = 2; // focus/open-keypad tap + Done tap

function tapsForFixedShipped(startWeight, startReps, targetWeight, targetReps) {
  // Reproduces the pre-fix shipped contract exactly: handleWorkoutKeypad
  // never checks selection state, backspace always drops one character, and
  // every key (including the first) always appends.
  let taps = 0;
  const backspacesNeeded = String(startWeight).length;
  taps += backspacesNeeded + String(targetWeight).length;
  taps += 1; // Next
  taps += String(startReps).length + String(targetReps).length;
  return taps;
}

function tapsWithFirstKeyReplace(startWeight, startReps, targetWeight, targetReps) {
  const weight = makeInput(String(startWeight));
  const reps = makeInput(String(startReps), { reps: true });
  allInputs = [weight, reps];
  let taps = 0;
  context.showWorkoutKeypad(weight);
  for (const ch of String(targetWeight)) { context.handleWorkoutKeypad(ch); taps += 1; }
  context.handleWorkoutKeypad('next'); taps += 1;
  for (const ch of String(targetReps)) { context.handleWorkoutKeypad(ch); taps += 1; }
  assert.equal(weight.value, String(targetWeight));
  assert.equal(reps.value, String(targetReps));
  return taps;
}

const legacyKeypadTaps = tapsForFixedShipped(100, 10, 90, 8);
const newKeypadTaps = tapsWithFirstKeyReplace(100, 10, 90, 8);
assert.equal(legacyKeypadTaps, 9, `legacy keypad-only tap count must be the documented 9, got ${legacyKeypadTaps}`);
assert.equal(newKeypadTaps, 4, `first-key-replace keypad-only tap count must be the documented 4, got ${newKeypadTaps}`);

// Pinned acceptance metric: the full end-to-end path including the shared
// focus/open-keypad tap and the shared final Done tap.
const legacyEndToEndTaps = legacyKeypadTaps + COMMON_INTERACTION_TAPS;
const newEndToEndTaps = newKeypadTaps + COMMON_INTERACTION_TAPS;
assert.equal(legacyEndToEndTaps, 11, `legacy end-to-end tap count must be the documented 11, got ${legacyEndToEndTaps}`);
assert.equal(newEndToEndTaps, 6, `first-key-replace end-to-end tap count must be the documented 6, got ${newEndToEndTaps}`);
assert.ok(newEndToEndTaps < legacyEndToEndTaps, `first-key replace must reduce taps: legacy=${legacyEndToEndTaps} new=${newEndToEndTaps}`);

console.log('workout_keypad_first_key_check.mjs: all assertions passed', {
  legacyKeypadTaps, newKeypadTaps, legacyEndToEndTaps, newEndToEndTaps,
});
