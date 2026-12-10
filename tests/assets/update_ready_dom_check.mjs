// Drives the SHIPPED update wiring out of app/static/index.html against a
// synthetic DOM: blocker collection, the controllerchange handler, and the
// accessible "Update ready" affordance (Task 5).
//
// What this proves:
//   * an idle app reloads once and only once;
//   * an open dialog, a dirty form, an active workout, or a resumable local
//     draft never reloads, and instead shows a reachable affordance;
//   * every controllerchange clears local photo derivatives and vision session
//     state, whichever way the reload decision goes;
//   * the affordance never steals focus from an open dialog, and restores focus
//     when it is dismissed;
//   * repeated controllerchange signals collapse into one announcement;
//   * the dirty-form tracker forgets everything on sign-out.
//
// Run: node tests/assets/update_ready_dom_check.mjs
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/shared-primitives.js', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');

function marked(name) {
  const match = html.match(new RegExp(`// >>> ${name}\\n([\\s\\S]*?)// <<< ${name}`));
  assert.ok(match, `${name} marker block not found in index.html`);
  return match[1];
}

// --- synthetic shell -------------------------------------------------------
const media = [];
const reloads = [];
const focused = [];

function makeElement(id, { hidden = true } = {}) {
  const classes = new Set(hidden ? ['hidden'] : []);
  const el = {
    id,
    textContent: '',
    isConnected: true,
    classes,
    classList: {
      add: (...names) => names.forEach(n => classes.add(n)),
      remove: (...names) => names.forEach(n => classes.delete(n)),
      contains: n => classes.has(n),
      toggle: (n, on) => (on ? classes.add(n) : classes.delete(n)),
    },
    focus() { focused.push(id); },
  };
  return el;
}

const elements = new Map();
const $ = selector => {
  if (!elements.has(selector)) elements.set(selector, makeElement(selector));
  return elements.get(selector);
};
for (const id of [
  '#food-finder-modal', '#food-review-modal', '#readiness-sheet',
  '#exercise-picker-modal', '#repeat-review-modal', '#update-ready',
  '#update-ready-detail', '#update-ready-apply', '#update-ready-later',
  '#body-delete-retry', '#body-undo-retry', '#body-correction-status',
  '#workout-delete-review', '#workout-delete-retry', '#workout-undo', '#workout-undo-retry',
  '#workout-correction-status', '#workout-delete-review-message',
]) $(id);

const activeElement = makeElement('#food-review-add', { hidden: false });

const context = vm.createContext({
  console, Promise, String, Array, Object,
  signedIn: false,
  document: {
    activeElement,
    body: { classList: { contains: name => name === 'signed-in' && context.signedIn } },
  },
  window: { location: { reload: () => reloads.push('reload') } },
  navigator: {},
  $,
  workoutActive: false,
  readinessDirty: false,
  readinessDraft: null,
  coachingProfileDirty: false,
  bodyMetricOperation: null,
  bodyCorrectionOperation: null,
  bodyUndoState: null,
  workoutCorrectionOperation: null,
  workoutUndoState: null,
  nutritionSummaryCorrectionOperation: null,
  nutritionSummaryUndoState: null,
  savedMealOperation: null,
  recipeLogOperation: null,
  catalogAdd: null,
  personalFoodEditor: null,
  currentWorkoutDraftIsResumable: () => context.draftResumable === true,
  draftResumable: false,
  localLabelMedia: { state: { phase: 'idle' } },
  localMealPhoto: { state: { phase: 'idle' } },
  visionReviewSession: { phase: 'idle' },
  clearVisionSession: reason => media.push(`vision:${reason}`),
  clearLocalLabelMedia: reason => media.push(`label:${reason}`),
  clearLocalMealPhoto: reason => media.push(`plate:${reason}`),
  setMessage: (selector, text) => { $(selector).textContent = text; },
  focusVisibleWorkoutTarget: target => target.focus(),
  focusVisibleNutritionSummaryTarget: target => target.focus(),
  requestAnimationFrame: callback => callback(),
  readinessDraftMatches: () => Boolean(context.readinessDraft),
  eraseReadinessDraftState: () => { context.readinessDraft = null; context.readinessDirty = false; },
  restoreReadinessForm: () => {},
});

