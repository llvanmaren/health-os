import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const source = fs.readFileSync(new URL('../../app/static/meal-photo.js', import.meta.url), 'utf8');
const context = { window: {}, console, Set, Promise };
vm.createContext(context);
vm.runInContext(source, context);
const { reduceMealPhotoCapture, describeMealPhotoAnalysis, shouldClearMealPhotoForMode, MealPhotoSelectionGuard } = context.window.MealPhoto;

// --- the plate machine has no write path at all -----------------------------
let state = { phase: 'idle' };
state = reduceMealPhotoCapture(state, { type: 'PHOTO_SELECTED' });
assert.equal(state.phase, 'sanitizing');
state = reduceMealPhotoCapture(state, { type: 'SANITIZE_SUCCEEDED' });
assert.equal(state.phase, 'local_preview');

// A plate photo can never enter review/submit/added: this release logs nothing
// from a photo, so no event may move it toward a mutation.
for (const type of ['START_MANUAL_REVIEW', 'ADD_REQUESTED', 'ADD_SUCCEEDED', 'ADD_FAILED', 'ANALYZE', 'UPLOAD']) {
  const next = reduceMealPhotoCapture({ phase: 'local_preview' }, { type });
  assert.equal(next.phase, 'local_preview', `${type} must be inert for plate media`);
}
const reachable = new Set();
for (const type of [
  'PHOTO_SELECTED', 'SANITIZE_SUCCEEDED', 'SANITIZE_FAILED', 'DISCARD', 'RETAKE',
  'LOGOUT', 'PAGEHIDE', 'FINDER_CLOSED', 'MODE_LEFT', 'ADD_REQUESTED', 'ADD_SUCCEEDED',
]) {
  for (const phase of ['idle', 'sanitizing', 'local_preview', 'error']) {
    reachable.add(reduceMealPhotoCapture({ phase }, { type }).phase);
  }
}
assert.deepEqual([...reachable].sort(), ['error', 'idle', 'local_preview', 'sanitizing']);

// --- every session-ending event returns to idle from any phase --------------
for (const type of ['DISCARD', 'LOGOUT', 'PAGEHIDE', 'FINDER_CLOSED', 'MODE_LEFT', 'RETAKE']) {
  for (const phase of ['idle', 'sanitizing', 'local_preview', 'error']) {
    const next = reduceMealPhotoCapture({ phase }, { type });
    assert.equal(next.phase, 'idle', `${type} from ${phase}`);
    // Clearing must leave no residue — no operation key, blob handle, or token.
    assert.deepEqual(Object.keys(next), ['phase'], `${type} from ${phase} must carry no residue`);
  }
}
assert.equal(reduceMealPhotoCapture({ phase: 'sanitizing' }, { type: 'SANITIZE_FAILED' }).phase, 'error');
assert.equal(reduceMealPhotoCapture({ phase: 'local_preview' }, undefined).phase, 'local_preview');

// --- the client quotes the server verdict; it never asserts its own ---------
const served = describeMealPhotoAnalysis({
  state: 'disabled',
  analysis: 'disabled',
  provider: null,
  accepts_upload: false,
  headline: 'Photo analysis is off.',
  detail: 'No provider is configured, no photo is uploaded, and nothing is saved.',
});
assert.equal(served.analysisOff, true);
assert.equal(served.headline, 'Photo analysis is off.');
assert.equal(served.detail, 'No provider is configured, no photo is uploaded, and nothing is saved.');

// An unreachable or malformed capabilities response must still read as off.
for (const broken of [null, undefined, 'disabled', 42, {}, { state: 'disabled' }, { headline: '   ' }]) {
  const described = describeMealPhotoAnalysis(broken);
  assert.equal(described.analysisOff, true, `${JSON.stringify(broken)} must fail closed to off`);
  assert.ok(described.headline.trim().length > 0);
  assert.ok(described.detail.trim().length > 0);
}

// A server that reports analysis on is a state this client cannot honour: it
// has no per-photo confirmation and no component review, so it must refuse
// rather than repeat the server's enabled copy.
const activated = describeMealPhotoAnalysis({
  state: 'enabled',
  analysis: 'enabled',
  accepts_upload: true,
  provider: 'some-gateway',
  headline: 'Photo analysis is ready.',
  detail: 'Send this photo for an estimate.',
});
assert.equal(activated.analysisOff, false);
assert.equal(activated.headline.includes('off in this version'), true);
assert.ok(activated.detail.includes('cannot send a photo anywhere'));
assert.equal(activated.detail.includes('Send this photo'), false, 'enabled server copy must never be shown');
assert.equal(JSON.stringify(activated).includes('some-gateway'), false, 'no provider name may be surfaced');

// A half-activated payload stays off rather than being treated as usable.
assert.equal(describeMealPhotoAnalysis({ state: 'enabled', analysis: 'disabled' }).analysisOff, true);
assert.equal(describeMealPhotoAnalysis({ state: 'disabled', analysis: 'enabled' }).analysisOff, true);

// --- leaving the search panel ends the plate-reference session --------------
assert.equal(shouldClearMealPhotoForMode('local_preview', false), true);
assert.equal(shouldClearMealPhotoForMode('sanitizing', false), true);
assert.equal(shouldClearMealPhotoForMode('error', false), true);
assert.equal(shouldClearMealPhotoForMode('idle', false), false);
assert.equal(shouldClearMealPhotoForMode('local_preview', true), false, 'staying in search must keep the reference');

// --- selection ownership survives neither a newer pick nor a re-login -------
const guard = new MealPhotoSelectionGuard();
const first = guard.begin(3);
assert.equal(guard.isCurrent(first, 3, true), true);
assert.equal(guard.isCurrent(first, 3, false), false, 'a closed capture panel invalidates the selection');
assert.equal(guard.isCurrent(first, 4, true), false, 're-authentication invalidates the selection');
const second = guard.begin(3);
assert.equal(guard.isCurrent(first, 3, true), false, 'a newer pick must win');
assert.equal(guard.isCurrent(second, 3, true), true);
guard.invalidate();
assert.equal(guard.isCurrent(second, 3, true), false);
assert.equal(guard.isCurrent(null, 3, true), false);
assert.equal(guard.isCurrent(undefined, 3, true), false);

console.log('meal photo state, disabled-verdict, and ownership checks passed');
