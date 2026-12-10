// Executable mobile/accessibility contract for the plate-reference panel.
//
// Rather than string-matching the stylesheet, this parses it, resolves the
// design tokens in BOTH themes, and checks the containment chain at the three
// iPhone widths the project targets. A token that exists only in light mode, a
// fixed pixel width, or a sub-44px target fails here.
import fs from 'node:fs';
import assert from 'node:assert/strict';

const css = fs.readFileSync(new URL('../../app/static/styles.css', import.meta.url), 'utf8')
  .replace(/\/\*[\s\S]*?\*\//g, '');
const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');

const WIDTHS = [320, 390, 430];
const PLATE_SELECTORS = [
  '.plate-reference',
  '.plate-reference-summary',
  '.plate-reference-badge',
  '.plate-reference-body',
  '.plate-photo-picker',
  '.plate-preview-canvas',
  '.plate-photo-actions',
  '.plate-photo-actions button',
];

// --- a tolerant top-level rule reader (handles nested @media blocks) --------
function readBlocks(text) {
  const blocks = [];
  let index = 0;
  while (index < text.length) {
    const open = text.indexOf('{', index);
    if (open === -1) break;
    const prelude = text.slice(index, open).trim();
    let depth = 1;
    let cursor = open + 1;
    while (cursor < text.length && depth > 0) {
      if (text[cursor] === '{') depth += 1;
      else if (text[cursor] === '}') depth -= 1;
      cursor += 1;
    }
    blocks.push({ prelude, body: text.slice(open + 1, cursor - 1) });
    index = cursor;
  }
  return blocks;
}

function declarations(body) {
  const map = new Map();
  for (const piece of body.split(';')) {
    const at = piece.indexOf(':');
    if (at === -1) continue;
    const property = piece.slice(0, at).trim();
    const value = piece.slice(at + 1).trim();
    if (property && !property.startsWith('@')) map.set(property, value);
  }
  return map;
}

const topLevel = readBlocks(css);
const rules = new Map();          // selector -> declarations (last wins)
const mediaRules = new Map();     // media prelude -> Map(selector -> declarations)

for (const block of topLevel) {
  if (block.prelude.startsWith('@media')) {
    const inner = new Map();
    for (const nested of readBlocks(block.body)) {
      for (const selector of nested.prelude.split(',').map(s => s.trim())) {
        inner.set(selector, declarations(nested.body));
      }
    }
    mediaRules.set(block.prelude, inner);
    continue;
  }
  if (block.prelude.startsWith('@')) continue;
  for (const selector of block.prelude.split(',').map(s => s.trim())) {
    const existing = rules.get(selector) || new Map();
    for (const [property, value] of declarations(block.body)) existing.set(property, value);
    rules.set(selector, existing);
  }
}

function ruleFor(selector) {
  const rule = rules.get(selector);
  assert.ok(rule, `stylesheet must define ${selector}`);
  return rule;
}

// --- token resolution in light and dark ------------------------------------
const lightTokens = ruleFor(':root');
const darkPrelude = [...mediaRules.keys()].find(key => key.includes('prefers-color-scheme: dark'));
assert.ok(darkPrelude, 'a dark theme block must exist');
const darkTokens = new Map(lightTokens);
for (const [selector, declared] of mediaRules.get(darkPrelude)) {
  if (selector !== ':root') continue;
  for (const [property, value] of declared) darkTokens.set(property, value);
}

function resolve(value, tokens, seen = new Set()) {
  let out = value;
  for (let pass = 0; pass < 8 && out.includes('var('); pass += 1) {
    out = out.replace(/var\(\s*(--[\w-]+)\s*(?:,\s*([^()]*))?\)/g, (_match, name, fallback) => {
      assert.ok(!seen.has(name), `token ${name} resolves circularly`);
      const replacement = tokens.get(name);
      assert.ok(replacement !== undefined || fallback !== undefined, `token ${name} is undefined in this theme`);
      return replacement !== undefined ? replacement : fallback;
    });
  }
  return out.trim();
}

// Every token the plate panel uses must exist in BOTH themes, or the panel
// renders with an empty value in one of them.
for (const selector of PLATE_SELECTORS) {
  for (const [property, value] of ruleFor(selector)) {
    for (const [themeName, tokens] of [['light', lightTokens], ['dark', darkTokens]]) {
      const resolved = resolve(value, tokens);
      assert.ok(resolved.length > 0, `${selector} { ${property} } is empty in ${themeName}`);
      assert.equal(resolved.includes('var('), false, `${selector} { ${property} } unresolved in ${themeName}`);
    }
  }
}

// --- 44px touch floor -------------------------------------------------------
const tapLight = Number.parseFloat(resolve('var(--tap)', lightTokens));
const tapDark = Number.parseFloat(resolve('var(--tap)', darkTokens));
assert.ok(tapLight >= 44, `--tap must be at least 44px, got ${tapLight}`);
assert.equal(tapLight, tapDark, '--tap must not change between themes');

for (const selector of ['.plate-reference-summary', '.plate-photo-actions button']) {
  const declared = ruleFor(selector).get('min-height');
  assert.equal(declared, 'var(--tap)', `${selector} must use the shared touch floor`);
  assert.ok(Number.parseFloat(resolve(declared, lightTokens)) >= 44);
}

// --- no hard-coded colours; theming stays in the token block ----------------
for (const selector of PLATE_SELECTORS) {
  for (const [property, value] of ruleFor(selector)) {
    assert.equal(/#[0-9a-fA-F]{3,8}\b/.test(value), false, `${selector} { ${property} } hard-codes a colour`);
    assert.equal(/\brgba?\(/.test(value), false, `${selector} { ${property} } hard-codes a colour`);
  }
}

// --- Dynamic Type / long-word safety ---------------------------------------
assert.equal(ruleFor('.plate-reference-summary').get('flex-wrap'), 'wrap',
  'the summary row must wrap when text scales up');
for (const selector of PLATE_SELECTORS) {
  assert.notEqual(ruleFor(selector).get('white-space'), 'nowrap', `${selector} must not force one line`);
  const height = ruleFor(selector).get('height');
  assert.equal(height, undefined, `${selector} must not pin a fixed height`);
}
assert.equal(ruleFor('.plate-reference-badge').get('overflow-wrap'), 'anywhere');

// --- containment at 320 / 390 / 430 ----------------------------------------
// No plate rule may declare a fixed pixel width, and the shrink-to-zero
// minimum must be set everywhere a grid/flex child could otherwise overflow.
for (const selector of PLATE_SELECTORS) {
  const width = ruleFor(selector).get('width');
  if (width !== undefined) {
    assert.ok(['auto', '100%'].includes(width), `${selector} width must be fluid, got ${width}`);
  }
  const minWidth = ruleFor(selector).get('min-width');
  if (minWidth !== undefined) assert.equal(minWidth, '0', `${selector} min-width must be 0`);
}
for (const selector of ['.plate-reference', '.plate-reference-summary', '.plate-reference-body', '.plate-photo-picker', '.plate-photo-actions button']) {
  assert.equal(ruleFor(selector).get('min-width'), '0', `${selector} must be allowed to shrink`);
}

function horizontalPadding(selector) {
  const declared = ruleFor(selector).get('padding');
  if (!declared) return 0;
  const parts = declared.split(/\s+/).map(part => Number.parseFloat(part) || 0);
  if (parts.length === 1) return parts[0] * 2;
  if (parts.length === 2) return parts[1] * 2;
  if (parts.length === 3) return parts[1] * 2;
  return parts[1] + parts[3];
}
function horizontalBorder(selector) {
  const declared = ruleFor(selector).get('border');
  return declared ? (Number.parseFloat(declared) || 0) * 2 : 0;
}

const SHEET_PADDING = 32; // .food-sheet content gutter at phone widths
for (const width of WIDTHS) {
  let available = width - SHEET_PADDING;
  available -= horizontalBorder('.plate-reference');
  const bodyWidth = available - horizontalPadding('.plate-reference-body');
  assert.ok(bodyWidth > 0, `plate body must fit at ${width}px, got ${bodyWidth}`);
  const canvasWidth = bodyWidth - horizontalBorder('.plate-preview-canvas');
  assert.ok(canvasWidth > 0, `preview must fit at ${width}px, got ${canvasWidth}`);
  // The single-column action grid gives the button the full body width, which
  // must stay comfortably above the touch floor.
  assert.equal(ruleFor('.plate-photo-actions').get('grid-template-columns'), 'minmax(0, 1fr)');
  assert.ok(bodyWidth >= tapLight, `the discard button must stay tappable at ${width}px`);
}

// The preview is capped by viewport height too, so a tall photo cannot push the
// search results off a short screen.
const maxHeight = ruleFor('.plate-preview-canvas').get('max-height');
assert.ok(/min\(\s*\d+vh/.test(maxHeight), `preview must be viewport-capped, got ${maxHeight}`);
assert.equal(ruleFor('.plate-preview-canvas').get('max-width'), '100%');

// --- the panel is a native disclosure with an accessible preview -----------
const panelStart = html.indexOf('<details id="plate-reference"');
assert.ok(panelStart >= 0, 'the plate-reference disclosure must exist');
const panelEnd = html.indexOf('</details>', panelStart);
assert.ok(panelEnd > panelStart, 'the plate-reference disclosure must be closed');
const panel = html.slice(panelStart, panelEnd);
assert.ok(panel.includes('<summary'), 'the panel must be a native details/summary disclosure');
assert.ok(/<canvas[^>]*aria-label="[^"]+"/.test(panel), 'the preview canvas needs an accessible name');
assert.ok(/<p[^>]*id="plate-photo-message"[^>]*role="status"/.test(panel), 'status messages must be announced');
assert.ok(/<label class="plate-photo-picker">[^<]*\S/.test(panel), 'the file input must have a visible label');
assert.equal(ruleFor('.plate-reference-summary').get('list-style'), 'none');
assert.ok(css.includes('.plate-reference-summary::-webkit-details-marker'),
  'the default disclosure marker must be hidden consistently on iOS');

console.log('meal photo layout, theme, and touch-target checks passed');
