// Drives the SHIPPED plate arithmetic (app.js, >>> PLATE_MATH) against the
// cases the Ledger brief specifies, plus the rounding traps a greedy fill
// invites. Run: node tests/assets/plate_math_check.mjs
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const app = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const match = app.match(/\/\/ >>> PLATE_MATH\n([\s\S]*?)\/\/ <<< PLATE_MATH/);
assert.ok(match, 'PLATE_MATH marker block not found in app.js');

const store = new Map();
const context = {
  console,
  workoutWeightUnit: 'kg',
  platesRequestedThisSession: false,
  activeWorkoutInput: null,
  fmtNum: (value, places = 0) => Number(value).toFixed(places),
  $: () => null,
  localStorage: {
    getItem: key => (store.has(key) ? store.get(key) : null),
    setItem: (key, value) => store.set(key, String(value)),
  },
};
vm.createContext(context);
vm.runInContext(match[1], context);
vm.runInContext('this.platesPerSide = platesPerSide; this.workoutBarWeight = workoutBarWeight;'
  + ' this.cycleWorkoutBarWeight = cycleWorkoutBarWeight; this.PLATE_SETS = PLATE_SETS;'
  + ' this.nearestLoadableTotals = nearestLoadableTotals; this.loadableStep = loadableStep;'
  + ' this.exerciseUsesPlateMath = exerciseUsesPlateMath; this.platesVerdict = platesVerdict;',
context);

const { workoutBarWeight, cycleWorkoutBarWeight, loadableStep } = context;
const nearestLoadableTotals = (...args) => {
  const result = context.nearestLoadableTotals(...args);
  return result && { down: result.down, up: result.up };
};
// Values cross the vm realm boundary, so copy arrays into this realm before
// comparing them: deepStrictEqual checks the prototype as well as the shape.
const platesPerSide = (...args) => {
  const result = context.platesPerSide(...args);
  return { plates: [...result.plates], short: result.short };
};
const PLATE_SETS = Object.fromEntries(
  Object.entries(context.PLATE_SETS).map(([unit, plates]) => [unit, [...plates]]),
);

// The five cases the brief names.
assert.deepEqual(platesPerSide(142.5, 20, 'kg').plates, [25, 25, 10, 1.25]);
assert.equal(platesPerSide(142.5, 20, 'kg').short, 0);
assert.deepEqual(platesPerSide(60, 20, 'kg').plates, [20]);
assert.deepEqual(platesPerSide(20, 20, 'kg').plates, []);
assert.deepEqual(platesPerSide(100, 45, 'lb').plates, [25, 2.5]);
const short = platesPerSide(61, 20, 'kg');
assert.deepEqual(short.plates, [20]);
assert.equal(short.short, 0.5, 'a 0.5 kg gap is said out loud, not rounded away');

// Below the bar, at the bar, and nonsense input all mean "no plates" rather
// than a negative stack.
for (const total of [0, 10, 19.9, NaN, null, undefined, '']) {
  assert.deepEqual(platesPerSide(total, 20, 'kg'), { plates: [], short: 0 }, String(total));
}

// Repeats are allowed, and the floating-point residue of 2.5 + 1.25 steps
// must not leave a phantom shortfall.
assert.deepEqual(platesPerSide(20 + 2 * 7.5, 20, 'kg').plates, [5, 2.5]);
assert.equal(platesPerSide(20 + 2 * 48.75, 20, 'kg').short, 0);
assert.deepEqual(platesPerSide(20 + 2 * 48.75, 20, 'kg').plates, [25, 20, 2.5, 1.25]);
assert.deepEqual(platesPerSide(200, 20, 'kg').plates, [25, 25, 25, 15]);

// The plate sets are the owner's rack, in descending order, with no duplicates.
for (const [unit, plates] of Object.entries(PLATE_SETS)) {
  assert.deepEqual(plates, [...plates].sort((a, b) => b - a), unit);
  assert.equal(new Set(plates).size, plates.length, unit);
}

// Bar weight is a device preference that cycles 20 -> 15 -> 10 -> 20 in kg
// and 45 -> 35 -> 45 in lb, and a corrupt stored value falls back to the
// default rather than loading a bar that does not exist.
assert.equal(workoutBarWeight('kg'), 20);
assert.equal(cycleWorkoutBarWeight('kg'), 15);
assert.equal(cycleWorkoutBarWeight('kg'), 10);
assert.equal(cycleWorkoutBarWeight('kg'), 20);
assert.equal(workoutBarWeight('lb'), 45);
assert.equal(cycleWorkoutBarWeight('lb'), 35);
assert.equal(cycleWorkoutBarWeight('lb'), 45);
store.set('personal-health-os-bar-weight', '{"kg": 17.5}');
assert.equal(workoutBarWeight('kg'), 20, 'an unknown bar weight falls back to the default');
store.set('personal-health-os-bar-weight', 'not json');
assert.equal(workoutBarWeight('kg'), 20, 'unreadable storage falls back to the default');

