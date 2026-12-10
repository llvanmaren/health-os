import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const source = fs.readFileSync(new URL('../../app/static/label-capture.js', import.meta.url), 'utf8');
const context = { window: {}, console, Uint8Array, Set, Promise };
vm.createContext(context);
vm.runInContext(source, context);
const {
  reduceLabelCapture, LabelReviewSession, buildStructuredLabel, setReviewControlsSubmitting,
  labelEnergyHeading, labelPageLifecycleAction, shouldClearLabelMediaForReview, LatestRequestGuard,
  LabelPhotoSelectionGuard,
} = context.window.LabelCapture;

let state = { phase: 'idle', operationKey: null };
state = reduceLabelCapture(state, { type: 'PHOTO_SELECTED' });
assert.equal(state.phase, 'sanitizing');
state = reduceLabelCapture(state, { type: 'SANITIZE_SUCCEEDED' });
assert.equal(state.phase, 'local_preview');
state = reduceLabelCapture(state, { type: 'START_MANUAL_REVIEW', operationKey: 'label-one' });
assert.deepEqual({ phase: state.phase, key: state.operationKey }, { phase: 'reviewing', key: 'label-one' });

const session = new LabelReviewSession();
const firstToken = session.begin('label-one');
assert.equal(session.key, 'label-one');
assert.equal(session.requestAdd(), firstToken);
assert.equal(session.requestAdd(), null, 'double Add must be ignored while submitting');
assert.equal(session.fail(firstToken), true);
assert.equal(session.key, 'label-one', 'ambiguous failure must preserve the operation key');
assert.equal(session.requestAdd(), firstToken);
session.discard();
assert.equal(session.succeed(firstToken), false, 'stale completion after close/logout must be ignored');
const secondToken = session.begin('label-two');
assert.notEqual(secondToken, firstToken);
assert.equal(session.key, 'label-two');

const controls = [{ disabled: false }, { disabled: false }];
const modal = {
  classList: { value: false, toggle(_name, value) { this.value = value; } },
  querySelectorAll() { return controls; },
};
setReviewControlsSubmitting(modal, true);
assert.equal(modal.classList.value, true);
assert.deepEqual(controls.map(control => control.disabled), [true, true]);
setReviewControlsSubmitting(modal, false);
assert.equal(modal.classList.value, false);
assert.deepEqual(controls.map(control => control.disabled), [false, false], 'lifecycle cancellation must restore controls');
assert.equal(labelPageLifecycleAction(true, false), 'close_review');
assert.equal(labelPageLifecycleAction(true, true), 'clear_media');
assert.equal(labelEnergyHeading(true, 'per_serving', 'kj'), 'Energy kJ /serving');
assert.equal(labelEnergyHeading(false, 'per_serving', 'kj'), 'Calories /100g');
assert.equal(shouldClearLabelMediaForReview('local_preview', false, false), true);
assert.equal(shouldClearLabelMediaForReview('reviewing', true, false), true);
assert.equal(shouldClearLabelMediaForReview('idle', false, false), false);
assert.equal(shouldClearLabelMediaForReview('local_preview', false, true), false);

const barcodeGuard = new LatestRequestGuard();
const staleBarcode = barcodeGuard.begin();
barcodeGuard.invalidate();
assert.equal(barcodeGuard.isCurrent(staleBarcode), false, 'switching to Label must invalidate deferred barcode completion');
const currentBarcode = barcodeGuard.begin();
assert.equal(barcodeGuard.isCurrent(currentBarcode), true);

const pickerGuard = new LabelPhotoSelectionGuard();
const pickerOwner = pickerGuard.begin(12);
assert.equal(pickerGuard.isCurrent(pickerOwner, 12, true), true);
pickerGuard.invalidate();
assert.equal(pickerGuard.isCurrent(pickerOwner, 12, true), false, 'auth invalidation must reject a late native picker result');
const nextPickerOwner = pickerGuard.begin(13);
assert.equal(pickerGuard.isCurrent(nextPickerOwner, 12, true), false, 'auth generation mismatch must reject selection');
assert.equal(pickerGuard.isCurrent(nextPickerOwner, 13, false), false, 'hidden/non-label Finder must reject selection');

const structured = buildStructuredLabel({
  name: 'Swiss bar', brand: '', barcode: '', servingLabel: '1 bar', servingGrams: '40,0',
  basis: 'per_serving', energyUnit: 'kj', energy: "836,8", protein: '4,0', carbs: '24',
  fat: '8', fiber: '2', sugar: '12', saturatedFat: '3,2', sodium: '', salt: '0,2',
});
assert.equal(structured.valid, true);
assert.equal(structured.label.serving_quantity_g, '40,0');
assert.equal(structured.label.per_serving.energy_kj, '836,8');
assert.equal(structured.label.per_serving.salt_g, '0,2');
assert.equal(structured.label.per_serving.sodium_mg, undefined);
assert.equal(buildStructuredLabel({ ...structured.draft, fiber: '' }).valid, false);

console.log('label capture state/idempotency/Swiss transcription checks passed');
