import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const start = source.indexOf('const NUTRIENT_UI =');
const end = source.indexOf('// <<< NUTRIENT_KNOWLEDGE_UI');
if (start < 0 || end < 0) throw new Error('nutrient rendering seam missing');

const elements = new Map();
const element = selector => {
  if (!elements.has(selector)) elements.set(selector, { innerHTML: '' });
  return elements.get(selector);
};
const sandbox = {
  console,
  fmtNutrient: value => String(value),
  $: element,
  renderNutritionEntryRecovery: () => {},
  escapeHtml: value => String(value).replace(/[&<>"']/g, character => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;',
  })[character]),
};
vm.createContext(sandbox);
vm.runInContext(`${source.slice(start, end)}\nthis.__stage2 = { nutrientPresentation, compactNutrientMarkup, nutrientDisclosureMarkup };`, sandbox);

const keys = ['calories','protein_g','carbs_g','fat_g','fiber_g','sugar_g','saturated_fat_g','sodium_mg'];
const knowledge = Object.fromEntries(keys.map((key, index) => [key, {
  known_total: index === 0 ? 600 : index === 1 ? 45 : 0,
  known_count: 1,
  unknown_count: 0,
  unverified_count: 0,
  value: index === 0 ? 600 : index === 1 ? 45 : 0,
}]));
const record = { calories: 600, protein_g: 45, nutrient_knowledge: knowledge };
const compact = sandbox.__stage2.compactNutrientMarkup(record, ['calories', 'protein_g'], { statusKeys: keys });
const details = sandbox.__stage2.nutrientDisclosureMarkup(record, keys, 'Full nutrient knowledge and provenance');
if (!compact.includes('Nutrient data coverage: complete')) throw new Error(compact);
if (compact.includes('>Complete<')) throw new Error('bare Complete badge retained');
if (!details.includes('Full nutrient knowledge and provenance')) throw new Error(details);
for (const label of ['Calories','Protein','Carbs','Fat','Fiber','Sugar','Saturated fat','Sodium']) {
  if (!details.includes(label)) throw new Error(`missing ${label}`);
}
const fact = (known_total, known_count, unknown_count, unverified_count, value) => ({known_total, known_count, unknown_count, unverified_count, value});
const cases = {
  knownZero: {calories: 0, nutrient_knowledge: {calories: fact(0, 1, 0, 0, 0)}},
  unknown: {nutrient_knowledge: {calories: fact(null, 0, 1, 0, null)}},
  mixed: {calories: 120, nutrient_knowledge: {calories: fact(120, 1, 1, 0, null)}},
  unverified: {calories: 120},
  empty: {nutrient_knowledge: {calories: fact(null, 0, 0, 0, null)}},
  legacy: {calories: 120, nutrient_knowledge: {}},
};
const rendered = Object.fromEntries(Object.entries(cases).map(([name, value]) => [name, sandbox.__stage2.nutrientPresentation(value, ['calories']).items[0]]));
if (rendered.knownZero.state !== 'known' || rendered.knownZero.value !== 0) throw new Error('known zero collapsed');
if (rendered.unknown.state !== 'unknown' || rendered.unknown.text.includes('0 kcal')) throw new Error('unknown became zero');
if (rendered.mixed.state !== 'mixed' || !rendered.mixed.text.includes('incomplete')) throw new Error('mixed state lost');
if (rendered.unverified.state !== 'unverified' || rendered.empty.state !== 'empty' || rendered.legacy.state !== 'unverified') throw new Error('knowledge states collapsed');

function shippedFunction(name) {
  const marker = `function ${name}(`;
  const offset = source.indexOf(marker);
  if (offset < 0) throw new Error(`missing ${name}`);
  const body = source.indexOf('{', offset);
  let depth = 0;
  for (let index = body; index < source.length; index += 1) {
    if (source[index] === '{') depth += 1;
    if (source[index] === '}' && --depth === 0) return source.slice(offset, index + 1);
  }
  throw new Error(`unterminated ${name}`);
}
// S39: meal rows print grams with Today's formatter (§1.3).
vm.runInContext(`${shippedFunction('fmtGrouped')}\nthis.fmtGrouped = fmtGrouped;`, sandbox);
vm.runInContext(`${shippedFunction('renderNutritionDiary')}\nthis.renderNutritionDiary = renderNutritionDiary;`, sandbox);
const allFacts = values => Object.fromEntries(keys.map(key => [key, values[key]]));
const zero = fact(0, 1, 0, 0, 0);
const mixed = fact(7, 1, 1, 0, null);
const entryKnowledge = allFacts(Object.fromEntries(keys.map(key => [key, zero])));
const mealKnowledge = allFacts(Object.fromEntries(keys.map(key => [key, key === 'sugar_g' ? mixed : zero])));
const entry = {
  id: 1, food_name: 'Oats <b>', serving: '1 bowl <script>', source: 'user & catalog', notes: '',
  calories: 0, protein_g: 0, nutrient_knowledge: entryKnowledge,
};
sandbox.renderNutritionDiary({
  totals: {calories: 0, protein_g: 0}, nutrient_knowledge: mealKnowledge,
  meals: {Breakfast: {entries: [entry], totals: {calories: 0, protein_g: 0}, nutrient_knowledge: mealKnowledge}},
});
const diary = element('#nutrition-diary').innerHTML;
if (!diary.includes('Breakfast nutrient details')) throw new Error('meal disclosure missing');
for (const label of ['Calories','Protein','Carbs','Fat','Fiber','Sugar','Saturated fat','Sodium']) {
  if (!diary.includes(label)) throw new Error(`meal disclosure missing ${label}`);
}
if (!diary.includes('0 kcal') || !diary.includes('7 g known · incomplete')) throw new Error('meal known-zero or mixed truth lost');
if ((diary.match(/Aggregate of logged entries · no single serving basis/g) || []).length !== 1) throw new Error('meal aggregate basis is not honest');
if (diary.includes('Aggregate of logged entries · serving basis:')) throw new Error('aggregate invented a serving basis');
if (!diary.includes('user &amp; catalog') || !diary.includes('<strong>Original portion</strong> · 1 bowl &lt;script&gt;')) throw new Error('entry provenance/serving not exact and escaped');
if (diary.includes('user & catalog') || diary.includes('1 bowl <script>')) throw new Error('entry provenance/serving escaped output regressed');
console.log('stage2 nutrition clarity checks passed');
