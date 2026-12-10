// Deterministic harness for the Today snapshot pure helpers: goal-aware
// "remaining" math, progress clamping, number formatting, and defensive
// active-workout-draft detection. It extracts the shipped
// TODAY_SNAPSHOT_HELPERS block from index.html so it tests exactly what runs
// in the browser.
//
// Run: node tests/assets/today_snapshot_check.mjs
import fs from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';

const html = fs.readFileSync(path.join(process.cwd(), 'app/static/index.html'), 'utf8') + '\n' + fs.readFileSync(path.join(process.cwd(), 'app/static/app.js'), 'utf8');

function extractMarker(name) {
  const match = html.match(new RegExp(`// >>> ${name}([\\s\\S]*?)// <<< ${name}`));
  assert.ok(match, `${name} marker block not found in index.html`);
  return match[1];
}

const helpers = new Function(`${extractMarker('TODAY_SNAPSHOT_HELPERS')}
return { clampPercent, fmtNum, goalMetricState, hasResumableWorkoutDraft, describeWorkoutDraft };`)();
const { clampPercent, fmtNum, goalMetricState, hasResumableWorkoutDraft, describeWorkoutDraft } = helpers;

// clampPercent never overshoots 100 and floors junk/negative input at 0.
assert.equal(clampPercent(-10), 0);
assert.equal(clampPercent(0), 0);
assert.equal(clampPercent(75), 75);
assert.equal(clampPercent(150), 100);
assert.equal(clampPercent(NaN), 0);
assert.equal(clampPercent(Infinity), 0);

// fmtNum rounds to whole numbers or a single decimal.
assert.equal(fmtNum(1500.4, 0), 1500);
assert.equal(fmtNum(175.34, 1), 175.3);
assert.equal(fmtNum(4.0, 0), 4);
assert.equal(fmtNum('nonsense', 0), 0);

// under target → amount left, progress below 100.
const under = goalMetricState(1500, 2000);
assert.equal(under.hasTarget, true);
assert.equal(under.remaining, 500);
assert.equal(under.over, false);
assert.equal(under.onTarget, false);
assert.equal(under.percent, 75);

// exactly on target, including values that display as equal at the metric's
// chosen precision (prevents contradictory "0 left" / "0 over" copy).
const onTarget = goalMetricState(2000, 2000);
assert.equal(onTarget.onTarget, true);
assert.equal(onTarget.over, false);
assert.equal(onTarget.remaining, 0);
assert.equal(onTarget.percent, 100);
const proteinDisplayEqualUnder = goalMetricState(149.96, 150, 1);
assert.equal(proteinDisplayEqualUnder.onTarget, true);
assert.equal(proteinDisplayEqualUnder.remaining, 0);
const proteinDisplayEqualOver = goalMetricState(150.04, 150, 1);
assert.equal(proteinDisplayEqualOver.onTarget, true);
assert.equal(proteinDisplayEqualOver.remaining, 0);
assert.equal(goalMetricState(149.94, 150, 1).onTarget, false);
assert.equal(goalMetricState(150.06, 150, 1).over, true);

// over target → neutral overshoot, negative remaining, clamped progress.
const over = goalMetricState(2200, 2000);
assert.equal(over.over, true);
assert.equal(over.onTarget, false);
assert.equal(over.remaining, -200);
assert.equal(over.percent, 100);

// protein overshoot must clamp too (never implies "bad").
const proteinOver = goalMetricState(200, 150);
assert.equal(proteinOver.over, true);
assert.equal(proteinOver.percent, 100);

// zero logged with a target → full amount remaining, empty progress.
const zeroLogged = goalMetricState(0, 2000);
assert.equal(zeroLogged.remaining, 2000);
assert.equal(zeroLogged.percent, 0);
assert.equal(zeroLogged.over, false);

