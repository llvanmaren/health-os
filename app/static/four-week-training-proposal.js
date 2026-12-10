// >>> FOUR_WEEK_TRAINING_PROPOSAL
// Private read-only renderer. Every dynamic value interpolated into markup is
// escaped before the final innerHTML assignment; raw API/database errors are never rendered.
const FOUR_WEEK_PROPOSAL_REASON_COPY = {
  profile_missing: 'Complete the coaching profile first.',
  primary_goal_unknown: 'Choose a training goal in the coaching profile.',
  timeline_unknown: 'Review the coaching timeline.',
  training_age_unknown: 'Add training experience to the coaching profile.',
  available_days_unknown: 'Review available training days.',
  session_duration_unknown: 'Review available session time.',
  equipment_unknown: 'Review available equipment.',
  exercise_preferences_unknown: 'Review exercise preferences.',
  constraints_unknown: 'Review training constraints.',
  pain_injury_unknown: 'Answer the coaching-profile pain question.',
  goal_outside_strength_hypertrophy_v1: 'This first proposal supports strength and hypertrophy goals only.',
  no_training_days_available: 'At least one available training day is required.',
  timeline_shorter_than_proposal_horizon: 'The current target timeline ends before this four-week window.',
  nutrition_safety_unknown: 'Answer the nutrition-safety question before planning.',
  nutrition_safety_concern: 'Planning is paused because a nutrition concern is recorded.',
  constraints_require_manual_review: 'Your recorded constraints need manual review before a proposal.',
  pain_injury_present: 'Planning is paused because current pain or injury is recorded.',
  exact_date_readiness_pain_reported: 'Planning is paused because pain is recorded today.',
  readiness_pain_recent_week: 'Planning is paused because pain was recorded in the last seven days.',
  training_history_insufficient_workouts: 'At least six completed workouts are needed in the baseline.',
  training_history_insufficient_span: 'The completed-workout baseline must span at least 14 days.',
  readiness_history_insufficient_days: 'At least seven readiness days are needed in the baseline.',
  current_split_audit_not_ready: 'Your training split has not been reviewed yet.',
  current_template_snapshot_not_known: 'A valid saved template snapshot is required.',
  current_template_pool_empty: 'At least one saved template is required.',
  current_template_exercises_empty: 'At least one saved template exercise is required.',
  current_split_safety_not_clear: 'The safety state of your training split is not clear.',
};

function setFourWeekTrainingProposalStatus(text) {
  const status = $('#four-week-training-proposal-status');
  if (status) status.textContent = text;
}

function clearFourWeekTrainingProposal() {
  fourWeekTrainingProposalRequestId += 1;
  const root = $('#four-week-training-proposal');
  if (root) { root.innerHTML = ''; root.hidden = false; }
  fourWeekTrainingProposalSignature = null;
  setFourWeekTrainingProposalStatus('');
}

function fourWeekProposalIsoDay(value) {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return null;
  const parsed = new Date(`${value}T00:00:00Z`);
  if (!Number.isFinite(parsed.getTime()) || parsed.toISOString().slice(0, 10) !== value) return null;
  return Math.floor(parsed.getTime() / 86400000);
}

function fourWeekProposalShapeIsBounded(payload) {
  const proposal = payload && payload.proposal;
  const window = payload && payload.proposal_window;
  const facts = proposal && proposal.current_template_facts;
  if (
    !proposal
    || proposal.kind !== 'stabilize_current_template_snapshot'
    || proposal.applies_nothing !== true
    || typeof proposal.summary !== 'string'
    || typeof proposal.rationale !== 'string'
    || !window
    || window.calendar_days !== 28
    || !Array.isArray(window.weeks)
    || window.weeks.length !== 4
    || !Array.isArray(proposal.weeks)
    || proposal.weeks.length !== 4
    || !facts
    || !Array.isArray(facts.templates)
    || facts.templates.length === 0
    || !Array.isArray(payload.unknowns)
    || !payload.unknowns.every(item => typeof item === 'string')
  ) return false;
  const windowStart = fourWeekProposalIsoDay(window.start);
  const windowEnd = fourWeekProposalIsoDay(window.end);
  if (windowStart === null || windowEnd !== windowStart + 27) return false;
  const weeksAreBounded = proposal.weeks.every((week, index) => {
    const start = week && fourWeekProposalIsoDay(week.start);
    const end = week && fourWeekProposalIsoDay(week.end);
    const windowWeek = window.weeks[index];
    return (
      week
      && week.week_number === index + 1
      && start === windowStart + index * 7
      && end === start + 6
      && windowWeek
      && windowWeek.week_number === week.week_number
      && windowWeek.start === week.start
      && windowWeek.end === week.end
      && week.mode === 'hold_current_template_pool'
      && week.template_pool_ref === 'current_template_facts'
      && week.assigned_sessions === null
      && week.weekly_frequency === null
      && week.weekday_schedule === null
      && week.template_sequence === null
      && Array.isArray(week.prescription_changes)
      && week.prescription_changes.length === 0
    );
  });
  const factsAreStrict = facts.templates.every(template => (
    template
    && typeof template.template_key === 'string'
    && template.template_key.length > 0
    && typeof template.title === 'string'
    && template.title.length > 0
    && Array.isArray(template.exercises)
    && template.exercises.every(exercise => (
      exercise
      && typeof exercise.name === 'string'
      && exercise.name.length > 0
      && Number.isInteger(exercise.sets_per_template_occurrence)
      && exercise.sets_per_template_occurrence >= 1
      && exercise.sets_per_template_occurrence <= 12
    ))
  ));
  const hasSavedExercise = facts.templates.some(template => template.exercises.length > 0);
  return weeksAreBounded && factsAreStrict && hasSavedExercise;
}

