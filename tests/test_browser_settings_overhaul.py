"""S3: every baseline Settings control remains reachable via native views."""
import pytest
import re
import subprocess
from html.parser import HTMLParser

from playwright.sync_api import expect
from test_browser_my_foods_management import lane, fullpage, evidence_dir


# Exact input/select/textarea/button IDs from adb8bdd, including conditional UI.
BASELINE_CONTROLS = {
    'account': ['logout'],
    'myfoods': ['my-foods-search', 'my-foods-retry', 'my-foods-more'],
    'goals': ['goal-calories', 'goal-protein', 'goal-weight', 'goal-workouts', 'goal-notes'],
    'coaching': ['profile-effective-date', 'profile-primary-goal', 'profile-timeline-kind',
        'profile-target-date', 'profile-training-age', 'profile-available-days',
        'profile-session-minutes', 'profile-equipment', 'profile-equipment-answered',
        'profile-exercise-preferences', 'profile-exercise-preferences-answered',
        'profile-constraints', 'profile-constraints-answered', 'profile-weight-direction',
        'profile-pain-status', 'profile-pain-note', 'profile-nutrition-status',
        'profile-nutrition-note', 'save-coaching-profile'],
    'password': ['current-password', 'new-password'],
}


def test_baseline_inventory_is_complete():
    class Controls(HTMLParser):
        ids = []
        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if tag in ('input', 'select', 'textarea', 'button') and 'id' in attrs:
                self.ids.append(attrs['id'])
    baseline = subprocess.check_output(['git', 'show', 'adb8bdd:app/static/index.html'], text=True)
    panel = baseline.split('<section id="settings-panel"', 1)[1].split('<section id="exercise-picker-modal"', 1)[0]
    parser = Controls(); parser.feed(panel)
    assert sorted(parser.ids) == sorted(sum(BASELINE_CONTROLS.values(), []))


@pytest.mark.parametrize('width', [430])
def test_every_baseline_control_is_reachable(fullpage, width):
    page, _, _, errors = fullpage
    page.set_viewport_size({'width': 430, 'height': 932})
    page.click('[data-target=settings-panel]')
    expect(page.locator('#my-foods-more')).to_be_enabled()
    top = page.locator('.settings-groups')
    assert top.locator('#logout, .danger, [data-action*=delete], button[type=submit]').count() == 0
    assert not re.search(r'\b\d{4}-\d{2}-\d{2}\b', top.inner_text())
    # Re-planned in S51, not silently raised: S50 left Settings at 1393 under a
    # 1398 cap. S51 adds the Appearance group (heading + one 60px theme row,
    # about 107px with its gap) and gives back about 48px by moving rows from
    # 64px to the 56px Ledger row and group gaps from 24px to 20px: 1452,
    # with the same 5px of headroom.
    assert page.evaluate('document.documentElement.scrollHeight') <= 1457
    for view, controls in BASELINE_CONTROLS.items():
        row = page.locator(f'[data-settings-open={view}]').first
        row.evaluate("n => n.scrollIntoView({block:'center', behavior:'instant'})")
        row.click(trial=True)
        scroll = page.evaluate('scrollY')
        row.click()
        child = page.locator(f'[data-settings-view={view}]')
        expect(child.locator('h2')).to_be_focused()
        if view == 'coaching':
            page.select_option('#profile-timeline-kind', 'target_date')
            page.select_option('#profile-pain-status', 'present')
            page.select_option('#profile-nutrition-status', 'concern')
        for control in controls:
            if control == 'my-foods-retry':
                # Retry is intentionally visible only following a failed read.
                page.route('**/api/foods/personal?**', lambda route: route.fulfill(status=503, json={'detail':'Synthetic failure'}))
                page.locator('#my-foods-search').fill('Synthetic failure')
                page.locator('#my-foods-search').press('Enter')
                expect(page.locator('#my-foods-retry')).to_be_visible()
                page.unroute('**/api/foods/personal?**')
                page.locator('#my-foods-retry').click()
                page.locator('#my-foods-search').fill('')
                page.locator('#my-foods-search').press('Enter')
                continue
            expect(page.locator('#' + control)).to_be_visible()
            expect(page.locator('#' + control)).to_be_enabled()
        # ID-less baseline controls also remain interactive.
        if view in ('goals', 'password', 'myfoods'):
            expect(child.locator('button[type=submit]')).to_be_visible()
            expect(child.locator('button[type=submit]')).to_be_enabled()
        child.locator('.settings-back').click()
        expect(row).to_be_focused()
        assert abs(page.evaluate('scrollY') - scroll) <= 1
    for unit in ('kg', 'lb'):
        button = page.locator(f'#workout-weight-units [data-workout-weight-unit={unit}]')
        expect(button).to_be_visible(); expect(button).to_be_enabled()
        button.click(); expect(button).to_have_attribute('aria-pressed', 'true')
    page.set_viewport_size({'width': 160, 'height': 932})
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    assert not errors


