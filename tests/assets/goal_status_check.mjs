import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const context = vm.createContext({});
const slice = (name, next) => source.slice(source.indexOf(`    function ${name}(`), source.indexOf(`    function ${next}(`));
vm.runInContext(slice('clampPercent', 'hasResumableWorkoutDraft'), context);
vm.runInContext(slice('nutrientGoalStatus', 'catalogKnowledge'), context);
const status = (value, target, key = 'calories', available = true) => context.nutrientGoalStatus({
  available, value, target, remaining: target - value, complete: value >= target,
}, key);
for (const value of [0, 1200, 2199, 2199.5, 2199.51, 2199.6, 2200]) {
  assert.equal(status(value, 2200).className === 'is-goal-met',
    value > 0 && context.goalMetricState(value, 2200, 0).onTarget);
}
assert.equal(status(2200.01, 2200).className, 'is-over');
assert.equal(status(0, 2200).className, '');
assert.equal(status(150, 150, 'protein_g').label, '✓ Protein goal met');
assert.equal(status(151, 150, 'protein_g').className, 'is-goal-met');
assert.equal(status(149.99, 150, 'protein_g').className, '');
assert.equal(status(150, 150, 'protein_g', false).className, '');
for (const key of ['carbs_g', 'fat_g']) assert.equal(status(200, 100, key).className, '');
console.log('Goal status matches existing calorie precision; protein, unknown and untargeted boundaries pass.');
