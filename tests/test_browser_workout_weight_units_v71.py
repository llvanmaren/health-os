"""Real-Chromium checks for non-destructive workout kg/lb switching."""

from tests.test_browser_session_expiry_v70 import _signed_in_page, browser, shell_server  # noqa: F401


def test_lb_preference_converts_visible_input_but_keeps_canonical_kg(browser, shell_server):
    page, _ = _signed_in_page(browser, shell_server)
    try:
        page.evaluate("localStorage.setItem('health-os-workout-weight-unit-v1', 'lb')")
        page.reload(wait_until="load")
        page.wait_for_selector("#app-card:not(.hidden)", timeout=15000)
        assert page.get_attribute('[data-workout-weight-unit="lb"]', "aria-pressed") == "true"

        # Enter the tab through navigation before activating the synthetic session.
        page.click('[data-target="workouts-panel"]')
        page.evaluate("""() => {
            setWorkoutActive(true);
            document.querySelector('#workouts-panel').classList.remove('hidden');
            document.querySelector('#workout-form').classList.remove('hidden');
            document.querySelector('#sets').replaceChildren();
            addExerciseGroup('Bench press', 0);
            addSetToGroup(document.querySelector('.exercise-block'), 'Bench press', { set_index: 1, weight_kg: 100, reps: 5 });
        }""")
        assert page.input_value(".set-weight") == "220.5"
        assert page.text_content(".weight-unit-label") == "lb"

        page.evaluate("document.querySelector('.set-weight').value = '135'")
        assert page.evaluate("workoutSets()[0].weight_kg") == 61.235
        page.locator('.workout-options').evaluate('n=>n.open=true')
        page.click('[data-workout-weight-unit="kg"]')
        assert page.input_value(".set-weight") == "61.235"
        page.locator('.workout-options').evaluate('n=>n.open=true')
        page.click('[data-workout-weight-unit="lb"]')
        assert page.input_value(".set-weight") == "135"
        assert page.evaluate("JSON.parse(localStorage.getItem('personal-health-os-active-workout-v2')).sets[0].weight_kg") == 61.235
    finally:
        page.close()


def test_unit_toggle_is_touch_sized_and_does_not_mutate_previous_kg(browser, shell_server):
    page, _ = _signed_in_page(browser, shell_server)
    try:
        # Enter the tab through navigation before activating the synthetic session.
        page.click('[data-target="workouts-panel"]')
        page.evaluate("""() => {
            setWorkoutActive(true);
            document.querySelector('#workouts-panel').classList.remove('hidden');
            document.querySelector('#workout-form').classList.remove('hidden');
            document.querySelector('#sets').replaceChildren();
            addExerciseGroup('Row', 0);
            addSetToGroup(document.querySelector('.exercise-block'), 'Row', { set_index: 1, weight_kg: 50, reps: 8 });
        }""")
        page.locator('.workout-options').evaluate('n=>n.open=true')
        page.click('[data-workout-weight-unit="lb"]')
        assert page.get_attribute(".previous-value", "data-weight-kg") == "50"
        assert "110.2 lb" in page.text_content(".previous-value")
        page.locator('.workout-options').evaluate('n=>n.open=true')
        page.click('[data-workout-weight-unit="kg"]')
        assert page.input_value('.set-weight') == '50'
        assert page.evaluate('workoutSets()[0].weight_kg') == 50
        box = page.locator('[data-workout-weight-unit="lb"]').bounding_box()
        assert box and box["width"] >= 44 and box["height"] >= 44
    finally:
        page.close()


