import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const source = fs.readFileSync(new URL('../../app/static/label-capture.js', import.meta.url), 'utf8');
const draws = [];
const clears = [];
const context2d = {
  drawImage(...args) { draws.push(args); },
  clearRect(...args) { clears.push(args); },
};
const canvas = {
  width: 1, height: 1, hidden: true,
  getContext() { return context2d; },
  toBlob(callback) { callback({ type: 'image/jpeg', size: 123, marker: 'sanitized-only' }); },
};
const file = { type: 'image/jpeg', size: 1000, marker: 'EXIF-GPS-ORIGINAL' };
const input = { files: [file], value: 'C:\\fakepath\\label.jpg' };
let closed = 0;
let fetchCalls = 0;
let createBitmap = async candidate => {
  assert.equal(candidate, file);
  return { width: 4000, height: 2000, close() { closed += 1; } };
};
const context = {
  window: {}, console, Uint8Array, Set, Promise,
  createImageBitmap: candidate => createBitmap(candidate),
  fetch: () => { fetchCalls += 1; throw new Error('must not fetch'); },
};
vm.createContext(context);
vm.runInContext(source, context);
const media = new context.window.LabelCapture.LocalLabelMedia(input, canvas);
assert.equal(await media.sanitizeSelected(), true);
assert.equal(input.value, '', 'original input must be cleared immediately');
assert.equal(canvas.width, 2048);
assert.equal(canvas.height, 1024);
assert.equal(canvas.hidden, false);
assert.equal(media.sanitizedBlob.marker, 'sanitized-only');
assert.equal(String(media.sanitizedBlob).includes('EXIF-GPS-ORIGINAL'), false);
assert.equal(fetchCalls, 0);
assert.equal(closed, 1);
media.clear('LOGOUT');
assert.equal(media.sanitizedBlob, null);
assert.equal(canvas.hidden, true);
assert.equal(canvas.width, 1);
assert.equal(canvas.height, 1);
assert.ok(clears.length >= 1);

input.files = [{ type: 'image/heic', size: 100 }];
input.value = 'bad';
await assert.rejects(() => media.sanitizeSelected());
assert.equal(input.value, '');
assert.equal(media.sanitizedBlob, null);
assert.equal(canvas.hidden, true);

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
const currentSelection = media.sanitizeSelected();
assert.equal(await currentSelection, true);
const currentBlob = media.sanitizedBlob;
rejectFirst(new Error('stale decode failed'));
const staleResult = await staleOutcome;
assert.equal(staleResult.value, false, 'stale decode failure must be ignored');
assert.equal(staleResult.error, undefined);
assert.equal(media.sanitizedBlob, currentBlob, 'stale failure must not clear the newer sanitized preview');
assert.equal(canvas.hidden, false);

let resolveCancelledReplacement;
createBitmap = async candidate => {
  assert.equal(candidate, firstFile);
  return new Promise(resolve => { resolveCancelledReplacement = resolve; });
};
input.files = [firstFile];
const pendingBeforeReplacementPicker = media.sanitizeSelected();
await Promise.resolve();
media.clear('RETAKE');
resolveCancelledReplacement({ width: 96, height: 48, close() { closed += 1; } });
assert.equal(await pendingBeforeReplacementPicker, false, 'opening then cancelling a replacement picker must keep the prior decode stale');
assert.equal(media.state.phase, 'idle');
assert.equal(media.sanitizedBlob, null);
assert.equal(canvas.hidden, true);
assert.equal(canvas.width, 1);
assert.equal(canvas.height, 1);

console.log('label media bounded re-encode and cleanup checks passed');
