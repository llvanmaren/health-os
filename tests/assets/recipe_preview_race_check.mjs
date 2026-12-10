// Deterministic regression harness for the recipe-log preview race guard.
//
// It extracts the pure, DOM-free `RecipePreviewGate` class straight out of the
// shipped app/static/index.html (between the RECIPE_PREVIEW_GATE markers) and
// drives out-of-order request/response scenarios, asserting that a stale
// response can never overwrite a newer preview and that Confirm is only enabled
// when the rendered preview matches the current inputs.
//
// Run: node tests/assets/recipe_preview_race_check.mjs
import fs from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';

const html = fs.readFileSync(path.join(process.cwd(), 'app/static/index.html'), 'utf8') + '\n' + fs.readFileSync(path.join(process.cwd(), 'app/static/app.js'), 'utf8');
const match = html.match(/\/\/ >>> RECIPE_PREVIEW_GATE([\s\S]*?)\/\/ <<< RECIPE_PREVIEW_GATE/);
assert.ok(match, 'RECIPE_PREVIEW_GATE marker block not found in index.html');
// The block defines `class RecipePreviewGate`; evaluate it in an isolated scope.
const RecipePreviewGate = new Function(`${match[1]}\nreturn RecipePreviewGate;`)();

// 1) Monotonic tokens: a newer request makes the older token stale.
{
  const gate = new RecipePreviewGate();
  const t1 = gate.begin();
  const t2 = gate.begin();
  assert.ok(t2 > t1, 'begin() must return strictly increasing tokens');
  assert.equal(gate.isStale(t1), true, 'the older request must be stale');
  assert.equal(gate.isStale(t2), false, 'the newest request must be current');
}

// 2) Out-of-order responses: request A starts, then request B; even if A's
//    response arrives LAST it must not render, and Confirm tracks B's inputs.
{
  const gate = new RecipePreviewGate();
  const sigA = JSON.stringify({ portions: '1', meal: 'Lunch' });
  const tokenA = gate.begin();
  const sigB = JSON.stringify({ portions: '2', meal: 'Lunch' });
  const tokenB = gate.begin();

  // B resolves first and renders.
  assert.equal(gate.commit(tokenB, sigB), true, 'the current request must render');
  assert.equal(gate.confirmReady(sigB), true, 'Confirm enabled for the rendered (latest) inputs');
  assert.equal(gate.confirmReady(sigA), false, 'Confirm disabled for the superseded inputs');

  // A resolves late: its stale commit is rejected and B's preview stands.
  assert.equal(gate.commit(tokenA, sigA), false, 'a stale response must not render');
  assert.equal(gate.confirmReady(sigB), true, 'the latest preview survives a late stale response');
  assert.equal(gate.confirmReady(sigA), false, 'the stale inputs never become confirmable');
}

// 3) Any new request invalidates the rendered preview (pending => Confirm off).
{
  const gate = new RecipePreviewGate();
  const sig = JSON.stringify({ portions: '3', meal: 'Dinner' });
  gate.commit(gate.begin(), sig);
  assert.equal(gate.confirmReady(sig), true, 'a freshly rendered preview is confirmable');
  gate.begin();  // an input change kicks off a new request
  assert.equal(gate.confirmReady(sig), false, 'a pending request invalidates the previous preview');
}

// 4) Confirm is gated by an EXACT signature match (changed inputs disable it).
{
  const gate = new RecipePreviewGate();
  const rendered = JSON.stringify({ portions: '1', date: '2026-07-14', meal: 'Lunch' });
  gate.commit(gate.begin(), rendered);
  const changed = JSON.stringify({ portions: '1', date: '2026-07-14', meal: 'Dinner' });
  assert.equal(gate.confirmReady(changed), false, 'a changed meal/date/portion must disable Confirm');
  assert.equal(gate.confirmReady(rendered), true);
}

console.log('recipe preview gate: all race/gating assertions passed');
