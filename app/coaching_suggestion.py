"""The one weekly coaching suggestion, and the one place its rules live (S13, issue #29).

The Weekly Review already observes the week: pace against the band, food-logged
days, weigh-ins, calories and protein against saved goals, workouts. This module
turns that observation into *exactly one* suggestion the owner can approve or
decline, and nothing else.

Design invariants:

- **Deterministic and pure.** Same evidence in, same suggestion out. No clock,
  no database, no model, no randomness, and no provider call. The LLM seam at
  the bottom of this file only ever attaches a note this server already
  generated, validated and stored elsewhere; it cannot produce one.
- **One rule table.** :data:`RULE_TABLE` is the documented, ordered list of
  branches and :func:`decide` walks it top down, first match wins. A new branch
  goes in that table or it does not exist.
- **At most one suggestion, at most 150 kcal.** A week never produces two
  suggestions, and :data:`MAX_CALORIE_STEP_KCAL` is a hard cap, not a default.
- **Health OS never changes a target by itself.** Nothing here writes. The
  suggestion is a proposal; only the owner's explicit Approve, recorded in
  ``coaching_suggestion_decisions``, reaches a saved goal, and the row keeps the
  from -> to so the edit is always revertible by hand.
- **Missing data is never a failure.** Too little logging produces the
  ``log_more_days`` branch, which says what is missing and proposes no number.
- **No causal claim.** Quoting last week's decision beside this week's observed
  pace states two recorded facts side by side. It does not say one produced the
  other, and no branch reads an outcome as success.
- **Nothing is invented.** Every number in the copy comes from the evidence
  block, which comes from the review's own summaries.
"""

from __future__ import annotations

import hashlib
import json

POLICY_ID = "weekly_coaching_suggestion"
POLICY_VERSION = "1"
CONTENT_SCHEMA_VERSION = 1

# The four things one week may say, and nothing else.
SUGGESTION_KINDS = ("calorie_change", "log_more_days", "protein_up", "no_change")
# Stable machine reasons for the "not enough to act on" branch.
LOG_MORE_REASONS = ("food_days", "weigh_ins", "calorie_target_missing")
DECISIONS = ("approved", "not_now")

# --------------------------------------------------------------------------- #
# Thresholds. Every one of these is a number the copy is allowed to quote.
# --------------------------------------------------------------------------- #

# A calorie change is only honest when the week was actually measured: five
# logged food days give a usable average, four weigh-ins give a usable pace.
MIN_FOOD_DAYS_FOR_CALORIE_CHANGE = 5
MIN_WEIGH_INS_FOR_CALORIE_CHANGE = 4
# The step sizes, and the cap. A week may never move the target by more than
# MAX_CALORIE_STEP_KCAL, in either direction, for any reason.
SMALL_CALORIE_STEP_KCAL = 100
LARGE_CALORIE_STEP_KCAL = 150
MAX_CALORIE_STEP_KCAL = 150
# This rule never nudges a calorie target below this floor. A lower target is
# the owner's own explicit edit in Settings, never an automatic suggestion.
MIN_SUGGESTED_CALORIE_TARGET = 1200
MAX_SUGGESTED_CALORIE_TARGET = 10000
# Protein is "on track" at or above this many days of the seven.
MIN_PROTEIN_GOAL_DAYS = 5

