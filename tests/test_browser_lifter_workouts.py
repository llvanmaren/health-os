"""Synthetic workout interaction and responsive acceptance for Slice 1."""
import pytest
from playwright.sync_api import expect
from tests.test_browser_workout_previous_provenance import _page
from tests.test_browser_session_expiry_v70 import browser, shell_server  # noqa: F401


def test_desktop_native_entry(browser, shell_server):
    page, _ = _page(browser, shell_server)
    try:
        page.set_viewport_size({'width': 1440, 'height': 900})
        page.evaluate("addExerciseGroup('Synthetic press', 1)")
        field = page.locator('.set-weight')
        assert not field.evaluate('n=>n.readOnly')
        field.fill('62.5')
        page.locator('.set-reps').fill('8')
        expect(page.locator('#workout-keypad')).to_be_hidden()
        assert page.evaluate('workoutSets()[0].weight_kg') == 62.5
    finally:
        page.close()


@pytest.mark.parametrize('width,height', [(390, 844), (1440, 900)])
def test_session_geometry_and_rest_controls(browser, shell_server, width, height):
    page, _ = _page(browser, shell_server)
    try:
        page.set_viewport_size({'width': width, 'height': height})
        page.evaluate("""() => {
            addExerciseGroup('Synthetic press', 3);
            addExerciseGroup('Synthetic row', 3);
            addExerciseGroup('Synthetic squat', 3);
            window.scrollTo(0,0);
        }""")
        first = page.locator('.exercise-block').first.bounding_box()
        assert first['y'] <= 205
        assert page.locator('#template-strip').is_hidden()
        assert page.locator('.workout-options summary').bounding_box()['height'] >= 44
        if width > 1023:
            rail = page.locator('.workout-session-rail').bounding_box()
            assert first['width'] <= 720
            assert rail['x'] >= first['x'] + first['width']
        page.locator('.done-set').first.click()
        expect(page.locator('.rest-pill')).to_be_visible()
        before = page.evaluate('restSecondsRemaining')
        page.locator('#rest-plus').click()
        assert page.evaluate('restSecondsRemaining') >= before + 29
        page.locator('#rest-minus').click()
        assert page.evaluate('restSecondsRemaining') <= before
        page.locator('.exercise-block').last.scroll_into_view_if_needed()
        rest = page.locator('.rest-pill').bounding_box()
        assert rest['y'] >= 0 and rest['y'] + rest['height'] < height
        assert page.locator('.rest-pill > span').is_visible()
        for button in ('#rest-plus', '#rest-minus', '#rest-skip'):
            box = page.locator(button).bounding_box()
            assert min(box['width'], box['height']) >= 44
        page.locator('#rest-skip').click()
        expect(page.locator('.rest-pill')).to_be_hidden()
        assert page.evaluate('restEndTime') is None
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        # Undoing completion must not start another rest.
        page.locator('.done-set').first.click()
        expect(page.locator('.rest-pill')).to_be_hidden()
    finally:
        page.close()


def test_rpe_previous_and_pr_roundtrip(browser, shell_server):
    page, _ = _page(browser, shell_server)
    try:
        page.evaluate("""() => {
            exerciseLibrary = [{name:'Synthetic press', last_session_sets:[{set_index:1,weight_kg:50,reps:8}],
                best_weight_kg:60, best_e1rm_kg:80}];
            addExerciseGroup('Synthetic press',2);
        }""")
        expect(page.locator('.previous-value').first).to_have_text('50 kg × 8')
        expect(page.locator('.previous-value').nth(1)).to_have_text('No prior set')
        assert page.locator('.set-effort:visible').count() == 0
        page.locator('.workout-options summary').click()
        page.locator('#workout-rpe-enabled').check()
        page.locator('.workout-options summary').click()
        row = page.locator('.set-row').first
        row.locator('.set-effort summary').click()
        row.locator('[data-rpe="8"]').click()
        assert page.evaluate('workoutSets()[0].rpe') == 8
        page.evaluate("""() => {
            setWorkoutWeightInputFromKg(document.querySelector('.set-weight'),70);
            document.querySelector('.set-reps').value='8';
        }""")
        row.locator('.done-set').click()
        expect(row.locator('.set-pr')).to_have_text('PR · load & estimated 1RM')
        page.evaluate('setWorkoutWeightUnit("lb")')
        expect(row.locator('.previous-value')).to_have_text('110.2 lb × 8')
        expect(row.locator('.set-pr')).to_be_visible()
        page.evaluate('saveWorkoutDraft(); setWorkoutActive(false); restoreWorkoutDraft()')
        assert page.evaluate('workoutSets()[0].rpe') == 8
        expect(page.locator('.previous-value').first).to_have_text('110.2 lb × 8')
        expect(page.locator('.set-pr').first).to_be_visible()
        expect(page.locator('#workout-rpe-enabled')).to_be_checked()
        row = page.locator('.set-row').first
        row.locator('.set-effort summary').click()
        row.locator('[data-rpe=""]').click()
        assert page.evaluate('workoutSets()[0].rpe') is None
        # A first-ever exercise has no record to beat.
        page.evaluate("addExerciseGroup('Never recorded', 1)")
        expect(page.locator('.previous-value').last).to_have_text('First time')
        page.locator('.done-set').last.click()
        expect(page.locator('.set-pr').last).to_be_hidden()
    finally:
        page.close()


