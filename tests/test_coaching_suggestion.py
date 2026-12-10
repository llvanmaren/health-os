"""The one weekly coaching suggestion — pure rules (issue #29, S13).

The rule table in ``app/coaching_suggestion.py`` is the only thing allowed to
turn the Weekly Review's observations into a suggestion. These tests walk every
branch of it, pin the hard ±150 kcal cap, and prove the branches that *refuse*
to suggest: a recorded safety concern, an unanswered goal with no own target,
and a week with too little logging to act on.

Nothing here writes, and nothing here may read a decision as success or failure.
"""

from datetime import date, timedelta

import pytest

from app import coaching_suggestion as cs
from app import weekly_review as wr


# --------------------------------------------------------------------------- #
# Evidence: the week's own published numbers, and nothing else
# --------------------------------------------------------------------------- #

WEEK_START = date(2026, 10, 19)
WEEK_END = WEEK_START + timedelta(days=6)


def _week(*, food_days=6, weigh_ins=4, calories=3400.0, protein=180.0,
          calorie_target=3000, protein_target=160, protein_days=6, sessions=3):
    """One current-week summary shaped exactly like the review publishes it."""
    return {
        "start": WEEK_START.isoformat(),
        "end": WEEK_END.isoformat(),
        "workouts": {"completed_sessions": sessions},
        "body_weight": {"observations": weigh_ins},
        "nutrition": {
            "verified_average_calories": calories,
            "verified_average_protein_g": protein,
            "cut_goals": {
                "calorie_target": calorie_target,
                "protein_target_g": protein_target,
                "protein_goal_days": protein_days,
            },
        },
    }


def _cut(*, rate, direction="gain", target_rate=0.2, food_days=6,
         reference_weight=71.0):
    """A cut_review block for one week, built by the real summariser."""
    bands = wr.review_band(direction, target_rate_kg_per_week=target_rate,
                           reference_weight_kg=reference_weight)
    if target_rate is not None:
        position = wr.band_position(rate, wr.target_rate_band(target_rate))
    else:
        pct = None if rate is None else rate / reference_weight * 100
        position = wr.band_position(pct, wr.GOAL_REVIEW_BANDS.get(direction))
    return {
        "goal": direction,
        "target_rate_kg_per_week": target_rate,
        "bands": bands,
        "band_position": position,
        "change_kg_per_week": rate,
        "change_pct_per_week": None if rate is None else rate / reference_weight * 100,
        "food_days": food_days,
    }


CLEAR = {"state": "clear"}


def _decide(**over):
    week = _week(**{k: v for k, v in over.items() if k in {
        "food_days", "weigh_ins", "calories", "protein", "calorie_target",
        "protein_target", "protein_days", "sessions"}})
    cut = _cut(**{k: v for k, v in over.items() if k in {
        "rate", "direction", "target_rate", "reference_weight"}},
        food_days=over.get("food_days", 6))
    safety = over.get("safety", CLEAR)
    return cs.build_suggestion(week=week, cut_review=cut, safety=safety,
                               decision=over.get("decision"))


# --------------------------------------------------------------------------- #
# The rule table is the behaviour
# --------------------------------------------------------------------------- #

def test_the_rule_table_is_ordered_documented_and_exhaustive():
    codes = [code for code, _, _ in cs.RULE_TABLE]
    assert codes == list(cs.RULE_CODES)
    assert len(codes) == len(set(codes))
    kinds = {kind for _, _, kind in cs.RULE_TABLE if kind is not None}
    assert kinds == set(cs.SUGGESTION_KINDS)
    for code, rationale, kind in cs.RULE_TABLE:
        assert rationale and isinstance(rationale, str), code
        assert kind is None or kind in cs.SUGGESTION_KINDS, code


def test_a_recorded_safety_concern_earns_no_suggestion_at_all():
    assert _decide(rate=1.0, safety={"state": "abstained"}) is None


