#!/usr/bin/env node
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const index = fs.readFileSync('app/static/index.html', 'utf8') + '\n' + fs.readFileSync('app/static/app.js', 'utf8');
const start = index.indexOf('function roundWorkoutWeight(');
const end = index.indexOf('function syncWorkoutWeightUnitUi(', start);
assert.ok(start >= 0 && end > start, 'weight conversion block not found');

const context = vm.createContext({ workoutWeightUnit: 'kg', workoutLbPerKg: 2.2046226218, Number, Math, String });
vm.runInContext(`${index.slice(start, end)}\nthis.api = { roundWorkoutWeight, formatWorkoutWeight, workoutWeightFromKg, workoutWeightToKg, localizeWorkoutWeightText };`, context);

assert.equal(context.api.workoutWeightFromKg(100), '100');
assert.equal(context.api.workoutWeightToKg('100'), 100);
context.workoutWeightUnit = 'lb';
assert.equal(context.api.workoutWeightFromKg(100), '220.5');
assert.equal(context.api.workoutWeightToKg('135'), 61.235);
assert.equal(context.api.workoutWeightFromKg(context.api.workoutWeightToKg('135')), '135');
assert.equal(
  context.api.localizeWorkoutWeightText('Repeat 100 kg × 5, then 102.5 kg.'),
  'Repeat 220.5 lb × 5, then 226 lb.'
);
assert.equal(context.api.workoutWeightToKg(''), null);
assert.equal(context.api.workoutWeightToKg('not-a-number'), null);

console.log('workout weight unit checks passed');
