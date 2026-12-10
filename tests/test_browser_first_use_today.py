"""First-use Today, real writes through a disposable synthetic HTTP lane."""
import os
import tempfile
from pathlib import Path

import pytest
from playwright.sync_api import expect
from test_personal_foods import lane  # noqa: F401
from test_browser_my_foods_management import fullpage  # noqa: F401
import test_browser_personal_food_first_use as native


@pytest.fixture
def evidence_dir(monkeypatch):
    path = Path(os.environ.get("TODAY_EVIDENCE_DIR") or tempfile.mkdtemp(prefix="today-evidence-"))
    path.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(native, "EVIDENCE", path)
    return path


def TODAY_YMD(page):
    """The date the page itself is standing in, which is what the sheet fills."""
    return page.evaluate('localDateYmd()')


def above_nav(page, selector):
    box = page.locator(selector).bounding_box()
    nav = page.locator('.tab-nav').bounding_box()
    assert box['y'] >= 0 and box['y'] + box['height'] < nav['y'], (box, nav)
    assert box['height'] >= 44


def clears_nav_when_scrolled_to(page, selector):
    """The Ledger fold, and the v105 guarantee that outlived it.

    Today now leads with the decision (Up next) before Nutrition, so the Log
    rail's third row is below the fold on a 390x844 phone by design -- the
    approved acceptance criterion is that Up next, the Nutrition number and
    the *first* Log row are above the tab bar, which `above_nav` still
    asserts for #today-log-food. What must never come back is the v105 defect
    this helper keeps guarding: a row the fixed tab bar covers even once it
    has been scrolled to. scrollIntoView honours the
    `scroll-margin-block: 8px calc(var(--mobile-nav-height) + 48px)` the panel
    declares, so a row that is not clear of the bar afterwards is a real bug.
    """
    page.locator(selector).evaluate("n => n.scrollIntoView({block: 'nearest'})")
    page.wait_for_timeout(100)
    above_nav(page, selector)


def log_meal(page):
    page.locator('[data-today-setup=food]').click() if page.locator('[data-today-setup=food]').count() else page.click('#today-log-food')
    page.click('#finder-mode-manual')
    page.fill('#review-name-input', 'Synthetic first meal')
    page.fill('#review-cal-input', '400')
    page.fill('#review-protein-input', '30')
    page.click('#review-add-button')
    expect(page.locator('#food-review-modal')).to_be_hidden()
    if page.locator('#food-finder-modal').is_visible():
        page.click('#close-food-finder')
    page.click('[data-target=overview-panel]')
    page.wait_for_load_state('networkidle')