def test_an_unanswered_goal_with_no_own_target_earns_no_suggestion():
    # No band to miss, so nothing may be proposed: the card keeps its existing
    # pointer into Settings instead of inventing a verdict.
    assert _decide(rate=0.5, direction="unknown", target_rate=None) is None


@pytest.mark.parametrize("food_days,weigh_ins,reason", [
    (0, 4, "food_days"),
    (4, 4, "food_days"),
    (5, 0, "weigh_ins"),
    (5, 3, "weigh_ins"),
])
def test_too_little_logging_says_what_is_missing_and_proposes_no_number(
        food_days, weigh_ins, reason):
    suggestion = _decide(rate=1.0, food_days=food_days, weigh_ins=weigh_ins)
    assert suggestion["kind"] == "log_more_days"
    assert suggestion["reason"] == reason
    assert suggestion["headline"] == "Log more days first"
    assert suggestion["calorie_delta_kcal"] is None
    assert suggestion["to_calorie_target"] is None
    assert suggestion["changes_calorie_target"] is False


def test_missing_logging_counts_are_unknown_not_zero():
    week = _week()
    week["body_weight"]["observations"] = None
    cut = _cut(rate=1.0)
    cut["food_days"] = None
    suggestion = cs.build_suggestion(week=week, cut_review=cut, safety=CLEAR)
    assert (suggestion["kind"], suggestion["reason"]) == ("log_more_days", "food_days")
    assert "no days" in suggestion["detail"]


def test_a_missed_band_with_no_saved_calorie_goal_asks_for_the_goal_first():
    suggestion = _decide(rate=1.0, calorie_target=None)
    assert suggestion["kind"] == "log_more_days"
    assert suggestion["reason"] == "calorie_target_missing"
    assert "No calorie goal is saved" in suggestion["detail"]


@pytest.mark.parametrize("rate,delta", [
    # Own band is +0.1..+0.3 kg/week, so its width is 0.2.
    (0.35, -100),   # missed by 0.05: narrower than the band
    (0.49, -100),   # missed by 0.19: still narrower
    (0.50, -150),   # missed by exactly the band's own width
    (1.05, -150),   # far above: still capped at the large step
    (-0.1, 150),    # below the band: the target goes up
    (0.05, 100),    # missed by 0.05 below
])
def test_a_missed_band_moves_the_calorie_target_one_bounded_step(rate, delta):
    suggestion = _decide(rate=rate)
    assert suggestion["kind"] == "calorie_change"
    assert suggestion["rule"] == "pace_outside_band"
    assert suggestion["calorie_delta_kcal"] == delta
    assert suggestion["from_calorie_target"] == 3000
    assert suggestion["to_calorie_target"] == 3000 + delta
    assert suggestion["changes_calorie_target"] is True
    assert suggestion["headline"].endswith("kcal next week")


@pytest.mark.parametrize("rate", [-5.0, -1.5, 0.9, 2.0, 25.0])
def test_no_week_can_ever_move_the_target_by_more_than_the_cap(rate):
    suggestion = _decide(rate=rate)
    assert abs(suggestion["calorie_delta_kcal"]) <= cs.MAX_CALORIE_STEP_KCAL
    assert cs.MAX_CALORIE_STEP_KCAL == 150
    assert suggestion["max_step_kcal"] == 150


@pytest.mark.parametrize("direction,rate,delta", [
    # Without an own rate the generic percent band decides the side. At 71 kg,
    # 0.25 %/week is about 0.1775 kg and 1.0 %/week about 0.71 kg.
    ("lose", 0.5, -150),      # gained while cutting: above the loss band
    ("lose", -1.2, 100),      # lost faster than the band: below it, eat more
    ("gain", 0.9, -150),      # gained far faster than the lean-bulk band
    ("maintain", 0.6, -150),  # drifting up
    ("maintain", -0.6, 150),  # drifting down
])
def test_the_generic_goal_band_decides_the_side_when_no_own_rate_is_set(
        direction, rate, delta):
    suggestion = _decide(rate=rate, direction=direction, target_rate=None)
    assert suggestion["kind"] == "calorie_change"
    assert suggestion["calorie_delta_kcal"] == delta


