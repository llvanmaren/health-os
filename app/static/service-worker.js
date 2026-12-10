const CACHE_NAME = 'personal-health-os-v165';
const UI_PATCH = 'offline-today-1';
const APP_SHELL = [
  '/',
  '/static/styles.css?v=165&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5',
  '/static/theme.js?v=165&sha256=d4b1ebda4b6fb3531e5540193ef0cb62f4e7e061bca1229628a42f4d9f3db027',
  '/static/label-capture.js?v=165',
  '/static/meal-photo.js?v=165',
  '/static/four-week-training-proposal.js?v=165',
  '/static/vision-review.js?v=165',
  '/static/shared-primitives.js?v=165',
  '/static/app.js?v=165&sha256=fdf9223d6e5432d53adf00ea200477fe02f5b8a4e1757842f61125c27cb40c59',
  '/static/manifest.webmanifest',
  '/static/icon.svg',
  '/static/scanner.js',
  '/static/vendor/zxing/zxing-0.21.3.min.js',
];
const APP_SHELL_KEYS = new Set(APP_SHELL);
// Content-addressed shell URLs only. A `sha256=` query that matches the bytes
// this worker precached cannot change meaning, so it is answered from the cache
// without touching the network. Every other shell URL — the document, the
// unhashed helpers, the icons, the decoder — keeps the network-first strategy it
// had, so an unhashed asset can still be replaced by a deployment and the
// offline cold start still falls back to the cache.
const HASHED_KEYS = new Set(APP_SHELL.filter(key => /[?&]sha256=[0-9a-f]{64}$/.test(key)));

self.addEventListener('install', event => {
  event.waitUntil(caches.open(CACHE_NAME).then(cache => cache.addAll(APP_SHELL)));
  self.skipWaiting();
});

self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys().then(keys => Promise.all(keys.filter(key => key !== CACHE_NAME).map(key => caches.delete(key))))
  );
  self.clients.claim();
});

self.addEventListener('fetch', event => {
  const request = event.request;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith('/api/')) return;
  const shellKey = url.pathname + url.search;
  if (!APP_SHELL_KEYS.has(shellKey)) return;
  if (HASHED_KEYS.has(shellKey)) {
    event.respondWith(caches.match(request).then(hit => hit || fetch(request)));
    return;
  }
  event.respondWith(fetch(request).catch(() => caches.match(request)));
});
