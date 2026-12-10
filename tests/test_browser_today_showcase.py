"""Truth, responsive navigation and private lifecycle of the Today presentation."""
import pytest
from playwright.sync_api import expect
from test_browser_my_foods_management import lane, fullpage, evidence_dir
from tests.browser_bounds import bounded


@pytest.mark.parametrize('width', [390, 1440])
def test_nutrition_truth_and_navigation(fullpage, width):
    page, _, _, errors = fullpage
    page.set_viewport_size({'width': width, 'height': 844 if width == 390 else 900})
    page.click('[data-target=overview-panel]')
    page.wait_for_load_state('networkidle')
    root = page.locator('.today-nutrition-visual')
    page.evaluate('renderTodayNutrition({goals:{calorie_target:2200}})')
    expect(root).to_contain_text('Log your first meal')
    expect(root.locator('[role=progressbar]')).to_have_count(0)
    # Ledger slice 2 retires the calorie ring: the day's energy is one 44px
    # number with its unit, and the three macros are 6px bars.
    expect(root.locator('.ring-value,.today-calorie-ring')).to_have_count(0)
    page.evaluate('''renderTodayNutrition({nutrition:nutrientRecordFromValues({calories:0,protein_g:0,carbs_g:0,fat_g:0}),
      goals:{calorie_target:2200,protein_target_g:150,fat_g:70}})''')
    # S37 (spec §3.1, §1.3): "of 2,200 kcal" and "2,200 left" with separators;
    # one calorie bar and the Protein bar. Carbs and Fat are numbers only, so
    # the derived-carb note and its bar are gone.
    expect(root).to_contain_text('2,200 left')
    expect(root.locator('[role=progressbar]')).to_have_count(2)
    expect(root).not_to_contain_text('Derived from')
    page.evaluate('''renderTodayNutrition({nutrition:nutrientRecordFromValues({calories:2500,protein_g:180,carbs_g:260,fat_g:80}),
      goals:{calorie_target:2200,protein_target_g:150,fat_g:70}})''')
    expect(root).to_contain_text('300 over')
    assert root.locator('.today-ring-copy strong').evaluate(
        'n => parseFloat(getComputedStyle(n).fontSize) >= 40'), 'the kcal total is the display number'
    assert root.locator('.today-macro .today-macro-track > span').first.evaluate(
        'n => n.style.width === "100%"'), 'a met protein goal fills its bar'
    assert root.locator('[role=progressbar]').evaluate_all('ns=>ns.every(n=>+n.ariaValueNow<=+n.ariaValueMax)')
    page.evaluate('''renderTodayNutrition({nutrition:nutrientRecordFromValues({calories:500,protein_g:20,carbs_g:45,fat_g:12}),goals:{}})''')
    expect(root).to_contain_text('Set your goals')
    expect(root.locator('[role=progressbar]')).to_have_count(0)
    page.evaluate('''renderTodayNutrition({nutrition:{calories:500,nutrient_knowledge:{calories:{known_total:500,known_count:1,unknown_count:1,unverified_count:0,value:null}}},goals:{calorie_target:2200,protein_target_g:150}})''')
    expect(root).to_contain_text('incomplete')
    expect(root).not_to_contain_text(' left')
    # Ledger: an incomplete day never paints a percentage. The number says it
    # is incomplete, and S37 (spec §2.7) draws no bar at all where there is no
    # usable progress, rather than a dashed placeholder track.
    expect(root.locator('.today-ring-copy strong.ring-incomplete')).to_have_count(1)
    expect(root.locator('.today-macro-track')).to_have_count(0)
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    nav = page.locator('.tab-nav').bounding_box()
    assert nav['x'] == 0
    assert nav['height'] >= 900 if width == 1440 else nav['y'] >= 744
    for panel in ['nutrition', 'workouts', 'trends', 'settings', 'overview']:
        button = page.locator(f'.tab-button[data-target={panel}-panel]')
        assert button.bounding_box()['height'] >= 44
        button.click()
        expect(button).to_have_attribute('aria-current', 'page')
        expect(page.locator(f'#{panel}-panel')).to_be_visible()
    page.evaluate('expireSession()')
    expect(root).to_have_text('')
    expect(page.locator('.today-recent-meals')).to_have_text('')
    assert not errors


@pytest.mark.parametrize('width', [390])
def test_late_diary_cannot_repopulate_after_logout(fullpage, width):
    page, _, _, errors = fullpage
    page.click('[data-target=overview-panel]')
    page.wait_for_load_state('networkidle')
    page.evaluate(bounded('''() => {
      const original = api;
      window.finishShowcaseDiary = null;
      api = (url, ...args) => url.endsWith('/entries')
        ? new Promise(resolve => { window.finishShowcaseDiary = resolve; }) : original(url, ...args);
      window.pendingShowcaseDiary = loadTodayRecentMeals(statusRequestId, authViewGeneration, localDateYmd());
      expireSession();
      window.finishShowcaseDiary({date:localDateYmd(),meals:{Lunch:{entries:[{id:1,food_name:'Must not return',meal:'Lunch'}]}}});
      api = original;
      return window.pendingShowcaseDiary;
    }'''))
    expect(page.locator('.today-recent-meals')).to_have_text('')
    assert not errors