def test_a_calorie_floor_is_never_crossed_by_a_suggestion():
    suggestion = _decide(rate=1.0, calorie_target=cs.MIN_SUGGESTED_CALORIE_TARGET)
    assert suggestion["kind"] == "no_change"
    assert suggestion["rule"] == "calorie_floor_reached"
    assert str(cs.MIN_SUGGESTED_CALORIE_TARGET) in suggestion["detail"]
    assert suggestion["to_calorie_target"] is None


def test_a_step_that_would_cross_the_floor_is_clamped_to_it_not_past_it():
    suggestion = _decide(rate=1.0, calorie_target=cs.MIN_SUGGESTED_CALORIE_TARGET + 40)
    assert suggestion["to_calorie_target"] == cs.MIN_SUGGESTED_CALORIE_TARGET
    assert suggestion["calorie_delta_kcal"] == -40


def test_an_on_pace_week_behind_on_protein_asks_for_protein_not_calories():
    suggestion = _decide(rate=0.2, protein_days=2)
    assert suggestion["kind"] == "protein_up"
    assert suggestion["rule"] == "protein_behind"
    assert "2 of 7 days" in suggestion["detail"]
    assert "160 g" in suggestion["detail"]
    assert suggestion["to_calorie_target"] is None


def test_protein_is_only_judged_against_an_explicitly_saved_goal():
    suggestion = _decide(rate=0.2, protein_target=None, protein_days=None)
    assert suggestion["kind"] == "no_change"
    assert suggestion["rule"] == "on_track"


def test_an_on_pace_week_on_track_for_protein_changes_nothing():
    suggestion = _decide(rate=0.2)
    assert suggestion["kind"] == "no_change"
    assert suggestion["rule"] == "on_track"
    assert suggestion["headline"] == "No change — keep going"
    assert suggestion["calorie_delta_kcal"] is None


def test_every_suggestion_quotes_only_numbers_from_its_own_evidence():
    suggestion = _decide(rate=1.05)
    evidence = suggestion["evidence"]
    assert evidence["week_start"] == WEEK_START.isoformat()
    assert evidence["observed_rate"] == 1.05
    assert evidence["band_unit"] == "kg_per_week"
    assert (evidence["band_low"], evidence["band_high"]) == (0.1, 0.3)
    assert evidence["food_days"] == 6 and evidence["weigh_ins"] == 4
    assert evidence["calorie_target"] == 3000
    # Workouts are recorded context; no branch turns on them.
    assert evidence["completed_sessions"] == 3
    assert "3000" in suggestion["detail"] and "2850" in suggestion["detail"]


def test_the_identity_is_deterministic_and_changes_with_the_numbers():
    first = _decide(rate=1.05)["suggestion_id"]
    assert first == _decide(rate=1.05)["suggestion_id"]
    assert len(first) == 16 and first.islower()
    # A different step is a different suggestion.
    assert _decide(rate=0.35)["suggestion_id"] != first
    # So is a different kind.
    assert _decide(rate=0.2)["suggestion_id"] != first


def test_a_decided_week_still_publishes_its_suggestion_but_is_closed():
    decision = {"week_start": WEEK_START.isoformat(), "decision": "approved",
                "kind": "calorie_change", "applied": True,
                "from_calorie_target": 3000, "to_calorie_target": 2850}
    open_suggestion = _decide(rate=1.05)
    assert open_suggestion["open"] is True and open_suggestion["decided"] is None
    closed = _decide(rate=1.05, decision=decision)
    assert closed["open"] is False
    assert closed["decided"] == decision
    assert closed["suggestion_id"] == open_suggestion["suggestion_id"]


# --------------------------------------------------------------------------- #
# The step 2 seam is named and off
# --------------------------------------------------------------------------- #

