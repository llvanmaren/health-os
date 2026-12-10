"""Active session presentation, synthetic shell only."""
import pytest
from tests.test_browser_workout_previous_provenance import _page
from tests.test_browser_session_expiry_v70 import browser, shell_server  # noqa: F401


@pytest.mark.parametrize("width", [390, 430, 1440])
def test_session_focus_pill_and_navigation(browser, shell_server, width):
    page, state = _page(browser, shell_server)
    try:
        page.set_viewport_size({"width": width, "height": 932})
        page.evaluate("""() => {
            addExerciseGroup('Bench press', 3);
            suggestedTargets = {'bench press': {available: true, kind: 'progress',
                target_display: '62.5 kg × 10', rationale: 'one more rep than last time',
                source: {date:'2026-07-10'}, history_count:2}};
            renderSuggestedTargetInto(document.querySelector('.exercise-block'));
        }""")
        pill = page.locator(".suggested-pill")
        # S35 (spec §2.6, §2.11): the arrow is an SVG, not a "↑" glyph.
        assert " ".join(pill.inner_text().split()) == "62.5 × 10"
        assert pill.locator("svg[aria-hidden=true]").count() == 1
        assert pill.get_attribute("aria-label") == "Suggested next: 62.5 kg × 10, one more rep than last time"
        title = page.locator(".exercise-head h3").bounding_box()
        hint = pill.bounding_box()
        assert abs(title["y"]+title["height"]/2-hint["y"]-hint["height"]/2) <= .5
        assert not page.locator(".suggested-explanation").is_visible()
        assert page.locator("#finish-workout").is_visible()
        assert page.locator("#save-workout").evaluate("n=>getComputedStyle(n).backgroundColor") != page.locator("#finish-workout").evaluate("n=>getComputedStyle(n).backgroundColor")
        before = page.evaluate("JSON.stringify(workoutSets())")
        pill.click()
        assert page.locator(".suggested-explanation").is_visible()
        page.evaluate("renderSuggestedTargetInto(document.querySelector('.exercise-block'))")
        assert page.locator(".suggested-explanation").is_visible()
        pill.press("Enter")
        assert not page.locator(".suggested-explanation").is_visible()
        assert page.evaluate("JSON.stringify(workoutSets())") == before
        page.evaluate("setWorkoutWeightUnit('lb')")
        assert " ".join(pill.inner_text().split()) == "137.8 × 10"
        assert "137.8 lb" in pill.get_attribute("aria-label")
        page.evaluate("setWorkoutWeightUnit('kg')")
        assert page.locator(".previous-source:visible").count() == 0
        page.locator(".exercise-block").evaluate("n=>n.scrollIntoView({block:'start',behavior:'instant'})")
        page.wait_for_timeout(100)
        boxes = """() => [...document.querySelectorAll('.set-row')].map(n => {
            const r=n.getBoundingClientRect(); return [r.x,r.y,r.width,r.height];
        })"""
        initial = page.evaluate(boxes)
        for selector in (".set-weight", ".set-reps"):
            field = page.locator(selector).first
            field.focus()
            page.wait_for_timeout(300)
            current = page.evaluate(boxes)
            assert all(abs(a-b)<=.5 for old,new in zip(initial,current) for a,b in zip(old,new)), (initial,current)
            assert field.bounding_box()["height"] >= 44
        page.evaluate("dismissWorkoutKeypad()")
        if width < 700:
            for scroll in (0, 400):
                page.evaluate("(y)=>window.scrollTo(0,y)", scroll)
                nav = page.locator(".tab-nav")
                assert nav.evaluate("n=>getComputedStyle(n).position") == "fixed"
                box = nav.bounding_box()
                assert abs(box["y"]+box["height"]-932)<=.5
            page.locator("#finish-workout").scroll_into_view_if_needed()
            page.evaluate("window.scrollTo(0,document.documentElement.scrollHeight)")
            finish = page.locator("#finish-workout").bounding_box()
            nav = page.locator(".tab-nav").bounding_box()
            assert finish["y"]+finish["height"] <= nav["y"]
        page.evaluate("""() => {
            suggestedTargets['bench press'].kind='rebuild';
            renderSuggestedTargetInto(document.querySelector('.exercise-block'));
        }""")
        # S35: a hold says "Hold" beside its SVG arrow instead of "↻".
        assert " ".join(pill.inner_text().split()) == "Hold 62.5 × 10"
        assert pill.locator("svg[aria-hidden=true]").count() == 1
        page.evaluate("""() => {
            suggestedTargets['bench press'].available=false;
            renderSuggestedTargetInto(document.querySelector('.exercise-block'));
        }""")
        assert pill.count() == 0
        assert page.locator(".suggested-next-slot").bounding_box() is None
        assert not state["external"]
    finally:
        page.close()


def test_historical_save_remains_primary_without_finish(browser, shell_server):
    from tests.test_browser_workout_edit_state_v104 import WORKOUT
    page, _ = _page(browser, shell_server)
    try:
        page.evaluate("w=>applyWorkoutToForm(w)", WORKOUT)
        assert page.locator("#finish-workout").is_hidden()
        assert page.locator("#save-workout").inner_text() == "Save changes"
        # Switching editor mode retains the shared button colour transition.
        page.wait_for_function("""() => getComputedStyle(document.querySelector('#save-workout')).backgroundColor
            === getComputedStyle(document.querySelector('#start-workout')).backgroundColor""")
    finally:
        page.close()