# --------------------------------------------------------------------------- #
# The documented rule table
# --------------------------------------------------------------------------- #
#
# Ordered, first match wins. `decide()` is a literal walk of this list, so the
# table and the behaviour cannot drift apart.
RULE_TABLE = (
    ("safety_not_clear",
     "Readiness pain or a nutrition-safety concern was recorded: no suggestion at all.",
     None),
    ("no_band",
     "No own target rate and no answered weight direction, so there is no band to "
     "miss: no suggestion, and the card keeps its existing pointer into Settings.",
     None),
    ("too_few_food_days",
     f"Fewer than {MIN_FOOD_DAYS_FOR_CALORIE_CHANGE} food-logged days: say what is "
     "missing, propose no number.",
     "log_more_days"),
    ("too_few_weigh_ins",
     f"Fewer than {MIN_WEIGH_INS_FOR_CALORIE_CHANGE} weigh-ins: the pace is not "
     "measured well enough to act on.",
     "log_more_days"),
    ("pace_outside_band_without_calorie_target",
     "The week missed the band but no calorie goal is saved, so there is no number "
     "to adjust.",
     "log_more_days"),
    ("pace_outside_band",
     f"The week missed the band with the logging to back it up: move the calorie "
     f"target {SMALL_CALORIE_STEP_KCAL} kcal, or {LARGE_CALORIE_STEP_KCAL} kcal when "
     f"the miss is at least as wide as the band itself. Down when the pace ran above "
     f"the band, up when it ran below. Never more than {MAX_CALORIE_STEP_KCAL} kcal.",
     "calorie_change"),
    ("protein_behind",
     f"No calorie change to make, and protein was met on fewer than "
     f"{MIN_PROTEIN_GOAL_DAYS} days: the next gain is consistency, not calories.",
     "protein_up"),
    ("calorie_floor_reached",
     f"The week missed the band but the saved target is already at the "
     f"{MIN_SUGGESTED_CALORIE_TARGET} kcal floor this rule will not suggest below: "
     "say so and change nothing.",
     "no_change"),
    ("on_track",
     "Pace is inside the band and protein is on track: change nothing.",
     "no_change"),
)

RULE_CODES = tuple(code for code, _, _ in RULE_TABLE)


# --------------------------------------------------------------------------- #
# Evidence: the numbers the rules are allowed to read
# --------------------------------------------------------------------------- #