@pytest.mark.parametrize('width', [390])
def test_first_open_goals_food_and_checkin(fullpage, width):
    page, client, _, errors = fullpage
    page.set_viewport_size({'width': 390, 'height': 844})
    page.click('[data-target=overview-panel]')
    page.wait_for_load_state('networkidle')
    expect(page.locator('.today-nutrition-card h2')).to_have_text('Get started')
    expect(page.locator('[data-today-setup]')).to_have_count(3)
    for text in ['Set your goals', 'Log your first meal', 'Start a workout']:
        expect(page.locator('.today-setup')).to_contain_text(text)
    expect(page.locator('.today-macro-bars')).to_have_count(0)
    above_nav(page, '.today-setup .primary-action')
    expect(page.locator('.today-setup .primary-action')).to_have_count(1)
    above_nav(page, '#today-log-food')
    # Ledger: one accent marks every action, so the primary setup step is the
    # accent fill rather than the old ink-on-paper one.
    assert page.locator('.today-setup .primary-action').evaluate("""n => {
      const probe = document.createElement('span');
      probe.style.backgroundColor = 'var(--accent)'; document.body.append(probe);
      const same = getComputedStyle(n).backgroundColor === getComputedStyle(probe).backgroundColor;
      probe.remove(); return same;
    }""")
    clears_nav_when_scrolled_to(page, '#today-log-weigh')
    # S18B: the Weight row opens its own sheet over Today, the same chrome the
    # Sleep and Check-in rows open, instead of switching tabs to the Trends
    # re-weigh form. Escape closes it and leaves the owner where they were.
    page.click('#today-log-weigh')
    expect(page.locator('#weight-sheet')).to_be_visible()
    expect(page.locator('#weight-sheet-date')).to_have_value(TODAY_YMD(page))
    page.keyboard.press('Escape')
    expect(page.locator('#weight-sheet')).to_be_hidden()
    page.click('[data-target=overview-panel]')
    page.click('#today-set-goals')
    expect(page.locator('#goal-calories')).to_be_focused()
    expect(page.locator('[data-settings-view=goals]')).to_contain_text('numbers you choose yourself')
    page.fill('#goal-calories', '2200')
    page.fill('#goal-protein', '150')
    page.click('#goals-form button[type=submit]')
    expect(page.locator('#goals-message')).to_contain_text('Saved goals')
    page.click('[data-target=overview-panel]')
    expect(page.locator('[data-today-setup=goals]')).to_have_class('today-setup-step is-goal-met')
    expect(page.locator('[data-today-setup=goals]')).to_contain_text('Done')
    log_meal(page)
    expect(page.locator('.today-setup')).to_have_count(0)
    expect(page.locator('.today-macro-bars')).to_be_visible()
    page.evaluate('scrollTo(0,0)')
    clears_nav_when_scrolled_to(page, '#today-log-food')
    clears_nav_when_scrolled_to(page, '#today-log-weigh')
    page.click('#open-readiness')
    page.select_option('#readiness-pain-status', 'none')
    page.click('#save-readiness')
    expect(page.locator('#readiness-sheet')).to_be_hidden()
    expect(page.locator('#open-readiness')).to_contain_text('Check-in saved')
    expect(page.locator('#open-readiness .day-loop-action')).to_have_text('Edit')
    # Saving the check-in starts a Today refresh. Settle it before asserting
    # the settled CTA; the transient "Log food" this used to race against --
    # the Now-card fallback reading "has food been logged today?" out of a
    # dataset attribute clearTodayShowcase() deletes mid-refresh -- is fixed
    # and pinned by test_up_next_remembers_the_logged_meal_across_a_refresh.
    page.wait_for_function(
        "() => document.querySelector('.today-nutrition-visual')?.dataset?.foodLogged === 'true'"
    )
    page.evaluate('renderTodayPlan([])')
    expect(page.locator('#today-now-cta')).to_contain_text('Start workout')
    for forbidden in ['Start here', "Set today’s context", 'rank the next action', 'Review check-in']:
        assert forbidden not in page.locator('#overview-panel').inner_text()
    page.reload()
    expect(page.locator('#open-readiness')).to_contain_text('Check-in saved')
    expect(page.locator('.today-setup')).to_have_count(0)
    assert not errors


@pytest.mark.parametrize('width', [390])
def test_first_meal_without_goals(fullpage, width):
    page, _, _, errors = fullpage
    page.click('[data-target=overview-panel]')
    log_meal(page)
    expect(page.locator('[data-today-setup=food]')).to_contain_text('Done')
    expect(page.locator('[data-today-setup=goals]')).not_to_contain_text('Done')
    expect(page.locator('#today-food-status')).to_contain_text('400')
    assert not errors


@pytest.mark.parametrize('width', [390])
def test_saved_checkin_without_logs_offers_food_and_edit(fullpage, width):
    page, _, _, errors = fullpage
    page.click('[data-target=overview-panel]')
    expect(page.locator('#today-now-action')).to_have_text('How are you feeling today?')
    expect(page.locator('#today-now-freshness')).to_have_text('Optional')
    page.click('#today-now-cta button')
    page.select_option('#readiness-pain-status', 'none')
    page.click('#save-readiness')
    expect(page.locator('#readiness-sheet')).to_be_hidden()
    expect(page.locator('#today-now-cta button')).to_have_text('Log food')
    page.click('#today-now-cta button')
    expect(page.locator('#food-finder-modal')).to_be_visible()
    page.click('#close-food-finder')
    page.click('#open-readiness')
    expect(page.locator('#readiness-pain-status')).to_have_value('none')
    page.click('#close-readiness')
    page.reload()
    expect(page.locator('#today-now-cta button')).to_have_text('Log food')
    expect(page.locator('#open-readiness')).to_contain_text('Check-in saved')
    assert not errors
