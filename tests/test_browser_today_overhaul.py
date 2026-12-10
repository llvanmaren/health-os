"""S4 Today hierarchy and baseline control reachability."""
import re
import subprocess
from html.parser import HTMLParser
import pytest
from playwright.sync_api import expect
from test_browser_my_foods_management import lane, fullpage, evidence_dir
from tests.browser_bounds import bounded

BASELINE_CONTROLS = [
    'open-settings', 'today-log-food', 'today-start-workout', 'open-readiness',
    'today-log-weigh', 'retry-readiness', 'today-status-retry',
    'dismiss-readiness-completion', 'close-readiness', 'readiness-date',
    'readiness-pain-status', 'readiness-pain-note', 'readiness-available-time',
    'readiness-intent', 'reload-readiness', 'discard-readiness-draft', 'save-readiness',
]

def test_baseline_inventory():
    class Controls(HTMLParser):
        def __init__(self):
            super().__init__(); self.ids = []
        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if tag in ('button', 'a', 'input', 'select', 'textarea', 'summary') and 'id' in attrs:
                self.ids.append(attrs['id'])
    source = subprocess.check_output(['git', 'show', 'e702636:app/static/index.html'], text=True)
    parser = Controls()
    parser.feed(source.split('<section id="overview-panel"', 1)[1].split('<section id="workouts-panel"', 1)[0])
    assert sorted(parser.ids) == sorted(BASELINE_CONTROLS)

@pytest.mark.parametrize('width', [430])
def test_today_hierarchy_and_rows(fullpage, width):
    page, _, _, errors = fullpage
    page.click('[data-target=overview-panel]')
    expect(page.locator('#today-now-cta button')).to_be_visible()
    titles = page.locator('h1:visible,h2:visible,h3:visible').all_text_contents()
    assert sum(t.strip() == 'Today' for t in titles) == 1
    assert re.fullmatch(r'[A-Za-z]{3} \d{1,2} [A-Za-z]{3}', page.inner_text('#page-date'))
    expect(page.locator('#today-details')).not_to_have_attribute('open', '')
    assert not re.search(r'\b\d{4}-\d{2}-\d{2}\b', page.inner_text('#overview-panel'))
    assert page.locator('#overview-panel [data-now-primary]:visible').count() == 1
    # S37 (spec §3.1): Food is the Nutrition group's quiet "Log food" button
    # (same id, listener and accessible name); the Log rows keep a short verb.
    food = page.locator('#today-log-food')
    expect(food).to_be_visible(); expect(food).to_be_enabled()
    assert food.locator('#today-food-target').inner_text() == 'Log food'
    expect(food).to_have_accessible_name(re.compile(r'^Food, Log food · '))
    assert food.bounding_box()['height'] >= 44
    for control, label, verbs in [
        ('today-start-workout', 'Workout', ['Start','Resume']),
        ('open-readiness', 'Check-in', ['Check in','Edit']),
        ('today-log-weigh', 'Weight', ['Log weight']),
    ]:
        row = page.locator('#'+control)
        expect(row).to_be_visible(); expect(row).to_be_enabled()
        assert row.locator('.list-row-value').inner_text() in verbs
        assert label in row.inner_text()
        expect(row).to_have_accessible_name(re.compile(re.escape(label) + r'.+' + re.escape(row.locator('.list-row-value').inner_text())))
        assert row.bounding_box()['height'] >= 44
        # S37: the copy wrapper is display: contents (title and second line
        # sit in the row's own grid), so the title's column is measured.
        assert row.locator('.day-loop-label').bounding_box()['width'] >= 140
        assert row.bounding_box()['height'] <= 180
    page.set_viewport_size({'width':160,'height':932})
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    page.set_viewport_size({'width':430,'height':932})
    page.evaluate('scrollTo(0, document.documentElement.scrollHeight)')
    expect(page.locator('.tab-nav')).to_be_visible()
    assert page.locator('#today-details > summary').bounding_box()['y'] + page.locator('#today-details > summary').bounding_box()['height'] <= page.locator('.tab-nav').bounding_box()['y']
    assert not errors


