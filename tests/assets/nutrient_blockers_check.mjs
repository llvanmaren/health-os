import fs from 'node:fs';
import assert from 'node:assert/strict';
import { test } from 'node:test';

const source = fs.readFileSync('app/static/app.js', 'utf8');

test('blank optional manual fiber is omitted while explicit zero is retained', () => {
  const marker = source.match(/\/\/ >>> NUTRITION_DAY_PAYLOAD\n([\s\S]*?)\/\/ <<< NUTRITION_DAY_PAYLOAD/);
  assert.ok(marker, 'manual nutrition payload helper must ship');
  const factory = Function(`${marker[1]}; return nutritionDayPayload;`)();
  assert.equal(Object.hasOwn(factory({ date: '2026-09-12', calories: '1', protein_g: '2', carbs_g: '3', fat_g: '4', fiber_g: '', notes: '' }), 'fiber_g'), false);
  assert.equal(factory({ date: '2026-09-12', calories: '1', protein_g: '2', carbs_g: '3', fat_g: '4', fiber_g: '0', notes: '' }).fiber_g, 0);
});

test('correction preview uses reviewed all-eight nutrient knowledge', () => {
  assert.ok(source.includes('nutrient_knowledge: review.after_nutrient_knowledge'));
  assert.ok(source.includes('nutrientSummaryText(correctionPreviewRecord(review), Object.keys(NUTRIENT_UI))'));
});

test('recipe receipt renders reviewed unknown and mixed calorie knowledge', () => {
  const marker = source.match(/\/\/ >>> NUTRIENT_KNOWLEDGE_UI\n([\s\S]*?)\/\/ <<< NUTRIENT_KNOWLEDGE_UI/);
  const factory = Function('fmtNutrient', `${marker[1]}; return recipeReceiptAction;`)(String);
  const unknown = { plan: { totals: { calories: 0 } }, reviewed_totals: { calories: 0 }, reviewed_nutrient_knowledge: { calories: { known_total: null, known_count: 0, unknown_count: 1, unverified_count: 0, value: null } } };
  assert.match(factory(unknown), /Unknown calories/);
  const mixed = structuredClone(unknown);
  mixed.reviewed_nutrient_knowledge.calories = { known_total: 75, known_count: 1, unknown_count: 1, unverified_count: 0, value: null };
  assert.match(factory(mixed), /75 kcal known · incomplete/);
  unknown.duplicate = true;
  assert.match(factory(unknown), /Already logged · reviewed when logged: Unknown calories/);
  assert.ok(source.includes('const action = recipeReceiptAction(result);'));
});
