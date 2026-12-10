// Immutable deployed-v93 Git object used only for v93 -> v94 acceptance.
// Never replace these identifiers or hashes when advancing the current shell.
import crypto from 'node:crypto';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';

export const TARGET_VERSION = 94;
export const COMMIT = 'b81f5d1817898bbdc08c0de93f699bb80f19568c';
export const TREE = 'a4b75a1824183455a4095fb3a0903bd9e1f87aea';
export const CACHE_NAME = 'personal-health-os-v93';
export const SERVICE_WORKER_SHA256 = '78a3a3a04f167db0d7abd61433b842d1bf2fb296ebafa8fd4c47b5f337dce1d3';
const repository = new URL('../..', import.meta.url);
export const SERVICE_WORKER_SOURCE = execFileSync(
  'git', ['show', `${COMMIT}:app/static/service-worker.js`],
  { cwd: repository, encoding: 'utf8' },
);
assert.equal(execFileSync('git', ['rev-parse', `${COMMIT}^{tree}`], { cwd: repository, encoding: 'utf8' }).trim(), TREE);
assert.equal(crypto.createHash('sha256').update(SERVICE_WORKER_SOURCE).digest('hex'), SERVICE_WORKER_SHA256);
export const APP_SHELL = [
  '/',
  '/static/styles.css?v=93',
  '/static/label-capture.js?v=93',
  '/static/meal-photo.js?v=93',
  '/static/four-week-training-proposal.js?v=93',
  '/static/vision-review.js?v=93',
  '/static/shared-primitives.js?v=93',
  '/static/app.js?v=93',
  '/static/manifest.webmanifest',
  '/static/icon.svg',
  '/static/scanner.js',
  '/static/vendor/zxing/zxing-0.21.3.min.js',
];
export const SHELL_SHA256 = Object.freeze({
  '/': 'd9851744febd45c52bb6f8cdd7d5b543bb07b9febd5e5daefce48b806b0b52c3',
  '/static/styles.css?v=93': 'fbf49dcc5498ad9f2602ee47b1a05d3ca31361b97c64cf7866f83ae4ca231bef',
  '/static/label-capture.js?v=93': 'd1c424e0d66d3144e982653ed0e817636d6121a2628dd0d123a0f9983fac8c26',
  '/static/meal-photo.js?v=93': '6e474fab7dd3112a5157e4a6362564fc7f7c91a69b09731cb80f78c0036a0b4b',
  '/static/four-week-training-proposal.js?v=93': '5a9a5dd24dc72febbe2043256bdae751f317d09122210d9dcc9b8c3a95fd0a13',
  '/static/vision-review.js?v=93': 'd60de5b8be2ad6fc92295a25022b761f147bae9ef5b3149092a331db47df806d',
  '/static/shared-primitives.js?v=93': '88e419c6640f7445cd16d4d45181cdf51ec630c15f14b36e878c0fce226c0639',
  '/static/app.js?v=93': '7e655c551a5f3cf37070b49fcea85e85c797439902ea77a50422dd4c657fe885',
  '/static/manifest.webmanifest': '1d41853ba45fda3477dd12a5fb82e5072571ce89557e896be591d270d10827e0',
  '/static/icon.svg': 'bc2de00928036620de11038ee48a492c58ef0f4ef0006a6409ed2a9240758618',
  '/static/scanner.js': 'c20136b6bb5c65bd54795ee076fab277b56d018ca1cd6e86f2b74281f0c50ae2',
  '/static/vendor/zxing/zxing-0.21.3.min.js': 'd7cc8f69dd70bdcf3ac00c9ae572bf2acb9f4132ba379c72df842e4db918652d',
});
