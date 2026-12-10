// Executable DOM harness for the shipped recommendation follow-through block
// (issue #29, PWA v59). Runs the real block from app/static/index.html against
// stub elements that parse innerHTML and support querySelector/querySelectorAll,
// addEventListener, click(), disabled, hidden, dataset, value, and textContent.
//
// Every check executes shipped code. There are no substring tests of the source.
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const block = html
  .split('// >>> RECOMMENDATION_FOLLOWTHROUGH', 2)[1]
  .split('// <<< RECOMMENDATION_FOLLOWTHROUGH', 1)[0];

// ---------- Minimal DOM stub ----------

function parseChildren(htmlStr) {
  const elements = [];
  const re = /<(button|textarea|div|p|strong|h3)(\s[^>]*)?>/gi;
  let m;
  while ((m = re.exec(htmlStr)) !== null) {
    const tagName = m[1].toLowerCase();
    const attrsStr = m[2] || '';
    const attrs = {};
    const attrRe = /([\w-]+)(?:="([^"]*)")?/g;
    let am;
    while ((am = attrRe.exec(attrsStr)) !== null) {
      attrs[am[1]] = am[2] !== undefined ? am[2] : '';
    }
    const dataset = {};
    for (const [k, v] of Object.entries(attrs)) {
      if (k.startsWith('data-')) {
        const prop = k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
        dataset[prop] = v;
      }
    }
    elements.push({
      tagName,
      _attrs: attrs,
      _classes: (attrs.class || '').split(/\s+/).filter(Boolean),
      dataset,
      id: attrs.id || '',
      disabled: false,
      hidden: Object.prototype.hasOwnProperty.call(attrs, 'hidden'),
      value: '',
      textContent: '',
      _listeners: {},
      addEventListener(ev, fn) { (this._listeners[ev] = this._listeners[ev] || []).push(fn); },
      click() { (this._listeners.click || []).forEach(fn => fn({ type: 'click', target: this })); },
      focus() {},
      getAttribute(name) { return this._attrs[name]; },
      setAttribute(name, value) { this._attrs[name] = String(value); },
    });
  }
  return elements;
}

