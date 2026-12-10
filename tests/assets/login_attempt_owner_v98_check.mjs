import assert from 'node:assert/strict';
import fs from 'node:fs';

const app = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8');

assert.match(app, /let loginAttemptSequence = 0;/, 'login attempt owner must have a monotonic identity');
assert.match(app, /if \(loginAttempt\?\.pending\) return;/, 'a pending attempt must reject duplicate submit');
assert.match(app, /function ownsLoginAttempt\(attemptId\)/, 'async outcomes must prove ownership');
assert.match(app, /invalidateLoginAttempt\(\);[\s\S]*sessionExpiry\.invalidate\(\)/, 'expiry teardown must invalidate login outcomes first');
assert.match(app, /usernameInput\.disabled = pending;/, 'username must be disabled while pending');
assert.match(app, /passwordInput\.disabled = pending;/, 'password must be disabled while pending');
assert.match(app, /loginSubmit\.disabled = pending;/, 'submit must be disabled while pending');
assert.match(html, /id="login-progress"[^>]*role="status"[^>]*aria-live="polite"/, 'pending progress must be announced politely');
assert.match(html, /id="login-submit"/, 'submit needs an actionable focus target');
console.log('login owner: 9/9 static ownership and pending contracts passed');
