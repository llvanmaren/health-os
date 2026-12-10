import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');

function extract(name) {
  const start = source.search(new RegExp(`function ${name}\\(`));
  assert.ok(start >= 0, `${name} must exist`);
  const brace = source.indexOf('{', start);
  let depth = 0;
  for (let i = brace; i < source.length; i += 1) {
    if (source[i] === '{') depth += 1;
    if (source[i] === '}' && --depth === 0) return source.slice(start, i + 1);
  }
  throw new Error(`unterminated ${name}`);
}

const context = vm.createContext({});
vm.runInContext(`${extract('loginOutcomeFor')}; this.loginOutcomeFor = loginOutcomeFor;`, context);

const cases = [
  [{ status: 401 }, "Username or password wasn’t accepted.", 'password', false],
  [{ status: 429 }, 'Too many sign-in attempts. Wait a few minutes, then try again.', 'submit', false],
  [{ code: 'OFFLINE_WRITE_BLOCKED' }, 'You’re offline. Sign-in wasn’t sent. Reconnect, then try again.', 'submit', false],
  [{ status: 503 }, 'Health OS can’t complete sign-in right now. Try again.', 'submit', true],
  [{}, 'Couldn’t confirm sign-in. Check your connection, then try again.', 'submit', true],
  [{ status: 422 }, 'Check your username and password, then try again.', 'username', false],
];
for (const [error, message, focus, reconcile] of cases) {
  const actual = JSON.parse(JSON.stringify(context.loginOutcomeFor(error)));
  assert.deepEqual(actual, { message, focus, reconcile });
}
console.log(`login outcomes: ${cases.length}/6 classifications passed`);