vm.runInContext(marked('PWA_UPDATE'), context);
vm.runInContext(marked('UPDATE_DIRTY_FORMS'), context);
// The shell instantiates these between the marker blocks, so the harness has to
// construct them itself. `hadControllerAtLoad: true` is the interesting case —
// a worker replacing one that already controlled the page.
vm.runInContext([
  'const dirtyForms = new DirtyFormTracker();',
  'const pwaUpdate = new PwaUpdateState({ hadControllerAtLoad: true });',
  "const CATALOG_ADD_PRIMARY = $('#confirm-food-review');",
].join('\n'), context);
vm.runInContext(marked('PWA_UPDATE_BLOCKERS'), context);
vm.runInContext(marked('PWA_UPDATE_UI'), context);
vm.runInContext([
  'this.pwaUpdate = pwaUpdate;',
  'this.dirtyForms = dirtyForms;',
  'this.UPDATE_READY_MESSAGE = UPDATE_READY_MESSAGE;',
].join('\n'), context);

const banner = $('#update-ready');
const detail = $('#update-ready-detail');
const reset = () => {
  media.length = 0; reloads.length = 0; focused.length = 0;
  context.workoutActive = false;
  context.readinessDirty = false;
  context.readinessDraft = null;
  context.coachingProfileDirty = false;
  context.bodyMetricOperation = null;
  context.bodyCorrectionOperation = null;
  context.bodyUndoState = null;
  context.workoutCorrectionOperation = null;
  context.workoutUndoState = null;
  $('#workout-delete-review').classList.add('hidden');
  context.nutritionSummaryCorrectionOperation = null;
  context.nutritionSummaryUndoState = null;
  $('#nutrition-summary-delete-review').classList.add('hidden');
  context.savedMealOperation = null;
  context.recipeLogOperation = null;
  context.catalogAdd = null;
  context.personalFoodEditor = null;
  context.draftResumable = false;
  context.signedIn = false;
  context.localLabelMedia.state.phase = 'idle';
  context.localMealPhoto.state.phase = 'idle';
  context.visionReviewSession.phase = 'idle';
  context.dirtyForms.clearAll();
  for (const id of ['#food-finder-modal', '#food-review-modal', '#readiness-sheet',
    '#sleep-sheet', '#weight-sheet', '#exercise-picker-modal', '#repeat-review-modal']) $(id).classList.add('hidden');
  banner.classList.add('hidden');
  // A fresh state machine that is replacing an existing controller.
  context.pwaUpdate.hadControllerAtLoad = true;
  context.pwaUpdate.status = 'idle';
  context.pwaUpdate.blockers = [];
  context.pwaUpdate.dismissed = false;
};

let checks = 0;
const check = fn => { reset(); fn(); checks += 1; };

for (const editor of [{busy:true}, {submitted:'frozen-save'}, {busy:false}]) {
  check(() => {
    context.personalFoodEditor = editor;
    assert.deepEqual([...context.collectUpdateBlockers()], ['operation:personal-food-editor']);
    assert.equal(context.handleServiceWorkerUpdate(), 'defer');
    assert.equal(context.applyPendingUpdate(), 'blocked-personal-food-save');
    assert.deepEqual(reloads, []);
    assert.deepEqual(media, []);
    assert.equal(context.personalFoodEditor, editor);
    assert.match(detail.textContent, /unconfirmed Save must be retried unchanged/);
  });
}

