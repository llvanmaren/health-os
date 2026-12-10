import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
import { test } from 'node:test';

const source = fs.readFileSync('app/static/app.js', 'utf8');
const match = source.match(/\/\/ >>> NUTRIENT_KNOWLEDGE_UI\n([\s\S]*?)\/\/ <<< NUTRIENT_KNOWLEDGE_UI/);
assert.ok(match, 'a shared nutrient-knowledge UI adapter must ship');
const context = vm.createContext({
  console, Number, Object, Array, Math, String,
  fmtNutrient: value => Number.isInteger(value) ? String(value) : String(Math.round(value * 10) / 10),
});
vm.runInContext(`${match[1]}; this.ui = {
  nutrientView, nutrientSummaryText, nutrientGoalView, catalogKnowledge, sheetNutrientText,
  nutrientPresentation, compactNutrientMarkup, nutrientDisclosureMarkup,
};`, context);
const ui = context.ui;

const keys = ['calories', 'protein_g', 'carbs_g', 'fat_g', 'fiber_g', 'sugar_g', 'saturated_fat_g', 'sodium_mg'];
const fact = (knownTotal, knownCount, unknownCount = 0, unverifiedCount = 0) => ({
  known_total: knownTotal, known_count: knownCount, unknown_count: unknownCount,
  unverified_count: unverifiedCount,
  value: knownCount > 0 && unknownCount === 0 && unverifiedCount === 0 ? knownTotal : null,
});
const envelope = overrides => Object.fromEntries(keys.map(key => [key, overrides[key] || fact(null, 0, 1, 0)]));

test('known zero is observed while unknown is not rendered as zero', () => {
  const knowledge = envelope({ sugar_g: fact(0, 1), fiber_g: fact(null, 0, 1) });
  assert.equal(ui.nutrientView({ nutrient_knowledge: knowledge }, 'sugar_g').text, '0 g sugar');
  const unknown = ui.nutrientView({ nutrient_knowledge: knowledge }, 'fiber_g');
  assert.equal(unknown.text, 'Unknown fiber');
  assert.match(unknown.explanation, /not provided/i);
});

test('mixed and all-unknown aggregates disclose coverage without false totals', () => {
  const mixed = envelope({ calories: fact(120, 1, 1) });
  assert.equal(ui.nutrientView({ nutrient_knowledge: mixed }, 'calories').text, '120 kcal known · incomplete');
  assert.match(ui.nutrientView({ nutrient_knowledge: mixed }, 'calories').explanation, /1 known.*1 unknown/i);
  const allUnknown = envelope({ calories: fact(null, 0, 2) });
  assert.equal(ui.nutrientView({ nutrient_knowledge: allUnknown }, 'calories').text, 'Unknown calories');
  assert.doesNotMatch(ui.nutrientSummaryText({ nutrient_knowledge: allUnknown }), /0 kcal/);
});

test('legacy and malformed envelopes fail closed while retaining recorded history', () => {
  const legacy = ui.nutrientView({ calories: 87 }, 'calories');
  assert.equal(legacy.text, 'Recorded 87 kcal · completeness unverified');
  const malformed = envelope({ calories: { ...fact(87, 1), value: 999 } });
  assert.equal(ui.nutrientView({ calories: 87, nutrient_knowledge: malformed }, 'calories').text,
    'Recorded 87 kcal · completeness unverified');
});

test('goal arithmetic is available only for complete nutrient values', () => {
  const known = envelope({ calories: fact(100, 1) });
  assert.deepEqual({ ...ui.nutrientGoalView({ nutrient_knowledge: known }, 'calories', 250) },
    { available: true, value: 100, target: 250, remaining: 150, percent: 40, complete: false });
  const incomplete = envelope({ calories: fact(100, 1, 1) });
  assert.deepEqual({ ...ui.nutrientGoalView({ nutrient_knowledge: incomplete }, 'calories', 250) },
    { available: false, value: null, target: 250, remaining: null, percent: null, complete: false });
});

test('catalog nullable values become explicit one-observation knowledge', () => {
  const knowledge = ui.catalogKnowledge({ calories_kcal: 0, sugar_g: 0, fiber_g: null });
  assert.equal(knowledge.calories.value, 0);
  assert.equal(knowledge.sugar_g.value, 0);
  assert.equal(knowledge.fiber_g.value, null);
  assert.equal(knowledge.fiber_g.unknown_count, 1);
});