// S31. The lb rack has no 1.25, so the 2.5 lb keypad step keeps asking for a
// half-plate that is not on the floor. The shortfall is still computed, but
// what the strip now says is the pair of totals the rack can actually make --
// and the lower of the two is exactly what the chips on screen add up to.
assert.equal(loadableStep('lb'), 5, 'a 2.5 lb pair is the smallest lb change');
assert.equal(loadableStep('kg'), 2.5, 'a 1.25 kg pair is the smallest kg change');
assert.deepEqual(nearestLoadableTotals(127.5, 45, 'lb'), { down: 125, up: 130 });
assert.deepEqual(nearestLoadableTotals(147.5, 45, 'lb'), { down: 145, up: 150 });
assert.deepEqual(nearestLoadableTotals(61, 20, 'kg'), { down: 60, up: 62.5 });
// The chips and the lower total agree: 35 + 5 a side on a 45 lb bar is 125.
{
  const { plates } = platesPerSide(127.5, 45, 'lb');
  const { down } = nearestLoadableTotals(127.5, 45, 'lb');
  assert.equal(45 + 2 * plates.reduce((sum, plate) => sum + plate, 0), down);
}
// An exactly loadable total still answers, so the caller -- not the maths --
// decides when there is nothing to say.
assert.deepEqual(nearestLoadableTotals(125, 45, 'lb'), { down: 125, up: 130 });
// At or under the bar there is no pair of totals to offer.
for (const total of [45, 44, 0, NaN, null, undefined, '']) {
  assert.equal(nearestLoadableTotals(total, 45, 'lb'), null, String(total));
}
// Floating point: 2.5 lb steps all the way to 405 must land on whole 5s.
for (let total = 45; total <= 405; total += 2.5) {
  const nearest = nearestLoadableTotals(total, 45, 'lb');
  if (!nearest) continue;
  assert.ok(nearest.down <= total && total <= nearest.up, String(total));
  assert.equal(Math.round((nearest.up - nearest.down) * 100) / 100, 5, String(total));
  assert.equal(platesPerSide(nearest.down, 45, 'lb').short, 0, `${nearest.down} must be loadable`);
}

// S32. The Plates chip is only on the lifts that have plates, and the chip and
// the strip's own `no-bar` verdict are the same sentence said by the same
// function -- a second regex somewhere else would be a second opinion.
const { exerciseUsesPlateMath, platesVerdict } = context;
for (const name of ['Bench Press (Barbell)', 'Squat', 'Deadlift', 'Barbell Row',
                    'Romanian Deadlift', 'Overhead Press', 'Hip Thrust',
                    // Neither list: a name this app has never heard of keeps
                    // plate maths rather than having it guessed away.
                    'Zercher Carry', 'Lateral Raise', '']) {
  assert.equal(exerciseUsesPlateMath(name), true, `${name} is a bar lift`);
}
for (const name of ['Cable Fly', 'Lat Pulldown', 'Dumbbell Curl', 'Leg Press Machine',
                    'Push Ups', 'Triceps Pressdown', 'Pec Deck', 'Assisted Pull Ups',
                    'Kettlebell Swing',
                    // The implement in brackets outranks the movement's name:
                    // a bench press done with dumbbells has no bar to load.
                    'Incline Bench Press (Dumbbell)', 'Chest Press (Machine)',
                    'Squat (Smith)']) {
  assert.equal(exerciseUsesPlateMath(name), false, `${name} has no bar`);
}
// One rule: whatever hides the chip is exactly what makes the strip say so.
for (const name of ['Cable Fly', 'Incline Bench Press (Dumbbell)', 'Squat', 'Zercher Carry']) {
  assert.equal(platesVerdict(name, 100, 20) === 'no-bar', !exerciseUsesPlateMath(name), name);
}
// A bar lift still goes through the arithmetic rather than past it.
assert.equal(platesVerdict('Squat', 100, 20), 'bar');
assert.equal(platesVerdict('Squat', 10, 20), 'under-bar');
assert.equal(platesVerdict('Squat', 0, 20), 'no-weight');

console.log('plate math contract passed');
