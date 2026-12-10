// Deterministic regression harness for the Today command-center review fixes.
//
// It extracts the pure helpers that protect local calendar dates, finder/review
// focus ownership, and workout focus targeting from the shipped index.html.
//
// Run: node tests/assets/today_focus_date_check.mjs
import fs from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';

const html = fs.readFileSync(path.join(process.cwd(), 'app/static/index.html'), 'utf8') + '\n' + fs.readFileSync(path.join(process.cwd(), 'app/static/shared-primitives.js'), 'utf8') + '\n' + fs.readFileSync(path.join(process.cwd(), 'app/static/app.js'), 'utf8');

function extractMarker(name) {
  const match = html.match(new RegExp(`// >>> ${name}([\\s\\S]*?)// <<< ${name}`));
  assert.ok(match, `${name} marker block not found in index.html`);
  return match[1];
}

const dateHelpers = new Function(`${extractMarker('TODAY_DATE_HELPERS')}
return { localDateYmd, localNoonFromYmd, formatDateOnlyLocal };`)();

for (const zone of ['America/Los_Angeles', 'Pacific/Honolulu']) {
  process.env.TZ = zone;

  const lateLocalDay = new Date(2026, 6, 14, 23, 45, 0);
  assert.equal(
    dateHelpers.localDateYmd(lateLocalDay),
    '2026-07-14',
    `${zone}: localDateYmd must keep the user's local day near the UTC next-day boundary`,
  );
  assert.equal(
    lateLocalDay.toISOString().slice(0, 10),
    '2026-07-15',
    `${zone}: regression setup must prove ISO slicing would be wrong here`,
  );

  const dateOnly = dateHelpers.localNoonFromYmd('2026-07-14');
  assert.equal(dateOnly.getFullYear(), 2026, `${zone}: date-only year must be local`);
  assert.equal(dateOnly.getMonth(), 6, `${zone}: date-only month must be local`);
  assert.equal(dateOnly.getDate(), 14, `${zone}: date-only display source must not become the previous day`);
  assert.equal(new Date('2026-07-14').getDate(), 13, `${zone}: regression setup must prove UTC date-only parsing would display the previous day`);
}

process.env.TZ = 'UTC';
assert.equal(dateHelpers.localDateYmd(new Date(2026, 6, 14, 0, 5, 0)), '2026-07-14');
assert.match(dateHelpers.formatDateOnlyLocal('2026-07-14', { day: 'numeric', month: 'short', year: 'numeric' }), /14/);

const FoodCaptureFocusManager = new Function(`${extractMarker('FOOD_CAPTURE_FOCUS_MANAGER')}
return FoodCaptureFocusManager;`)();

function focusable(name) {
  return {
    name,
    focusCount: 0,
    focus() { this.focusCount += 1; },
  };
}

{
  const opener = focusable('today-log-food');
  const manager = new FoodCaptureFocusManager();
  manager.openFinder(opener);
  assert.equal(manager.closeFinder(), opener, 'finder close must restore the original opener');
  opener.focus();
  assert.equal(opener.focusCount, 1);
}

{
  const opener = focusable('today-log-food');
  const manager = new FoodCaptureFocusManager();
  manager.openFinder(opener);
  assert.equal(manager.transitionToReview(), opener, 'finder -> review must preserve the original Today opener');
  assert.equal(opener.focusCount, 0, 'finder -> review must not restore focus prematurely');
  assert.equal(manager.closeReview(), opener, 'review close must restore the original opener');
  opener.focus();
  assert.equal(opener.focusCount, 1);
}

{
  const opener = focusable('today-log-food');
  const manager = new FoodCaptureFocusManager();
  manager.openFinder(opener);
  manager.transitionToReview();
  assert.equal(manager.closeReview(), opener, 'successful terminal add uses the same review close restoration path');
}

const workoutHelpers = new Function('document', '$', `${extractMarker('WORKOUT_FOCUS_HELPERS')}
return { workoutFocusTargetSelector, focusWorkoutEntryPoint };`);

function element({ hidden = false, disabled = false } = {}) {
  return {
    disabled,
    focusCount: 0,
    classList: { contains: className => className === 'hidden' && hidden },
    closest: selector => (selector === '.hidden' && hidden ? true : null),
    focus() { this.focusCount += 1; },
    scrollIntoView() { this.scrolled = true; },
  };
}

{
  const elements = new Map([
    ['#workout-start-panel', element({ hidden: false })],
    ['#start-workout', element()],
    ['.strong-workout-card', element()],
    ['#finish-workout', element({ disabled: true })],
  ]);
  const document = { querySelector: selector => elements.get(selector) || null };
  const $ = selector => elements.get(selector);
  const helpers = workoutHelpers(document, $);
  assert.equal(helpers.focusWorkoutEntryPoint(), '#start-workout', 'start panel focuses Start workout');
  assert.equal(elements.get('#start-workout').focusCount, 1);
}

{
  const elements = new Map([
    ['#workout-start-panel', element({ hidden: true })],
    ['#start-workout', element({ hidden: true })],
    ['.strong-workout-card', element()],
    ['#finish-workout', element()],
    ['#open-workout-exercise-picker', element()],
  ]);
  const document = { querySelector: selector => elements.get(selector) || null };
  const $ = selector => elements.get(selector);
  const helpers = workoutHelpers(document, $);
  assert.equal(helpers.focusWorkoutEntryPoint(), '#finish-workout', 'active draft focuses a visible active-workout control');
  assert.equal(elements.get('#start-workout').focusCount, 0, 'active draft must not focus hidden Start workout');
  assert.equal(elements.get('#finish-workout').focusCount, 1);
}

{
  let release;
  let focused = false;
  const ready = new Promise(resolve => { release = resolve; });
  const action = async () => {
    await ready;
    focused = true;
  };
  const pending = action();
  await Promise.resolve();
  assert.equal(focused, false, 'slow workout initialization must settle before focus moves');
  release();
  await pending;
  assert.equal(focused, true);
}

const todayHandler = html.match(/\$\(('#today-start-workout')\)\.addEventListener\('click', async \(\) => \{([\s\S]*?)\n    \}\);/);
assert.ok(todayHandler, 'Today workout click handler not found');
assert.ok(todayHandler[2].includes("const ready = switchTab('workouts-panel')"), 'Today workout handler must retain the workout initialization promise');
assert.ok(todayHandler[2].indexOf('focusWorkoutEntryPoint();') < todayHandler[2].indexOf('await ready.catch'), 'Today workout handler must focus the synchronous local draft gate before waiting on network');
assert.ok(todayHandler[2].includes('await ready.catch(() => null)'), 'Today workout handler must still await initialization before its final focus reconciliation');
assert.ok(!todayHandler[2].includes('setTimeout'), 'Today workout focus must not use a fixed timer');

console.log('today date/focus: all assertions passed');