test('presentation separates compact truth from complete provenance detail', () => {
  const mixed = envelope({
    calories: fact(120, 1, 1), protein_g: fact(6, 2), sugar_g: fact(0, 2),
  });
  const model = ui.nutrientPresentation({ nutrient_knowledge: mixed }, keys);
  assert.equal(model.knownCount, 2);
  assert.equal(model.totalCount, 8);
  assert.equal(model.status, 'Nutrient data coverage: 2 of 8 recorded nutrients known');
  assert.equal(model.items.length, 8);
  assert.equal(model.items[0].text, '120 kcal known · incomplete');
  assert.equal(model.items[0].amountText, '120 kcal');
  assert.equal(model.items[0].value, null, 'partial amounts must never enable complete-total arithmetic');
  assert.equal(model.items[4].amountText, undefined, 'unknown has no numeric amount');
  assert.match(model.items[0].explanation, /1 known, 1 unknown, 0 unverified/);
  assert.equal(model.items[5].text, '0 g sugar');
  assert.equal(model.items[4].text, 'Unknown fiber');
  assert.doesNotMatch(model.status, /coverage is|was not provided|completeness was verified/i);
});

test('compact markup has distinct labels and values without inline provenance', () => {
  const unknown = envelope({});
  const markup = ui.compactNutrientMarkup({ nutrient_knowledge: unknown }, ['calories', 'protein_g']);
  assert.match(markup, /class="nutrient-label">Calories</);
  // An unrecorded nutrient is a dash that still names itself to assistive tech.
  assert.match(markup, /class="nutrient-value" title="Unknown calories" aria-label="Unknown calories">\u2014</);
  assert.doesNotMatch(markup, />Unknown calories</);
  assert.match(markup, /Nutrient data coverage: 0 of 2 recorded nutrients known/);
  assert.doesNotMatch(markup, /was not provided|coverage is|completeness was verified/i);
});

test('disclosure distills known rows and explains exceptional coverage once', () => {
  const mixed = envelope({ calories: fact(120, 1, 1), protein_g: fact(6, 2) });
  const markup = ui.nutrientDisclosureMarkup({ nutrient_knowledge: mixed }, keys, 'Full nutrient details', { disclaimers: true });
  assert.match(markup, /^<details class="nutrient-details">/);
  assert.doesNotMatch(markup, /<details[^>]+open/);
  assert.match(markup, /<summary>Full nutrient details/);
  for (const label of ['Calories', 'Protein', 'Carbs', 'Fat', 'Fiber', 'Sugar', 'Saturated fat', 'Sodium']) {
    assert.match(markup, new RegExp(label));
  }
  assert.match(markup, /Incomplete · 1 of 2 observations known/);
  // A shown number explains its own coverage; a dash does not repeat the
  // screen's one coverage line underneath itself.
  assert.equal((markup.match(/<li>[^<]*<span class="nutrient-label">[^<]*<\/span><span class="nutrient-value" title/g) || []).length, 6);
  assert.doesNotMatch(markup, /No observations logged/);
  assert.doesNotMatch(markup, /Missing ·|0 known|0 unverified/);
  assert.doesNotMatch(markup, /Protein is known for all 2 recorded observations/);
  assert.match(markup, /class="nutrient-coverage-note" role="note"/);
  assert.match(markup, /Coverage counts refer to recorded observations\. Missing values are unknown, not zero\./);
  assert.equal((markup.match(/nutrient-coverage-note/g) || []).length, 1);
});

test('fully known disclosure has only label-value rows and no coverage note', () => {
  const known = Object.fromEntries(keys.map(key => [key, fact(0, 2)]));
  const markup = ui.nutrientDisclosureMarkup({ nutrient_knowledge: known }, keys, '<Known & safe>');
  assert.match(markup, /<summary>&lt;Known &amp; safe&gt;<\/summary>/);
  assert.equal((markup.match(/<li>/g) || []).length, keys.length);
  assert.doesNotMatch(markup, /<li>[\s\S]*?<small/);
  assert.doesNotMatch(markup, /known for all|nutrient-coverage-note/i);
});