@pytest.mark.parametrize('width', [430])
def test_every_baseline_control_is_reachable(fullpage, width):
    page, _, _, errors = fullpage
    page.click('[data-target=overview-panel]')
    seen = set()

    def reachable(control):
        node = page.locator('#' + control)
        expect(node).to_be_visible(); expect(node).to_be_enabled()
        node.scroll_into_view_if_needed()
        if node.evaluate('n=>n.tagName') == 'BUTTON':
            node.click(trial=True)
        seen.add(control)

    # S37 (spec §3.1): the Today gear only duplicated the Settings tab, so it
    # is out of view (still in the DOM, still wired); Settings stays one tap
    # away on the tab bar.
    expect(page.locator('#open-settings')).to_be_hidden()
    expect(page.locator('.tab-button[data-target=settings-panel]')).to_be_visible()
    for control in BASELINE_CONTROLS[1:5]:
        reachable(control)
    # Dynamic baseline controls: goal deep link, plan and fallback CTAs.
    reachable('today-set-goals')
    page.click('#today-set-goals')
    expect(page.locator('#goal-calories')).to_be_focused()
    page.click('[data-target=overview-panel]')
    page.evaluate('renderTodayPlan([])')
    fallback = page.locator('[data-now-fallback=readiness]')
    expect(fallback).to_be_visible(); expect(fallback).to_be_enabled()
    fallback.click()
    expect(page.locator('#readiness-sheet')).to_be_visible()
    page.click('#close-readiness')
    actions = [{'id': key, 'action': 'Synthetic action', 'why': 'Recorded 2026-10-22 <script>private</script>',
                'freshness': {'status':'current'}} for key in
               ['nutrition_gap','training_gap','weight_data_caution','nutrition_conflict_caution']]
    page.evaluate('actions=>renderTodayPlan(actions)', actions)
    page.locator('#today-details > summary').click()
    page.locator('.today-plan-secondary-disclosure > summary').click()
    for action in actions:
        cta = page.locator('[data-plan-action=' + action['id'] + ']')
        expect(cta).to_be_visible(); expect(cta).to_be_enabled(); cta.click(trial=True)
    for summary in page.locator('#today-details summary:visible').all():
        expect(summary).to_be_enabled()
    # One disclosure: opening "Guidance & daily stats" is enough to reach the
    # stats grid (S24 / B17).
    assert page.locator('.all-stats-card > summary').count() == 0
    expect(page.locator('#status-summary')).to_be_visible()
    assert not re.search(r'\b\d{4}-\d{2}-\d{2}\b', page.inner_text('#overview-panel'))
    assert page.locator('#overview-panel script').count() == 0
    page.locator('#today-details > summary').click()
    # Real failure paths keep both recoveries above the closed disclosure.
    page.route('**/api/status?**', lambda r: r.fulfill(status=503, json={'detail':'Synthetic failure'}))
    page.route('**/api/readiness?**', lambda r: r.fulfill(status=503, json={'detail':'Synthetic failure'}))
    page.evaluate(bounded('() => Promise.all([loadStatus(), loadReadiness()])'))
    reachable('today-status-retry'); reachable('retry-readiness')
    # S28/B14: the failed read speaks once, in the banner beside that Retry.
    # The subtitle keeps describing the day the server last gave, and the rows
    # keep their numbers (visual review s04 printed the apology six times).
    expect(page.locator('#quick-actions-title')).not_to_contain_text('Couldn’t load')
    expect(page.locator('#quick-actions-title')).to_have_attribute('data-day-summary', 'empty')
    assert page.inner_text('#overview-panel').count("Couldn't load") == 1
    page.unroute('**/api/readiness?**')
    page.click('#retry-readiness')
    expect(page.locator('#retry-readiness')).to_be_hidden()
    page.unroute('**/api/status?**')
    page.click('#today-status-retry')
    expect(page.locator('#today-status-error')).to_be_hidden()
    page.click('#open-readiness')
    # readiness-date is deliberately a hidden form transport, never a visible input.
    expect(page.locator('#readiness-date')).to_have_attribute('type', 'hidden')
    assert re.fullmatch(r'\d{4}-\d{2}-\d{2}', page.locator('#readiness-date').input_value())
    seen.add('readiness-date')
    page.select_option('#readiness-pain-status', 'present')
    for control in ['close-readiness','readiness-pain-status','readiness-pain-note',
                    'readiness-available-time','readiness-intent','save-readiness']:
        reachable(control)
    page.fill('#readiness-pain-note', 'Synthetic note')
    page.click('#close-readiness'); page.click('#open-readiness')
    reachable('discard-readiness-draft')
    page.route('**/api/readiness', lambda r: r.fulfill(status=409, json={'detail':'Synthetic conflict'}))
    page.click('#save-readiness')
    reachable('reload-readiness')
    page.unroute('**/api/readiness')
    page.click('#reload-readiness')
    page.select_option('#readiness-pain-status', 'none')
    page.click('#save-readiness')
    expect(page.locator('#readiness-sheet')).to_be_hidden()
    reachable('dismiss-readiness-completion')
    expect(page.locator('#open-readiness .list-row-value')).to_have_text('Edit')
    page.click('#dismiss-readiness-completion')
    assert set(BASELINE_CONTROLS) - {'open-settings'} <= seen
    assert not errors


