import assert from 'node:assert/strict';
import fs from 'node:fs';

const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8');
const button = html.match(/<button[^>]*id="login-submit"[^>]*>/)?.[0] || '';
assert.ok(button, 'login submit must exist');
assert.doesNotMatch(button, /data-online-required/, 'login owner, not the generic connectivity guard, must classify offline-before-send');
console.log('login offline ownership: 2/2 contracts passed');
