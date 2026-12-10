import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const styles = fs.readFileSync(new URL('../../app/static/styles.css', import.meta.url), 'utf8');
const start = source.indexOf('const NUTRIENT_UI =');
const end = source.indexOf('// <<< NUTRIENT_KNOWLEDGE_UI');
if (start < 0 || end < 0) throw new Error('nutrient renderer seam missing');

const elements = new Map();
const element = selector => {
  if (!elements.has(selector)) elements.set(selector, { innerHTML: '' });
  return elements.get(selector);
};
const escapeHtml = value => String(value).replace(/[&<>"']/g, character => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;',
})[character]);
const sandbox = { console, $: element, escapeHtml, fmtNutrient: value => String(value), renderNutritionEntryRecovery: () => {} };
vm.createContext(sandbox);
vm.runInContext(source.slice(start, end), sandbox);

function shippedFunction(name) {
  const offset = source.indexOf(`function ${name}(`);
  if (offset < 0) throw new Error(`missing shipped function ${name}`);
  const body = source.indexOf('{', offset);
  let depth = 0;
  for (let index = body; index < source.length; index += 1) {
    if (source[index] === '{') depth += 1;
    if (source[index] === '}' && --depth === 0) return source.slice(offset, index + 1);
  }
  throw new Error(`unterminated shipped function ${name}`);
}

// S39: the shared summary prints with Today's formatter (§1.3).
for (const name of ['fmtGrouped', 'progressBar', 'renderNutritionDashboard', 'renderNutritionDiary']) {
  vm.runInContext(`${shippedFunction(name)}\nthis.${name} = ${name};`, sandbox);
}

const keys = ['calories', 'protein_g', 'carbs_g', 'fat_g', 'fiber_g', 'sugar_g', 'saturated_fat_g', 'sodium_mg'];
const fact = (knownTotal, knownCount = 1, unknownCount = 0, unverifiedCount = 0, value = knownTotal) => ({
  known_total: knownTotal, known_count: knownCount, unknown_count: unknownCount, unverified_count: unverifiedCount, value,
});
const knowledge = overrides => Object.fromEntries(keys.map(key => [key, overrides[key] ?? fact(0)]));
const completeRecord = (calories, protein) => ({
  calories, protein_g: protein,
  nutrient_knowledge: knowledge({ calories: fact(calories), protein_g: fact(protein) }),
});
const mode = process.argv[2] || 'all';