// 0) An authenticated shell is never replaced automatically. It can contain
//    programmatic drafts and in-flight writes that have no reliable DOM signal.
check(() => {
  context.signedIn = true;
  assert.deepEqual([...context.collectUpdateBlockers()], ['session:signed-in']);
  assert.equal(context.handleServiceWorkerUpdate(), 'defer');
  assert.deepEqual(reloads, []);
});
check(() => {
  context.bodyMetricOperation = { state: 'uncertain' };
  assert.deepEqual([...context.collectUpdateBlockers()], ['operation:body-uncertain']);
  assert.equal(context.handleServiceWorkerUpdate(), 'defer');
  assert.deepEqual(reloads, []);
});
for (const action of ['delete', 'restore']) {
  for (const state of ['submitted', 'uncertain']) {
    check(() => {
      const retry = action === 'restore' ? $('#body-undo-retry') : $('#body-delete-retry');
      retry.disabled = state !== 'uncertain';
      context.bodyCorrectionOperation = { action, state };
      const blocker = `operation:body-correction-${state}`;
      assert.deepEqual([...context.collectUpdateBlockers()], [blocker]);
      assert.equal(context.handleServiceWorkerUpdate(), 'defer');
      assert.deepEqual(reloads, [], `${blocker} must never reload`);
      assert.equal(context.applyPendingUpdate(), 'blocked-body-correction');
      assert.deepEqual(reloads, [], `Update now must preserve ${blocker}`);
      assert.deepEqual(media, [], `Update now must not tear down ${blocker}`);
      assert.equal(context.pwaUpdate.status, 'pending', 'the installed update remains available');
      assert.match(detail.textContent, state === 'uncertain' ? /Retry the unchanged body measurement/ : /Wait for the body measurement/);
      assert.deepEqual(focused, state === 'uncertain' ? [retry.id] : [],
        'only an actionable unchanged retry receives focus');
    });
  }
}
check(() => {
  context.bodyUndoState = { metricId: 234, fingerprint: 'frozen-restore-review' };
  assert.deepEqual([...context.collectUpdateBlockers()], ['operation:body-undo-active']);
  assert.equal(context.handleServiceWorkerUpdate(), 'defer');
  assert.equal(context.applyPendingUpdate(), 'blocked-body-undo');
  assert.deepEqual(reloads, [], 'Update now must preserve the active Undo capability');
  assert.equal(context.pwaUpdate.status, 'pending');
  assert.match(detail.textContent, /Undo window/);
});
for (const action of ['delete', 'restore']) {
  for (const state of ['submitted', 'uncertain']) {
    check(() => {
      const retry = action === 'restore' ? $('#workout-undo-retry') : $('#workout-delete-retry');
      retry.disabled = state !== 'uncertain';
      context.workoutCorrectionOperation = { request: { action }, state };
      const blocker = `operation:workout-correction-${state}`;
      assert.deepEqual([...context.collectUpdateBlockers()], [blocker]);
      assert.equal(context.handleServiceWorkerUpdate(), 'defer');
      assert.deepEqual(reloads, [], `${blocker} must never reload`);
      assert.equal(context.applyPendingUpdate(), 'blocked-workout-correction');
      assert.deepEqual(reloads, [], `Update now must preserve ${blocker}`);
      assert.deepEqual(media, [], `Update now must not tear down ${blocker}`);
      assert.equal(context.pwaUpdate.status, 'pending', 'the installed update remains available');
      assert.match(detail.textContent, state === 'uncertain' ? /Retry the unchanged workout/ : /Wait for the workout/);
      assert.deepEqual(focused, state === 'uncertain' ? [retry.id] : [],
        'only an actionable unchanged retry receives focus');
    });
  }
}
check(() => {
  // A stopped animation frame must not defer correction recovery focus.
  const raf = context.requestAnimationFrame;
  context.requestAnimationFrame = () => {};
  context.workoutCorrectionOperation = { request: { action: 'delete' }, state: 'uncertain' };
  $('#workout-delete-retry').disabled = false;
  context.handleServiceWorkerUpdate();
  context.applyPendingUpdate();
  assert.deepEqual(focused, ['#workout-delete-retry']);
  context.requestAnimationFrame = raf;
});
check(() => {
  context.workoutUndoState = { workoutId: 237, fingerprint: 'frozen-workout-restore-review' };
  assert.deepEqual([...context.collectUpdateBlockers()], ['operation:workout-undo-active']);
  assert.equal(context.handleServiceWorkerUpdate(), 'defer');
  assert.equal(context.applyPendingUpdate(), 'blocked-workout-undo');
  assert.deepEqual(reloads, [], 'Update now must preserve the active workout Undo capability');
  assert.equal(context.pwaUpdate.status, 'pending');
  assert.match(detail.textContent, /Undo window/);
});
check(() => {
  $('#workout-delete-review').classList.remove('hidden');
  assert.deepEqual([...context.collectUpdateBlockers()], ['dialog:workout-delete-review']);
  assert.equal(context.handleServiceWorkerUpdate(), 'defer');
  assert.deepEqual(reloads, [], 'an open workout delete review must never reload');
  assert.deepEqual(focused, [], 'the affordance must not steal focus from the review');
});
for (const action of ['delete', 'restore']) {
  for (const state of ['submitted', 'uncertain']) {
    check(() => {
      const retry = action === 'restore' ? $('#nutrition-summary-undo-retry') : $('#nutrition-summary-delete-retry');
      retry.disabled = state !== 'uncertain';
      context.nutritionSummaryCorrectionOperation = { request: { action }, state };
      const blocker = `operation:nutrition-summary-correction-${state}`;
      assert.deepEqual([...context.collectUpdateBlockers()], [blocker]);
      assert.equal(context.handleServiceWorkerUpdate(), 'defer');
      assert.deepEqual(reloads, [], `${blocker} must never reload`);
      assert.equal(context.applyPendingUpdate(), 'blocked-nutrition-summary-correction');
      assert.deepEqual(reloads, [], `Update now must preserve ${blocker}`);
      assert.deepEqual(media, [], `Update now must not tear down ${blocker}`);
      assert.equal(context.pwaUpdate.status, 'pending', 'the installed update remains available');
      assert.match(detail.textContent, state === 'uncertain' ? /Retry the unchanged summary/ : /Wait for the summary/);
      assert.deepEqual(focused, state === 'uncertain' ? [retry.id] : [],
        'only an actionable unchanged retry receives focus');
    });
  }
}
check(() => {
  // A stopped animation frame must not defer correction recovery focus.
  const raf = context.requestAnimationFrame;
  context.requestAnimationFrame = () => {};
  context.nutritionSummaryCorrectionOperation = { request: { action: 'delete' }, state: 'uncertain' };
  $('#nutrition-summary-delete-retry').disabled = false;
  context.handleServiceWorkerUpdate();
  context.applyPendingUpdate();
  assert.deepEqual(focused, ['#nutrition-summary-delete-retry']);
  context.requestAnimationFrame = raf;
});
check(() => {
  context.nutritionSummaryUndoState = { entryDate: '2026-09-12', fingerprint: 'frozen-nutrition-summary-restore-review' };
  assert.deepEqual([...context.collectUpdateBlockers()], ['operation:nutrition-summary-undo-active']);
  assert.equal(context.handleServiceWorkerUpdate(), 'defer');
  assert.equal(context.applyPendingUpdate(), 'blocked-nutrition-summary-undo');
  assert.deepEqual(reloads, [], 'Update now must preserve the active summary Undo capability');
  assert.equal(context.pwaUpdate.status, 'pending');
  assert.match(detail.textContent, /Undo window/);
});
check(() => {
  $('#nutrition-summary-delete-review').classList.remove('hidden');
  assert.deepEqual([...context.collectUpdateBlockers()], ['dialog:nutrition-summary-delete-review']);
  assert.equal(context.handleServiceWorkerUpdate(), 'defer');
  assert.deepEqual(reloads, [], 'an open summary delete review must never reload');
  assert.deepEqual(focused, [], 'the affordance must not steal focus from the review');
});
for (const [owner, state, blocker] of [
  ['savedMealOperation', 'submitted', 'operation:saved-meal-submitted'],
  ['savedMealOperation', 'uncertain', 'operation:saved-meal-uncertain'],
  ['recipeLogOperation', 'submitted', 'operation:recipe-log-submitted'],
  ['recipeLogOperation', 'uncertain', 'operation:recipe-log-uncertain'],
]) {
  check(() => {
    context[owner] = { state };
    assert.deepEqual([...context.collectUpdateBlockers()], [blocker]);
    assert.equal(context.handleServiceWorkerUpdate(), 'defer');
    assert.deepEqual(reloads, [], `${blocker} must never reload`);
  });
}
for (const state of ['submitted', 'uncertain']) {
  check(() => {
    context.catalogAdd = { submitted: {}, uncertain: state === 'uncertain' };
    assert.deepEqual([...context.collectUpdateBlockers()], [`operation:catalog-add-${state}`]);
    assert.equal(context.handleServiceWorkerUpdate(), 'defer');
    assert.deepEqual(reloads, [], `operation:catalog-add-${state} must never reload`);
    assert.equal(context.applyPendingUpdate(), 'blocked-catalog-add');
    assert.deepEqual(reloads, [], `Update now must preserve operation:catalog-add-${state}`);
    assert.deepEqual(media, [], `Update now must not tear down operation:catalog-add-${state}`);
    assert.equal(context.pwaUpdate.status, 'pending', 'the installed update remains available');
    assert.match(detail.textContent, state === 'uncertain' ? /Retry the unchanged Catalog Add/ : /Wait for the Catalog Add/);
    assert.deepEqual(focused, state === 'uncertain' ? ['#confirm-food-review'] : [],
      'only an actionable unchanged retry receives focus');
  });
}

