"""S37 Design 5/5: Today (design spec §3.1, §3.2, §1.3, §4, §8 slice 5).

Renders a synthetic day through the shipped renderers and checks the
composition the owner reviews on the phone: one filled button, the full
nutrition summary with "Log food", numbers with separators and one-decimal
weight, the Log rows' value-or-verb, the freshness line only when stale, the
gear out of view with the live region kept, and the desktop columns.
"""
import pytest
from playwright.sync_api import expect
from test_browser_my_foods_management import lane, fullpage, evidence_dir  # noqa: F401

DAY = """() => {
  const data = {today: localDateYmd(),
    nutrition: nutrientRecordFromValues({calories: 1328, protein_g: 97, carbs_g: 164, fat_g: 30}),
    goals: {calorie_target: 2800, protein_target_g: 150, fat_g: 80, workouts_per_week: 4},
    latest_weight: {date: localDateYmd(), weight_kg: 72},
    latest_workout: {date: '2026-01-01', title: 'Upper body'},
    trends: {workouts_7d: {count: 3}}};
  renderTodayStatus(data);
  renderNowCardFromPlan({id: 'training_gap', action: 'Upper body',
    why: 'On the plan today. Bench press and barbell row lead.',
    freshness: {status: 'current', as_of: localDateYmd(), signal_date: localDateYmd()}});
}"""


def _token(page, name):
    return page.evaluate("""name => { const i = document.createElement('i'); i.style.color = `var(${name})`;
      document.body.append(i); const c = getComputedStyle(i).color; i.remove(); return c; }""", name)


@pytest.mark.parametrize('width', [430])
def test_today_numbers_rows_and_copy(fullpage, width):
    page, _, _, errors = fullpage
    page.set_viewport_size({'width': 430, 'height': 932})
    page.click('[data-target=overview-panel]')
    page.wait_for_load_state('networkidle')
    page.evaluate(DAY)
    nutrition = page.locator('.today-nutrition-card')
    expect(nutrition.locator('.today-ring-copy strong')).to_have_text('1,328')
    expect(nutrition.locator('.today-ring-copy')).to_contain_text('of 2,800 kcal')
    expect(nutrition.locator('.today-remaining')).to_have_text('1,472 left')
    # One calorie bar and the Protein bar; Carbs and Fat are numbers only.
    expect(nutrition.locator('[role=progressbar]')).to_have_count(2)
    expect(nutrition.locator('.today-macro').nth(0)).to_contain_text('97g of 150')
    for gone in ('No target set', 'Derived from', 'kcal remaining', 'Nutrient data coverage'):
        expect(page.locator('#overview-panel')).not_to_contain_text(gone)
    # "Log food" is the Nutrition group's quiet button, not a Log row.
    food = nutrition.locator('#today-log-food')
    expect(food).to_be_visible()
    assert food.evaluate('n => getComputedStyle(n).backgroundColor') == _token(page, '--surface-2')
    expect(page.locator('#day-loop-rail [data-loop-row]')).to_have_count(4)
    # Done rows: green mark, the value at the right, no verb. To do: ring + verb.
    weigh = page.locator('#today-log-weigh')
    expect(page.locator('#today-weigh-status')).to_have_text('72.0 kg')
    assert weigh.locator('.today-mark').evaluate('n => getComputedStyle(n).backgroundColor') == _token(page, '--success')
    expect(weigh.locator('.day-loop-action')).to_be_hidden()
    value, label = weigh.locator('.day-loop-value').bounding_box(), weigh.locator('.day-loop-label').bounding_box()
    assert value['x'] > label['x'] + 100, (value, label)
    train = page.locator('#today-start-workout')
    expect(page.locator('#today-train-status')).to_have_text('3 of 4 in the last 7 days')
    expect(train.locator('.day-loop-action')).to_have_text('Start')
    assert train.locator('.today-mark').evaluate('n => getComputedStyle(n).backgroundColor') == 'rgba(0, 0, 0, 0)'
    # Hero: the heading, one sentence, one filled button; no freshness line while current.
    expect(page.locator('#today-now-action')).to_have_text('Upper body')
    expect(page.locator('#today-now-why')).to_have_text('On the plan today.')
    expect(page.locator('#today-now-freshness')).to_be_hidden()
    assert page.locator('#overview-panel button:visible').evaluate_all('''buttons => { const i = document.createElement('i');
      i.style.color = 'var(--accent)'; document.body.append(i); const accent = getComputedStyle(i).color; i.remove();
      return buttons.filter(b => getComputedStyle(b).backgroundColor === accent).length; }''') == 1
    page.evaluate("""() => renderNowCardFromPlan({id: 'training_gap', action: 'Upper body', why: 'x.',
      freshness: {status: 'stale', as_of: localDateYmd(), signal_date: '2026-01-02'}})""")
    expect(page.locator('#today-now-freshness')).to_be_visible()
    # S53 copy pass: the stale line names its signal instead of saying "Stale".
    expect(page.locator('#today-now-freshness')).to_have_text('Based on your last workout, ' + page.evaluate("friendlyDate('2026-01-02')"))
    # Title row: the gear is out of view, the status sentence is still a live region.
    expect(page.locator('#open-settings')).to_be_hidden()
    status = page.locator('#quick-actions-title')
    expect(status).to_have_attribute('role', 'status')
    # Visually hidden by its row's 1px clip box; still in the DOM and announced.
    box = page.locator('#overview-panel > .today-intro').bounding_box()
    assert box and box['width'] <= 1 and box['height'] <= 1, box
    assert page.locator('#overview-panel > .today-intro').evaluate('n => getComputedStyle(n).overflow') == 'hidden'
    expect(page.locator('#today-now .today-next-heading')).to_have_text('Up next')
    assert page.locator('#today-now .today-next-heading').bounding_box()['width'] <= 1
    assert not errors


