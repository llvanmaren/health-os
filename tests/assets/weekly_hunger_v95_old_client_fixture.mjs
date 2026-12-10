// Immutable exact v95 client fixture for the v95 -> v96 upgrade gate.
export const COMMIT = '1f86830498da305bc1355fe0565c604d105c32e4';
export const TREE = 'bd4bec015f8523876ac849c2ee17c76273bf1baa';
export const CACHE_NAME = 'personal-health-os-v95';
export const TARGET_VERSION = 96;
export const SERVICE_WORKER_SHA256 = 'b5419a6f13f07d90319c3a2664f23ffe243f257cd4ece15c98f4f537cd4dbf9c';
export const APP_SHELL = [
  '/',
  '/static/styles.css?v=95',
  '/static/label-capture.js?v=95',
  '/static/meal-photo.js?v=95',
  '/static/four-week-training-proposal.js?v=95',
  '/static/vision-review.js?v=95',
  '/static/shared-primitives.js?v=95',
  '/static/app.js?v=95',
  '/static/manifest.webmanifest',
  '/static/icon.svg',
  '/static/scanner.js',
  '/static/vendor/zxing/zxing-0.21.3.min.js',
];
export const SHELL_SHA256 = {
  '/': 'ecba3c92c76e78388cd3108a9927511f3d795845910b6e4d1a0d78b2ff4cbeab',
  '/static/styles.css?v=95': '177e2f07523d2eda82eab87e1a2b5b0e5e22dac999bfffcbf9bc241c1c31f72b',
  '/static/label-capture.js?v=95': 'd1c424e0d66d3144e982653ed0e817636d6121a2628dd0d123a0f9983fac8c26',
  '/static/meal-photo.js?v=95': '6e474fab7dd3112a5157e4a6362564fc7f7c91a69b09731cb80f78c0036a0b4b',
  '/static/four-week-training-proposal.js?v=95': '5a9a5dd24dc72febbe2043256bdae751f317d09122210d9dcc9b8c3a95fd0a13',
  '/static/vision-review.js?v=95': 'd60de5b8be2ad6fc92295a25022b761f147bae9ef5b3149092a331db47df806d',
  '/static/shared-primitives.js?v=95': '88e419c6640f7445cd16d4d45181cdf51ec630c15f14b36e878c0fce226c0639',
  '/static/app.js?v=95': '3d5af0ab66d8fae6ff684223145c068db92db3e77b649bc0f07a975ee2dfc7d3',
  '/static/manifest.webmanifest': '1d41853ba45fda3477dd12a5fb82e5072571ce89557e896be591d270d10827e0',
  '/static/icon.svg': 'bc2de00928036620de11038ee48a492c58ef0f4ef0006a6409ed2a9240758618',
  '/static/scanner.js': 'c20136b6bb5c65bd54795ee076fab277b56d018ca1cd6e86f2b74281f0c50ae2',
  '/static/vendor/zxing/zxing-0.21.3.min.js': 'd7cc8f69dd70bdcf3ac00c9ae572bf2acb9f4132ba379c72df842e4db918652d',
};
