"""Real-DOM acceptance for PR detection and history numbers (S25, B8 + B9).

The static sweep in ``tests/test_static_prs_history_s25.py`` proves the shipped
source says the right things; this drives the shipped renderers in Chromium with
the real stylesheet and asserts what the owner would actually see. Static assets
come from disk and every ``/api/*`` call is stubbed, so nothing here touches a
database or real health data.
"""
from __future__ import annotations

import pytest
from playwright.sync_api import expect

from tests.test_browser_session_expiry_v70 import _route_api, browser, shell_server  # noqa: F401
from tests.test_browser_workout_previous_provenance import _page

# One exercise with seven weeks of progression behind it: the owner's heaviest
# single is 140 kg and the best estimate comes from that same single, so neither
# all-time number can see an extra rep at 100 kg.
LIBRARY = """() => {
    exerciseLibrary = [{name: 'Synthetic squat', best_weight_kg: 140, best_e1rm_kg: 144.7,
        rep_bests: {'1': 140, '5': 120, '8': 100}}];
    exerciseLibraryReady = true;
    addExerciseGroup('Synthetic squat', 1);
}"""


def _complete(page, weight, reps):
    page.evaluate(
        """({weight, reps}) => {
            setWorkoutWeightInputFromKg(document.querySelector('.set-weight'), weight);
            document.querySelector('.set-reps').value = String(reps);
        }""",
        {"weight": weight, "reps": reps},
    )
    page.locator(".done-set").first.click()


@pytest.mark.parametrize("weight,reps,expected", [
    (100, 9, "PR · 9-rep best"),
    (105, 8, "PR · 8-rep best"),
    (100, 8, None),
    (100, 5, None),
    (145, 1, "PR · load & estimated 1RM"),
])
def test_the_badge_fires_on_a_rep_best_the_all_time_numbers_cannot_see(
        browser, shell_server, weight, reps, expected):
    page, _ = _page(browser, shell_server)
    try:
        page.evaluate(LIBRARY)
        badge = page.locator(".set-pr")
        expect(badge).to_be_hidden()
        _complete(page, weight, reps)
        if expected:
            expect(badge).to_have_text(expected)
            expect(badge).to_be_visible()
            assert "heaviest load for this many reps or more" in badge.get_attribute("title")
        else:
            expect(badge).to_be_hidden()
        # Un-completing the set withdraws the claim, as it always has.
        page.locator(".done-set").first.click()
        expect(badge).to_be_hidden()
    finally:
        page.close()


def test_an_exercise_with_no_recorded_rep_counts_claims_no_rep_record(browser, shell_server):
    """An absent baseline is unknown, not zero — otherwise every set is a PR."""
    page, _ = _page(browser, shell_server)
    try:
        page.evaluate("""() => {
            exerciseLibrary = [{name: 'Synthetic squat', best_weight_kg: 140, best_e1rm_kg: 144.7}];
            exerciseLibraryReady = true;
            addExerciseGroup('Synthetic squat', 1);
        }""")
        _complete(page, 100, 9)
        expect(page.locator(".set-pr")).to_be_hidden()
    finally:
        page.close()


def test_the_rep_baseline_survives_a_resumed_draft(browser, shell_server):
    page, _ = _page(browser, shell_server)
    try:
        page.evaluate(LIBRARY)
        _complete(page, 100, 9)
        expect(page.locator(".set-pr")).to_have_text("PR · 9-rep best")
        page.evaluate("saveWorkoutDraft(); setWorkoutActive(false); exerciseLibrary = []; restoreWorkoutDraft()")
        expect(page.locator(".set-pr").first).to_have_text("PR · 9-rep best")
    finally:
        page.close()


def _workouts_page(browser, shell_server):
    page = browser.new_page(viewport={"width": 430, "height": 932})
    _route_api(page, {"expired": False})
    page.goto(shell_server, wait_until="load")
    page.wait_for_selector("#app-card:not(.hidden)")
    page.locator('[data-target="workouts-panel"]').click()
    # The tab's own loads land in these two lists; let them finish, or the
    # synthetic render below is quietly replaced by the stubbed empty payload.
    page.wait_for_selector("#workout-history p.muted")
    page.wait_for_selector("#cardio-list p.muted")
    return page


HISTORY = [
    {"id": 51, "date": "2026-11-04", "title": "Lower A", "set_count": 7,
     "records": [{"exercise": "Squat", "metric": "e1rm", "claims": ["load", "e1rm"]}],
     "sets": [{"exercise": "Squat", "set_index": 1, "reps": 5, "weight_kg": 142.5},
              {"exercise": "Squat", "set_index": 2, "reps": 8, "weight_kg": 120},
              {"exercise": "Pull-up", "set_index": 1, "reps": 12, "weight_kg": None}]},
    {"id": 52, "date": "2026-11-02", "title": "Upper B", "set_count": 4, "records": [],
     "sets": [{"exercise": "Bench", "set_index": 1, "reps": 5, "weight_kg": 100}]},
]