@pytest.mark.parametrize('width', [430])
def test_today_first_screen_and_desktop_columns(fullpage, width):
    page, _, _, errors = fullpage
    page.set_viewport_size({'width': 430, 'height': 932})
    page.click('[data-target=overview-panel]')
    page.wait_for_load_state('networkidle')
    page.evaluate(DAY)
    page.evaluate('scrollTo(0, 0)')
    nav_top = page.locator('.tab-nav').bounding_box()['y']
    # Spec §3.1: the first 430x932 screen holds the hero and its button, the
    # whole nutrition summary with Log food, and the first three Log rows.
    for selector in ('#today-now-cta button', '.today-macro-bars', '#today-log-food',
                     '#today-start-workout', '#today-log-weigh', '#today-log-sleep'):
        b = page.locator(selector).bounding_box()
        assert b['y'] >= 0 and b['y'] + b['height'] <= nav_top + 0.5, (selector, b, nav_top)
    order = page.evaluate("""() => ['#today-now', '.today-nutrition-card', '#day-loop-rail', '#checklist-card',
      '.today-meals-card', '.today-more-card'].map(s => document.querySelector(s).getBoundingClientRect().top)""")
    assert order == sorted(order), order
    for phone in (375, 430):
        page.set_viewport_size({'width': phone, 'height': 812})
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), phone
    # Spec §3.2: two columns, 7fr / 5fr, both starting under the title, edges on the title row.
    page.set_viewport_size({'width': 1440, 'height': 900})
    page.wait_for_timeout(200)
    r = page.evaluate("""() => Object.fromEntries(Object.entries({hero: '#today-now', log: '#day-loop-rail',
      nutrition: '.today-nutrition-card', meals: '.today-meals-card', checklist: '#checklist-card', more: '.today-more-card',
      title: '#page-title', date: '#page-date'}).map(([k, s]) => [k, document.querySelector(s).getBoundingClientRect().toJSON()]))""")
    assert abs(r['hero']['top'] - r['log']['top']) <= 1.5, r
    assert abs(r['hero']['left'] - r['title']['left']) <= 1.5, r
    assert abs(r['log']['right'] - r['date']['right']) <= 1.5, r
    assert r['log']['left'] > r['hero']['right'], r
    main, side = r['hero']['width'], r['log']['width']
    assert 1.25 <= main / side <= 1.55, (main, side)
    for left, right in (('nutrition', 'checklist'), ('meals', 'more')):
        assert r[left]['right'] < r[right]['left'], r
    assert r['nutrition']['top'] >= r['hero']['bottom'] and r['meals']['top'] >= r['nutrition']['bottom'], r
    assert not errors