@pytest.mark.parametrize('width', [430])
def test_missing_loading_error_and_primary_truth(fullpage, width):
    page, _, _, _ = fullpage
    page.click('[data-target=overview-panel]')
    page.wait_for_load_state('networkidle')
    page.evaluate('renderReadiness({readiness:null}, localDateYmd()); renderTodayStatus({today:localDateYmd(), goals:{}})')
    expect(page.locator('#quick-actions-title')).to_have_text('Your day, at a glance.')
    expect(page.locator('#today-train-status')).to_have_text('Recent workout count unavailable')
    page.evaluate('renderTodayStatus({today:localDateYmd(),latest_weight:{date:localDateYmd(),weight_kg:80},goals:{}})')
    expect(page.locator('#quick-actions-title')).to_have_text('Today’s activity')
    page.evaluate('renderTodayStatusLoading()')
    expect(page.locator('#quick-actions-title')).to_contain_text('Loading')
    page.evaluate('renderTodayStatusOffline()')
    # S28/B14: offline restores the last day the server described rather than
    # blanking the rail and adding "unavailable offline" under the shell's own
    # offline banner (visual review p87 showed five offline sentences).
    expect(page.locator('#quick-actions-title')).to_have_text('Today’s activity')
    expect(page.locator('#today-weigh-status')).to_have_text('80.0 kg')
    page.evaluate('renderTodayStatusError()')
    expect(page.locator('#today-status-retry')).to_be_visible()
    page.evaluate('renderReadiness({readiness:{energy:4}}, localDateYmd())')
    expect(page.locator('#open-readiness .list-row-value')).to_have_text('Edit')
    expect(page.locator('#quick-actions-title')).to_have_text('Today’s activity')
    page.evaluate('renderNowCardError()')
    # S28/B14: Today's banner is still showing from renderTodayStatusError
    # above, so Up next offers the ordinary no-plan card rather than a second
    # and third sentence about the same outage. Still nothing private: the one
    # control is the generic prompt, never a plan-derived action.
    expect(page.locator('#today-now-cta button[data-now-fallback]')).to_have_count(1)
    expect(page.locator('#today-now-cta button[data-plan-action]')).to_have_count(0)
    page.evaluate('clearTodayStatusError(); renderNowCardError()')
    expect(page.locator('#today-now-cta button')).to_have_count(0)
    expect(page.locator('#today-now-action')).to_have_text("Couldn't load today's plan.")
    page.evaluate('renderTodayPlan([{id:"unknown",action:"No supported action",why:"Unknown"}])')
    expect(page.locator('#today-now-cta button')).to_have_count(0)
    # S28/B14: a failed read no longer wipes the nutrition card, so the day
    # below is a day that has been read -- not the first-run setup card, which
    # legitimately offers its own "Set your goals" action.
    page.evaluate('''renderTodayStatus({today:localDateYmd(),latest_weight:{date:localDateYmd(),weight_kg:80},
      goals:{calorie_target:2200,protein_target_g:150}})''')
    page.evaluate('renderTodayPlan([])')
    # One filled ink button on the screen (spec §1.1 rule 1). S37's "Log food"
    # is the quiet --surface-2 kind (spec §2.4), so the count is of accent fills.
    assert page.locator('#overview-panel button:visible').evaluate_all('''buttons => { const i = document.createElement('i');
      i.style.color = 'var(--accent)'; document.body.append(i); const accent = getComputedStyle(i).color; i.remove();
      return buttons.filter(b => getComputedStyle(b).backgroundColor === accent).map(b=>b.hasAttribute('data-now-primary')); }''') == [True]
    page.evaluate('expireSession()')
    expect(page.locator('#quick-actions-title')).to_have_text('')
    assert page.locator('#quick-actions-title').evaluate('n=>n.dataset.daySummary === undefined')


