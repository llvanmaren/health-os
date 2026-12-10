(() => {
  'use strict';

  const MAX_SOURCE_BYTES = 12 * 1024 * 1024;
  const MAX_DECODED_PIXELS = 24 * 1024 * 1024;
  const MAX_EDGE = 2048;
  const ALLOWED_TYPES = new Set(['image/jpeg', 'image/png', 'image/webp']);

  function reduceLabelCapture(state, event) {
    const type = event && event.type;
    if (['DISCARD', 'LOGOUT', 'PAGEHIDE'].includes(type)) return { phase: 'idle', operationKey: null };
    if (type === 'PHOTO_SELECTED') return { phase: 'sanitizing', operationKey: null };
    if (type === 'SANITIZE_SUCCEEDED') return { phase: 'local_preview', operationKey: null };
    if (type === 'SANITIZE_FAILED') return { phase: 'error', operationKey: null };
    if (type === 'START_MANUAL_REVIEW') return { phase: 'reviewing', operationKey: event.operationKey };
    if (type === 'ADD_REQUESTED' && state.phase === 'reviewing') return { ...state, phase: 'submitting' };
    if (type === 'ADD_FAILED' && state.phase === 'submitting') return { ...state, phase: 'reviewing' };
    if (type === 'ADD_SUCCEEDED' && state.phase === 'submitting') return { phase: 'added', operationKey: null };
    if (type === 'RETAKE') return { phase: 'idle', operationKey: null };
    return state;
  }

  function parseLocaleNumber(value) {
    if (value === null || value === undefined || value === '') return null;
    if (typeof value === 'boolean') return null;
    let text = String(value).trim().replace(/[\u00a0\u202f '\u2019]/g, '');
    if (!text) return null;
    if (text.includes(',') && text.includes('.')) {
      if (text.lastIndexOf(',') > text.lastIndexOf('.')) text = text.replace(/\./g, '').replace(',', '.');
      else text = text.replace(/,/g, '');
    } else text = text.replace(',', '.');
    if (!/^(?:\d+(?:\.\d*)?|\.\d+)$/.test(text)) return null;
    const number = Number(text);
    return Number.isFinite(number) && number >= 0 ? number : null;
  }

  function buildStructuredLabel(draft) {
    const basis = draft.basis === 'per_serving' ? 'per_serving' : 'per_100g';
    const energyUnit = draft.energyUnit === 'kj' ? 'kj' : 'kcal';
    const required = ['energy', 'protein', 'carbs', 'fat', 'fiber', 'sugar', 'saturatedFat'];
    const parsed = Object.fromEntries(required.map(field => [field, parseLocaleNumber(draft[field])]));
    const sodium = parseLocaleNumber(draft.sodium);
    const salt = parseLocaleNumber(draft.salt);
    const servingGrams = parseLocaleNumber(draft.servingGrams);
    const complete = required.every(field => parsed[field] !== null) && (sodium !== null || salt !== null);
    const valid = complete && (basis !== 'per_serving' || (servingGrams !== null && servingGrams > 0));
    const column = {
      [`energy_${energyUnit}`]: draft.energy,
      protein_g: draft.protein,
      carbs_g: draft.carbs,
      fat_g: draft.fat,
      fiber_g: draft.fiber,
      sugar_g: draft.sugar,
      saturated_fat_g: draft.saturatedFat,
    };
    if (sodium !== null) column.sodium_mg = draft.sodium;
    if (salt !== null) column.salt_g = draft.salt;
    return {
      valid,
      reason: complete ? (valid ? '' : 'Serving grams are required for per-serving values.') : 'Unknown — required before Add.',
      draft: { ...draft },
      label: {
        name: String(draft.name || '').trim(),
        brand: String(draft.brand || '').trim(),
        barcode: String(draft.barcode || '').trim(),
        serving_label: String(draft.servingLabel || '').trim(),
        serving_quantity_g: draft.servingGrams || null,
        [basis]: column,
      },
    };
  }

  function setReviewControlsSubmitting(container, submitting) {
    container.classList.toggle('is-submitting', submitting);
    container.querySelectorAll('input, select, textarea, button').forEach(control => {
      control.disabled = submitting;
    });
  }

  function labelEnergyHeading(fromLabel, basis, unit) {
    if (!fromLabel) return 'Calories /100g';
    return `${unit === 'kj' ? 'Energy kJ' : 'Calories kcal'} /${basis === 'per_serving' ? 'serving' : '100g'}`;
  }

  function labelPageLifecycleAction(fromLabel, reviewHidden) {
    return fromLabel && !reviewHidden ? 'close_review' : 'clear_media';
  }

  function shouldClearLabelMediaForReview(mediaPhase, currentFromLabel, enteringLabel) {
    return !enteringLabel && (currentFromLabel || mediaPhase !== 'idle');
  }

  class LatestRequestGuard {
    constructor() { this.generation = 0; }
    begin() { this.generation += 1; return this.generation; }
    invalidate() { this.generation += 1; }
    isCurrent(owner) { return owner === this.generation; }
  }

  class LabelPhotoSelectionGuard {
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
    isCurrent(owner, authGeneration, finderActive) {
      return !!owner && finderActive && owner === this.owner
        && owner.generation === this.generation && owner.authGeneration === authGeneration;
    }
  }

  class LabelReviewSession {
    constructor() { this.generation = 0; this.phase = 'idle'; this.key = null; }
    begin(key) { this.generation += 1; this.phase = 'reviewing'; this.key = key; return this.generation; }
    requestAdd() { if (this.phase !== 'reviewing') return null; this.phase = 'submitting'; return this.generation; }
    fail(token) { if (token !== this.generation || this.phase !== 'submitting') return false; this.phase = 'reviewing'; return true; }
    succeed(token) { if (token !== this.generation || this.phase !== 'submitting') return false; this.phase = 'added'; this.key = null; return true; }
    discard() { this.generation += 1; this.phase = 'idle'; this.key = null; }
  }

  class LocalLabelMedia {
    constructor(input, canvas) {
      this.input = input;
      this.canvas = canvas;
      this.sanitizedBlob = null;
      this.state = { phase: 'idle', operationKey: null };
      this.generation = 0;
    }

    transition(event) {
      this.state = reduceLabelCapture(this.state, event);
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
          this.canvas.toBlob(blob => blob ? resolve(blob) : reject(new Error('Photo cleanup failed.')), 'image/jpeg', 0.86);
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

  window.LabelCapture = {
    LocalLabelMedia,
    LabelReviewSession,
    reduceLabelCapture,
    parseLocaleNumber,
    buildStructuredLabel,
    setReviewControlsSubmitting,
    labelEnergyHeading,
    labelPageLifecycleAction,
    shouldClearLabelMediaForReview,
    LatestRequestGuard,
    LabelPhotoSelectionGuard,
    MAX_SOURCE_BYTES,
    MAX_DECODED_PIXELS,
  };
})();
