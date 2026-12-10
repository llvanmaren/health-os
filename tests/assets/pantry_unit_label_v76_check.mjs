// Executable contract for the shipped Pantry unit formatter (issue #169).
//
// The block is extracted straight out of app/static/index.html and run in a
// bare vm, so this proves the code the phone actually loads: the seven canonical
// keys render with the decided vocabulary, countable units agree with their
// quantity, custom text is shown verbatim (case-significant, never pluralized,
// never converted), and the shipped escapeHtml neutralizes markup a user typed
// into a custom unit.
//
// Run: node tests/assets/pantry_unit_label_v76_check.mjs
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');

const block = html.match(/\/\/ >>> PANTRY_UNIT_V76\n([\s\S]*?)\/\/ <<< PANTRY_UNIT_V76/);
assert.ok(block, 'PANTRY_UNIT_V76 marker block not found in index.html');
const escaper = html.match(/function escapeHtml\(value\) \{[\s\S]*?\n {4}\}/);
assert.ok(escaper, 'escapeHtml not found in index.html');

const context = vm.createContext({ console });
vm.runInContext(
  `${escaper[0]}\n${block[1]}\n` +
  'this.formatUnitLabel = formatUnitLabel;\n' +
  'this.formatQuantityWithUnit = formatQuantityWithUnit;\n' +
  'this.customUnitValue = customUnitValue;\n' +
  'this.selectedUnitValue = selectedUnitValue;\n' +
  'this.customUnitControlState = customUnitControlState;\n' +
  'this.escapeHtml = escapeHtml;\n' +
  'this.PANTRY_UNIT_VOCABULARY = PANTRY_UNIT_VOCABULARY;\n' +
  'this.BLANK_UNIT_DISPLAY = BLANK_UNIT_DISPLAY;\n' +
  'this.CUSTOM_UNIT_MAX_LENGTH = CUSTOM_UNIT_MAX_LENGTH;\n',
  context,
);
const {
  formatUnitLabel, formatQuantityWithUnit, customUnitValue, selectedUnitValue,
  customUnitControlState, escapeHtml, PANTRY_UNIT_VOCABULARY, BLANK_UNIT_DISPLAY,
  CUSTOM_UNIT_MAX_LENGTH,
} = context;

// --- The vocabulary matches the decided contract exactly ---------------------
assert.deepEqual(Array.from(PANTRY_UNIT_VOCABULARY, entry => entry.key),
  ['g', 'kg', 'ml', 'l', 'item', 'serving', 'package']);
assert.deepEqual(Array.from(PANTRY_UNIT_VOCABULARY, entry => entry.entryLabel),
  ['Grams (g)', 'Kilograms (kg)', 'Millilitres (mL)', 'Litres (L)', 'Items', 'Servings', 'Packages']);
assert.equal(BLANK_UNIT_DISPLAY, 'Unit not set — Pantry stocking unavailable.');
assert.equal(CUSTOM_UNIT_MAX_LENGTH, 40);

// --- Measured units never inflect; countable units always do -----------------
for (const quantity of [0, 1, 2, 0.5, 1000]) {
  assert.equal(formatUnitLabel('g', quantity), 'g');
  assert.equal(formatUnitLabel('kg', quantity), 'kg');
  assert.equal(formatUnitLabel('ml', quantity), 'mL');
  assert.equal(formatUnitLabel('l', quantity), 'L');
}
assert.equal(formatUnitLabel('item', 1), 'item');
assert.equal(formatUnitLabel('item', 2), 'items');
assert.equal(formatUnitLabel('item', 0), 'items');
assert.equal(formatUnitLabel('serving', 1), 'serving');
assert.equal(formatUnitLabel('serving', 3), 'servings');
assert.equal(formatUnitLabel('package', 1), 'package');
assert.equal(formatUnitLabel('package', 1.5), 'packages');
// No quantity to agree with: the singular base form, never a guess.
assert.equal(formatUnitLabel('item'), 'item');
assert.equal(formatUnitLabel('package', null), 'package');
assert.equal(formatUnitLabel('serving', undefined), 'serving');

// --- Custom text is verbatim, case-significant, and never pluralized ---------
assert.equal(formatUnitLabel('custom:Scoop', 1), 'Scoop');
assert.equal(formatUnitLabel('custom:Scoop', 9), 'Scoop');
assert.notEqual(formatUnitLabel('custom:Scoop', 1), formatUnitLabel('custom:scoop', 1));
assert.equal(formatUnitLabel('custom:Heaping scoop', 3), 'Heaping scoop');