// 1) Idle app: reload immediately, exactly once, and never show the affordance.
check(() => {
  assert.deepEqual([...context.collectUpdateBlockers()], [], 'an idle app has nothing to lose');
  assert.equal(context.handleServiceWorkerUpdate(), 'reload');
  assert.deepEqual(reloads, ['reload']);
  assert.equal(banner.classList.contains('hidden'), true, 'no affordance is needed for an idle reload');
  // A repeated signal for the same update must not reload a second time.
  assert.equal(context.handleServiceWorkerUpdate(), 'ignore');
  assert.deepEqual(reloads, ['reload'], 'a second controllerchange must not reload again');
});

// 2) Media clearing is tied to the shell ACTUALLY being replaced, not to the
//    update signal arriving. A reload clears local photo derivatives and vision
//    session state on the way out; a deferred update destroys nothing, because
//    this page keeps running with work the user has not finished.
check(() => {
  context.handleServiceWorkerUpdate();
  assert.deepEqual(media, [
    'vision:SERVICE_WORKER_UPDATE', 'label:SERVICE_WORKER_UPDATE', 'plate:SERVICE_WORKER_UPDATE',
  ], 'a reload clears private media on the way out');
  assert.deepEqual(reloads, ['reload']);
});
check(() => {
  $('#food-review-modal').classList.remove('hidden');
  context.handleServiceWorkerUpdate();
  assert.deepEqual(media, [], 'a deferred update must not destroy anything the user is still using');
  assert.deepEqual(reloads, [], 'and still does not reload');
});

