import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const sourcePath = process.env.HEALTH_OS_APP_JS || new URL('../../app/static/app.js', import.meta.url);
const source = fs.readFileSync(sourcePath, 'utf8');

function extract(name) {
  const start = source.search(new RegExp(`(?:async )?function ${name}\\(`));
  assert.ok(start >= 0, `${name} must exist`);
  const brace = source.indexOf('{', start);
  let depth = 0;
  let quote = null;
  let escaped = false;
  for (let i = brace; i < source.length; i += 1) {
    const char = source[i];
    if (quote) {
      if (escaped) escaped = false;
      else if (char === '\\') escaped = true;
      else if (char === quote) quote = null;
      continue;
    }
    // Comments are skipped before quotes are considered: an apostrophe in a
    // prose comment ("the owner's day") is not a string delimiter, and treating
    // it as one used to swallow the rest of the function and break extraction.
    if (char === '/' && source[i + 1] === '/') {
      const newline = source.indexOf('\n', i);
      assert.ok(newline >= 0, `unterminated line comment in ${name}`);
      i = newline;
      continue;
    }
    if (char === '/' && source[i + 1] === '*') {
      const end = source.indexOf('*/', i + 2);
      assert.ok(end >= 0, `unterminated block comment in ${name}`);
      i = end + 1;
      continue;
    }
    if (char === "'" || char === '"' || char === '`') { quote = char; continue; }
    if (char === '{') depth += 1;
    if (char === '}' && --depth === 0) return source.slice(start, i + 1);
  }
  throw new Error(`unterminated ${name}`);
}

function element(value = '') {
  return {
    value, disabled: false, textContent: '', focusCount: 0, attributes: new Map(),
    focus() { this.focusCount += 1; },
    setAttribute(name, next) { this.attributes.set(name, String(next)); },
  };
}

const usernameInput = element('owner');
const passwordInput = element('secret');
const loginSubmit = element();
const loginError = element();
const loginProgress = element();
const loginForm = element();
const loginCard = {
  hidden: false,
  classList: { contains(name) { return name === 'hidden' ? loginCard.hidden : false; } },
};
const navigator = { onLine: true };
const apiCalls = [];
const fetchCalls = [];
let apiImpl = async () => { throw new Error('unconfigured api'); };
let fetchImpl = async () => { throw new Error('unconfigured fetch'); };
let loadStatusImpl = async () => true;
const context = vm.createContext({
  console, Promise, Error, Boolean, Number, JSON,
  usernameInput, passwordInput, loginSubmit, loginError, loginProgress, loginForm, loginCard, navigator,
  api: async (...args) => { apiCalls.push(args); return apiImpl(...args); },
  fetch: async (...args) => { fetchCalls.push(args); return fetchImpl(...args); },
  loadStatus: async (...args) => loadStatusImpl(...args),
});
vm.runInContext(`
  let loginAttemptSequence = 0;
  let loginAttempt = null;
  let loginReconciliationRequired = false;
  let csrfToken = null;
  ${extract('loginOutcomeFor')}
  ${extract('ownsLoginAttempt')}
  ${extract('syncLoginPending')}
  ${extract('invalidateLoginAttempt')}
  ${extract('finishLoginFailure')}
  ${extract('reconcileLoginSession')}
  ${extract('handleLoginSubmit')}
  this.submit = handleLoginSubmit;
  this.invalidate = invalidateLoginAttempt;
  this.state = () => ({ loginAttemptSequence, loginAttempt, loginReconciliationRequired, csrfToken });
  this.resetState = ({ reconciliation = false, csrf = null } = {}) => {
    loginAttemptSequence += 1;
    loginAttempt = null;
    loginReconciliationRequired = reconciliation;
    csrfToken = csrf;
  };
`, context);

const event = () => ({ prevented: 0, preventDefault() { this.prevented += 1; } });
const response = (status, body, json = async () => body) => ({ ok: status >= 200 && status < 300, status, json });
const defer = () => { let resolve; let reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return { promise, resolve, reject }; };
function reset({ reconciliation = false } = {}) {
  context.resetState({ reconciliation });
  navigator.onLine = true;
  usernameInput.value = 'owner';
  passwordInput.value = 'secret';
  for (const item of [usernameInput, passwordInput, loginSubmit]) { item.disabled = false; item.focusCount = 0; }
  loginError.textContent = '';
  loginProgress.textContent = '';
  loginCard.hidden = false;
  apiCalls.length = 0;
  fetchCalls.length = 0;
  apiImpl = async () => { throw new Error('unconfigured api'); };
  fetchImpl = async () => { throw new Error('unconfigured fetch'); };
  loadStatusImpl = async () => true;
}

let checks = 0;
const failureCases = [
  [{ status: 401 }, "Username or password wasn’t accepted.", 'password', true],
  [{ status: 429 }, 'Too many sign-in attempts. Wait a few minutes, then try again.', 'submit', false],
  [{ status: 503 }, 'Health OS can’t complete sign-in right now. Try again.', 'submit', false],
  [{}, 'Couldn’t confirm sign-in. Check your connection, then try again.', 'submit', false],
  [{ status: 422 }, 'Check your username and password, then try again.', 'username', false],
];
for (const [error, message, focused, passwordCleared] of failureCases) {
  reset();
  apiImpl = async () => { throw Object.assign(new Error('private server detail'), error); };
  await context.submit(event());
  assert.equal(loginError.textContent, message);
  assert.equal(usernameInput.value, 'owner', 'username must survive every ordinary login failure');
  assert.equal(passwordInput.value === '', passwordCleared, 'only confirmed 401 clears the password');
  assert.equal({ username: usernameInput, password: passwordInput, submit: loginSubmit }[focused].focusCount, 1);
  assert.equal(context.state().loginAttempt, null);
  assert.equal(usernameInput.disabled || passwordInput.disabled || loginSubmit.disabled, false);
  assert.equal(apiCalls.length, 1);
  checks += 1;
}