def test_editing_existing_workout_and_review_respect_lb_preference(browser, shell_server):
    page, _ = _signed_in_page(browser, shell_server)
    try:
        page.evaluate("setWorkoutWeightUnit('lb')")
        page.evaluate("""() => applyWorkoutToForm({
            id: 7,
            date: '2026-09-03',
            title: 'Existing workout',
            notes: '',
            sets: [{ exercise: 'Bench press', set_index: 1, weight_kg: 61.235, reps: 5 }]
        })""")
        assert page.input_value('.set-weight') == '135'
        assert page.evaluate('workoutSets()[0].weight_kg') == 61.235
        assert page.evaluate("reviewSetLine({weight_kg: 61.235, reps: 5, e1rm_kg: 70})") == '135 lb × 5 · e1RM 154.3 lb'
        assert page.evaluate("formatSet({weight_kg: 61.235, reps: 5, estimated_1rm_kg: 70})") == '135 lb × 5 · est. 1RM 154.3 lb'
    finally:
        page.close()


def test_explicit_null_bodyweight_survives_edit_and_draft_resume(browser, shell_server):
    page, _ = _signed_in_page(browser, shell_server)
    try:
        page.evaluate("""() => {
            exerciseLibrary = [{name: 'Pull-up', latest_sets: [{set_index: 1, weight_kg: 20, reps: 5}]}];
            applyWorkoutToForm({
                id: 8, date: '2026-09-03', title: 'Bodyweight', notes: '',
                sets: [{exercise: 'Pull-up', set_index: 1, weight_kg: null, reps: 8}]
            });
        }""")
        assert page.input_value('.set-weight') == ''
        assert page.evaluate('workoutSets()[0].weight_kg') is None

        page.evaluate("""() => applyWorkoutToForm({
            id: 9, date: '2026-09-03', title: 'Explicit zero', notes: '',
            sets: [{exercise: 'Pull-up', set_index: 1, weight_kg: 0, reps: 8}]
        })""")
        assert page.input_value('.set-weight') == '0'
        assert page.evaluate('workoutSets()[0].weight_kg') == 0

        restored = page.evaluate("""() => {
            setWorkoutActive(false);
            document.querySelector('#sets').replaceChildren();
            localStorage.setItem('personal-health-os-active-workout-v2', JSON.stringify({
                active: true, date: '2026-09-03', title: 'Bodyweight draft', notes: '',
                sets: [{exercise: 'Pull-up', set_index: 1, weight_kg: null, reps: 9}]
            }));
            return restoreWorkoutDraft();
        }""")
        assert restored is True
        assert page.input_value('.set-weight') == ''
        assert page.evaluate('workoutSets()[0].weight_kg') is None
    finally:
        page.close()


def test_toggle_rerenders_existing_progress_review_and_picker_metadata(browser, shell_server):
    page, _ = _signed_in_page(browser, shell_server)
    try:
        page.evaluate("""() => {
            const status = {nutrition: null, latest_weight: null, latest_workout: null, goals: {}, trends: {
                exercise_progression: [{exercise: 'Bench', latest: {weight_kg: 100, reps: 5}, best: {weight_kg: 100, reps: 5}}]
            }};
            renderStatus(status);
            latestPostWorkoutReview = {summary: {headline: 'Top set 100 kg'}, exercises: [{
                exercise: 'Bench', observation: 'progress', observation_label: 'Progress',
                this_session: {weight_kg: 100, reps: 5, e1rm_kg: 110, set_count: 1},
                previous: null, suggestion: 'Try 102.5 kg',
            }], provenance: 'Compared with 100 kg'};
            renderPostWorkoutReviewData(latestPostWorkoutReview);
            exerciseLibrary = [{name: 'Bench', latest_weight_kg: 100, latest_reps: 5}];
            renderExercisePickerList();
            setWorkoutWeightUnit('lb');
        }""")
        assert '220.5 lb × 5' in page.text_content('#status-summary')
        assert '220.5 lb × 5' in page.text_content('#post-workout-review')
        assert '226 lb' in page.text_content('#post-workout-review')
        assert '220.5 lb × 5' in page.text_content('#exercise-picker-list')
        assert ' kg' not in page.text_content('#post-workout-review')
    finally:
        page.close()