function fourWeekProposalEnvelopeIsValid(payload) {
  if (!payload || typeof payload !== 'object' || !Array.isArray(payload.reason_codes)) return false;
  if (!payload.reason_codes.every(code => typeof code === 'string')) return false;
  if (payload.state === 'available') return payload.reason_codes.length === 0 && fourWeekProposalShapeIsBounded(payload);
  if (payload.state === 'abstained' || payload.state === 'unavailable') return payload.proposal === null;
  return false;
}

function fourWeekProposalMalformedMarkup() {
  return '<div class="four-week-proposal-card four-week-proposal-unavailable" role="status">'
    + '<h3>Proposal response could not be verified</h3>'
    + '<p>Health OS rejected an unexpected response shape. Nothing was scheduled, saved, or applied.</p></div>';
}

function fourWeekTrainingProposalMarkup(payload) {
  if (!fourWeekProposalEnvelopeIsValid(payload)) return fourWeekProposalMalformedMarkup();
  if (payload.state === 'unavailable') {
    return '<div class="four-week-proposal-card four-week-proposal-unavailable" role="status">'
      + '<h3>Proposal temporarily unavailable</h3>'
      + '<p>Health OS could not establish a complete, coherent read of the required private data. Nothing was scheduled, saved, or applied.</p></div>';
  }
  if (payload.state === 'abstained') {
    const codes = Array.isArray(payload.reason_codes) ? payload.reason_codes : [];
    const reasons = codes.length ? codes.map(code => {
      const copy = FOUR_WEEK_PROPOSAL_REASON_COPY[code] || 'A prerequisite is unavailable for this proposal.';
      return `<li>${escapeHtml(copy)}</li>`;
    }).join('') : '<li>A prerequisite is unavailable for this proposal.</li>';
    return '<div class="four-week-proposal-card four-week-proposal-abstained" role="status">'
      + '<h3>Proposal paused</h3>'
      + `<ul>${reasons}</ul>`
      + '<p>Nothing was scheduled, saved, or applied.</p></div>';
  }
  const proposal = payload.proposal;
  const window = payload.proposal_window;
  const weeks = proposal.weeks.map(week => {
    const number = Number.isInteger(week.week_number) ? week.week_number : '';
    return '<details class="four-week-proposal-week">'
      + `<summary class="four-week-proposal-week-head"><span>Observation window ${escapeHtml(String(number))}</span><span>${escapeHtml(String(week.start || ''))}–${escapeHtml(String(week.end || ''))}</span></summary>`
      + '<div class="four-week-proposal-week-body">'
      + '<p>This is an evidence and review window, not an assigned workout week or schedule.</p>'
      + '<dl><div><dt>Assigned sessions</dt><dd>Not specified</dd></div><div><dt>Weekly frequency</dt><dd>Unknown</dd></div><div><dt>Weekdays</dt><dd>Not assigned</dd></div><div><dt>Prescription changes</dt><dd>None</dd></div></dl>'
      + '</div></details>';
  }).join('');
  const facts = proposal.current_template_facts && Array.isArray(proposal.current_template_facts.templates)
    ? proposal.current_template_facts.templates : [];
  const templateMarkup = facts.length ? facts.map(template => {
    const exercises = Array.isArray(template.exercises) ? template.exercises : [];
    const rows = exercises.length ? exercises.map(exercise => {
      const sets = Number.isInteger(exercise.sets_per_template_occurrence)
        ? exercise.sets_per_template_occurrence : 0;
      return `<li>${escapeHtml(String(exercise.name || 'Unknown exercise'))} · ${escapeHtml(String(sets))} set${sets === 1 ? '' : 's'} per template occurrence</li>`;
    }).join('') : '<li>No saved exercises.</li>';
    return `<section><h4>${escapeHtml(String(template.title || 'Untitled template'))}</h4><ul>${rows}</ul></section>`;
  }).join('') : '<p>No saved template facts are available.</p>';
  const unknowns = Array.isArray(payload.unknowns) ? payload.unknowns : [];
  const unknownMarkup = unknowns.map(item => `<li>${escapeHtml(String(item).replaceAll('_', ' '))}</li>`).join('');
  return '<div class="four-week-proposal-card">'
    + '<p class="four-week-proposal-instruction"><strong>Keep your current saved workout templates unchanged for the next 28 days.</strong></p>'
    + '<p class="four-week-proposal-boundary"><strong>Why hold steady?</strong> There is enough grounded evidence for a stable observation block, but not enough to prescribe an optimized schedule or progression.</p>'
    + `<p><strong>Window:</strong> ${escapeHtml(String(window.start || ''))}–${escapeHtml(String(window.end || ''))} · 28 days.</p>`
    + '<p><strong>Four consecutive observation and review windows — not a workout schedule.</strong> No weekdays, frequency, or template rotation are assigned.</p>'
    + '<p><strong>Read-only.</strong> Nothing is scheduled, saved, or applied.</p>'
    + `<div class="four-week-proposal-weeks">${weeks}</div>`
    + `<details class="four-week-proposal-templates"><summary>Details and source: current template facts</summary><div><p>${escapeHtml(String(proposal.summary || ''))}</p><p>${escapeHtml(String(proposal.rationale || ''))}</p>${templateMarkup}</div></details>`
    + `<details class="four-week-proposal-limits"><summary>Unknowns and limits</summary><p>This block does not infer a schedule, frequency, rotation order, muscle coverage, exercise technique, progression method, or efficacy.</p><ul>${unknownMarkup}</ul></details>`
    + '</div>';
}