def test_touch_keypad_and_native_pointer_at_phone_width(browser, shell_server):
    from tests.test_browser_session_expiry_v70 import _route_api
    for touch in (False, True):
        page = browser.new_page(viewport={'width':390,'height':844}, has_touch=touch, is_mobile=touch)
        _route_api(page, {'expired':False, 'requests':[], 'external':[]})
        try:
            page.goto(shell_server)
            page.wait_for_selector('#app-card:not(.hidden)')
            page.locator('[data-target="workouts-panel"]').click()
            page.locator('#start-workout').click()
            page.evaluate("addExerciseGroup('Synthetic entry',1)")
            page.locator('.set-weight').first.click()
            assert page.locator('#workout-keypad').is_visible() is touch
            assert page.locator('.set-weight').first.evaluate('n=>n.readOnly') is touch
            if touch:
                page.locator('#workout-keypad [data-key="6"]').click()
                assert page.locator('.set-weight').first.input_value() == '6'
            else:
                page.locator('.set-weight').first.fill('62.5')
                assert page.evaluate('workoutSets()[0].weight_kg') == 62.5
        finally:
            page.close()


def test_template_save_is_separate_and_cancel_is_confirmed(browser, shell_server):
    page, _ = _page(browser, shell_server)
    writes = []
    try:
        page.route('**/api/workout-templates', lambda route: (
            writes.append(route.request.post_data_json),
            route.fulfill(json={'templates':route.request.post_data_json['templates']})
        ) if route.request.method == 'PUT' else route.fallback())
        page.evaluate("addExerciseGroup('Synthetic press',2)")
        before = page.evaluate('JSON.stringify(workoutSets())')
        page.once('dialog', lambda d:d.accept('My reusable session'))
        page.locator('#save-workout-template').click()
        expect(page.locator('#workout-message')).to_contain_text('Workout still in progress')
        assert writes[-1]['templates'][-1]['title'] == 'My reusable session'
        assert writes[-1]['templates'][-1]['exercises'] == [{'name':'Synthetic press','sets':2}]
        assert page.evaluate('JSON.stringify(workoutSets())') == before
        assert page.evaluate('workoutActive')
        page.once('dialog', lambda d:d.dismiss())
        page.locator('#cancel-workout').click()
        assert page.evaluate('workoutActive')
        page.once('dialog', lambda d:d.accept())
        page.locator('#cancel-workout').click()
        assert not page.evaluate('workoutActive')
        assert page.evaluate('localStorage.getItem(workoutDraftKey)') is None
    finally:
        page.close()


@pytest.mark.parametrize('weight,reps,expected', [(60,10,None), (61,1,'PR · load'),
    (55,15,'PR · estimated 1RM'), (0,20,None), (70,0,None)])
def test_pr_requires_a_completed_set_and_a_strict_record(browser, shell_server, weight, reps, expected):
    page, _ = _page(browser, shell_server)
    try:
        page.evaluate("""({weight,reps}) => {
            exerciseLibrary=[{name:'PR test',best_weight_kg:60,best_e1rm_kg:80}];
            addExerciseGroup('PR test',0);
            addSetToGroup(document.querySelector('.exercise-block'),'PR test',{weight_kg:weight,reps});
        }""", {'weight':weight,'reps':reps})
        badge = page.locator('.set-pr')
        expect(badge).to_be_hidden()
        page.locator('.done-set').click()
        if expected:
            expect(badge).to_have_text(expected)
            expect(badge).to_be_visible()
        else:
            expect(badge).to_be_hidden()
        page.locator('.done-set').click()
        expect(badge).to_be_hidden()
    finally:
        page.close()


def test_unavailable_history_is_not_first_time(browser, shell_server):
    page, _ = _page(browser, shell_server)
    try:
        page.evaluate("exerciseLibrary=[]; exerciseLibraryReady=false; addExerciseGroup('Unknown history',1)")
        expect(page.locator('.previous-value')).to_have_text('History unavailable')
        expect(page.locator('.set-pr')).to_be_hidden()
    finally:
        page.close()


@pytest.mark.parametrize('field,value', [('.set-weight','abc'), ('.set-reps','1.5')])
def test_invalid_native_entry_never_silently_saves_as_zero(browser, shell_server, field, value):
    page, state = _page(browser, shell_server)
    try:
        page.set_viewport_size({'width':1440,'height':900})
        page.evaluate("addExerciseGroup('Invalid input test',1)")
        page.locator('.set-weight').fill('50')
        page.locator('.set-reps').fill('8')
        page.locator(field).fill(value)
        page.locator('.done-set').click()
        page.locator('#save-workout').click()
        expect(page.locator('#workout-message')).to_contain_text('Check load and reps')
        assert page.evaluate('workoutActive')
        assert not [r for r in state['requests'] if r[0] in ('POST','PUT')]
        assert page.locator(field).input_value() == value
    finally:
        page.close()
