(() => {
  'use strict';

  // Shared confirmed-photo vision flow (issue #143) for the nutrition-label and
  // plate-photo panels.
  //
  // Both panels send the same thing — the already-sanitized, bounded JPEG
  // derivative their own capture module produced — under the same rule: one
  // fresh explicit confirmation naming the active provider, for exactly one photo, for
  // exactly one request. That rule lives here once so the two panels cannot
  // drift apart, and so there is a single place to audit what may be sent.
  //
  // Nothing here starts a transmission on its own. Selection, capture,
  // replacement, mode entry, startup, retry, and background lifecycle all reach
  // this module only as *clearing* events.

  function providerName(id) {
    if (id === 'openai') return 'OpenAI';
    if (id === 'anthropic') return 'Claude (Anthropic)';
    return null;
  }

  function consentCopy(id, purpose, reservationCents) {
    const name = providerName(id);
    if (!name) return null;
    const label = purpose === 'label';
    const retention = id === 'openai'
      ? ' Health OS requests OpenAI not to store application state. OpenAI may still retain customer content in abuse-monitoring logs for up to 30 days.' : '';
    const reservation = Number.isInteger(reservationCents) && reservationCents > 0
      ? `This attempt reserves US$${(reservationCents / 100).toFixed(2)} from the monthly cap. ` : '';
    return {
      title: `Send this ${label ? 'label photo' : 'photo'} to ${name}?`,
      body: `This cleaned photo will be transmitted to ${name} once, ${label ? 'to read the nutrition table' : 'for this one analysis'}. The cleaned photo is not stored by Health OS; neither are the prompt or raw answer.${retention} ${reservation}${label ? 'Every value comes back into editable Review' : 'What comes back is a rough estimate you must review'} — nothing is added to your diary automatically.`,
      send: `Send to ${name}`,
      analyse: `${label ? 'Read' : 'Estimate'} with ${name}`,
    };
  }

  function labelProvenanceText(id) {
    const name = providerName(id);
    if (!name) return null;
    const retention = id === 'openai'
      ? ', and requested store:false for application state. OpenAI may retain abuse-monitoring content for up to 30 days.' : '.';
    return `Source: ${name} draft. A cleaned derivative was sent once to ${name}. Health OS did not store the photo, prompt, or raw answer${retention} Every value remains editable and must be reviewed before Add.`;
  }

  // Five independent generations, because they expire for different reasons:
  // media (replacement/discard), confirmation (per photo, single use), provider
  // request (in-flight response ownership), review (which draft is on screen),
  // and mutation (owned by the existing Add path, not by this module).

  function describeVisionGate(capabilities) {
    const source = capabilities && typeof capabilities === 'object' ? capabilities : null;
    const vision = source && source.vision && typeof source.vision === 'object' ? source.vision : null;
    const available = !!vision
      && vision.state === 'enabled'
      && vision.accepts_upload === true
      && providerName(vision.provider) !== null;
    return {
      available,
      provider: available ? providerName(vision.provider) : null,
      providerId: available ? vision.provider : null,
      reservationCents: available ? vision.reservation_cents : null,
      model: available && typeof vision.model === 'string' ? vision.model : null,
      reason: (vision && typeof vision.reason === 'string' && vision.reason) || 'not_enabled',
    };
  }

  function visionRequestKey() {
    const bytes = new Uint8Array(16);
    if (typeof crypto !== 'undefined' && crypto.getRandomValues) crypto.getRandomValues(bytes);
    let suffix = '';
    for (let index = 0; index < bytes.length; index += 1) {
      suffix += bytes[index].toString(16).padStart(2, '0');
    }
    // A key must be unique per attempt: a reused key is refused server-side
    // without retransmission, so a fresh one is minted for each confirmation.
    return `vision-${Date.now().toString(36)}-${suffix}`;
  }

  // Explicit per-photo confirmation. Requesting a confirmation is not
  // confirming it, and a confirmation authorises exactly one transmission of
  // exactly one media generation.
  class VisionConfirmation {
    constructor() {
      this.generation = 0;
      this.token = null;
    }
    request(mediaGeneration) {
      this.generation += 1;
      this.token = { generation: this.generation, mediaGeneration, confirmed: false };
      return this.token;
    }
    confirm(token) {
      if (!token || token !== this.token || token.confirmed) return null;
      token.confirmed = true;
      return token;
    }
    isCurrent(token, mediaGeneration) {
      return !!token && token === this.token && token.confirmed === true
        && token.generation === this.generation && token.mediaGeneration === mediaGeneration;
    }
    consume(token) {
      if (!token || !this.isCurrent(token, token.mediaGeneration)) return false;
      this.invalidate();
      return true;
    }
    invalidate() {
      this.generation += 1;
      this.token = null;
    }
  }

  // Owns one in-flight provider request. The owner is rechecked after the fetch
  // resolves *and* again after the body is parsed, so a slow response cannot
  // repopulate a review for media that has since been replaced or a session
  // that has since ended.
  class VisionRequestGuard {
    constructor() {
      this.generation = 0;
      this.owner = null;
      this.inFlight = false;
    }
    begin(mediaGeneration, authGeneration) {
      if (this.inFlight) return null;
      this.generation += 1;
      this.inFlight = true;
      this.owner = { generation: this.generation, mediaGeneration, authGeneration };
      return this.owner;
    }
    isCurrent(owner, mediaGeneration, authGeneration) {
      return !!owner && owner === this.owner && owner.generation === this.generation
        && owner.mediaGeneration === mediaGeneration && owner.authGeneration === authGeneration;
    }
    settle(owner) {
      if (owner === this.owner) this.inFlight = false;
    }
    invalidate() {
      this.generation += 1;
      this.owner = null;
      this.inFlight = false;
    }
  }

  // Owns which analysis result is on screen, separately from the mutation
  // generation of the existing Add path.
  class VisionReviewSession {
    constructor() {
      this.generation = 0;
      this.phase = 'idle';
    }
    open() {
      this.generation += 1;
      this.phase = 'reviewing';
      return this.generation;
    }
    isCurrent(token) {
      return token === this.generation && this.phase === 'reviewing';
    }
    discard() {
      this.generation += 1;
      this.phase = 'idle';
    }
  }

  const CLEARING_EVENTS = ['DISCARD', 'LOGOUT', 'PAGEHIDE', 'FINDER_CLOSED', 'MODE_LEFT', 'REPLACED'];

  function reduceVisionAnalysis(state, event) {
    const type = event && event.type;
    if (CLEARING_EVENTS.includes(type)) return { phase: 'idle' };
    const phase = state && state.phase;
    if (type === 'CONFIRM_REQUESTED' && (phase === 'idle' || phase === 'error')) return { phase: 'confirming' };
    if (type === 'CANCEL' && phase === 'confirming') return { phase: 'idle' };
    if (type === 'CONFIRMED' && phase === 'confirming') return { phase: 'sending' };
    if (type === 'ANALYSIS_SUCCEEDED' && phase === 'sending') return { phase: 'reviewing' };
    if (type === 'ANALYSIS_FAILED' && phase === 'sending') return { phase: 'error' };
    return { phase };
  }

  // Failure copy is a fixed table keyed by controlled server codes. Provider
  // text is never rendered, and an unrecognised code degrades to one safe
  // sentence rather than echoing whatever arrived.
  const ERROR_MESSAGES = {
    vision_disabled: 'Photo analysis is switched off on the server. Nothing was sent.',
    not_enabled: 'Photo analysis is switched off on the server. Nothing was sent.',
    kill_switch_engaged: 'Photo analysis is switched off on the server. Nothing was sent.',
    monthly_cap_reached: 'This month’s photo-analysis budget is used up. Nothing was sent. Log this one manually.',
    duplicate_request_key: 'That photo was already submitted once. Take or choose the photo again to analyse it.',
    request_too_large: 'That photo is too large to send. Take a new one.',
    unsupported_media_type: 'Only a cleaned JPEG can be sent. Take or choose the photo again.',
    image_too_large: 'That photo is too large to send. Take a new one.',
    image_too_small: 'That photo could not be read. Take a new one.',
    image_dimensions_too_large: 'That photo is too large to send. Take a new one.',
    malformed_image: 'That photo could not be read. Take a new one.',
    provider_timeout: '{provider} did not answer in time. Nothing came back, but this attempt may already have been counted against the monthly budget. Log this one manually or confirm a fresh photo.',
    provider_unreachable: '{provider} could not be reached. This attempt may already have been counted against the monthly budget. Log this one manually or confirm a fresh photo.',
    provider_rate_limited: '{provider} is rate-limiting requests right now. Try again later or log this one manually.',
    provider_unavailable: '{provider} is unavailable right now. Try again later or log this one manually.',
    provider_rejected: '{provider} refused this request. Log this one manually.',
    provider_refused: '{provider} declined to analyse this photo. Log this one manually.',
    provider_output_invalid: 'The answer could not be read safely, so nothing was filled in. This attempt may already have been counted against the monthly budget.',
    provider_output_incomplete: 'The answer was cut off, so nothing was filled in. This attempt may already have been counted against the monthly budget.',
  };
  const FALLBACK_ERROR = 'That photo could not be analysed. Nothing was filled in and nothing was logged.';

  function analysisErrorMessage(code, providerId) {
    return ((typeof code === 'string' && Object.hasOwn(ERROR_MESSAGES, code) && ERROR_MESSAGES[code]) || FALLBACK_ERROR)
      .replace('{provider}', providerName(providerId) || 'The photo-analysis provider');
  }

  const CONFIDENCE_LABELS = { low: 'Low confidence', medium: 'Medium confidence', high: 'High confidence', unknown: 'Confidence unknown' };
  const ASSUMPTION_LABELS = {
    hidden_oil: 'Assumed cooking oil or fat you cannot see',
    sauce: 'Assumed sauce or dressing',
    mixed_dish: 'Mixed dish — ingredients are guessed',
    occluded: 'Part of the plate is hidden',
    portion_scale: 'Portion size is guessed from the photo',
    unknown_ingredient: 'At least one item could not be identified',
    unknown: 'Other uncertainty reported',
  };
  const WARNING_LABELS = {
    blurry_image: 'The photo was blurry',
    glare: 'Glare on the label',
    partial_label: 'Part of the label was not visible',
    cropped_values: 'Some values were cut off',
    handwritten: 'Handwritten text',
    non_nutrition_image: 'This may not be a nutrition label',
    multiple_labels: 'More than one label was visible',
    units_ambiguous: 'The units were unclear',
    basis_ambiguous: 'Per 100 g or per serving was unclear — check the basis',
    low_confidence: 'Low confidence overall',
    values_inconsistent: 'Some values contradict each other — check them before adding',
    values_out_of_range: 'Some values were implausible and were left blank',
    unknown: 'Other uncertainty reported',
  };

  function confidenceLabel(level) {
    return CONFIDENCE_LABELS[level] || CONFIDENCE_LABELS.unknown;
  }
  function assumptionLabels(codes) {
    return (Array.isArray(codes) ? codes : []).map(code => ASSUMPTION_LABELS[code] || ASSUMPTION_LABELS.unknown);
  }
  function warningLabels(codes) {
    return (Array.isArray(codes) ? codes : []).map(code => WARNING_LABELS[code] || WARNING_LABELS.unknown);
  }

  function formatPortion(component) {
    const amount = component && typeof component.portion_amount === 'number' && isFinite(component.portion_amount)
      ? component.portion_amount : null;
    const unit = component && typeof component.portion_unit === 'string' ? component.portion_unit : 'unknown';
    if (amount === null || unit === 'unknown') return 'Portion unknown';
    return `about ${Number(amount.toFixed(1))} ${unit}`;
  }

  function formatCalorieRange(payload) {
    const low = payload && typeof payload.total_calories_kcal_low === 'number' ? payload.total_calories_kcal_low : null;
    const high = payload && typeof payload.total_calories_kcal_high === 'number' ? payload.total_calories_kcal_high : null;
    if (low === null && high === null) return 'Estimated total unknown';
    if (low === null || high === null) return `Estimated total about ${Math.round(low === null ? high : low)} kcal`;
    return `Estimated total ${Math.round(low)}–${Math.round(high)} kcal`;
  }

  // Only user-reviewed fields cross the diary boundary. Missing is not zero.
  function plateTotals(items, fallback = null) {
    const number = value => typeof value === 'number' && Number.isFinite(value) && value >= 0;
    const caloriesKnown = items.some(item => number(item.calories));
    const result = { calories: null, protein_g: null, carbs_g: null, fat_g: null };
    if (!items.length) return result;
    if (!caloriesKnown) {
      result.calories = number(fallback) ? Math.round(fallback) : null;
      return result;
    }
    result.calories = Math.round(items.reduce((sum, item) => sum + (number(item.calories) ? item.calories : 0), 0));
    for (const key of ['protein_g', 'carbs_g', 'fat_g']) {
      if (items.every(item => number(item[key]))) result[key] = Math.round(items.reduce((sum, item) => sum + item[key], 0) * 10) / 10;
    }
    return result;
  }

  function plateEntry(items, fallback, date, meal, name) {
    if (items.some(item => item.calories == null) && items.some(item => item.calories != null)) throw new Error('Fill in missing calories or remove that item before Add.');
    const totals = plateTotals(items, fallback);
    if (totals.calories === null) throw new Error('Enter calories for at least one item before Add.');
    const body = { date, meal, food_name: name.trim().slice(0, 120), serving: '1 meal', source: 'photo_estimate',
      notes: items.map(item => `${item.name.trim()}${item.portion.trim() ? ` ${item.portion.trim()}` : ''} · ${item.calories == null ? '?' : item.calories} kcal`).join('; ').slice(0, 500) };
    if (!body.food_name) throw new Error('Enter a meal name.');
    for (const [key, value] of Object.entries(totals)) if (value !== null) body[key] = value;
    return body;
  }

  async function sanitizedJpegBase64(blob) {
    const buffer = await blob.arrayBuffer();
    const bytes = new Uint8Array(buffer);
    let binary = '';
    for (let index = 0; index < bytes.length; index += 1) binary += String.fromCharCode(bytes[index]);
    return btoa(binary);
  }

  window.VisionReview = {
    plateTotals,
    plateEntry,
    providerName,
    consentCopy,
    labelProvenanceText,
    describeVisionGate,
    visionRequestKey,
    VisionConfirmation,
    VisionRequestGuard,
    VisionReviewSession,
    reduceVisionAnalysis,
    analysisErrorMessage,
    confidenceLabel,
    assumptionLabels,
    warningLabels,
    formatPortion,
    formatCalorieRange,
    sanitizedJpegBase64,
  };
})();