function matches(el, sel) {
  if (sel.startsWith('.')) return el._classes.includes(sel.slice(1));
  if (sel.startsWith('#')) return el.id === sel.slice(1);
  if (sel.startsWith('[')) {
    const inner = sel.slice(1, -1);
    const eq = inner.indexOf('=');
    if (eq === -1) return Object.prototype.hasOwnProperty.call(el._attrs, inner);
    const name = inner.slice(0, eq);
    const want = inner.slice(eq + 1).replace(/^["']|["']$/g, '');
    return el._attrs[name] === want;
  }
  return el.tagName === sel;
}

function container(id) {
  const el = {
    id,
    _children: [],
    textContent: '',
    hidden: false,
    get innerHTML() { return this._html || ''; },
    set innerHTML(value) {
      this._html = value;
      this._children = parseChildren(value);
    },
    querySelector(sel) { return this._children.find(c => matches(c, sel)) || null; },
    querySelectorAll(sel) {
      const found = this._children.filter(c => matches(c, sel));
      found.forEach = Array.prototype.forEach.bind(found);
      return found;
    },
  };
  el.innerHTML = '';
  return el;
}

const els = {
  '#recommendation-followthrough': container('recommendation-followthrough'),
  '#recommendation-followthrough-status': container('recommendation-followthrough-status'),
};

const card = els['#recommendation-followthrough'];
const status = els['#recommendation-followthrough-status'];

let pending = [];

const context = {
  console, Date, Math, Object, Array, String, JSON, Promise, setTimeout, clearTimeout, URL,
  logoutPending: false,
  authViewGeneration: 0,
  followthroughRequestId: 0,
  weeklyReloads: 0,
  loadWeeklyRecommendation: async () => { context.weeklyReloads += 1; },
  localDateYmd: () => '2090-07-22',
  $: selector => els[selector] || null,
  escapeHtml: value => String(value ?? '').replace(/[&<>"']/g, c => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  )),
  api: (path, options) => new Promise((resolve, reject) =>
    pending.push({ path, options, resolve, reject })
  ),
  encodeURIComponent,
};
vm.createContext(context);
vm.runInContext(block, context);

// ---------- Fixtures ----------

const WINDOW = {
  start: '2090-07-08', end: '2090-07-14', calendar_days: 7, evaluable_on: '2090-07-15',
};

function payload(over = {}) {
  return {
    recommendation_revision_id: 12,
    as_of_date: WINDOW.start,
    outcome_window: WINDOW,
    observed: {
      window_state: 'evaluable',
      completeness: 'complete',
      observed_sessions: 2,
      observed_session_ids: [4, 7],
      comparison: 'below_target',
      target_sessions_per_week: 4,
      summary: 'Between 2090-07-08 and 2090-07-14, 2 sessions were logged.',
    },
    decision_applicability: {
      state: 'actionable', decision: 'accept', decision_revision_id: 31, reason_code: null,
    },
    followthrough: null,
    concurrency_head_followthrough_revision_id: null,
    provenance: { summary: 'observation only' },
    ...over,
  };
}

async function load(over = {}) {
  pending = [];
  context.followthroughRequestId = 0;
  context.weeklyReloads = 0;
  const promise = context.loadRecommendationFollowthrough(12, context.authViewGeneration);
  pending.shift().resolve(payload(over));
  await promise;
}

let passed = 0;
async function check(name, fn) {
  await fn();
  console.log(`ok - ${name}`);
  passed += 1;
}

// ---------- Checks ----------

await check('a pending window states its dates and offers no way to record', async () => {
  await load({
    observed: {
      ...payload().observed,
      window_state: 'pending', completeness: 'partial', comparison: 'unknown',
      summary: 'The 7-day observation window runs 2090-07-08 to 2090-07-14.',
    },
  });
  assert.match(card.innerHTML, /2090-07-08/);
  assert.match(card.innerHTML, /2090-07-14/);
  assert.match(card.innerHTML, /2090-07-15/, 'names the date it becomes recordable');
  assert.equal(card.querySelectorAll('[data-followthrough-choice]').length, 0);
  assert.equal(card.querySelector('.followthrough-submit'), null);
});

await check('a read issues exactly one GET and never a mutating request', async () => {
  pending = [];
  const promise = context.loadRecommendationFollowthrough(12, context.authViewGeneration);
  assert.equal(pending.length, 1);
  assert.equal(pending[0].options, undefined, 'no options means it can only be a GET');
  assert.match(pending[0].path, /\/followthrough\?date=2090-07-22$/);
  pending.shift().resolve(payload());
  await promise;
});

for (const [reason, fragment] of [
  ['no_decision_recorded', /Record a decision/i],
  ['decision_under_discussion', /discussion/i],
  ['decision_rejected', /not recorded as unfollowed/i],
  ['decision_unreadable', /could not be read/i],
]) {
  await check(`an inapplicable decision (${reason}) explains itself and offers no control`, async () => {
    await load({
      decision_applicability: {
        state: 'inapplicable', decision: null, decision_revision_id: null, reason_code: reason,
      },
    });
    assert.match(card.innerHTML, fragment);
    assert.equal(card.querySelectorAll('[data-followthrough-choice]').length, 0);
  });
}

await check('an unrecognized future reason code degrades safely', async () => {
  await load({
    decision_applicability: {
      state: 'inapplicable', decision: null, decision_revision_id: null,
      reason_code: 'constructor',
    },
  });
  assert.match(card.innerHTML, /not available for this recommendation yet/i);
  assert.equal(card.querySelectorAll('[data-followthrough-choice]').length, 0);
});

await check('an evaluable window offers exactly the four controlled answers', async () => {
  await load();
  const choices = card.querySelectorAll('[data-followthrough-choice]');
  assert.deepEqual(
    choices.map(c => c.dataset.followthroughChoice),
    ['followed', 'partially_followed', 'not_followed', 'unknown']
  );
});

await check('no answer is preselected from what the logs show', async () => {
  await load();
  const choices = card.querySelectorAll('[data-followthrough-choice]');
  assert.ok(choices.every(c => c.getAttribute('aria-pressed') === 'false'));
});

await check('choosing an answer records no request and presses only that answer', async () => {
  await load();
  pending = [];
  const choices = card.querySelectorAll('[data-followthrough-choice]');
  choices[1].click();
  assert.equal(pending.length, 0, 'choosing must not mutate anything');
  assert.equal(choices[1].getAttribute('aria-pressed'), 'true');
  assert.ok(choices.filter((_, i) => i !== 1).every(c => c.getAttribute('aria-pressed') === 'false'));
});

await check('submitting without choosing asks rather than guessing', async () => {
  await load();
  pending = [];
  card.querySelector('.followthrough-submit').click();
  assert.equal(pending.length, 0);
  assert.match(status.textContent, /Choose what you did/i);
  assert.equal(card.querySelector('.followthrough-confirm').hidden, true);
});

await check('the submit button only arms an explicit confirmation, it never posts', async () => {
  await load();
  card.querySelectorAll('[data-followthrough-choice]')[0].click();
  pending = [];
  card.querySelector('.followthrough-submit').click();
  assert.equal(pending.length, 0, 'no request before the explicit confirm');
  const confirm = card.querySelector('.followthrough-confirm');
  assert.equal(confirm.hidden, false);
  const text = card.querySelector('.followthrough-confirm-text').textContent;
  assert.match(text, /Followed it/);
  assert.match(text, /2090-07-08/);
  assert.match(text, /2090-07-14/);
});

await check('cancelling the confirmation posts nothing', async () => {
  await load();
  card.querySelectorAll('[data-followthrough-choice]')[0].click();
  card.querySelector('.followthrough-submit').click();
  pending = [];
  card.querySelector('.followthrough-confirm-cancel').click();
  assert.equal(pending.length, 0);
  assert.equal(card.querySelector('.followthrough-confirm').hidden, true);
});

await check('confirming posts the chosen answer, both heads, and the local date', async () => {
  await load();
  card.querySelectorAll('[data-followthrough-choice]')[2].click();
  card.querySelector('.followthrough-note').value = '  Travelled midweek.  ';
  card.querySelector('.followthrough-submit').click();
  pending = [];
  card.querySelector('.followthrough-confirm-yes').click();
  await Promise.resolve();

  assert.equal(pending.length, 1);
  const sent = JSON.parse(pending[0].options.body);
  assert.equal(pending[0].options.method, 'POST');
  assert.equal(sent.reported_status, 'not_followed');
  assert.equal(sent.note, 'Travelled midweek.', 'trimmed and bounded');
  assert.equal(sent.expected_decision_revision_id, 31);
  assert.equal(sent.expected_followthrough_revision_id, null);
  assert.equal(sent.date, '2090-07-22');
  assert.ok(/^ft-/.test(sent.request_id), 'carries an idempotency key');
});

await check('controls lock while the confirmation is in flight', async () => {
  await load();
  card.querySelectorAll('[data-followthrough-choice]')[0].click();
  card.querySelector('.followthrough-submit').click();
  pending = [];
  card.querySelector('.followthrough-confirm-yes').click();
  await Promise.resolve();
  assert.ok(card.querySelectorAll('[data-followthrough-choice]').every(c => c.disabled));
  assert.equal(card.querySelector('.followthrough-submit').disabled, true);
  assert.equal(card.querySelector('.followthrough-note').disabled, true);
});

await check('a 409 keeps the draft and re-anchors only when the decision is unchanged', async () => {
  await load();
  card.querySelectorAll('[data-followthrough-choice]')[1].click();
  card.querySelector('.followthrough-note').value = 'Two of four.';
  card.querySelector('.followthrough-submit').click();
  pending = [];
  card.querySelector('.followthrough-confirm-yes').click();
  await Promise.resolve();

  const post = pending.shift();
  const originalKey = JSON.parse(post.options.body).request_id;
  const err = new Error('conflict');
  err.status = 409;
  post.reject(err);
  await new Promise(r => setTimeout(r, 0));

  assert.equal(card.querySelector('.followthrough-note').value, 'Two of four.');
  assert.equal(
    card.querySelectorAll('[data-followthrough-choice]')[1].getAttribute('aria-pressed'), 'true'
  );
  assert.ok(card.querySelectorAll('[data-followthrough-choice]').every(c => c.disabled));

  // The decision is unchanged; only the follow-through head may move.
  assert.equal(pending.length, 1);
  assert.equal(pending[0].options, undefined, 'the refresh is a GET');
  pending.shift().resolve(payload({
    concurrency_head_followthrough_revision_id: 99,
  }));
  await new Promise(r => setTimeout(r, 0));
  assert.match(status.textContent, /still here/i);
  assert.ok(card.querySelectorAll('[data-followthrough-choice]').every(c => !c.disabled));

  pending = [];
  card.querySelector('.followthrough-submit').click();
  card.querySelector('.followthrough-confirm-yes').click();
  await Promise.resolve();
  const retried = JSON.parse(pending[0].options.body);
  assert.equal(retried.expected_followthrough_revision_id, 99);
  assert.equal(retried.expected_decision_revision_id, 31);
  assert.equal(retried.request_id, originalKey, 'an ambiguous retry reuses its idempotency key');
});

await check('an ambiguous network failure reuses the same request key for unchanged intent', async () => {
  await load();
  card.querySelectorAll('[data-followthrough-choice]')[0].click();
  card.querySelector('.followthrough-note').value = 'Same intent.';
  card.querySelector('.followthrough-submit').click();
  pending = [];
  card.querySelector('.followthrough-confirm-yes').click();
  await Promise.resolve();
  const first = pending.shift();
  const firstKey = JSON.parse(first.options.body).request_id;
  const err = new Error('response lost');
  err.status = 0;
  first.reject(err);
  await new Promise(r => setTimeout(r, 0));

  card.querySelector('.followthrough-submit').click();
  card.querySelector('.followthrough-confirm-yes').click();
  await Promise.resolve();
  const secondKey = JSON.parse(pending[0].options.body).request_id;
  assert.equal(secondKey, firstKey);
});

await check('a moved decision cannot silently inherit the preserved answer', async () => {
  await load();
  card.querySelectorAll('[data-followthrough-choice]')[1].click();
  card.querySelector('.followthrough-note').value = 'Keep this draft.';
  card.querySelector('.followthrough-submit').click();
  pending = [];
  card.querySelector('.followthrough-confirm-yes').click();
  await Promise.resolve();
  const post = pending.shift();
  const err = new Error('conflict');
  err.status = 409;
  post.reject(err);
  await new Promise(r => setTimeout(r, 0));

  pending.shift().resolve(payload({
    concurrency_head_followthrough_revision_id: 99,
    decision_applicability: {
      state: 'actionable', decision: 'modify', decision_revision_id: 44, reason_code: null,
    },
  }));
  await new Promise(r => setTimeout(r, 0));

  assert.match(status.textContent, /decision changed/i);
  assert.equal(context.weeklyReloads, 1, 'the visible recommendation is reloaded for review');
  assert.ok(card.querySelectorAll('[data-followthrough-choice]').every(c => c.disabled));
  assert.equal(card.querySelector('.followthrough-note').value, 'Keep this draft.');
  assert.equal(pending.length, 0, 'no POST is silently rebound to decision 44');
});

await check('a non-conflict failure reports itself without wiping the answer', async () => {
  await load();
  card.querySelectorAll('[data-followthrough-choice]')[0].click();
  card.querySelector('.followthrough-submit').click();
  pending = [];
  card.querySelector('.followthrough-confirm-yes').click();
  await Promise.resolve();
  const err = new Error('offline');
  err.status = 0;
  pending.shift().reject(err);
  await new Promise(r => setTimeout(r, 0));
  assert.match(status.textContent, /Could not record follow-through/i);
  assert.equal(
    card.querySelectorAll('[data-followthrough-choice]')[0].getAttribute('aria-pressed'), 'true'
  );
});

await check('an already-recorded answer is shown and correction is offered', async () => {
  await load({
    followthrough: {
      followthrough_revision_id: 5,
      reported_status: 'partially_followed',
      note: 'Two of four.',
      decision_revision_id: 31,
    },
    concurrency_head_followthrough_revision_id: 5,
  });
  assert.match(card.innerHTML, /Partly followed it/);
  assert.match(card.innerHTML, /Two of four\./);
  assert.match(card.innerHTML, /Record correction/);
  // The prior answer is text, not a preselected control.
  assert.ok(
    card.querySelectorAll('[data-followthrough-choice]')
      .every(c => c.getAttribute('aria-pressed') === 'false')
  );
});

await check('an answer tied to an earlier decision is labeled as historical', async () => {
  await load({
    followthrough: {
      followthrough_revision_id: 5,
      reported_status: 'partially_followed',
      note: 'Before the plan changed.',
      decision_revision_id: 30,
    },
    concurrency_head_followthrough_revision_id: 5,
  });
  assert.match(card.innerHTML, /Earlier decision answer/i);
  assert.match(card.innerHTML, /decision changed after this answer/i);
  assert.ok(!card.innerHTML.includes('You recorded:'), 'historical input must not look current');
  assert.ok(
    card.querySelectorAll('[data-followthrough-choice]')
      .every(c => c.getAttribute('aria-pressed') === 'false')
  );
});

await check('a correction posts against the current follow-through head', async () => {
  await load({
    followthrough: { followthrough_revision_id: 5, reported_status: 'not_followed', note: '' },
    concurrency_head_followthrough_revision_id: 5,
  });
  card.querySelectorAll('[data-followthrough-choice]')[0].click();
  card.querySelector('.followthrough-submit').click();
  pending = [];
  card.querySelector('.followthrough-confirm-yes').click();
  await Promise.resolve();
  const sent = JSON.parse(pending[0].options.body);
  assert.equal(sent.expected_followthrough_revision_id, 5);
  assert.equal(sent.reported_status, 'followed');
});

await check('server text is escaped before it reaches the card', async () => {
  await load({
    observed: {
      ...payload().observed,
      summary: '<img src=x onerror="alert(1)">',
    },
  });
  assert.ok(!card.innerHTML.includes('<img src=x'), 'raw markup must not survive');
  assert.match(card.innerHTML, /&lt;img/);
});

await check('logout wipes the card and its status immediately', async () => {
  await load();
  assert.notEqual(card.innerHTML, '');
  context.clearRecommendationFollowthrough();
  assert.equal(card.innerHTML, '');
  assert.equal(status.textContent, '');
});

await check('a logout mid-request discards the response instead of rendering it', async () => {
  pending = [];
  context.followthroughRequestId = 0;
  const promise = context.loadRecommendationFollowthrough(12, context.authViewGeneration);
  context.logoutPending = true;
  pending.shift().resolve(payload());
  await promise;
  context.logoutPending = false;
  assert.equal(card.innerHTML, '', 'private content must not land after logout');
});

await check('a superseded response is discarded so the newest read wins', async () => {
  pending = [];
  context.followthroughRequestId = 0;
  const first = context.loadRecommendationFollowthrough(12, context.authViewGeneration);
  const second = context.loadRecommendationFollowthrough(12, context.authViewGeneration);
  // Resolve the newer request first, then the stale one.
  pending[1].resolve(payload({
    observed: { ...payload().observed, summary: 'NEWEST' },
  }));
  pending[0].resolve(payload({
    observed: { ...payload().observed, summary: 'STALE' },
  }));
  await Promise.all([first, second]);
  assert.match(card.innerHTML, /NEWEST/);
  assert.ok(!card.innerHTML.includes('STALE'));
});

await check('a response from a superseded auth generation is discarded', async () => {
  pending = [];
  context.followthroughRequestId = 0;
  const promise = context.loadRecommendationFollowthrough(12, context.authViewGeneration);
  context.authViewGeneration += 1;
  pending.shift().resolve(payload({
    observed: { ...payload().observed, summary: 'OTHER SESSION' },
  }));
  await promise;
  assert.ok(!card.innerHTML.includes('OTHER SESSION'));
  context.authViewGeneration -= 1;
});

await check('a refresh conceals stale private content until a matching success', async () => {
  await load();
  const prior = card.innerHTML;
  pending = [];
  const promise = context.loadRecommendationFollowthrough(12, context.authViewGeneration);
  assert.equal(card.hidden, true, 'the old window is not visibly current while pending');
  pending.shift().resolve(payload());
  await promise;
  assert.equal(card.hidden, false);
  assert.equal(card.innerHTML, prior);
});

await check('a failed read clears previous private content', async () => {
  await load();
  assert.notEqual(card.innerHTML, '');
  pending = [];
  const promise = context.loadRecommendationFollowthrough(12, context.authViewGeneration);
  pending.shift().reject(new Error('network down'));
  await promise;
  assert.equal(card.innerHTML, '', 'a stale window must not survive a failed refresh');
  assert.match(status.textContent, /Could not load follow-through/i);
});

console.log(`${passed} checks passed`);
