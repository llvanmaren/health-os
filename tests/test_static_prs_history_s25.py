"""The shipped PR tag and history numbers, read off the delivered assets (S25).

Backlog B8 and B9 of the 2026-11-04 visual review: the ``.set-pr`` slot existed
but could not fire on a volume day, a history row showed "17 sets" and nothing
else, and eighteen cardio rows pushed Recent thousands of pixels down the page.
These assertions are about the files the browser is actually served.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / "app/static/styles.css").read_text()
APP = (ROOT / "app/static/app.js").read_text()
CARDIO = APP[APP.index("// >>> CARDIO_SESSIONS"):APP.index("// <<< CARDIO_SESSIONS")]


def _function(name: str, until: str) -> str:
    return APP[APP.index(f"function {name}("):APP.index(f"function {until}(")]


def test_the_session_badge_can_fire_on_a_rep_best_not_only_an_all_time_load() -> None:
    records = _function("updateWorkoutRecords", "saveWorkoutAsTemplate")
    assert "workoutRepBestAtOrAbove(group, reps)" in records
    assert "`${reps}-rep best`" in records
    # The all-time heaviest load is heaviest at every rep count, so the rep
    # claim is only printed when it is the one that was earned.
    assert "const repPr = !loadPr && repBest != null && weight > repBest;" in records
    # The three original claims keep their exact wording.
    assert "claims.push('load')" in records
    assert "claims.push('estimated 1RM')" in records
    assert "`PR · ${claims.join(' & ')}`" in records


def test_an_unknown_rep_baseline_is_never_read_as_zero() -> None:
    """Otherwise every first completed set of a known exercise claims a record."""
    helper = _function("workoutRepBestAtOrAbove", "updateWorkoutRecords")
    assert "if (!counts.length) return null;" in helper
    assert "Number(key) >= reps" in helper


def test_the_rep_baseline_travels_with_the_resumed_draft() -> None:
    """A session resumed from a draft must compare with what it started with."""
    assert "group.dataset.repBests = JSON.stringify(record?.rep_bests ?? {});" in APP
    assert "group.dataset.repBests = values.record_baseline.rep_bests ?? '{}';" in APP
    assert "rep_bests: group.dataset.repBests" in APP


def test_the_finish_review_tags_the_record_it_already_decided() -> None:
    review = _function("renderReviewExercise", "renderPostWorkoutReviewData")
    assert "item.observation === 'pr'" in review
    assert '<span class="record-tag"' in review
    # The tag says which comparison it is making, because the review's own
    # window is recent sessions rather than all of history.
    assert "recent sessions this review compares" in review


def test_an_opened_history_row_shows_the_top_set_per_exercise() -> None:
    history = _function("renderWorkoutHistory", "workoutHistoryTopSet")
    assert 'class="workout-detail-sets"' in history
    assert "workoutHistoryExerciseLines(item)" in history
    assert 'class="workout-detail-exercise"' in history
    assert 'class="workout-detail-top"' in history
    # A row whose sets were never loaded still says so rather than claiming
    # the session had no exercises.
    assert "Open Edit to review exercises." in history
    assert "No exercises logged." in history
    top = _function("workoutHistoryTopSet", "workoutHistoryExerciseLines")
    assert "workoutWeightFromKg(loaded.weight)" in top
    assert "${bodyweight.reps} reps" in top
    assert "No performed set" in top


def test_a_history_row_tags_the_records_the_server_proved() -> None:
    history = _function("renderWorkoutHistory", "workoutHistoryTopSet")
    assert 'class="record-tag" title="${escapeHtml(String(prCount))} personal record' in history
    lines = _function("workoutHistoryExerciseLines", "workoutWeekWindow")
    assert "Array.isArray(item.records) ? item.records : []" in lines
    claims = _function("recordClaimText", "workoutHistoryExerciseLines")
    assert "every set logged before this session" in claims
    # Every owner-entered exercise name in the opened row goes through the
    # shared escaper, like the collapsed summary does.
    assert history.count("escapeHtml") >= 6
    assert "${line.exercise}" not in history
    assert "${line.top}" not in history


def test_the_cut_review_prints_a_new_best_only_from_the_servers_record() -> None:
    lifts = APP[APP.index("var lifts = !Array.isArray(cut.key_lifts)"):APP.index("const goalCopy = cutReviewGoal(cut);")]
    assert "lift.record" in lifts
    assert "cut-review-lift-record" in lifts
    assert "New best · " in lifts
    assert "heaviest for the reps" in lifts
    assert "most reps" in lifts
    # No client-side derivation: the line exists only when the server sent a
    # record with claims in it.
    assert "Array.isArray(lift.record.claims) ? lift.record.claims : []" in lifts


def test_the_cardio_list_shows_the_latest_three_and_says_what_it_is_hiding() -> None:
    assert "const CARDIO_COLLAPSED_COUNT = 3;" in CARDIO
    rendered = CARDIO[CARDIO.index("function renderCardioSessions"):CARDIO.index("function setCardioFormVisible")]
    assert "sessions.slice(0, CARDIO_COLLAPSED_COUNT)" in rendered
    assert "All cardio (" in rendered
    assert "older session${hidden === 1 ? '' : 's'} not shown" in rendered
    assert 'aria-expanded="${collapsed ? \'false\' : \'true\'}"' in rendered
    # The control appears only when there is something to collapse.
    assert "const collapsible = sessions.length > CARDIO_COLLAPSED_COUNT;" in rendered
    # The pressed control is replaced by the re-render, so focus is handed on.
    assert ".cardio-list-toggle')?.focus({ preventScroll: true })" in rendered


def test_the_cardio_toggle_mints_no_element_id_and_no_session_id() -> None:
    """The row-id inventory of test_task8_shared_primitives_v82 stays exact."""
    assert re.findall(r"\bid=\"([^\"\n]*)\"", CARDIO) == ["${escapeHtml(String(item.id))}"] * 3
    assert not re.search(r'(?<![\w-])id="', CARDIO)
    handler = APP[APP.index("$('#cardio-list').addEventListener"):]
    handler = handler[:handler.index("});")]
    # Decided before the session-id guard, which would refuse a control that
    # addresses no session.
    assert handler.index("toggle-cardio-list") < handler.index("Number(button.dataset.id)")


def test_one_tag_spelling_is_declared_once_for_every_surface_that_claims_a_record() -> None:
    assert CSS.count(".record-tag {") == 1
    rule = CSS[CSS.index(".record-tag {"):CSS.index("\n", CSS.index(".record-tag {"))]
    assert "color: var(--success)" in rule and "background: var(--success-bg)" in rule
    # The same two tokens the live set badge has always used, so dark mode and
    # the contrast sweep need no second pair.
    assert "color: var(--success); background: var(--success-bg);" in CSS[
        CSS.index("#workouts-panel .set-pr {"):CSS.index("#workouts-panel .done-set {")]
    for selector in (".workout-detail-sets {", ".workout-detail-exercise {",
                     ".workout-detail-top {", ".cut-review-lift-record {",
                     ".list-row-title {", ".cardio-list-toggle {"):
        assert CSS.count(selector) == 1, selector


def test_no_new_type_size_drops_under_the_sheets_eleven_pixel_floor() -> None:
    sizes = [int(value) for value in re.findall(r"font-size: (\d+)px", CSS)]
    assert sizes and min(sizes) >= 11