def test_the_optional_note_slot_is_still_off_by_default():
    assert cs.NOTE_PROVIDERS == ("off", "anthropic")
    assert cs.DEFAULT_NOTE_PROVIDER == "off"
    suggestion = _decide(rate=1.05)
    assert suggestion["note"] is None
    assert suggestion["note_provider"] == "off"
    assert cs.suggestion_note(suggestion) is None
    assert cs.suggestion_note(suggestion, provider="off") is None
    # The off provider ignores a note even if one is somehow handed to it.
    assert cs.suggestion_note(suggestion, provider="off", cached="Solid week.") is None
    # An unknown provider is refused rather than silently treated as off.
    with pytest.raises(NotImplementedError):
        cs.suggestion_note(suggestion, provider="claude")


def test_a_provider_note_is_only_ever_text_the_server_already_accepted():
    suggestion = _decide(rate=1.05)
    assert cs.suggestion_note(suggestion, provider="anthropic") is None
    assert cs.suggestion_note(suggestion, provider="anthropic", cached="") is None
    assert cs.suggestion_note(suggestion, provider="anthropic", cached=7) is None
    assert cs.suggestion_note(
        suggestion, provider="anthropic", cached="Solid week.") == "Solid week."


def test_a_cached_note_never_changes_a_number_or_the_suggestions_identity():
    plain = _decide(rate=1.05)
    with_note = cs.build_suggestion(
        week=_week(), cut_review=_cut(rate=1.05), safety=CLEAR,
        note_provider="anthropic", cached_note="Solid week.",
    )
    assert with_note["note"] == "Solid week."
    assert with_note["note_provider"] == "anthropic"
    assert {key: value for key, value in with_note.items()
            if key not in ("note", "note_provider")} == {
        key: value for key, value in plain.items()
        if key not in ("note", "note_provider")}


# --------------------------------------------------------------------------- #
# Last week's decision beside this week's pace — two facts, no causal claim
# --------------------------------------------------------------------------- #

def test_last_weeks_decision_is_restated_with_this_weeks_observed_pace():
    line = cs.describe_last_decision(
        {"week_start": "2026-10-12", "week_end": "2026-10-18", "decision": "approved",
         "kind": "calorie_change", "applied": True,
         "from_calorie_target": 2900, "to_calorie_target": 3000},
        pace_kg_per_week=0.22,
    )
    assert line["summary"] == "Last week: +100 kcal → pace +0.22 kg/wk"
    assert line["action"] == "+100 kcal"
    assert line["pace_kg_per_week"] == 0.22


def test_a_declined_suggestion_reads_as_no_change_and_a_lost_pace_as_unmeasured():
    declined = cs.describe_last_decision(
        {"week_start": "2026-10-12", "decision": "not_now", "kind": "calorie_change",
         "applied": False, "from_calorie_target": None, "to_calorie_target": None},
        pace_kg_per_week=-0.4,
    )
    assert declined["summary"] == "Last week: no change → pace −0.40 kg/wk"
    unmeasured = cs.describe_last_decision(
        {"week_start": "2026-10-12", "decision": "approved", "kind": "protein_up",
         "applied": False},
        pace_kg_per_week=None,
    )
    assert unmeasured["summary"] == "Last week: protein up → pace not measured"
    assert cs.describe_last_decision(None, pace_kg_per_week=0.2) is None


def test_no_wording_anywhere_claims_a_decision_produced_a_result():
    words = []
    for rate in (1.05, 0.35, 0.2, -1.0):
        for protein_days in (1, 6):
            suggestion = _decide(rate=rate, protein_days=protein_days)
            if suggestion:
                words += [suggestion["headline"], suggestion["detail"]]
    words.append(cs.describe_last_decision(
        {"week_start": "2026-10-12", "decision": "approved", "kind": "calorie_change",
         "applied": True, "from_calorie_target": 2900, "to_calorie_target": 3000},
        pace_kg_per_week=0.22)["summary"])
    joined = " ".join(words).lower()
    for banned in ("worked", "failed", "caused", "because", "effective", "helped",
                   "success", "proved", "thanks to", "result of"):
        assert banned not in joined, banned