if (mode === 'layout' || mode === 'all') {
  assert.match(styles, /#nutrition-dashboard\s*>\s*\.macro-card\s*\{[^}]*grid-column:\s*auto/s);
  assert.doesNotMatch(styles, /#nutrition-dashboard \.macro-card:(?:first-child|nth-child)/);
}

if (mode === 'summary' || mode === 'all') {
  const staleManual = { ...completeRecord(999, 99), source: 'manual_summary' };
  const entryDay = { ...completeRecord(80, 3.6), meals: { Breakfast: { entries: [{ id: 1 }] } } };
  sandbox.renderNutritionDashboard({ nutrition: staleManual, goals: { calorie_target: 2000, protein_target_g: 150 } }, entryDay);
  let html = element('#nutrition-dashboard').innerHTML;
  // S39: the day's numbers are the summary shared with Today (whole grams,
  // grouped kcal); the entries' canonical totals still win over a stale manual record.
  assert.match(html, /class="num"[^>]*>80<\/strong> <span class="today-kcal-target">of 2,000 kcal<\/span>/);
  assert.match(html, /aria-valuetext="80 of 2,000 kcal"/);
  assert.match(html, /class="num"[^>]*>4<\/strong><span class="unit">g<\/span> <span class="today-macro-target">of 150<\/span>/);
  assert.doesNotMatch(html, /999|>99</);
  assert.equal((html.match(/Nutrient data:/g) || []).length, 1);

  const manual = { ...completeRecord(640, 42), source: 'manual_summary' };
  sandbox.renderNutritionDashboard({ nutrition: manual, goals: {} }, { meals: {}, totals: {} });
  html = element('#nutrition-dashboard').innerHTML;
  assert.match(html, /Daily summary · manual record/);
  assert.match(html, /class="num"[^>]*>640<\/strong> <span class="today-kcal-target">kcal<\/span>/);
  assert.doesNotMatch(html, /Nothing logged yet/);

  const explicitEmpty = { ...completeRecord(0, 0), source: 'empty' };
  sandbox.renderNutritionDashboard({ nutrition: explicitEmpty, goals: {} }, { meals: {}, totals: {} });
  html = element('#nutrition-dashboard').innerHTML;
  assert.match(html, /Nothing logged yet/);
  assert.doesNotMatch(html, /manual record|Daily summary/);

  sandbox.renderNutritionDashboard({ nutrition: null, goals: {} }, { meals: {}, totals: {} });
  html = element('#nutrition-dashboard').innerHTML;
  assert.match(html, /Nothing logged yet/);
  // S39 (§2.12): an empty day is one line; no target placeholder, no dashes.
  assert.doesNotMatch(html, /No calorie target set|today-macro|of .* g/);
}

if (mode === 'rounding' || mode === 'all') {
  const floatTailDay = {
    ...completeRecord(79.99999999999999, 3.6000000000000005),
    meals: { Breakfast: { entries: [{ id: 2 }] } },
  };
  sandbox.renderNutritionDashboard({
    nutrition: null,
    goals: { calorie_target: 1999.9999999999998, protein_target_g: 149.99999999999997 },
  }, floatTailDay);
  let html = element('#nutrition-dashboard').innerHTML;
  assert.match(html, /class="num"[^>]*>80<\/strong> <span class="today-kcal-target">of 2,000 kcal<\/span>/);
  assert.match(html, /class="num"[^>]*>4<\/strong><span class="unit">g<\/span> <span class="today-macro-target">of 150<\/span>/);
  assert.doesNotMatch(html, /of (?:1999\.9999999999998|149\.99999999999997|1,999\.99)/);
  assert.doesNotMatch(html, /79\.999999|3\.600000000/);
  const incompleteDay = {
    nutrient_knowledge: knowledge({
      calories: fact(null, 0, 1, 0, null),
      protein_g: fact(null, 0, 1, 0, null),
    }),
  };
  sandbox.renderNutritionDashboard({
    nutrition: incompleteDay,
    goals: { calorie_target: 1999.9999999999998, protein_target_g: 149.99999999999997 },
  }, { meals: {}, totals: {} });
  html = element('#nutrition-dashboard').innerHTML;
  // Unknown energy prints a dash that names itself, with the target and no bar.
  assert.match(html, /title="Unknown calories" aria-label="Unknown calories">\u2014<\/strong> <span class="today-kcal-target">of 2,000 kcal<\/span>/);
  assert.doesNotMatch(html, /role="progressbar" aria-label="Calories"/);
  assert.match(html, /<strong class="num" title="Unknown protein" aria-label="Unknown protein">\u2014<\/strong> <span class="today-macro-target">of 150<\/span>/);
  assert.doesNotMatch(html, /1999\.9999999999998|149\.99999999999997/);
  const tieDay = { ...completeRecord(80.5, 3.25), meals: { Lunch: { entries: [{ id: 3 }] } } };
  sandbox.renderNutritionDashboard({ nutrition: null, goals: { calorie_target: 2000, protein_target_g: 150.04 } }, tieDay);
  // 80.5 rounds ties-to-even to 80 before it is printed (81 would mean the raw float leaked).
  assert.match(element('#nutrition-dashboard').innerHTML, /class="num"[^>]*>80<\/strong> <span class="today-kcal-target">of 2,000 kcal<\/span>/);
  assert.match(element('#nutrition-dashboard').innerHTML, /class="num"[^>]*>3<\/strong><span class="unit">g<\/span> <span class="today-macro-target">of 150<\/span>/);
  assert.equal(sandbox.canonicalNutrientDisplayValue('protein_g', 3.15), 3.1);
  const fractionalGoal = sandbox.nutrientGoalView(completeRecord(80, 150), 'protein_g', 150.04);
  assert.equal(fractionalGoal.target, 150.04);
  assert.equal(fractionalGoal.available, true);
  assert.equal(fractionalGoal.remaining, 0.03999999999999204);
  assert.equal(fractionalGoal.complete, false);
  assert.equal(fractionalGoal.percent, 100);
  const tinyGoal = sandbox.nutrientGoalView(completeRecord(0, 0), 'protein_g', 0.04);
  assert.equal(tinyGoal.target, 0.04);
  assert.equal(tinyGoal.available, true);
  assert.equal(tinyGoal.remaining, 0.04);
  assert.equal(tinyGoal.complete, false);
  assert.equal(tinyGoal.percent, 0);
}

if (mode === 'empty-diary' || mode === 'all') {
  const manualOnly = { ...completeRecord(640, 42), source: 'manual_summary' };
  const emptyDiary = { meals: {}, totals: {}, nutrient_knowledge: knowledge({}) };
  sandbox.renderNutritionDashboard({ nutrition: manualOnly, goals: {} }, emptyDiary);
  const summaryBeforeDiary = element('#nutrition-dashboard').innerHTML;
  assert.match(summaryBeforeDiary, /Daily summary · manual record/);
  assert.match(summaryBeforeDiary, /class="num"[^>]*>640<\/strong> <span class="today-kcal-target">kcal<\/span>/);
  sandbox.renderNutritionDiary(emptyDiary);
  assert.equal(element('#nutrition-dashboard').innerHTML, summaryBeforeDiary, 'empty diary must retain the genuine manual summary');
  const html = element('#nutrition-diary').innerHTML;
  const groups = [...html.matchAll(/<details class="meal-group"[^>]*data-meal-key="([^"]+)"[^>]*>([\s\S]*?)<\/details>/g)];
  assert.deepEqual(groups.map(([, meal]) => meal), ['Breakfast', 'Lunch', 'Dinner', 'Snacks']);
  for (const [, meal, markup] of groups) {
    // S39: one quiet row, "Add dinner", with its "+" icon.
    assert.ok(markup.includes(`data-add-meal="${meal}"><span>Add ${meal.toLowerCase()}</span><svg`));
    assert.doesNotMatch(markup, /Not logged/);
    assert.doesNotMatch(markup, /0 foods/);
    assert.equal((markup.match(/<p class="muted">No foods yet\.<\/p>/g) || []).length, 1);
    assert.doesNotMatch(markup, /\b(?:kcal|Calories|Protein|Carbs|Fat)\b|nutrient-details|food-entry/);
  }
  assert.doesNotMatch(html, /Nothing logged yet/);
}

if (mode === 'actions' || mode === 'all') {
  const truth = knowledge({
    calories: fact(0), protein_g: fact(null, 0, 1, 0, null),
    sugar_g: fact(7, 1, 1, 0, null), saturated_fat_g: fact(null, 0, 0, 1, null),
  });
  const entry = {
    id: 7, food_name: 'Oats <b>', serving: '120 g (120 g)', original_serving: '120 g (120 g)',
    source: 'user & catalog', user_corrected: true, notes: 'note <script>', calories: 0,
    protein_g: null, nutrient_knowledge: truth,
  };
  const group = { entries: [entry], totals: {}, nutrient_knowledge: truth };
  sandbox.renderNutritionDiary({ meals: { Breakfast: group }, totals: {}, nutrient_knowledge: truth });
  const html = element('#nutrition-diary').innerHTML;
  assert.doesNotMatch(html, /Recorded daily total/);
  const food = html.slice(html.indexOf('<article class="food-entry">'), html.indexOf('</article>') + 10);
  const assertActionOrder = (markup, state) => {
    const edit = markup.indexOf('data-action="edit-nutrition-entry"');
    const duplicate = markup.indexOf('data-action="repeat-nutrition-entry"');
    const remove = markup.indexOf('data-action="delete-nutrition-entry"');
    const details = markup.indexOf('<details');
    assert.ok(edit >= 0 && edit < duplicate && duplicate < remove && remove < details, `actions must precede ${state} disclosure`);
  };
  assertActionOrder(food, 'collapsed');
  assertActionOrder(food.replace('<details', '<details open'), 'expanded');
  for (const label of ['Calories', 'Protein', 'Carbs', 'Fat', 'Fiber', 'Sugar', 'Saturated fat', 'Sodium']) assert.match(food, new RegExp(label));
  assert.match(food, /0 kcal/);
  assert.match(food, /title="Unknown protein" aria-label="Unknown protein">\u2014</);
  assert.doesNotMatch(food, />Unknown protein</);
  assert.match(food, /7 g known · incomplete/);
  assert.match(food, /completeness unverified/);
  assert.match(food, /Original portion.*120 g \(120 g\)/s);
  assert.match(food, /user &amp; catalog/);
  assert.match(food, /User corrected · original source retained/);
  assert.doesNotMatch(food, /Oats <b>|note <script>|user & catalog/);
}

if (mode === 'serving' || mode === 'all') {
  const entry = { id: 9, food_name: 'Rice', serving: '120 g (120 g)', source: 'manual', nutrient_knowledge: knowledge({}) };
  sandbox.renderNutritionDiary({ meals: { Lunch: { entries: [entry], totals: {}, nutrient_knowledge: knowledge({}) } } });
  const html = element('#nutrition-diary').innerHTML;
  assert.equal((html.match(/120 g \(120 g\)/g) || []).length, 1, 'original portion must remain once in details only');
  assert.match(html, /<span class="food-serving">120 g<\/span>/);

  entry.serving = '120 g (4 oz)';
  entry.original_serving = '120 g (4 oz)';
  sandbox.renderNutritionDiary({ meals: { Lunch: { entries: [entry], totals: {}, nutrient_knowledge: knowledge({}) } } });
  assert.match(element('#nutrition-diary').innerHTML, /<span class="food-serving">120 g \(4 oz\)<\/span>/);
}

console.log(`nutrition presentation ${mode} checks passed`);