test('all required surfaces use the shared envelope adapter', () => {
  // The accepted premium renderer owns daily, meal, and entry consumption in
  // distinct functions; adapter calls elsewhere cannot satisfy these contracts.
  const ownedSource = (name, next) => {
    const start = source.indexOf(`    function ${name}(`);
    const end = source.indexOf(`    function ${next}(`, start + 1);
    assert.ok(start >= 0 && end > start, `missing nutrient consumer seam: ${name}`);
    return source.slice(start, end);
  };
  const dashboard = ownedSource('renderNutritionDashboard', 'macroLine');
  for (const needle of [
    'let nutrition = hasEntries ? canonicalDiaryDisplayRecord(diary) : data.nutrition;',
    'const presentation = nutrientPresentation(nutrition, allKeys);',
    "nutrientDisclosureMarkup(nutrition, allKeys, 'Daily details', { aggregate: hasEntries, disclaimers: true })",
    // S39: the daily numbers are the summary shared with Today.
    '${nutritionSummaryMarkup(nutrition, goals)}',
    '${dailyDetails}',
  ]) assert.ok(dashboard.includes(needle), `missing daily nutrient knowledge consumer: ${needle}`);
  const summary = ownedSource('nutritionSummaryMarkup', 'renderNutritionDashboard');
  for (const needle of [
    "const goal = nutrientGoalView(record, 'calories', goals.calorie_target);",
    "const view = nutrientView(record, 'calories');",
    'const nutrient = nutrientView(record, key);',
    'const progress = value > 0 ? nutrientGoalView(record, key, value) : { available: false };',
    "const protein = nutrientNumber(goals.protein_target_g);",
  ]) assert.ok(summary.includes(needle), `missing shared summary nutrient knowledge consumer: ${needle}`);
  const diary = ownedSource('renderNutritionDiary', 'renderNutritionEntryRecovery');
  for (const needle of [
    "const mealSummary = nutrientPresentation(group, ['calories', 'protein_g', 'carbs_g', 'fat_g']).items;",
    'mealSummary[0].displayText', 'grams(mealSummary[1])',
    'grams(mealSummary[2])', 'grams(mealSummary[3])', 'item.displayText',
    'nutrientEscapeHtml(short)', 'nutrientEscapeHtml(accessible)',
    'nutrientDisclosureMarkup(group, allKeys',
    "compactNutrientMarkup(entry, ['calories', 'protein_g', 'carbs_g', 'fat_g'], { status: false })",
    'nutritionEntryDisclosureMarkup(entry, allKeys)',
  ]) assert.ok(diary.includes(needle), `missing meal/entry nutrient knowledge consumer: ${needle}`);
  const entryDisclosure = ownedSource('nutritionEntryDisclosureMarkup', 'displayServing');
  assert.ok(entryDisclosure.includes('nutrientDisclosureMarkup({ ...entry, serving: null }, keys,'));
  const canonical = ownedSource('canonicalDiaryDisplayRecord', 'validNutrientFact');
  for (const needle of [
    'Object.entries(record.nutrient_knowledge)',
    'canonicalNutrientDisplayValue(key, fact.known_total)',
    'value: fact.value == null ? null : knownTotal',
    'return { ...record, nutrient_knowledge: nutrientKnowledge };',
  ]) assert.ok(canonical.includes(needle), `missing canonical nutrient envelope preservation: ${needle}`);
  for (const needle of [
    "nutrientSummaryText(plan", "nutrientSummaryText(t", "nutrientSummaryText(r",
    "nutrientSummaryText(correctionPreviewRecord(review)", "nutrientSummaryText(p",
    "nutrientGoalView(nutrition", "nutrientSummaryText(item, ['calories', 'protein_g']",
    "catalogCalorieText(food)", "nutrientSummaryText(summary",
  ]) assert.ok(source.includes(needle), `missing nutrient knowledge consumer: ${needle}`);
  for (const obsolete of [
    "const dailyText = hasEntries ? nutrientSummaryText(diary)",
    "group.entries.length ? nutrientSummaryText(group)",
    "escapeHtml(nutrientSummaryText(entry))",
    "escapeHtml(mealDraftNutrients(entry))",
    // The diary's coverage line belongs to the day summary, never to each row.
    "statusKeys: allKeys })}</div>",
  ]) assert.ok(!source.includes(obsolete), `expanded compact summary remains: ${obsolete}`);
  assert.ok(!source.includes('const caloriesLogged = hasFood ? nutrition.calories : 0;'));
  assert.ok(!source.includes('${e.calories || 0} kcal'));
  assert.ok(!source.includes('${totals.calories == null ? 0 : totals.calories} kcal'));
});


test('sheet summaries round display only and keep zero distinct from missing and incomplete', () => {
  const knowledge = envelope({calories: fact(527.4, 1), protein_g: fact(24.14, 1), carbs_g: fact(0, 1), fat_g: fact(9.05, 1)});
  assert.equal(ui.sheetNutrientText({nutrient_knowledge: knowledge}), '527 kcal · P 24.1 g · C 0 g · F 9.1 g');
  assert.equal(knowledge.calories.value, 527.4);
  assert.equal(ui.sheetNutrientText({nutrient_knowledge: envelope({})}, ['calories']), 'Unknown calories');
  assert.equal(ui.sheetNutrientText({nutrient_knowledge: envelope({calories: fact(120, 1, 1)})}, ['calories']), '120 kcal known · incomplete');
  assert.equal(ui.sheetNutrientText({calories: 120}, ['calories']), 'Recorded 120 kcal · completeness unverified');
});
