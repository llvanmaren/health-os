(() => {
  'use strict';

  // Plate-photo capture (issue #25), provider-neutral and analysis-off.
  //
  // This is intentionally NOT built on LabelCapture. Label media owns a
  // review/submit lifecycle that ends in a reviewed Add; a plate photo has no
  // Add path at all in this release, so it owns a strictly smaller machine and
  // its own guards. Sharing one object would make it possible for a meal-photo
  // change to move label media into a submitting phase it must never reach.
  //
  // Nothing here uploads, persists, hashes, names, or reads the original bytes:
  // the file is decoded, drawn once at bounded size, re-encoded, and the input
  // is cleared. Only the re-encoded canvas survives, and only until the finder
  // session ends.

  const MAX_SOURCE_BYTES = 12 * 1024 * 1024;
  const MAX_DECODED_PIXELS = 24 * 1024 * 1024;
  // Smaller than the label ceiling: a plate photo is a visual reminder of what
  // is on the plate, not something small print must stay legible in, so the
  // preview stays cheap to hold in memory on a phone.
  const MAX_EDGE = 1280;
  const PREVIEW_QUALITY = 0.8;
  const ALLOWED_TYPES = new Set(['image/jpeg', 'image/png', 'image/webp']);

  const CLEARING_EVENTS = ['DISCARD', 'LOGOUT', 'PAGEHIDE', 'FINDER_CLOSED', 'MODE_LEFT'];

  const FALLBACK_ANALYSIS = {
    headline: 'Photo analysis is off.',
    detail: 'The photo stays on this device. Log each item you can see using search below.',
  };
  const UNSUPPORTED_ANALYSIS = {
    headline: 'Photo analysis is off in this version.',
    detail: 'This version of Health OS cannot send a photo anywhere. Update Health OS before using photo analysis.',
  };

  function reduceMealPhotoCapture(state, event) {
    const type = event && event.type;
    if (CLEARING_EVENTS.includes(type)) return { phase: 'idle' };
    if (type === 'PHOTO_SELECTED') return { phase: 'sanitizing' };
    if (type === 'SANITIZE_SUCCEEDED') return { phase: 'local_preview' };
    if (type === 'SANITIZE_FAILED') return { phase: 'error' };
    if (type === 'RETAKE') return { phase: 'idle' };
    return state;
  }

  // The client never asserts its own claim about what the server does with a
  // photo; it quotes the capabilities endpoint. Anything other than an explicit
  // disabled verdict fails closed to copy this client can honour.
  function describeMealPhotoAnalysis(capabilities) {
    const source = capabilities && typeof capabilities === 'object' ? capabilities : null;
    const declaredOff = !source || source.state !== 'enabled' || source.analysis !== 'enabled';
    if (!declaredOff) return { analysisOff: false, ...UNSUPPORTED_ANALYSIS };
    const text = field => (typeof source[field] === 'string' && source[field].trim() ? source[field].trim() : null);
    return {
      analysisOff: true,
      headline: (source && text('headline')) || FALLBACK_ANALYSIS.headline,
      detail: (source && text('detail')) || FALLBACK_ANALYSIS.detail,
    };
  }

  // Leaving the search panel ends the plate-reference session: the photo is
  // only meaningful next to the search results it is being logged through.
  function shouldClearMealPhotoForMode(phase, enteringSearch) {
    return !enteringSearch && phase !== 'idle';
  }

  class MealPhotoSelectionGuard {
    constructor() {
      this.generation = 0;
      this.owner = null;
    }
    begin(authGeneration) {
      this.generation += 1;
      this.owner = { generation: this.generation, authGeneration };
      return this.owner;
    }
    invalidate() {
      this.generation += 1;
      this.owner = null;
    }
    isCurrent(owner, authGeneration, captureActive) {
      return !!owner && captureActive && owner === this.owner
        && owner.generation === this.generation && owner.authGeneration === authGeneration;
    }
  }

  class LocalMealPhoto {
    constructor(input, canvas) {
      this.input = input;
      this.canvas = canvas;
      this.sanitizedBlob = null;
      this.state = { phase: 'idle' };
      this.generation = 0;
    }

    transition(event) {
      this.state = reduceMealPhotoCapture(this.state, event);
      return this.state;
    }

    clear(eventType = 'DISCARD') {
      this.generation += 1;
      this.sanitizedBlob = null;
      if (this.input) this.input.value = '';
      if (this.canvas) {
        const context = this.canvas.getContext('2d');
        context && context.clearRect(0, 0, this.canvas.width, this.canvas.height);
        this.canvas.width = 1;
        this.canvas.height = 1;
        this.canvas.hidden = true;
      }
      this.transition({ type: eventType });
    }

    async sanitizeSelected() {
      let file = this.input && this.input.files && this.input.files[0];
      this.clear('RETAKE');
      if (this.input) this.input.value = '';
      this.transition({ type: 'PHOTO_SELECTED' });
      if (!file || !ALLOWED_TYPES.has(file.type) || file.size < 1 || file.size > MAX_SOURCE_BYTES) {
        file = null;
        this.clear('DISCARD');
        throw new Error('Choose a JPEG, PNG, or WebP photo no larger than 12 MB.');
      }
      const owner = ++this.generation;
      let bitmap;
      try {
        bitmap = await createImageBitmap(file, { imageOrientation: 'from-image' });
        file = null;
        if (owner !== this.generation) { bitmap.close(); return false; }
        const pixels = bitmap.width * bitmap.height;
        if (!bitmap.width || !bitmap.height || pixels > MAX_DECODED_PIXELS) throw new Error('Photo dimensions are too large.');
        const scale = Math.min(1, MAX_EDGE / Math.max(bitmap.width, bitmap.height));
        this.canvas.width = Math.max(1, Math.round(bitmap.width * scale));
        this.canvas.height = Math.max(1, Math.round(bitmap.height * scale));
        const context = this.canvas.getContext('2d', { alpha: false });
        context.drawImage(bitmap, 0, 0, this.canvas.width, this.canvas.height);
        bitmap.close();
        bitmap = null;
        const sanitizedBlob = await new Promise((resolve, reject) => {
          this.canvas.toBlob(blob => blob ? resolve(blob) : reject(new Error('Photo cleanup failed.')), 'image/jpeg', PREVIEW_QUALITY);
        });
        if (owner !== this.generation) return false;
        this.sanitizedBlob = sanitizedBlob;
        this.canvas.hidden = false;
        this.transition({ type: 'SANITIZE_SUCCEEDED' });
        return true;
      } catch (error) {
        if (bitmap && typeof bitmap.close === 'function') bitmap.close();
        if (owner !== this.generation) return false;
        this.clear('DISCARD');
        throw error;
      }
    }
  }

  window.MealPhoto = {
    LocalMealPhoto,
    MealPhotoSelectionGuard,
    reduceMealPhotoCapture,
    describeMealPhotoAnalysis,
    shouldClearMealPhotoForMode,
    MAX_SOURCE_BYTES,
    MAX_DECODED_PIXELS,
    MAX_EDGE,
  };
})();
