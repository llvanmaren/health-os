// Immutable deployed-v94 Git object used only for v94 -> v95 acceptance.
// Never replace these identifiers or hashes when advancing the current shell.
import crypto from 'node:crypto';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';

export const TARGET_VERSION = 95;
export const COMMIT = '010771670e8d8bb27b2674aba79bcc80589a0c21';
export const TREE = '6be2e382fab8f09bd0f75daad245d408493d1ad9';
export const CACHE_NAME = 'personal-health-os-v94';
export const SERVICE_WORKER_SHA256 = '520929a2154067b6106a799c618fe17abebffea60ed982bbb86b3d41737f8620';
const repository = new URL('../..', import.meta.url);
export const SERVICE_WORKER_SOURCE = execFileSync(
  'git', ['show', `${COMMIT}:app/static/service-worker.js`],
  { cwd: repository, encoding: 'utf8' },
);
assert.equal(execFileSync('git', ['rev-parse', `${COMMIT}^{tree}`], { cwd: repository, encoding: 'utf8' }).trim(), TREE);
assert.equal(crypto.createHash('sha256').update(SERVICE_WORKER_SOURCE).digest('hex'), SERVICE_WORKER_SHA256);
export const APP_SHELL = [
  '/',
  '/static/styles.css?v=94',
  '/static/label-capture.js?v=94',
  '/static/meal-photo.js?v=94',
  '/static/four-week-training-proposal.js?v=94',
  '/static/vision-review.js?v=94',
  '/static/shared-primitives.js?v=94',
  '/static/app.js?v=94',
  '/static/manifest.webmanifest',
  '/static/icon.svg',
  '/static/scanner.js',
  '/static/vendor/zxing/zxing-0.21.3.min.js',
];
export const SHELL_SHA256 = Object.freeze({
  '/': '1a352f2b55393ce5d13bf1e95c3bd0c168621a7c60f986116179863f5eb38bd5',
  '/static/styles.css?v=94': 'a0de8de8b172772aece68ba7adc0bc4ba2b09ef6471a1a9d497109dfb0811b43',
  '/static/label-capture.js?v=94': 'd1c424e0d66d3144e982653ed0e817636d6121a2628dd0d123a0f9983fac8c26',
  '/static/meal-photo.js?v=94': '6e474fab7dd3112a5157e4a6362564fc7f7c91a69b09731cb80f78c0036a0b4b',
  '/static/four-week-training-proposal.js?v=94': '5a9a5dd24dc72febbe2043256bdae751f317d09122210d9dcc9b8c3a95fd0a13',
  '/static/vision-review.js?v=94': 'd60de5b8be2ad6fc92295a25022b761f147bae9ef5b3149092a331db47df806d',
  '/static/shared-primitives.js?v=94': '88e419c6640f7445cd16d4d45181cdf51ec630c15f14b36e878c0fce226c0639',
  '/static/app.js?v=94': 'd6424724857ca2f293b32950de0318871010a2334d2244ce52f3f7dd79c6056f',
  '/static/manifest.webmanifest': '1d41853ba45fda3477dd12a5fb82e5072571ce89557e896be591d270d10827e0',
  '/static/icon.svg': 'bc2de00928036620de11038ee48a492c58ef0f4ef0006a6409ed2a9240758618',
  '/static/scanner.js': 'c20136b6bb5c65bd54795ee076fab277b56d018ca1cd6e86f2b74281f0c50ae2',
  '/static/vendor/zxing/zxing-0.21.3.min.js': 'd7cc8f69dd70bdcf3ac00c9ae572bf2acb9f4132ba379c72df842e4db918652d',
});