def test_an_opened_history_row_shows_the_top_set_and_tags_the_record(browser, shell_server):
    page = _workouts_page(browser, shell_server)
    try:
        page.evaluate("items => renderWorkoutHistory(items)", HISTORY)
        first = page.locator("#workout-history details").first
        first.locator("summary").click()
        rows = first.locator(".workout-detail-sets li")
        expect(rows).to_have_count(2)
        expect(rows.first).to_contain_text("Squat")
        expect(rows.first.locator(".workout-detail-top")).to_have_text("142.5 kg × 5")
        expect(rows.first.locator(".record-tag")).to_be_visible()
        # Bodyweight work is reported in reps and carries no load or estimate.
        expect(rows.nth(1).locator(".workout-detail-top")).to_have_text("12 reps")
        expect(rows.nth(1).locator(".record-tag")).to_have_count(0)
        # The collapsed summary says a record is in there before it is opened.
        expect(first.locator("summary .record-tag")).to_be_visible()
        second = page.locator("#workout-history details").nth(1)
        expect(second.locator("summary .record-tag")).to_have_count(0)
        # The numbers are readable without horizontal scrolling at 430 px.
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        # A row whose sets were never read keeps the honest fallback.
        page.evaluate("items => renderWorkoutHistory(items)",
                      [{"id": 53, "date": "2026-11-01", "title": "Unknown", "set_count": 3}])
        page.locator("#workout-history details").first.locator("summary").click()
        expect(page.locator("#workout-history .workout-detail-copy"))\
            .to_have_text("Open Edit to review exercises.")
    finally:
        page.close()


def test_the_unit_toggle_reaches_the_numbers_in_a_history_row(browser, shell_server):
    page = _workouts_page(browser, shell_server)
    try:
        page.evaluate("items => { setWorkoutWeightUnit('lb'); renderWorkoutHistory(items); }", HISTORY)
        page.locator("#workout-history details").first.locator("summary").click()
        expect(page.locator(".workout-detail-top").first).to_have_text("314.2 lb × 5")
    finally:
        page.close()


def _cardio(count):
    return [{"id": index, "date": f"2026-11-{index:02d}", "activity": "walk",
             "duration_min": 30 + index, "distance_km": None, "effort": "easy", "note": ""}
            for index in range(count, 0, -1)]


def test_the_cardio_list_collapses_to_the_latest_three(browser, shell_server):
    page = _workouts_page(browser, shell_server)
    try:
        page.evaluate("sessions => renderCardioSessions(sessions)", _cardio(5))
        rows = page.locator("#cardio-list details")
        expect(rows).to_have_count(3)
        expect(rows.first).to_contain_text("35 min")
        toggle = page.locator("#cardio-list .cardio-list-toggle")
        expect(toggle).to_have_text("All cardio (5)")
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(page.locator("#cardio-list .cardio-list-count")).to_have_text("2 older sessions not shown")
        toggle.click()
        expect(rows).to_have_count(5)
        toggle = page.locator("#cardio-list .cardio-list-toggle")
        expect(toggle).to_have_text("Latest 3 only")
        expect(toggle).to_have_attribute("aria-expanded", "true")
        expect(page.locator("#cardio-list .cardio-list-count")).to_have_count(0)
        # The control the tap replaced hands focus to its successor.
        assert page.evaluate("document.activeElement.classList.contains('cardio-list-toggle')")
        toggle.click()
        expect(page.locator("#cardio-list details")).to_have_count(3)
    finally:
        page.close()


def test_a_short_cardio_list_offers_no_control_at_all(browser, shell_server):
    page = _workouts_page(browser, shell_server)
    try:
        page.evaluate("sessions => renderCardioSessions(sessions)", _cardio(3))
        expect(page.locator("#cardio-list details")).to_have_count(3)
        expect(page.locator("#cardio-list .cardio-list-toggle")).to_have_count(0)
        page.evaluate("renderCardioSessions([])")
        expect(page.locator("#cardio-list .cardio-list-toggle")).to_have_count(0)
        expect(page.locator("#cardio-list p.muted")).to_contain_text("No cardio logged yet")
    finally:
        page.close()


def test_the_finish_review_tags_the_record_and_nothing_else(browser, shell_server):
    page = _workouts_page(browser, shell_server)
    try:
        page.evaluate("""review => renderPostWorkoutReviewData(review)""", {
            "exercises": [
                {"exercise": "Squat", "observation": "pr", "observation_label": "Estimated 1RM PR",
                 "metric": "e1rm", "this_session": {"weight_kg": 142.5, "reps": 5, "e1rm_kg": 166.3,
                                                    "set_count": 3},
                 "previous": {"date": "2026-10-28", "weight_kg": 140, "reps": 5, "e1rm_kg": 163.3},
                 "suggestion": "New best here."},
                {"exercise": "Bench", "observation": "stall", "observation_label": "Matched last session",
                 "metric": "e1rm", "this_session": {"weight_kg": 100, "reps": 5, "e1rm_kg": 116.7,
                                                    "set_count": 3},
                 "previous": {"date": "2026-10-28", "weight_kg": 100, "reps": 5, "e1rm_kg": 116.7},
                 "suggestion": "Same as last time."},
            ],
            "summary": {"headline": "1 PR, 1 matched"},
            "provenance": "Computed from your logged sets.",
        })
        items = page.locator("#post-workout-review .review-exercise")
        expect(items).to_have_count(2)
        expect(items.first.locator(".record-tag")).to_have_text("PR")
        expect(items.nth(1).locator(".record-tag")).to_have_count(0)
        expect(items.first.locator(".review-mark")).to_contain_text("Estimated 1RM PR")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    finally:
        page.close()
