"""Observed follow-through for a stored recommendation (issue #29, #50 Release 1).

This closes the first half of the deferred `action → outcome → evaluation` leg:

- Every stored recommendation already fixes an ``as_of_date``. That date fixes
  one exact seven-day **outcome window** — the same window
  ``coaching_eligibility`` already promises when it says a recommendation made
  today "could be judged on" a later date.
- Inside that window, follow-through is **observed** from canonical completed
  workout logs, counted in *sessions* because that is the unit the weekly
  training target is expressed in. Two sessions on one date are two sessions.
- A confirmation is only meaningful against a **resolved, actionable decision**
  (``accept``, ``modify``, ``keep``). No decision, ``discuss``, and ``reject``
  are explicitly *inapplicable*: none of them means "not followed".
- Separately, the user may **confirm or correct** what the logs show, using a
  controlled four-state vocabulary plus an optional bounded note.

What this module deliberately never does:

- It never claims a recommendation worked, did not work, or caused anything.
  Every sentence it produces is a comparison of two observed numbers inside a
  named date range. Adherence is not efficacy, and one week of one person's
  logs is not evidence of either.
- It never applies a proposal, edits a plan, or reads anything back into a
  goal, template, or workout.
- It never fills a gap with zero. A window that has not started observes
  ``None``; an incomplete window is explicitly ``partial``; an unreadable
  target is explicitly ``unknown``. Zero sessions in a complete window is a
  *known* count of zero.

Design invariants mirror ``coaching_eligibility.py`` and
``recommendation_outcomes.py``: pure, side-effect free, every value passed in,
stable machine codes, and fail-closed read normalization.
"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta

# --------------------------------------------------------------------------- #
# Controlled vocabularies and bounds
# --------------------------------------------------------------------------- #

# Must match coaching_eligibility.OUTCOME_WINDOW_DAYS (7). Kept local so the two
# pure modules stay independently importable; a test pins them together.
OUTCOME_WINDOW_DAYS = 7

# What the user may assert about the window. Deliberately about *behaviour*, not
# about results: no member of this vocabulary can be read as "it worked".
FOLLOWTHROUGH_STATUSES = ("followed", "partially_followed", "not_followed", "unknown")

# Only a resolved decision the user actually intended to act on can be followed.
# `reject` was a considered refusal and `discuss` is still open; neither is a
# failure to follow through, so neither may be recorded as one.
ACTIONABLE_DECISIONS = ("accept", "modify", "keep")

INAPPLICABLE_REASONS = (
    "no_decision_recorded",
    "decision_under_discussion",
    "decision_rejected",
    "decision_unreadable",
)

# Whether the window has elapsed far enough to be compared at all.
COMPLETENESS_STATES = ("not_started", "partial", "complete")
WINDOW_STATES = ("pending", "evaluable")
TARGET_STATUSES = ("known", "unknown")

# The only comparison this module will ever state.
COMPARISONS = ("at_or_above_target", "below_target", "unknown")

# The server fixes these; a client can never name its own source or provenance.
FOLLOWTHROUGH_SOURCE = "user"
CONTENT_SCHEMA_VERSION = 1
SCHEMA_VERSION = 1

OBSERVED_SOURCE_TYPE = "workouts"
OBSERVED_DERIVATION = "count_completed_workout_sessions_v1"

TARGET_SIGNAL = "training_target_sessions_per_week"

# A browser reports its own local date, which can legitimately sit one day
# either side of the server's UTC date (real offsets span UTC-12..UTC+14). More
# than that is not a timezone, it is a claim — and a claim must never unlock a
# window that has not actually elapsed.
MAX_LOCAL_DATE_SKEW_DAYS = 1

MAX_NOTE_LENGTH = 500
MAX_OBSERVED_JSON_LENGTH = 20_000
# One session per day for seven days is the honest ceiling for a week of logs;
# the bound exists so a corrupt row cannot carry an unbounded list.
MAX_OBSERVED_SESSIONS = 200

REQUEST_ID_PATTERN = r"^[A-Za-z0-9._-]{8,200}$"
MIN_REQUEST_ID_LENGTH = 8
MAX_REQUEST_ID_LENGTH = 200

PROVENANCE = (
    "Observed follow-through compares logged workout sessions with the recorded "
    "weekly target inside one fixed seven-day window. It describes what was "
    "logged, not whether the recommendation worked."
)

OBSERVED_FIELDS = (
    "schema_version", "window", "window_state", "completeness",
    "observed_sessions", "observed_session_ids", "observed_session_dates",
    "counted_through", "days_until_evaluable", "target_sessions_per_week",
    "target_status", "comparison", "summary", "source_type", "derivation",
)

WINDOW_FIELDS = ("start", "end", "calendar_days", "evaluable_on")

_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# --------------------------------------------------------------------------- #
# Date helpers
# --------------------------------------------------------------------------- #

def _as_date(value, label: str) -> date:
    """Accept a ``date`` or a strict ISO ``YYYY-MM-DD`` string; else ValueError."""
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not _ISO_DATE.fullmatch(value):
        raise ValueError(f"{label} must be an ISO date (YYYY-MM-DD)")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{label} must be an ISO date (YYYY-MM-DD)") from None
    if parsed.isoformat() != value:
        raise ValueError(f"{label} must be an ISO date (YYYY-MM-DD)")
    return parsed


def _parse_or_none(value):
    """A logged date that cannot be parsed is dropped, never counted."""
    try:
        return _as_date(value, "date")
    except (ValueError, TypeError):
        return None


def _shift(anchor: date, days: int, fallback: date) -> date:
    """Date arithmetic that degrades to a representable bound instead of raising."""
    try:
        return anchor + timedelta(days=days)
    except (OverflowError, ValueError):
        return fallback


def outcome_window(as_of) -> dict:
    """The exact fixed seven-day window one recommendation is judged on.

    ``start`` is the recommendation's own as-of date, so the window is
    inclusive of the day the proposal was made and closes six days later.
    ``evaluable_on`` is the first day the window is complete.

    Raises ``ValueError`` for a malformed date and ``OverflowError`` when the
    window boundary is not representable; the HTTP layer converts both.
    """
    anchor = _as_date(as_of, "as_of_date")
    return {
        "start": anchor.isoformat(),
        "end": (anchor + timedelta(days=OUTCOME_WINDOW_DAYS - 1)).isoformat(),
        "calendar_days": OUTCOME_WINDOW_DAYS,
        "evaluable_on": (anchor + timedelta(days=OUTCOME_WINDOW_DAYS)).isoformat(),
    }


def resolve_local_today(claimed, *, server_today: date) -> date:
    """The user's local date, bounded by physical timezone skew.

    Health OS treats the browser's local date as authoritative for "today"
    everywhere else, and this endpoint keeps that contract. But the outcome
    window gate depends on today, so an unbounded claim would let a client
    confirm a window that has not elapsed. Clamping to one day either side of
    the server's own date preserves every real timezone while making an
    arbitrary future claim inert.
    """
    if claimed is None:
        return server_today
    local = _as_date(claimed, "date")
    earliest = _shift(server_today, -MAX_LOCAL_DATE_SKEW_DAYS, date.min)
    latest = _shift(server_today, MAX_LOCAL_DATE_SKEW_DAYS, date.max)
    return min(max(local, earliest), latest)


# --------------------------------------------------------------------------- #
# Target extraction
# --------------------------------------------------------------------------- #

def target_from_evidence(evidence) -> int | None:
    """The recorded weekly session target, read only from a *known* signal.

    Anything else — a missing signal, an unknown status, a boolean, a string,
    a fraction, a negative — is explicitly no target rather than a guess.
    """
    if not isinstance(evidence, list):
        return None
    for item in evidence:
        if not isinstance(item, dict) or item.get("signal") != TARGET_SIGNAL:
            continue
        if item.get("status") != "known":
            return None
        return _valid_target(item.get("value"))
    return None


def _valid_target(raw) -> int | None:
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        return None
    return raw


# --------------------------------------------------------------------------- #
# Decision applicability
# --------------------------------------------------------------------------- #

def decision_applicability(decision_view, has_decision_row: bool = False) -> dict:
    """Whether this recommendation's current decision can be followed through on.

    ``reject`` and ``discuss`` are inapplicable, not "not followed": recording
    them as non-adherence would misattribute a deliberate refusal or an open
    conversation as a failure to act. An unreadable decision row is its own
    state, distinct from never having decided.
    """
    if decision_view is None:
        reason = "decision_unreadable" if has_decision_row else "no_decision_recorded"
        return {
            "state": "inapplicable",
            "decision": None,
            "decision_revision_id": None,
            "reason_code": reason,
        }

    decision = decision_view.get("decision")
    revision_id = decision_view.get("decision_revision_id")
    if decision in ACTIONABLE_DECISIONS:
        return {
            "state": "actionable",
            "decision": decision,
            "decision_revision_id": revision_id,
            "reason_code": None,
        }
    reason = {
        "discuss": "decision_under_discussion",
        "reject": "decision_rejected",
    }.get(decision, "decision_unreadable")
    return {
        "state": "inapplicable",
        "decision": decision,
        "decision_revision_id": revision_id,
        "reason_code": reason,
    }


# --------------------------------------------------------------------------- #
# Observed follow-through
# --------------------------------------------------------------------------- #

def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _usable_sessions(sessions):
    """Deduplicate by workout id, dropping anything not fully usable.

    A session is one completed workout **row**, so the id is the identity: the
    same workout offered twice is one session, and two workouts on one date are
    two sessions.
    """
    seen: dict[int, date] = {}
    for item in sessions or ():
        if not isinstance(item, dict):
            continue
        workout_id = item.get("id")
        if isinstance(workout_id, bool) or not isinstance(workout_id, int) or workout_id < 1:
            continue
        logged_on = _parse_or_none(item.get("date"))
        if logged_on is None:
            continue
        seen.setdefault(workout_id, logged_on)
    return seen


def build_observed_followthrough(
    *,
    as_of,
    today,
    sessions,
    target_sessions_per_week,
) -> dict:
    """Compare logged workout sessions with the recorded target inside the window.

    ``sessions`` must already be the canonical completed-workout rows the caller
    read from the database, as ``{"id": int, "date": "YYYY-MM-DD"}``; this
    function never decides what counts as completed, only how many such sessions
    fall inside the window and how that number reads against the recorded target.
    """
    window = outcome_window(as_of)
    start = _as_date(window["start"], "window start")
    end = _as_date(window["end"], "window end")
    evaluable_on = _as_date(window["evaluable_on"], "evaluable_on")
    now = _as_date(today, "today")

    target = _valid_target(target_sessions_per_week)
    target_status = "known" if target is not None else "unknown"

    if now < start:
        # The window has not begun. Observing "zero sessions" here would be a
        # false statement about days that have not happened.
        return _observed(
            window=window,
            window_state="pending",
            completeness="not_started",
            observed_sessions=None,
            session_ids=[],
            session_dates=[],
            counted_through=None,
            days_until_evaluable=(evaluable_on - now).days,
            target=target,
            target_status=target_status,
            comparison="unknown",
            summary=(
                f"The {OUTCOME_WINDOW_DAYS}-day observation window for this recommendation "
                f"runs {window['start']} to {window['end']} and has not started yet. "
                f"Nothing has been observed."
            ),
        )

    complete = now >= evaluable_on
    counted_through = end if complete else now
    inside = {
        workout_id: logged_on
        for workout_id, logged_on in _usable_sessions(sessions).items()
        if start <= logged_on <= counted_through
    }
    # Two stable, independently sorted projections: reproducible frozen evidence
    # that can be audited against the workout table without storing pairs.
    session_ids = sorted(inside)
    session_dates = sorted(value.isoformat() for value in inside.values())
    observed_sessions = len(session_ids)

    if not complete:
        return _observed(
            window=window,
            window_state="pending",
            completeness="partial",
            observed_sessions=observed_sessions,
            session_ids=session_ids,
            session_dates=session_dates,
            counted_through=counted_through.isoformat(),
            days_until_evaluable=(evaluable_on - now).days,
            target=target,
            target_status=target_status,
            # An incomplete window has no comparison, whatever the target is.
            comparison="unknown",
            summary=(
                f"The {OUTCOME_WINDOW_DAYS}-day observation window runs {window['start']} to "
                f"{window['end']}. {_plural(observed_sessions, 'session')} logged through "
                f"{counted_through.isoformat()}. The window is not complete, so no comparison "
                f"is reported yet; it can be compared on {window['evaluable_on']}."
            ),
        )

    if target is None:
        comparison = "unknown"
        summary = (
            f"Between {window['start']} and {window['end']}, "
            f"{_plural(observed_sessions, 'session')} were logged. "
            f"The recorded weekly target is unknown, so no comparison to a target is reported."
        )
    else:
        comparison = "at_or_above_target" if observed_sessions >= target else "below_target"
        relation = (
            "at or above the recorded target" if comparison == "at_or_above_target"
            else "below the recorded target"
        )
        summary = (
            f"Between {window['start']} and {window['end']}, "
            f"{_plural(observed_sessions, 'session')} were logged. "
            f"The recorded target was {_plural(target, 'session')} per week. "
            f"Logged sessions were {relation}."
        )

    return _observed(
        window=window,
        window_state="evaluable",
        completeness="complete",
        observed_sessions=observed_sessions,
        session_ids=session_ids,
        session_dates=session_dates,
        counted_through=counted_through.isoformat(),
        days_until_evaluable=0,
        target=target,
        target_status=target_status,
        comparison=comparison,
        summary=summary,
    )


def _observed(
    *,
    window,
    window_state,
    completeness,
    observed_sessions,
    session_ids,
    session_dates,
    counted_through,
    days_until_evaluable,
    target,
    target_status,
    comparison,
    summary,
) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "window": window,
        "window_state": window_state,
        "completeness": completeness,
        "observed_sessions": observed_sessions,
        "observed_session_ids": session_ids,
        "observed_session_dates": session_dates,
        "counted_through": counted_through,
        "days_until_evaluable": max(0, days_until_evaluable),
        "target_sessions_per_week": target,
        "target_status": target_status,
        "comparison": comparison,
        "summary": summary,
        "source_type": OBSERVED_SOURCE_TYPE,
        "derivation": OBSERVED_DERIVATION,
    }


# --------------------------------------------------------------------------- #
# Strict revalidation of a frozen observed snapshot
# --------------------------------------------------------------------------- #

def _fields(value, label: str, expected) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    extra = sorted(set(value) - set(expected))
    if extra:
        raise ValueError(f"{label} has unsupported fields: {', '.join(extra)}")
    missing = sorted(set(expected) - set(value))
    if missing:
        raise ValueError(f"{label} is missing required fields: {', '.join(missing)}")
    return value


def _enum(raw, allowed, label: str) -> str:
    if not isinstance(raw, str) or raw not in allowed:
        raise ValueError(f"{label} must be one of: {', '.join(allowed)}")
    return raw


def _fixed(raw, expected, label: str):
    if raw != expected or isinstance(raw, bool) != isinstance(expected, bool):
        raise ValueError(f"{label} must be {expected!r}")
    return expected


def _count(raw, label: str, *, minimum: int = 0) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < minimum:
        raise ValueError(f"{label} must be an integer >= {minimum}")
    return raw


def normalize_observed(value) -> dict:
    """Re-validate one frozen observed snapshot in full, or raise ``ValueError``.

    A stored row is not trusted merely because it is JSON and shaped like an
    object. Every enum, count, id, and date is checked, and the three
    projections (count, ids, dates) must agree with each other and sit inside
    the window they claim — otherwise a hand-edited or truncated row could
    present invented adherence as measured evidence.
    """
    data = _fields(value, "observed", OBSERVED_FIELDS)

    _fixed(data["schema_version"], SCHEMA_VERSION, "observed.schema_version")

    window_raw = _fields(data["window"], "observed.window", WINDOW_FIELDS)
    start = _as_date(window_raw["start"], "observed.window.start")
    _fixed(window_raw["calendar_days"], OUTCOME_WINDOW_DAYS, "observed.window.calendar_days")
    expected_window = outcome_window(start)
    if window_raw != expected_window:
        raise ValueError("observed.window is not the canonical seven-day window for its start")
    end = _as_date(expected_window["end"], "observed.window.end")

    completeness = _enum(data["completeness"], COMPLETENESS_STATES, "observed.completeness")
    window_state = _enum(data["window_state"], WINDOW_STATES, "observed.window_state")
    if (window_state == "evaluable") != (completeness == "complete"):
        raise ValueError("observed.window_state contradicts observed.completeness")

    comparison = _enum(data["comparison"], COMPARISONS, "observed.comparison")
    target_status = _enum(data["target_status"], TARGET_STATUSES, "observed.target_status")
    _fixed(data["source_type"], OBSERVED_SOURCE_TYPE, "observed.source_type")
    _fixed(data["derivation"], OBSERVED_DERIVATION, "observed.derivation")

    target = data["target_sessions_per_week"]
    if target_status == "unknown":
        if target is not None:
            raise ValueError("observed.target_sessions_per_week must be null when unknown")
    else:
        target = _count(target, "observed.target_sessions_per_week")
    if comparison != "unknown" and (target_status == "unknown" or completeness != "complete"):
        raise ValueError("observed.comparison requires a known target and a complete window")

    session_ids = data["observed_session_ids"]
    if not isinstance(session_ids, list) or len(session_ids) > MAX_OBSERVED_SESSIONS:
        raise ValueError("observed.observed_session_ids must be a bounded list")
    previous = 0
    for item in session_ids:
        current = _count(item, "observed.observed_session_ids item", minimum=1)
        if current <= previous:
            raise ValueError("observed.observed_session_ids must be sorted and unique")
        previous = current

    session_dates = data["observed_session_dates"]
    if not isinstance(session_dates, list) or len(session_dates) > MAX_OBSERVED_SESSIONS:
        raise ValueError("observed.observed_session_dates must be a bounded list")
    parsed_dates = [
        _as_date(item, "observed.observed_session_dates item") for item in session_dates
    ]
    if parsed_dates != sorted(parsed_dates):
        raise ValueError("observed.observed_session_dates must be sorted")
    if len(session_ids) != len(session_dates):
        raise ValueError("observed session ids and dates must describe the same sessions")

    counted_through = data["counted_through"]
    if completeness == "not_started":
        if counted_through is not None:
            raise ValueError("observed.counted_through must be null before the window starts")
        if data["observed_sessions"] is not None:
            raise ValueError("observed.observed_sessions must be null before the window starts")
        if session_ids or session_dates:
            raise ValueError("nothing can be observed before the window starts")
        bound = None
    else:
        bound = _as_date(counted_through, "observed.counted_through")
        if not start <= bound <= end:
            raise ValueError("observed.counted_through must sit inside the window")
        observed_sessions = _count(data["observed_sessions"], "observed.observed_sessions")
        if observed_sessions != len(session_ids):
            raise ValueError("observed.observed_sessions must equal the number of session ids")

    for logged_on in parsed_dates:
        if bound is None or not start <= logged_on <= bound:
            raise ValueError("every observed session date must sit inside the counted window")

    days_until_evaluable = _count(
        data["days_until_evaluable"], "observed.days_until_evaluable"
    )
    if not isinstance(data["summary"], str) or not data["summary"].strip():
        raise ValueError("observed.summary must be a non-empty string")

    # Rebuild the deterministic observation from its validated facts. Exact
    # equality proves the comparison arithmetic, countdown, counted-through
    # boundary, completeness, and neutral summary agree with one another.
    evaluable_on = _as_date(expected_window["evaluable_on"], "observed.window.evaluable_on")
    if completeness == "not_started":
        rebuilt_today = evaluable_on - timedelta(days=days_until_evaluable)
    elif completeness == "partial":
        rebuilt_today = bound
    else:
        rebuilt_today = evaluable_on
    rebuilt = build_observed_followthrough(
        as_of=start,
        today=rebuilt_today,
        sessions=[
            {"id": workout_id, "date": logged_on.isoformat()}
            for workout_id, logged_on in zip(session_ids, parsed_dates, strict=True)
        ],
        target_sessions_per_week=target,
    )
    if dict(data) != rebuilt:
        raise ValueError("observed evidence contradicts its deterministic derivation")

    return dict(data)


# --------------------------------------------------------------------------- #
# Confirmation validators
# --------------------------------------------------------------------------- #

def normalize_status(raw) -> str:
    if not isinstance(raw, str) or raw not in FOLLOWTHROUGH_STATUSES:
        raise ValueError(
            f"reported_status must be one of: {', '.join(FOLLOWTHROUGH_STATUSES)}"
        )
    return raw


def normalize_note(raw) -> str:
    """A bounded free-text note. Blank is allowed; it simply says nothing."""
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ValueError("note must be a string")
    note = raw.strip()
    if len(note) > MAX_NOTE_LENGTH:
        raise ValueError(f"note must be at most {MAX_NOTE_LENGTH} characters")
    return note


def canonical_json(value) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


# --------------------------------------------------------------------------- #
# Fail-closed read normalization
# --------------------------------------------------------------------------- #

def row_to_followthrough(row) -> dict | None:
    """Map one stored confirmation to a normalized view, or ``None``.

    A row that cannot be fully re-validated — including its frozen observed
    evidence — degrades to "nothing confirmed", never to a plausible-looking
    confirmation the user did not make.
    """
    if row is None:
        return None
    data = dict(row)
    try:
        observed_raw = data.get("observed_json")
        if not isinstance(observed_raw, str):
            raise ValueError("stored observed evidence is not text")
        observed = normalize_observed(json.loads(observed_raw))

        supersedes = data.get("supersedes_followthrough_revision_id")
        if supersedes is not None:
            supersedes = _positive_id(supersedes, "supersedes_followthrough_revision_id")

        start = _as_date(data.get("outcome_window_start"), "outcome_window_start")
        end = _as_date(data.get("outcome_window_end"), "outcome_window_end")
        if start > end:
            raise ValueError("outcome_window_start must not be later than outcome_window_end")
        if (
            start.isoformat() != observed["window"]["start"]
            or end.isoformat() != observed["window"]["end"]
        ):
            raise ValueError("stored outcome window contradicts frozen observed evidence")

        view = {
            "followthrough_revision_id": _positive_id(data.get("id"), "id"),
            "request_id": data.get("request_id"),
            "recommendation_revision_id": _positive_id(
                data.get("recommendation_revision_id"), "recommendation_revision_id"
            ),
            # The exact decision this confirmation answers about, frozen so a
            # later decision change cannot silently reattribute it.
            "decision_revision_id": _positive_id(
                data.get("decision_revision_id"), "decision_revision_id"
            ),
            "supersedes_followthrough_revision_id": supersedes,
            "outcome_window": {"start": start.isoformat(), "end": end.isoformat()},
            "reported_status": normalize_status(data.get("reported_status")),
            "note": normalize_note(data.get("note")),
            "observed_at_confirmation": observed,
            "source": _fixed(data.get("source"), FOLLOWTHROUGH_SOURCE, "source"),
            "content_schema_version": _fixed(
                data.get("content_schema_version"), CONTENT_SCHEMA_VERSION,
                "content_schema_version",
            ),
            "created_at": data.get("created_at"),
        }
    except (TypeError, ValueError, OverflowError, json.JSONDecodeError):
        return None
    return view


def _positive_id(raw, label: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise ValueError(f"{label} must be a positive integer")
    return raw