// --- Blank and uninterpretable keys are lossless, never converted ------------
assert.equal(formatUnitLabel('', 5), '');
assert.equal(formatUnitLabel(null, 5), '');
assert.equal(formatUnitLabel(undefined, 5), '');
// A key authored by a newer build (or left by a rollback) renders raw rather
// than collapsing onto a canonical unit.
assert.equal(formatUnitLabel('oz', 5), 'oz');

// --- Quantities are never rescaled -------------------------------------------
assert.equal(formatQuantityWithUnit(1000, 'g'), '1000 g');
assert.equal(formatQuantityWithUnit(1000, 'kg'), '1000 kg');
assert.equal(formatQuantityWithUnit(2, 'item'), '2 items');
assert.equal(formatQuantityWithUnit(1, 'item'), '1 item');
assert.equal(formatQuantityWithUnit(2.5, 'custom:Scoop'), '2.5 Scoop');
assert.equal(formatQuantityWithUnit(3, ''), '3', 'a blank unit must not leave a dangling space');

// --- XSS: the formatter returns raw text; the shipped escaper neutralizes it -
const payload = 'custom:<img src=x onerror="alert(1)">';
assert.equal(formatUnitLabel(payload, 1), '<img src=x onerror="alert(1)">');
const escaped = escapeHtml(formatQuantityWithUnit(2, payload));
for (const character of ['<', '>', '"']) {
  assert.ok(!escaped.includes(character), `escapeHtml must neutralize ${character}`);
}
assert.ok(escaped.includes('&lt;img'), 'the custom text must survive as visible, inert text');
assert.equal(escapeHtml(formatUnitLabel("custom:'; drop--", 1)), '&#39;; drop--');

// --- Custom entry values normalize the way the domain does -------------------
const pantryCustomInput = html.match(/<input id="pantry-item-custom-unit"[^>]*>/)?.[0] ?? '';
const shoppingCustomInput = html.match(/<input id="shopping-item-custom-unit"[^>]*>/)?.[0] ?? '';
assert.ok(pantryCustomInput && shoppingCustomInput, 'both custom unit inputs must ship');
assert.ok(!pantryCustomInput.includes('maxlength='));
assert.ok(!shoppingCustomInput.includes('maxlength='));

assert.equal(customUnitValue('Scoop'), 'custom:Scoop');
assert.equal(customUnitValue('  Heaping   scoop  '), 'custom:Heaping scoop');
assert.equal(customUnitValue('Heaping\tscoop'), 'custom:Heaping scoop');
assert.equal(customUnitValue('\u2003Heaping\u00a0\u2028scoop\u3000'), 'custom:Heaping scoop');
assert.equal(customUnitValue('scoop\u0085size'), 'custom:scoop\u0085size',
  'category-C whitespace must reach the authoritative server rejection unchanged');
assert.equal(customUnitValue('scoop'), 'custom:scoop');
assert.notEqual(customUnitValue('Scoop'), customUnitValue('scoop'));
assert.equal(customUnitValue('   '), '', 'blank custom text must not build a unit');
assert.equal(customUnitValue(''), '');
assert.equal(customUnitValue(null), '');
const astralForty = '🧺'.repeat(40);
assert.equal(selectedUnitValue({ value: '__custom__' }, { value: astralForty }), `custom:${astralForty}`,
  '40 Unicode code points must remain submittable even though they occupy 80 UTF-16 code units');
const longCollapsibleRaw = `${' '.repeat(121)}Scoop${' \t'.repeat(30)}size`;
assert.ok(longCollapsibleRaw.length > 120);
assert.equal(selectedUnitValue({ value: '__custom__' }, { value: longCollapsibleRaw }), 'custom:Scoop size');

// --- The select + custom input resolve to exactly one wire value -------------
assert.equal(selectedUnitValue({ value: 'g' }, { value: 'ignored' }), 'g');
assert.equal(selectedUnitValue({ value: '' }, { value: 'Scoop' }), '',
  'an unchosen placeholder must not silently fall back to a unit');
assert.equal(selectedUnitValue({ value: '__custom__' }, { value: 'Scoop' }), 'custom:Scoop');
assert.equal(selectedUnitValue({ value: '__custom__' }, { value: '   ' }), '');

// --- The custom input is only live when "Other unit…" is chosen --------------
assert.deepEqual({ ...customUnitControlState('__custom__') }, { visible: true, required: true, disabled: false });
assert.deepEqual({ ...customUnitControlState('g') }, { visible: false, required: false, disabled: true });
assert.deepEqual({ ...customUnitControlState('') }, { visible: false, required: false, disabled: true });

console.log('pantry unit label/entry contract v76 passed');
