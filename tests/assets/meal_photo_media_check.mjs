import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const source = fs.readFileSync(new URL('../../app/static/meal-photo.js', import.meta.url), 'utf8');
const draws = [];
const clears = [];
const context2d = {
  drawImage(...args) { draws.push(args); },
  clearRect(...args) { clears.push(args); },
};
const canvas = {
  width: 1, height: 1, hidden: true,
  getContext() { return context2d; },
  toBlob(callback, type, quality) {
    encodings.push({ type, quality });
    callback({ type: 'image/jpeg', size: 456, marker: 'sanitized-only' });
  },
};
const encodings = [];
const file = { type: 'image/jpeg', size: 2000, name: 'IMG_4821.HEIC.jpg', marker: 'EXIF-GPS-ORIGINAL' };
const input = { files: [file], value: 'C:\\fakepath\\IMG_4821.jpg' };
let closed = 0;
let fetchCalls = 0;
let createBitmap = async candidate => {
  assert.equal(candidate, file);
  return { width: 4032, height: 3024, close() { closed += 1; } };
};
const context = {
  window: {}, console, Uint8Array, Set, Promise,
  createImageBitmap: candidate => createBitmap(candidate),
  fetch: () => { fetchCalls += 1; throw new Error('plate media must not be transmitted'); },
};
vm.createContext(context);
vm.runInContext(source, context);
const MealPhoto = context.window.MealPhoto;
const media = new MealPhoto.LocalMealPhoto(input, canvas);

// --- bounded decode/re-encode strips metadata before any preview exists -----
assert.equal(await media.sanitizeSelected(), true);
assert.equal(input.value, '', 'the original selection must be cleared immediately');
assert.equal(canvas.width, MealPhoto.MAX_EDGE, 'long edge must be clamped to the plate preview ceiling');
assert.equal(canvas.height, 960);
assert.equal(canvas.hidden, false);
assert.equal(media.state.phase, 'local_preview');
assert.equal(media.sanitizedBlob.marker, 'sanitized-only');
assert.equal(String(media.sanitizedBlob).includes('EXIF-GPS-ORIGINAL'), false);
assert.equal(JSON.stringify(media.sanitizedBlob).includes('IMG_4821'), false, 'the filename must not survive');
assert.equal(encodings.at(-1).type, 'image/jpeg', 're-encode must be a fresh raster, not a passthrough');
assert.equal(fetchCalls, 0, 'no network call may happen during capture');
assert.equal(closed, 1, 'the decoded bitmap must be released');
assert.equal(draws.length, 1);

// --- every session-ending event drops the in-app copy -----------------------
for (const event of ['LOGOUT', 'PAGEHIDE', 'FINDER_CLOSED', 'MODE_LEFT', 'DISCARD']) {
  input.files = [file];
  input.value = 'restaged';
  createBitmap = async () => ({ width: 640, height: 480, close() { closed += 1; } });
  assert.equal(await media.sanitizeSelected(), true);
  const clearsBefore = clears.length;
  media.clear(event);
  assert.equal(media.sanitizedBlob, null, `${event} must drop the sanitized preview`);
  assert.equal(media.state.phase, 'idle', `${event} must return to idle`);
  assert.equal(input.value, '', `${event} must clear the file input`);
  assert.equal(canvas.hidden, true);
  assert.equal(canvas.width, 1);
  assert.equal(canvas.height, 1);
  assert.ok(clears.length > clearsBefore, `${event} must wipe the drawn pixels`);
}

// --- rejected sources never produce a preview -------------------------------
for (const rejected of [
  { type: 'image/heic', size: 100 },
  { type: 'application/pdf', size: 100 },
  { type: 'image/jpeg', size: MealPhoto.MAX_SOURCE_BYTES + 1 },
  { type: 'image/jpeg', size: 0 },
]) {
  input.files = [rejected];
  input.value = 'bad';
  await assert.rejects(() => media.sanitizeSelected(), `${rejected.type}/${rejected.size} must be refused`);
  assert.equal(input.value, '');
  assert.equal(media.sanitizedBlob, null);
  assert.equal(media.state.phase, 'idle');
  assert.equal(canvas.hidden, true);
}

// --- an oversized decode is refused after the bitmap is released ------------
input.files = [{ type: 'image/jpeg', size: 2000 }];
createBitmap = async () => ({ width: 40000, height: 40000, close() { closed += 1; } });
const closedBeforeOversize = closed;
await assert.rejects(() => media.sanitizeSelected());
assert.equal(closed, closedBeforeOversize + 1, 'an oversized bitmap must still be closed');
assert.equal(media.sanitizedBlob, null);

// --- a stale decode may never overwrite the newer preview -------------------
const firstFile = { type: 'image/jpeg', size: 1000, marker: 'first' };
const secondFile = { type: 'image/jpeg', size: 1000, marker: 'second' };
let rejectFirst;
let decodeCall = 0;
createBitmap = async candidate => {
  decodeCall += 1;
  if (decodeCall === 1) return new Promise((_resolve, reject) => { rejectFirst = reject; });
  assert.equal(candidate, secondFile);
  return { width: 100, height: 50, close() { closed += 1; } };
};
input.files = [firstFile];
const staleSelection = media.sanitizeSelected();
const staleOutcome = staleSelection.then(value => ({ value }), error => ({ error }));
input.files = [secondFile];
assert.equal(await media.sanitizeSelected(), true);
const currentBlob = media.sanitizedBlob;
rejectFirst(new Error('stale decode failed'));
const staleResult = await staleOutcome;
assert.equal(staleResult.value, false, 'a stale decode failure must be ignored');
assert.equal(staleResult.error, undefined);
assert.equal(media.sanitizedBlob, currentBlob, 'a stale failure must not clear the newer preview');
assert.equal(media.state.phase, 'local_preview');
assert.equal(canvas.hidden, false);

// --- opening then cancelling a replacement picker keeps the prior decode stale
let resolveCancelled;
createBitmap = async () => new Promise(resolve => { resolveCancelled = resolve; });
input.files = [firstFile];
const pendingSelection = media.sanitizeSelected();
await Promise.resolve();
media.clear('DISCARD');
resolveCancelled({ width: 96, height: 48, close() { closed += 1; } });
assert.equal(await pendingSelection, false, 'a cancelled replacement must not resurrect a preview');
assert.equal(media.state.phase, 'idle');
assert.equal(media.sanitizedBlob, null);
assert.equal(canvas.hidden, true);

// --- a decode that lands after logout must not leave a preview behind -------
let resolveAfterLogout;
createBitmap = async () => new Promise(resolve => { resolveAfterLogout = resolve; });
input.files = [firstFile];
const logoutRacer = media.sanitizeSelected();
await Promise.resolve();
media.clear('LOGOUT');
resolveAfterLogout({ width: 200, height: 100, close() { closed += 1; } });
assert.equal(await logoutRacer, false, 'a decode resolving after logout must be discarded');
assert.equal(media.sanitizedBlob, null);
assert.equal(media.state.phase, 'idle');
assert.equal(canvas.hidden, true);
assert.equal(fetchCalls, 0, 'no code path may transmit the plate photo');

console.log('meal photo bounded re-encode, lifecycle, and race checks passed');