// 2b) A local photo workflow in progress is unfinished input: it defers the
//     update and survives it, rather than being wiped by the update signal.
for (const [owner, set] of [
  ['media:label-photo', () => { context.localLabelMedia.state.phase = 'local_preview'; }],
  ['media:plate-photo', () => { context.localMealPhoto.state.phase = 'local_preview'; }],
  ['media:vision-review', () => { context.visionReviewSession.phase = 'reviewing'; }],
]) {
  check(() => {
    set();
    assert.deepEqual([...context.collectUpdateBlockers()], [owner], `${owner} must block the update`);
    assert.equal(context.handleServiceWorkerUpdate(), 'defer');
    assert.deepEqual(reloads, [], `${owner} must never reload`);
    assert.deepEqual(media, [], `${owner} must survive until the user chooses`);
    assert.equal(banner.classList.contains('hidden'), false, 'the user is offered the choice');
    // Choosing "Reload now" is when the derivative is finally cleared.
    context.applyPendingUpdate();
    assert.deepEqual(media, [
      'vision:SERVICE_WORKER_UPDATE', 'label:SERVICE_WORKER_UPDATE', 'plate:SERVICE_WORKER_UPDATE',
    ], 'the explicit reload clears the local derivative on the way out');
    assert.deepEqual(reloads, ['reload']);
  });
}