@pytest.mark.parametrize('width', [160, 430])
def test_queued_food_destination_wraps_and_clears(fullpage, width):
    page, _, _, errors = fullpage
    page.click('[data-target=overview-panel]')
    page.evaluate("mealDraft = {items:[{}], date:'2026-09-21', meal:'Snacks', submitted:false}; syncMealDraft()")
    row = page.locator('#today-log-food')
    draft = page.locator('#today-food-draft')
    expect(row.locator('#today-food-target')).to_have_text('Continue food')
    expect(row).to_have_accessible_name(re.compile(r'^Food, Continue food · snack · Mon 21 Sept?$'))
    expect(draft).to_have_text(re.compile(r'^Draft: snack · Mon 21 Sept?$'))
    expect(draft).to_be_visible()
    expect(row).to_have_attribute('aria-describedby', 'today-food-status today-food-detail')
    assert not re.search(r'\d{4}-\d{2}-\d{2}', row.inner_text())
    assert draft.evaluate("""node => {
      const range = document.createRange(); range.selectNodeContents(node);
      const box = node.getBoundingClientRect();
      return [...range.getClientRects()].every(r => r.left >= box.left - 1 && r.right <= box.right + 1);
    }""")
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    page.evaluate('mealDraft.items = []; syncMealDraft()')
    expect(row.locator('#today-food-target')).to_have_text('Log food')
    expect(draft).to_have_text('')
    expect(draft).to_be_hidden()
    assert not errors


@pytest.mark.parametrize('width', [430])
def test_ledger_fold_at_the_reference_phone(fullpage, width):
    """The approved Ledger acceptance criterion for Today, measured.

    At 430x932 the decision (eyebrow, heading, sentence, button), the day's
    energy number with its bars, and the first Log row must all be fully
    visible above the tab bar on first paint with synthetic data. This is the
    criterion the design was approved against; the 390x844 lane in
    test_browser_first_use_today asserts reachability on the shorter phone
    instead, because an 844px viewport cannot hold the same fold.
    """
    page, _, _, errors = fullpage
    page.set_viewport_size({'width': 430, 'height': 932})
    page.click('[data-target=overview-panel]')
    page.wait_for_load_state('networkidle')
    page.evaluate("""() => {
      const data = {today: localDateYmd(),
        nutrition: nutrientRecordFromValues({calories: 631, protein_g: 71, carbs_g: 54, fat_g: 12}),
        goals: {calorie_target: 2300, protein_target_g: 180, fat_g: 70},
        latest_weight: {date: '2026-11-08', weight_kg: 79.4},
        latest_workout: {date: '2026-11-04', title: 'Lower A'},
        trends: {workouts_7d: {count: 1}}};
      renderTodayNutrition(data); renderTodayStatus(data);
      renderNowCardFallback(null);
    }""")
    page.wait_for_timeout(200)
    nav_top = page.locator('.tab-nav').bounding_box()['y']
    for selector in ('#today-now .today-next-heading', '#today-now-action', '#today-now-cta',
                     '.today-ring-copy', '.today-macro-bars', '#today-log-food'):
        box = page.locator(selector).bounding_box()
        assert box['y'] >= 0 and box['y'] + box['height'] <= nav_top, (selector, box, nav_top)
    # One hero on the screen, and no card inside a card.
    # The Ledger hero modifier is `ledger-hero`: `.hero` is the signed-out
    # landing section, which `body.signed-in .hero` hides.
    assert page.locator('#overview-panel .card.ledger-hero').count() == 1
    assert page.locator('#overview-panel .card .card').count() == 0
    assert not errors