async function loadFourWeekTrainingProposal(generation = authViewGeneration) {
  if (logoutPending) return;
  const requestId = ++fourWeekTrainingProposalRequestId;
  const requestDate = localDateYmd();
  const root = $('#four-week-training-proposal');
  if (!root) return;
  root.hidden = true;
  setFourWeekTrainingProposalStatus('Loading four-week proposal…');
  let payload;
  try {
    payload = await api(`/api/coaching/four-week-training-proposal?date=${requestDate}`);
  } catch (_) {
    if (requestId === fourWeekTrainingProposalRequestId && generation === authViewGeneration) {
      root.innerHTML = '';
      fourWeekTrainingProposalSignature = null;
      root.hidden = false;
      setFourWeekTrainingProposalStatus("Couldn't load the four-week proposal.");
    }
    return;
  }
  if (logoutPending || requestId !== fourWeekTrainingProposalRequestId || generation !== authViewGeneration || localDateYmd() !== requestDate) {
    if (requestId === fourWeekTrainingProposalRequestId) clearFourWeekTrainingProposal();
    return;
  }
  const envelopeValid = fourWeekProposalEnvelopeIsValid(payload);
  const markup = fourWeekTrainingProposalMarkup(payload);
  if (markup !== fourWeekTrainingProposalSignature) {
    root.innerHTML = markup;
    fourWeekTrainingProposalSignature = markup;
  }
  root.hidden = false;
  const firstReason = (
    envelopeValid
    && payload.state === 'abstained'
    && payload.reason_codes.length
  ) ? (
      FOUR_WEEK_PROPOSAL_REASON_COPY[payload.reason_codes[0]]
      || 'A prerequisite is unavailable for this proposal.'
    ) : '';
  const statusCopy = !envelopeValid
    ? 'Proposal response could not be verified.'
    : payload.state === 'available'
      ? 'Keep current saved templates unchanged for 28 days.'
      : payload.state === 'abstained'
        ? `Proposal paused: ${firstReason}`
        : 'Four-week proposal is unavailable.';
  setFourWeekTrainingProposalStatus(statusCopy);
}
// <<< FOUR_WEEK_TRAINING_PROPOSAL