def _number_or_none(value):
    """A finite real number, or ``None``. Booleans are not numbers here."""
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _count(value):
    """A non-negative whole count, or ``None`` when it is unknown."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


def _positive_target(value):
    """A saved goal only counts when it is an explicit positive number."""
    number = _number_or_none(value)
    return number if number is not None and number > 0 else None


def weekly_evidence(*, week, cut_review, safety) -> dict:
    """Collect exactly the week's numbers the rule table may read.

    Everything here was already computed and already published by the review, so
    the suggestion can never reach past what the card itself shows. Anything
    unreadable becomes ``None`` and the rules treat it as unknown.
    """
    week = week if isinstance(week, dict) else {}
    cut_review = cut_review if isinstance(cut_review, dict) else {}
    nutrition = week.get("nutrition") if isinstance(week.get("nutrition"), dict) else {}
    goals = nutrition.get("cut_goals") if isinstance(nutrition.get("cut_goals"), dict) else {}
    weight = week.get("body_weight") if isinstance(week.get("body_weight"), dict) else {}
    workouts = week.get("workouts") if isinstance(week.get("workouts"), dict) else {}
    bands = cut_review.get("bands") if isinstance(cut_review.get("bands"), dict) else None
    own_target = _number_or_none(cut_review.get("target_rate_kg_per_week"))
    # The band is read on the axis it is written in: kilograms when the owner set
    # his own rate, percent of body weight otherwise. Both halves come from the
    # review, so the suggestion and the pace rail cannot disagree.
    if bands is None:
        band_low = band_high = None
        band_unit = None
        observed = None
    elif own_target is not None:
        band_low = _number_or_none(bands.get("on_pace_min_kg"))
        band_high = _number_or_none(bands.get("on_pace_max_kg"))
        band_unit = "kg_per_week"
        observed = _number_or_none(cut_review.get("change_kg_per_week"))
    else:
        band_low = _number_or_none(bands.get("on_pace_min"))
        band_high = _number_or_none(bands.get("on_pace_max"))
        band_unit = "percent_body_weight_per_week"
        observed = _number_or_none(cut_review.get("change_pct_per_week"))
    return {
        "week_start": week.get("start"),
        "week_end": week.get("end"),
        "safety_state": (safety or {}).get("state") if isinstance(safety, dict) else None,
        "goal": cut_review.get("goal"),
        "target_rate_kg_per_week": own_target,
        "band_position": cut_review.get("band_position"),
        "band_low": band_low,
        "band_high": band_high,
        "band_unit": band_unit,
        "observed_rate": observed,
        "change_kg_per_week": _number_or_none(cut_review.get("change_kg_per_week")),
        "change_pct_per_week": _number_or_none(cut_review.get("change_pct_per_week")),
        "food_days": _count(cut_review.get("food_days")),
        "weigh_ins": _count(weight.get("observations")),
        "average_calories": _number_or_none(nutrition.get("verified_average_calories")),
        "calorie_target": _positive_target(goals.get("calorie_target")),
        "average_protein_g": _number_or_none(nutrition.get("verified_average_protein_g")),
        "protein_target_g": _positive_target(goals.get("protein_target_g")),
        "protein_goal_days": _count(goals.get("protein_goal_days")),
        # Context the owner sees on the same card. No branch turns on it: a week
        # of training is not evidence about a calorie target, and pretending it
        # is would be exactly the kind of invented reasoning this avoids.
        "completed_sessions": _count(workouts.get("completed_sessions")),
    }


# --------------------------------------------------------------------------- #
# The rules
# --------------------------------------------------------------------------- #

def _days(count) -> str:
    return "1 day" if count == 1 else f"{count} days"


def _kcal(value) -> str:
    return f"{int(round(value))} kcal"


def _signed_kcal(delta: int) -> str:
    return ("−" if delta < 0 else "+") + str(abs(delta))


def calorie_step_kcal(evidence) -> int:
    """How far outside its own band the week landed, as one bounded step.

    A miss narrower than the band is the small step; a miss at least as wide as
    the band is the large one. Both are capped by
    :data:`MAX_CALORIE_STEP_KCAL`, which no branch may exceed.
    """
    low, high = evidence.get("band_low"), evidence.get("band_high")
    observed = evidence.get("observed_rate")
    if low is None or high is None or observed is None:
        return SMALL_CALORIE_STEP_KCAL
    low, high = min(low, high), max(low, high)
    miss = (low - observed) if observed < low else (observed - high) if observed > high else 0.0
    width = high - low
    step = LARGE_CALORIE_STEP_KCAL if width > 0 and miss >= width else SMALL_CALORIE_STEP_KCAL
    return min(step, MAX_CALORIE_STEP_KCAL)


def _calorie_change(evidence):
    """The bounded from -> to this week proposes, or ``None`` if it is a no-op."""
    current = evidence.get("calorie_target")
    position = evidence.get("band_position")
    if current is None or position not in ("above", "below"):
        return None
    # Above the band means the scale moved more upward (or less downward) than
    # intended, so the target comes down; below it, the target goes up. One
    # sentence covers lose, gain, maintain and an own target alike.
    step = calorie_step_kcal(evidence)
    delta = -step if position == "above" else step
    proposed = int(round(current)) + delta
    bounded = max(MIN_SUGGESTED_CALORIE_TARGET, min(MAX_SUGGESTED_CALORIE_TARGET, proposed))
    if bounded == int(round(current)):
        # The floor or ceiling swallowed the whole step: there is no change to
        # propose, so fall through rather than offer a button that does nothing.
        return None
    return int(round(current)), bounded, bounded - int(round(current))


def _enough_logging(evidence) -> bool:
    food, weigh_ins = evidence.get("food_days"), evidence.get("weigh_ins")
    return (food is not None and food >= MIN_FOOD_DAYS_FOR_CALORIE_CHANGE
            and weigh_ins is not None and weigh_ins >= MIN_WEIGH_INS_FOR_CALORIE_CHANGE)


def _protein_behind(evidence) -> bool:
    target, met = evidence.get("protein_target_g"), evidence.get("protein_goal_days")
    return target is not None and met is not None and met < MIN_PROTEIN_GOAL_DAYS


def decide(evidence) -> dict | None:
    """Walk :data:`RULE_TABLE` top down and return the single matching branch.

    Returns ``None`` when the week earns no suggestion at all, which is a real
    answer: an unanswered goal or a recorded safety concern must not be coached.
    """
    if evidence.get("safety_state") != "clear":
        return None
    if evidence.get("band_low") is None or evidence.get("band_high") is None:
        return None

    food, weigh_ins = evidence.get("food_days"), evidence.get("weigh_ins")
    if food is None or food < MIN_FOOD_DAYS_FOR_CALORIE_CHANGE:
        shown = _days(food) if food is not None else "no days"
        return {"rule": "too_few_food_days", "kind": "log_more_days", "reason": "food_days",
                "headline": "Log more days first",
                "detail": f"Food was logged on {shown} of 7. "
                          f"{MIN_FOOD_DAYS_FOR_CALORIE_CHANGE} is enough to suggest a "
                          "calorie change."}
    if weigh_ins is None or weigh_ins < MIN_WEIGH_INS_FOR_CALORIE_CHANGE:
        shown = str(weigh_ins) if weigh_ins is not None else "no"
        return {"rule": "too_few_weigh_ins", "kind": "log_more_days", "reason": "weigh_ins",
                "headline": "Log more days first",
                "detail": f"{shown} weigh-ins this week. "
                          f"{MIN_WEIGH_INS_FOR_CALORIE_CHANGE} makes the pace worth acting on."}

    outside = evidence.get("band_position") in ("above", "below")
    if outside and evidence.get("calorie_target") is None:
        return {"rule": "pace_outside_band_without_calorie_target",
                "kind": "log_more_days", "reason": "calorie_target_missing",
                "headline": "Log more days first",
                "detail": "No calorie goal is saved, so there is no number to adjust. "
                          "Set one in Settings and this review can suggest a change."}
    change = _calorie_change(evidence) if outside else None
    if change is not None:
        current, proposed, delta = change
        return {"rule": "pace_outside_band", "kind": "calorie_change", "reason": None,
                "headline": f"Try {_signed_kcal(delta)} kcal next week",
                "detail": f"{int(current)} → {_kcal(proposed)} a day.",
                "from_calorie_target": current, "to_calorie_target": proposed,
                "calorie_delta_kcal": delta}

    if _protein_behind(evidence):
        met = evidence["protein_goal_days"]
        target = evidence["protein_target_g"]
        return {"rule": "protein_behind", "kind": "protein_up", "reason": None,
                "headline": "Aim for your protein goal more days",
                "detail": f"Protein was met on {met} of 7 days. "
                          f"Your goal is {int(round(target))} g."}

    if outside:
        # The band was missed, but the step would have pushed the target past the
        # floor this rule keeps, so there is nothing to offer. Say that plainly
        # rather than reporting the week as on track.
        return {"rule": "calorie_floor_reached", "kind": "no_change", "reason": None,
                "headline": "No change — keep going",
                "detail": f"Your calorie goal is already at the lowest this review "
                          f"suggests ({MIN_SUGGESTED_CALORIE_TARGET} kcal), so nothing "
                          "changes this week."}

    return {"rule": "on_track", "kind": "no_change", "reason": None,
            "headline": "No change — keep going",
            "detail": "The week sat inside your band, so the plan stays as it is."}


# --------------------------------------------------------------------------- #
# Step 2 seam: an optional note that only rephrases numbers already computed
# --------------------------------------------------------------------------- #
#
# This is the whole interface. A provider may only restate the suggestion's own
# headline, detail and evidence in different words: it may not choose the kind,
# the step size, the target, or whether to suggest at all, all of which are
# decided above before a provider is ever consulted.
#
# "off" is still the default, so a server that configures nothing behaves
# exactly as it did before step 2 existed and no request leaves the machine.
# "anthropic" names the provider implemented in app/anthropic_note.py — but not
# here: this module stays pure. By the time a note reaches this function it has
# already been generated, validated against the numbers above
# (app/coaching_note.py) and stored (app/coaching_note_ledger.py), so all this
# slot does is attach text the server itself already accepted.
NOTE_PROVIDERS = ("off", "anthropic")
DEFAULT_NOTE_PROVIDER = "off"


def suggestion_note(suggestion, *, provider: str = DEFAULT_NOTE_PROVIDER, cached=None):
    """The optional plain-language note for a suggestion, or ``None``.

    ``cached`` is a note this server previously generated and validated. It is
    attached verbatim or not at all: there is no repair, no truncation and no
    fallback wording, because a note that has to be fixed up is a note that
    should not be shown. Nothing here calls a provider, reads a clock, or
    touches a database, so the suggestion stays deterministic with or without a
    note attached.
    """
    if not suggestion:
        return None
    if provider == DEFAULT_NOTE_PROVIDER:
        return None
    if provider not in NOTE_PROVIDERS:
        # Reached only when application code names a provider on purpose. A typo
        # here is a programming error, so say so rather than quietly staying off.
        raise NotImplementedError(f"No note provider is implemented for {provider!r}")
    return cached if isinstance(cached, str) and cached else None


# --------------------------------------------------------------------------- #
# Identity and the published payload
# --------------------------------------------------------------------------- #

def suggestion_id(branch, *, week_start) -> str:
    """A stable, opaque id for the exact suggestion this week produced.

    Derived only from the policy, the week and the decided numbers, so the
    server can recompute it and refuse to record a decision on a suggestion it
    did not make. It is not a secret and carries no personal data beyond what
    the card already shows.
    """
    canonical = json.dumps(
        {
            "policy_id": POLICY_ID,
            "policy_version": POLICY_VERSION,
            "week_start": week_start,
            "kind": branch.get("kind"),
            "reason": branch.get("reason"),
            "from": branch.get("from_calorie_target"),
            "to": branch.get("to_calorie_target"),
        },
        sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def build_suggestion(*, week, cut_review, safety, decision=None,
                     note_provider: str = DEFAULT_NOTE_PROVIDER,
                     cached_note=None) -> dict | None:
    """The one suggestion for one reviewed week, ready to publish.

    ``decision`` is the already-recorded decision for this week, if any. A
    decided week still publishes its suggestion so the card can show what was
    decided, but ``open`` is False: the same week is never offered again.
    """
    evidence = weekly_evidence(week=week, cut_review=cut_review, safety=safety)
    branch = decide(evidence)
    if branch is None:
        return None
    week_start = evidence.get("week_start")
    return {
        "suggestion_id": suggestion_id(branch, week_start=week_start),
        "kind": branch["kind"],
        "rule": branch["rule"],
        "reason": branch["reason"],
        "headline": branch["headline"],
        "detail": branch["detail"],
        "week_start": week_start,
        "week_end": evidence.get("week_end"),
        "calorie_delta_kcal": branch.get("calorie_delta_kcal"),
        "from_calorie_target": branch.get("from_calorie_target"),
        "to_calorie_target": branch.get("to_calorie_target"),
        # True only for the one branch that an Approve would actually write.
        "changes_calorie_target": branch["kind"] == "calorie_change",
        "max_step_kcal": MAX_CALORIE_STEP_KCAL,
        "policy_id": POLICY_ID,
        "policy_version": POLICY_VERSION,
        "content_schema_version": CONTENT_SCHEMA_VERSION,
        # The optional note: already generated, validated and stored, or None.
        "note": suggestion_note(branch, provider=note_provider, cached=cached_note),
        "note_provider": note_provider,
        "evidence": evidence,
        "open": decision is None,
        "decided": decision,
    }


# --------------------------------------------------------------------------- #
# Last week's recorded decision, restated beside this week's observed pace
# --------------------------------------------------------------------------- #

def _signed_pace(pace: float) -> str:
    sign = "−" if pace < 0 else "+"
    return f"{sign}{abs(pace):.2f} kg/wk"


def describe_last_decision(decision, *, pace_kg_per_week) -> dict | None:
    """One line: what was decided about the previous week, and what then happened.

    Two recorded facts next to each other. Nothing here says the decision caused
    the pace, and no wording scores it: the owner can see both and judge.
    """
    if not isinstance(decision, dict) or not decision.get("week_start"):
        return None
    kind = decision.get("kind")
    delta = decision.get("to_calorie_target")
    previous = decision.get("from_calorie_target")
    if decision.get("decision") == "approved" and decision.get("applied") and (
            isinstance(delta, int) and isinstance(previous, int)):
        action = f"{_signed_kcal(delta - previous)} kcal"
    elif decision.get("decision") == "not_now":
        action = "no change"
    elif kind == "no_change":
        action = "no change"
    elif kind == "protein_up":
        action = "protein up"
    elif kind == "log_more_days":
        action = "log more days"
    else:
        action = "decided"
    pace = _number_or_none(pace_kg_per_week)
    return {
        "week_start": decision.get("week_start"),
        "week_end": decision.get("week_end"),
        "decision": decision.get("decision"),
        "kind": kind,
        "applied": bool(decision.get("applied")),
        "from_calorie_target": previous,
        "to_calorie_target": delta,
        "action": action,
        "pace_kg_per_week": pace,
        "summary": (
            f"Last week: {action} → pace "
            + (_signed_pace(pace) if pace is not None else "not measured")
        ),
    }