reset();
navigator.onLine = false;
await context.submit(event());
assert.equal(loginError.textContent, 'You’re offline. Sign-in wasn’t sent. Reconnect, then try again.');
assert.equal(apiCalls.length + fetchCalls.length, 0, 'offline-before-send must make no request');
assert.equal(passwordInput.value, 'secret');
checks += 1;

reset();
const firstPost = defer();
apiImpl = () => firstPost.promise;
const first = context.submit(event());
const duplicate = context.submit(event());
assert.equal(apiCalls.length, 1, 'rapid duplicate activation must own one POST');
assert.equal(usernameInput.disabled && passwordInput.disabled && loginSubmit.disabled, true);
assert.equal(loginForm.attributes.get('aria-busy'), 'true');
firstPost.reject(Object.assign(new Error('service'), { status: 503 }));
await Promise.all([first, duplicate]);
checks += 1;

reset();
apiImpl = async () => { throw new Error('transport'); };
await context.submit(event());
assert.equal(context.state().loginReconciliationRequired, true);
fetchImpl = async () => response(200, { authenticated: true, user: { username: 'owner' }, csrf_token: 'status-csrf' });
loadStatusImpl = async () => { loginCard.hidden = true; return true; };
await context.submit(event());
assert.equal(fetchCalls[0][0], '/api/auth/status');
assert.equal(apiCalls.length, 1, 'authenticated status reconciliation must avoid a duplicate login POST');
assert.equal(context.state().csrfToken, 'status-csrf');
assert.equal(passwordInput.value, '');
checks += 1;

reset();
apiImpl = async () => { throw Object.assign(new Error('service'), { status: 503 }); };
await context.submit(event());
fetchImpl = async () => response(503, { detail: 'do not expose' });
await context.submit(event());
assert.equal(fetchCalls.length, 1);
assert.equal(apiCalls.length, 1, 'service retry must check status and stop before another POST');
assert.equal(loginError.textContent, 'Health OS can’t complete sign-in right now. Try again.');
assert.equal(context.state().loginReconciliationRequired, true);
checks += 1;

reset({ reconciliation: true });
const order = [];
fetchImpl = async () => { order.push('status'); return response(401, {}); };
apiImpl = async () => { order.push('login'); return { user: { username: 'owner' }, csrf_token: 'post-csrf' }; };
loadStatusImpl = async () => { loginCard.hidden = true; return true; };
await context.submit(event());
assert.deepEqual(order, ['status', 'login']);
assert.equal(context.state().csrfToken, 'post-csrf');
checks += 1;

reset({ reconciliation: true });
navigator.onLine = false;
await context.submit(event());
assert.equal(context.state().loginReconciliationRequired, true, 'offline retry must retain status-first ownership');
navigator.onLine = true;
fetchImpl = async () => response(503, {});
await context.submit(event());
assert.equal(apiCalls.length, 0);
assert.equal(fetchCalls.length, 1);
checks += 1;

reset();
const stalePost = defer();
apiImpl = () => stalePost.promise;
const staleCall = context.submit(event());
context.invalidate();
usernameInput.value = 'new-user';
passwordInput.value = 'new-password';
const focusBefore = usernameInput.focusCount + passwordInput.focusCount + loginSubmit.focusCount;
stalePost.resolve({ user: { username: 'old-user' }, csrf_token: 'stale-csrf' });
await staleCall;
assert.equal(context.state().csrfToken, null, 'stale POST result must not install CSRF');
assert.equal(usernameInput.value, 'new-user');
assert.equal(passwordInput.value, 'new-password');
assert.equal(usernameInput.focusCount + passwordInput.focusCount + loginSubmit.focusCount, focusBefore, 'stale result must not move focus');
checks += 1;

reset({ reconciliation: true });
const staleJson = defer();
fetchImpl = async () => response(200, null, () => staleJson.promise);
const staleStatusCall = context.submit(event());
await Promise.resolve();
context.invalidate();
staleJson.resolve({ authenticated: true, user: { username: 'old-user' }, csrf_token: 'stale-status-csrf' });
await staleStatusCall;
assert.equal(context.state().csrfToken, null, 'stale status body must not install CSRF');
assert.equal(apiCalls.length, 0);
checks += 1;

reset();
const draft = { workout: '{"sets":[{"reps":8}]}', readiness: '{"sleep_quality":4}' };
const storageWrites = [];
context.localStorage = { ...draft, setItem: (...args) => storageWrites.push(args) };
apiImpl = async () => { throw Object.assign(new Error('bad credentials'), { status: 401 }); };
await context.submit(event());
assert.deepEqual({ workout: context.localStorage.workout, readiness: context.localStorage.readiness }, draft);
assert.deepEqual(storageWrites, [], 'login must never persist credentials or rewrite local drafts');
assert.equal(loginCard.hidden, false, 'ordinary login failure must leave the private app concealed');
assert.ok(apiCalls.every(([path]) => path === '/api/auth/login'), 'login failures must make no health mutation request');
checks += 1;

console.log(`login runtime: ${checks}/14 behavior cells passed`);
