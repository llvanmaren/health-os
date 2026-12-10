// Shared frontend primitives (production-readiness Task 8, PWA v82).
//
// A classic deferred script loaded immediately before app.js. It owns the five
// cross-cutting primitives that every part of the client depends on, so they
// can be read, reviewed, and tested without opening the 7,000-line application
// script. It also exports the typed local error used by the request boundary.
//
// The seam stops deliberately at this boundary:
//
//   * mutable auth state (`csrfToken`), the login/logout teardown, the update
//     UI and its blocker survey, the modal DOM/inert behavior, and every domain
//     renderer stay in app.js;
//   * `createApiClient` receives the app's live auth state through an injected
//     accessor rather than caching it, so there is exactly one source of truth;
//   * this file touches no DOM, no storage, no network, and no global except
//     the single frozen namespace below.
//
// Everything here is behavior-identical to the inline implementations the owner
// accepted at PWA v81.
(function () {
  'use strict';

  // >>> SESSION_EXPIRY
  // One session-expiry decision for the whole client (issue: non-destructive
  // session expiry). Every API caller routes its 401 through this policy, so
  // an expired cookie can never leave the in-memory CSRF token alive, private
  // panels on screen, or the user stranded without an explanation.
  //
  // The session-transition endpoints are deliberately excluded. Sign-in and
  // change-password reject credentials with 401 while the current session is
  // still perfectly valid, and logout is already ending the session; judging
  // any of them against the session they are changing would be wrong.
  const SESSION_EXPIRED_MESSAGE = 'Your session ended for privacy, so Health OS signed you out. Sign in again to continue — everything you already saved is safe.';
  const SESSION_TRANSITION_PATHS = ['/api/auth/login', '/api/auth/logout', '/api/auth/change-password'];
  class SessionExpiryPolicy {
    constructor() {
      this.expired = false;
      // Monotonic session epoch. Requests stamp themselves with the epoch they
      // were issued under, so a private payload that resolves after an expiry
      // or a logout is dropped instead of rendered into a screen that has
      // already returned to login.
      this.epoch = 1;
    }
    static isSessionTransition(path) {
      const route = String(path || '').split('?')[0].split('#')[0];
      return SESSION_TRANSITION_PATHS.includes(route);
    }
    // True exactly once per session, for the first genuine private 401.
    shouldExpire(status, path) {
      if (status !== 401) return false;
      if (SessionExpiryPolicy.isSessionTransition(path)) return false;
      if (this.expired) return false;
      this.expired = true;
      this.epoch += 1;
      return true;
    }
    isExpired() { return this.expired; }
    // Stamp an outgoing request with the session it belongs to.
    mark() { return this.expired ? -1 : this.epoch; }
    isStale(token) { return this.expired || token !== this.epoch; }
    // An explicit logout ends the session without the expiry announcement.
    invalidate() { this.epoch += 1; }
    // A successful sign-in starts a new session; the next expiry must fire.
    restore() {
      if (!this.expired) return;
      this.expired = false;
      this.epoch += 1;
    }
  }
  // <<< SESSION_EXPIRY

  // >>> PWA_UPDATE
  // Explicit, non-destructive PWA update policy (issue: non-destructive PWA
  // upgrades). The previous shell reloaded the page the moment a new service
  // worker took control, which could discard an open review sheet, a
  // half-typed form, or an in-progress workout while a deployment landed.
  //
  // A newly installed shell is now a decision, not an event:
  //
  //   first install      -> ignore; there is no old shell to replace
  //   idle app           -> reload immediately; nothing is lost
  //   dialog/form/workout-> defer, and surface an "Update ready" affordance
  //   explicit press     -> reload, because the user chose the moment
  //
  // A deferred update never becomes an automatic reload behind the user's
  // back, and repeated controllerchange signals collapse into one pending
  // state so the affordance is announced exactly once.
  const UPDATE_READY_MESSAGE = 'A new version of Health OS is ready. Finish what you are doing, then reload — anything you have already saved stays saved.';
  class PwaUpdateState {
    constructor({ hadControllerAtLoad = false } = {}) {
      this.hadControllerAtLoad = !!hadControllerAtLoad;
      this.status = 'idle';   // 'idle' | 'pending' | 'applied'
      this.blockers = [];
      this.dismissed = false;
    }
    get updateVisible() { return this.status === 'pending' && !this.dismissed; }
    // `blockers` lists the reasons a reload right now would destroy work.
    noteUpdateReady(blockers = []) {
      if (this.status === 'applied') return 'ignore';
      if (!this.hadControllerAtLoad) return 'ignore';
      if (this.status === 'pending') return 'defer-again';
      if (blockers.length) {
        this.status = 'pending';
        this.blockers = [...blockers];
        return 'defer';
      }
      this.status = 'applied';
      return 'reload';
    }
    // The user pressed "Reload now". Explicit consent outranks any blocker.
    applyNow() {
      if (this.status !== 'pending') return 'ignore';
      this.status = 'applied';
      this.blockers = [];
      return 'reload';
    }
    // "Later" hides the affordance. The new shell stays installed and takes
    // effect on the next natural load; nothing is applied and nothing is lost.
    dismiss() {
      if (this.status !== 'pending' || this.dismissed) return 'ignore';
      this.dismissed = true;
      return 'dismissed';
    }
    // Signing out clears private state whatever the update state is. Update
    // bookkeeping is not private and must never gate that teardown.
    clearsPrivateStateOnSignOut() { return true; }
  }
  // <<< PWA_UPDATE

  // >>> UPDATE_DIRTY_FORMS
  // Remembers which forms the user has typed into but not yet submitted, so a
  // deployment cannot silently discard unsaved input. It stores form ids only
  // — never field values — and is emptied on sign-out.
  class DirtyFormTracker {
    constructor() { this.dirty = new Set(); this.revisions = new Map(); this.clock = 0; }
    note(formId) {
      if (!formId) return;
      const id = String(formId);
      this.revisions.set(id, ++this.clock);
      this.dirty.add(id);
    }
    revision(formId) { return this.revisions.get(String(formId)) || 0; }
    isDirty(formId) { return this.dirty.has(String(formId)); }
    clearIfUnchanged(formId, revision) {
      const id = String(formId || '');
      if (!id || this.revision(id) !== revision) return false;
      this.dirty.delete(id);
      return true;
    }
    clear(formId) {
      if (!formId) return;
      const id = String(formId);
      this.revisions.set(id, ++this.clock);
      this.dirty.delete(id);
    }
    clearAll() { this.clock += 1; this.dirty.clear(); this.revisions.clear(); }
    get size() { return this.dirty.size; }
    list() { return [...this.dirty].sort(); }
  }
  // <<< UPDATE_DIRTY_FORMS

  // >>> FOOD_CAPTURE_FOCUS_MANAGER
  class FoodCaptureFocusManager {
    constructor() {
      this.finderOpener = null;
      this.reviewOpener = null;
    }
    focusable(element) {
      return element && typeof element.focus === 'function' ? element : null;
    }
    openFinder(opener = null) {
      const target = this.focusable(opener);
      this.finderOpener = target;
      this.reviewOpener = target;
    }
    closeFinder() {
      const opener = this.finderOpener;
      this.finderOpener = null;
      this.reviewOpener = null;
      return opener;
    }
    transitionToReview(opener = null) {
      const target = this.focusable(opener) || this.reviewOpener || this.finderOpener;
      this.reviewOpener = target;
      this.finderOpener = null;
      return target;
    }
    closeReview() {
      const opener = this.reviewOpener;
      this.finderOpener = null;
      this.reviewOpener = null;
      return opener;
    }
  }
  // <<< FOOD_CAPTURE_FOCUS_MANAGER

  // >>> SHARED_API_CLIENT
  // The private-API request implementation. Behavior is byte-identical to the
  // inline v81 `api()`; only the collaborators changed from closed-over globals
  // to injected ones:
  //
  //   fetch            the transport (the app passes the window's own)
  //   sessionExpiry    the live SessionExpiryPolicy instance app.js owns
  //   getCsrfToken     reads app.js's mutable credential per request, so this
  //                    module never becomes a second source of truth
  //   onUnauthorized   hands every 401 back to app.js, which decides whether
  //                    it is a genuine expiry (the policy exempts sign-in,
  //                    sign-out, and change-password)
  class OfflineWriteError extends Error {
    constructor(method, path) {
      super('Offline. Nothing was sent. Reconnect, then retry.');
      this.name = 'OfflineWriteError';
      this.code = 'OFFLINE_WRITE_BLOCKED';
      this.offline = true;
      this.method = method;
      this.path = path;
    }
  }

  // >>> ERROR_DETAIL_TEXT
  // FastAPI answers a validation failure with `detail` as a *list* of pydantic
  // error objects, and a few routes answer with a single `{code, message}`
  // object. `new Error(detail)` stringifies either one as "[object Object]",
  // which is what the cardio form printed at the bottom of the sheet (visual
  // review s01 / code review N8). Every API error passes through the request
  // boundary below, so the shape is described here, once, and no caller has to
  // know it. A string `detail` is returned unchanged; anything undescribable
  // falls back to the caller's own message rather than inventing one.
  const DETAIL_LOCATION_PREFIXES = ['body', 'query', 'path', 'header', 'cookie'];
  function detailFieldName(loc) {
    if (!Array.isArray(loc)) return '';
    const named = loc.filter(part => typeof part === 'string' && !DETAIL_LOCATION_PREFIXES.includes(part));
    const last = named.length ? String(named[named.length - 1]).replace(/_/g, ' ').trim() : '';
    return last ? last.charAt(0).toUpperCase() + last.slice(1) : '';
  }
  function describeErrorDetail(detail, fallback = '') {
    if (detail == null) return fallback;
    if (typeof detail === 'string') return detail.trim() || fallback;
    if (typeof detail === 'number' || typeof detail === 'boolean') return String(detail);
    if (Array.isArray(detail)) {
      const described = [];
      for (const item of detail) {
        const text = describeErrorDetail(item, '');
        if (text && !described.includes(text)) described.push(text);
      }
      return described.length ? described.join(' ') : fallback;
    }
    if (typeof detail === 'object') {
      const message = typeof detail.msg === 'string' ? detail.msg
        : typeof detail.message === 'string' ? detail.message : '';
      if (!message.trim()) return fallback;
      const field = detailFieldName(detail.loc);
      const sentence = field ? `${field}: ${message.trim()}` : message.trim();
      return /[.!?…]$/.test(sentence) ? sentence : `${sentence}.`;
    }
    return fallback;
  }
  // <<< ERROR_DETAIL_TEXT

  function createApiClient({ fetch: fetchRequest, sessionExpiry, getCsrfToken, onUnauthorized, isOnline = () => true } = {}) {
    return async function apiRequest(path, options = {}) {
      const method = (options.method || 'GET').toUpperCase();
      if (!['GET', 'HEAD'].includes(method) && !isOnline()) {
        throw new OfflineWriteError(method, path);
      }
      const headers = { ...(options.headers || {}) };
      if (options.body && !headers['Content-Type']) headers['Content-Type'] = 'application/json';
      const csrfToken = getCsrfToken();
      if (csrfToken && ['POST', 'PUT', 'PATCH', 'DELETE'].includes((options.method || 'GET').toUpperCase())) headers['X-CSRF-Token'] = csrfToken;
      // Stamp the request with the session that issued it. Anything resolving
      // after an expiry or logout is dropped rather than handed to a renderer.
      const sessionToken = SessionExpiryPolicy.isSessionTransition(path) ? null : sessionExpiry.mark();
      const throwIfSessionChanged = status => {
        if (sessionToken === null || !sessionExpiry.isStale(sessionToken)) return;
        const stale = new Error('Signed out. Sign in again to continue.');
        stale.status = status;
        stale.staleSession = true;
        throw stale;
      };
      const response = await fetchRequest(path, { ...options, headers, credentials: 'same-origin' });
      if (response.status === 401) onUnauthorized(path);
      throwIfSessionChanged(response.status);
      if (!response.ok) {
        let detail = `Request failed: ${response.status}`;
        let errorPayload = null;
        try { errorPayload = await response.json(); } catch (_) {}
        throwIfSessionChanged(response.status);
        detail = describeErrorDetail(errorPayload && errorPayload.detail, detail);
        const error = new Error(detail);
        error.status = response.status;
        error.detail = errorPayload && errorPayload.detail;
        throw error;
      }
      const payload = await response.json();
      throwIfSessionChanged(response.status);
      return payload;
    };
  }
  // <<< SHARED_API_CLIENT

  // The one global this file publishes. Frozen so a later script cannot swap a
  // policy, a public message, or the request implementation out from under the
  // running app.
  window.HealthOSSharedPrimitives = Object.freeze({
    SESSION_EXPIRED_MESSAGE,
    SessionExpiryPolicy,
    UPDATE_READY_MESSAGE,
    PwaUpdateState,
    DirtyFormTracker,
    FoodCaptureFocusManager,
    createApiClient,
    OfflineWriteError,
    describeErrorDetail,
  });
}());