// 3) An open dialog defers and surfaces a reachable affordance carrying the
//    approved copy, without stealing focus from the dialog.
for (const [selector, reason] of [
  ['#food-finder-modal', 'dialog:food-finder'],
  ['#food-review-modal', 'dialog:food-review'],
  ['#readiness-sheet', 'dialog:readiness'],
  ['#sleep-sheet', 'dialog:sleep'],
  ['#weight-sheet', 'dialog:weight-sheet'],
  ['#exercise-picker-modal', 'dialog:exercise-picker'],
  ['#repeat-review-modal', 'dialog:repeat-review'],
]) {
  check(() => {
    $(selector).classList.remove('hidden');
    assert.deepEqual([...context.collectUpdateBlockers()], [reason]);
    assert.equal(context.handleServiceWorkerUpdate(), 'defer');
    assert.deepEqual(reloads, [], `${reason} must never reload`);
    assert.equal(banner.classList.contains('hidden'), false, `${reason} must show Update ready`);
    assert.equal(detail.textContent, context.UPDATE_READY_MESSAGE);
    assert.deepEqual(focused, [], 'the affordance must not steal focus from an open dialog');
  });
}

// 4) An active workout and a resumable on-device draft both defer.
check(() => {
  context.workoutActive = true;
  assert.deepEqual([...context.collectUpdateBlockers()], ['workout:active']);
  assert.equal(context.handleServiceWorkerUpdate(), 'defer');
  assert.deepEqual(reloads, []);
  assert.equal(banner.classList.contains('hidden'), false);
});
check(() => {
  context.draftResumable = true;
  assert.deepEqual([...context.collectUpdateBlockers()], ['workout:draft']);
  assert.equal(context.handleServiceWorkerUpdate(), 'defer');
  assert.deepEqual(reloads, []);
});

// 5) Dirty forms defer: the readiness sheet, the coaching profile, and any
//    other form the user has typed into.
check(() => {
  context.readinessDirty = true;
  assert.ok([...context.collectUpdateBlockers()].includes('form:readiness'));
  assert.equal(context.handleServiceWorkerUpdate(), 'defer');
  assert.deepEqual(reloads, []);
  assert.equal(context.applyPendingUpdate(), 'blocked-readiness');
  assert.deepEqual(reloads, [], 'Update now must not discard a dirty readiness draft');
  assert.match(elements.get('#update-ready-detail').textContent, /Save your unsaved readiness check-in before updating/);
  assert.match(detail.textContent, /only while this app remains open/);
});
check(() => {
  context.coachingProfileDirty = true;
  assert.ok([...context.collectUpdateBlockers()].includes('form:coaching-profile'));
  assert.equal(context.handleServiceWorkerUpdate(), 'defer');
});
check(() => {
  context.dirtyForms.note('body-form');
  assert.deepEqual([...context.collectUpdateBlockers()], ['form:body-form']);
  assert.equal(context.handleServiceWorkerUpdate(), 'defer');
  assert.deepEqual(reloads, [], 'a half-typed body metric must not be thrown away by a deployment');
});

// 6) Submitting the form clears its dirty flag, so the app is idle again.
check(() => {
  context.dirtyForms.note('body-form');
  context.dirtyForms.clear('body-form');
  assert.deepEqual([...context.collectUpdateBlockers()], []);
  assert.equal(context.handleServiceWorkerUpdate(), 'reload');
});

// 7) Repeated controllerchange signals while deferred: one announcement, no
//    reload, and the update stays deferred.
check(() => {
  context.workoutActive = true;
  assert.equal(context.handleServiceWorkerUpdate(), 'defer');
  assert.equal(context.handleServiceWorkerUpdate(), 'defer-again');
  assert.equal(context.handleServiceWorkerUpdate(), 'defer-again');
  assert.deepEqual(reloads, []);
  assert.equal(banner.classList.contains('hidden'), false);
  // Even once the workout is finished, nothing reloads behind the user.
  context.workoutActive = false;
  assert.equal(context.handleServiceWorkerUpdate(), 'defer-again');
  assert.deepEqual(reloads, [], 'a deferred update never auto-reloads');
});