@pytest.mark.parametrize('width', [430])
def test_active_workout_units_and_errors_remain_reachable(fullpage, width):
    page, _, _, errors = fullpage
    page.click('[data-target=workouts-panel]')
    page.click('#start-workout')
    page.locator('.workout-options summary').click()
    expect(page.locator('#active-workout-unit-slot #workout-weight-units')).to_be_visible()
    page.click('[data-target=settings-panel]')
    expect(page.locator('#settings-workout-unit-home #workout-weight-units')).to_be_visible()
    page.click('[data-workout-weight-unit=lb]')
    page.click('[data-target=workouts-panel]')
    expect(page.locator('#active-workout-unit-slot [data-workout-weight-unit=lb]')).to_have_attribute('aria-pressed', 'true')
    page.click('[data-target=settings-panel]')
    page.click('[data-settings-open=goals] >> nth=0')
    page.route('**/api/goals', lambda route: route.fulfill(status=503, json={'detail':'Synthetic save failure'}))
    page.locator('#goals-form button').click()
    expect(page.locator('#goals-message')).to_contain_text('Synthetic save failure')
    page.locator('[data-settings-view=goals] .settings-back').click()
    expect(page.locator('#goals-message')).to_be_visible()
    assert not errors


@pytest.mark.parametrize('width', [430])
def test_today_goals_shortcut_opens_the_focused_child(fullpage, width):
    page, _, _, errors = fullpage
    page.click('[data-target=overview-panel]')
    expect(page.locator('#today-set-goals')).to_be_visible()
    page.click('#today-set-goals')
    expect(page.locator('#goal-calories')).to_be_focused()
    expect(page.locator('#goals-form')).to_be_visible()
    page.locator('[data-settings-view=goals] .settings-back').click()
    expect(page.locator('[data-settings-open=goals]').first).to_be_focused()
    assert not errors


@pytest.mark.parametrize('width', [430])
def test_saved_values_missingness_reset_and_goal_retry(fullpage, width):
    page, client, _, errors = fullpage
    page.click('[data-target=settings-panel]')
    page.click('[data-settings-open=goals] >> nth=0')
    page.fill('#goal-calories', '2200'); page.fill('#goal-protein', '0')
    page.fill('#goal-weight', ''); page.fill('#goal-workouts', '3')
    page.locator('#goals-form button').click()
    expect(page.locator('#goals-message')).to_have_text('Saved goals.')
    page.locator('[data-settings-view=goals] .settings-back').click()
    expect(page.locator('[data-settings-goal=calorie_target]')).to_have_text('2,200 kcal')
    expect(page.locator('[data-settings-goal=protein_target_g]')).to_have_text('0 g')
    expect(page.locator('[data-settings-goal=body_weight_target_kg]')).to_have_text('Not set')
    page.click('[data-settings-open=password]')
    page.click('[data-target=overview-panel]'); page.click('[data-target=settings-panel]')
    expect(page.locator('.settings-groups')).to_be_visible()
    page.route('**/api/goals', lambda route: route.fulfill(status=503, json={'detail':'Synthetic failure'}))
    page.click('[data-target=overview-panel]'); page.click('[data-target=settings-panel]')
    expect(page.locator('#settings-tab-retry')).to_be_visible()
    page.unroute('**/api/goals'); page.click('#settings-tab-retry')
    expect(page.locator('#settings-tab-state')).to_be_empty()
    page.click('[data-settings-open=account]'); page.click('#logout')
    expect(page.locator('#app-card')).to_be_hidden()
    assert page.locator('.settings-groups').evaluate("n=>!n.classList.contains('hidden')")
    assert not errors