// no target → plain totals, no remaining math.
for (const target of [null, undefined, 0, -5, NaN]) {
  const noTarget = goalMetricState(1234, target);
  assert.equal(noTarget.hasTarget, false, `target ${String(target)} must be treated as no goal`);
  assert.equal(noTarget.logged, 1234);
  assert.equal(noTarget.remaining, null);
  assert.equal(noTarget.percent, 0);
}

// negative/NaN logged is floored to zero, never a negative bar.
assert.equal(goalMetricState(-5, 2000).logged, 0);
assert.equal(goalMetricState(NaN, 2000).logged, 0);
assert.equal(goalMetricState(NaN, 2000).percent, 0);

// Defensive workout-draft detection against missing/malformed localStorage.
function storageReturning(value, { throwOnGet = false } = {}) {
  return { getItem() { if (throwOnGet) throw new Error('blocked'); return value; } };
}
const KEY = 'personal-health-os-active-workout-v2';
assert.equal(hasResumableWorkoutDraft(storageReturning(null), KEY), false, 'missing draft → false');
assert.equal(hasResumableWorkoutDraft(storageReturning(''), KEY), false, 'empty draft → false');
assert.equal(hasResumableWorkoutDraft(storageReturning('{ not json'), KEY), false, 'malformed JSON → false');
assert.equal(hasResumableWorkoutDraft(storageReturning(JSON.stringify({ active: true, sets: [] })), KEY), true, 'active object → true');
assert.equal(hasResumableWorkoutDraft(storageReturning(JSON.stringify({ active: false })), KEY), false, 'inactive → false');
assert.equal(hasResumableWorkoutDraft(storageReturning(JSON.stringify({ active: 'yes' })), KEY), false, 'non-boolean active → false');
assert.equal(hasResumableWorkoutDraft(storageReturning(JSON.stringify({})), KEY), false, 'object without active → false');
assert.equal(hasResumableWorkoutDraft(storageReturning(JSON.stringify([1, 2, 3])), KEY), false, 'array → false');
assert.equal(hasResumableWorkoutDraft(storageReturning(JSON.stringify('active')), KEY), false, 'string → false');
assert.equal(hasResumableWorkoutDraft(storageReturning(JSON.stringify(42)), KEY), false, 'number → false');
assert.equal(hasResumableWorkoutDraft(storageReturning(JSON.stringify(null)), KEY), false, 'null → false');
assert.equal(hasResumableWorkoutDraft(storageReturning('anything', { throwOnGet: true }), KEY), false, 'storage throwing → false');

// Draft summary is derived only from stored sets and tolerates malformed items.
assert.equal(describeWorkoutDraft(null), '');
assert.equal(describeWorkoutDraft({ title: 'Chest', sets: [
  { exercise: 'Bench press', reps: 8, weight_kg: 80 },
  { exercise: 'Bench press', reps: null, weight_kg: null },
  { exercise: 'Fly', done: true },
] }), 'Chest · 2 exercises · 1 of 3 sets done'); // S53: pre-filled reps/weight are not progress
assert.equal(describeWorkoutDraft({ sets: ['bad', null, { exercise: '' }] }), 'Workout · 0 exercises · 0 of 3 sets done');
// S53: nine pre-filled sets, two ticked, reads "2 of 9 sets done" — never "9 logged".
{
  const nine = [];
  for (const exercise of ['Bench press', 'Incline press', 'Fly']) {
    for (let i = 0; i < 3; i += 1) nine.push({ exercise, reps: 8, weight_kg: 60, done: nine.length < 2 });
  }
  const text = describeWorkoutDraft({ title: 'Chest', sets: nine });
  assert.equal(text, 'Chest · 3 exercises · 2 of 9 sets done');
  assert.ok(!text.includes('9 logged'));
  assert.equal(describeWorkoutDraft({ title: 'Chest', sets: nine.map(set => ({ ...set, done: false })) }), 'Chest · 3 exercises · 0 of 9 sets done');
  assert.equal(describeWorkoutDraft({ title: 'Legs', sets: [{ exercise: 'Squat', done: true }] }), 'Legs · 1 exercise · 1 of 1 set done');
}

console.log('today snapshot: all assertions passed');