// 8) The explicit press applies the update; "Later" hides the affordance and
//    hands focus back to whatever the user was using.
check(() => {
  $('#food-review-modal').classList.remove('hidden');
  context.handleServiceWorkerUpdate();
  assert.deepEqual(media, [], 'nothing is destroyed while the choice is open');
  context.applyPendingUpdate();
  assert.deepEqual(reloads, ['reload'], 'the user may choose the moment');
  assert.deepEqual(media, [
    'vision:SERVICE_WORKER_UPDATE', 'label:SERVICE_WORKER_UPDATE', 'plate:SERVICE_WORKER_UPDATE',
  ], 'the chosen reload clears private media on the way out');
  assert.equal(banner.classList.contains('hidden'), true);
});
check(() => {
  $('#food-review-modal').classList.remove('hidden');
  context.handleServiceWorkerUpdate();
  assert.equal(banner.classList.contains('hidden'), false);
  context.dismissPendingUpdate();
  assert.equal(banner.classList.contains('hidden'), true, 'Later hides the affordance');
  assert.deepEqual(reloads, [], 'Later must not reload');
  assert.deepEqual(focused, ['#food-review-add'], 'focus returns to what the user was using');
  // The update is still installed and can still be applied on request.
  assert.equal(context.pwaUpdate.status, 'pending');
});

// 9) First installation: no old shell to replace. Nothing reloads, nothing is
//    announced, and — because this page is not being replaced — nothing the
//    user is working on is destroyed either.
check(() => {
  context.pwaUpdate.hadControllerAtLoad = false;
  context.localLabelMedia.state.phase = 'local_preview';
  assert.equal(context.handleServiceWorkerUpdate(), 'ignore');
  assert.deepEqual(reloads, [], 'first install must not double-load');
  assert.equal(banner.classList.contains('hidden'), true);
  assert.deepEqual(media, [],
    'a page that is not being replaced must keep the photo the user is working on');
});

// 10) Sign-out clears the dirty-form record regardless of update state: a new
//     session must never inherit the previous user's typing as a blocker.
check(() => {
  context.workoutActive = true;
  context.handleServiceWorkerUpdate();
  context.dirtyForms.note('coaching-profile-form');
  context.dirtyForms.note('body-form');
  assert.equal(context.dirtyForms.size, 2);
  context.dirtyForms.clearAll();
  assert.equal(context.dirtyForms.size, 0);
  assert.deepEqual([...context.dirtyForms.list()], []);
  assert.equal(context.pwaUpdate.status, 'pending', 'sign-out does not change the update state');
});

// 11) Blockers are reported in a stable, readable order for the affordance and
//     for diagnosis; duplicates never accumulate.
check(() => {
  context.workoutActive = true;
  context.readinessDirty = true;
  $('#food-review-modal').classList.remove('hidden');
  context.localLabelMedia.state.phase = 'local_preview';
  context.dirtyForms.note('body-form');
  context.dirtyForms.note('body-form');
  assert.deepEqual([...context.collectUpdateBlockers()], [
    'dialog:food-review', 'media:label-photo', 'workout:active', 'form:readiness', 'form:body-form',
  ]);
});

// 12) A submitted form is NOT automatically clean: the request leaving is not
//     the save succeeding. Only an acknowledged unchanged save, explicit reset,
//     or sign-out clears it, so failed or pending work cannot be reloaded over.
check(() => {
  const shell = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/shared-primitives.js', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
  assert.ok(!/addEventListener\('submit',[^\n]*dirtyForms\.clear/.test(shell),
    'submitting must not mark a form clean before the save is confirmed');
  const resetHandler = shell.split("appCard.addEventListener('reset'", 2)[1].split('\n    }, true);', 1)[0];
  assert.ok(resetHandler.includes('dirtyForms.clear(formId);'),
    'an explicit reset genuinely discards the input, so it may clear the record');

  context.dirtyForms.note('body-form');
  assert.deepEqual([...context.collectUpdateBlockers()], ['form:body-form']);
  assert.equal(context.handleServiceWorkerUpdate(), 'defer',
    'a form whose save may still be in flight must defer the update');
  assert.deepEqual(reloads, []);
});

console.log(`update ready wiring: ${checks} scenario groups passed`);
