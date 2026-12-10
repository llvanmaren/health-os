"""S5 computed foundation checks, using synthetic local records only."""
import re
import subprocess
from html.parser import HTMLParser
import pytest
from playwright.sync_api import expect
from test_browser_my_foods_management import lane, fullpage, evidence_dir
from tests.browser_bounds import bounded

# Composite transparent layers against the actual painted background.
AUDIT = r"""() => {
 const rgb = s => (s.match(/[\d.]+/g)||[]).map(Number);
 const over = (a,b) => a.slice(0,3).map((v,i)=>v*(a[3]??1)+b[i]*(1-(a[3]??1)));
 const bg = n => n ? over(rgb(getComputedStyle(n).backgroundColor),bg(n.parentElement)) : [255,255,255];
 const lum = c => c.map(v=>{v/=255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4}).reduce((s,v,i)=>s+v*[.2126,.7152,.0722][i],0);
 const visible = n => n.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}) && !n.closest('.sr-only');
 const root=document.querySelector('#nutrition-panel'), texts=[], nested=[];
 for(const n of root.querySelectorAll('*')) {
  if(!visible(n)) continue;
  const direct=[...n.childNodes].filter(t=>t.nodeType===3&&t.textContent.trim()).map(t=>t.textContent.trim()).join(' ');
  if(direct){const back=bg(n),fore=over(rgb(getComputedStyle(n).color),back),a=lum(fore),b=lum(back);
   texts.push({text:direct,color:getComputedStyle(n).color,background:back,ratio:(Math.max(a,b)+.05)/(Math.min(a,b)+.05)});}
  // Check all layout surfaces, not just nodes currently named "card".
  // Controls and the calorie progress fill are purposeful painted affordances.
  if(!n.matches('button,button *,input,select,textarea,option,.nutrition-calorie-progress,.nutrition-calorie-progress *')) {
   const c=rgb(getComputedStyle(n).backgroundColor);
   if((c[3]??1)>0) for(let p=n.parentElement;p&&p!==root;p=p.parentElement){
    if(p.matches('.card,.list-group,.meal-group,.food-entry')&&(rgb(getComputedStyle(p).backgroundColor)[3]??1)>0) nested.push([n.className,p.className]);
   }
  }
 }
 return {texts,nested};
}"""

@pytest.mark.parametrize('width',[430])
def test_nutrition_foundation_both_themes(fullpage, width):
    page, _, _, errors = fullpage
    page.click('[data-target=nutrition-panel]')
    page.locator('#nutrition-day-label').click()
    page.fill('#nutrition-date','2026-10-01')
    page.locator('#nutrition-date').dispatch_event('change')
    page.locator('#nutrition-day-label').click()
    meal=page.locator('.meal-group[data-meal-key=Lunch]')
    expect(meal.locator('.food-entry')).to_have_count(1)
    if meal.get_attribute('open') is None: meal.locator(':scope > summary').click()
    for details in page.locator('#nutrition-dashboard details, .meal-group[open] details').all():
        if details.get_attribute('open') is None: details.locator(':scope > summary').click()
    colors=[]
    for scheme in ['light','dark']:
        page.emulate_media(color_scheme=scheme)
        page.evaluate(bounded('() => Promise.all(document.getAnimations().map(a=>a.finished))'))
        audit=page.evaluate(AUDIT)
        assert audit['texts']
        assert not audit['nested'], audit['nested']
        assert not [t for t in audit['texts'] if t['ratio']<4.5], [t for t in audit['texts'] if t['ratio']<4.5]
        colors.append(page.locator('#nutrition-panel').evaluate('n=>getComputedStyle(n).color'))
        print(scheme, 'minimum contrast', min(t['ratio'] for t in audit['texts']))
        print(scheme, 'grey text', sorted({(t['color'], tuple(t['background']), round(t['ratio'], 2))
              for t in audit['texts'] if max(map(int, re.findall(r'\d+', t['color'])[:3]))
              - min(map(int, re.findall(r'\d+', t['color'])[:3])) < 12}))
        titles=page.locator('#page-title, #nutrition-panel h2').evaluate_all("ns=>ns.filter(n=>n.checkVisibility() && !n.classList.contains('sr-only')).map(n=>n.textContent)")
        # S39: Library is a list group with its header (spec §2.1); still one page title.
        assert titles == ['Nutrition', 'Library']
        assert re.fullmatch(r'[A-Za-z]{3} \d{1,2} [A-Za-z]{3}',page.inner_text('#page-date'))
        assert not re.search(r'\b\d{4}-\d{2}-\d{2}\b',' '.join(t['text'] for t in audit['texts']))
    assert colors[0]!=colors[1]
    page.set_viewport_size({'width':160, 'height':932})
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    page.set_viewport_size({'width':430, 'height':932})
    page.evaluate('scrollTo(0, document.documentElement.scrollHeight)')
    tail = page.locator('#nutrition-library > section:last-of-type').bounding_box()
    assert tail['y'] + tail['height'] <= page.locator('.tab-nav').bounding_box()['y']
    assert not errors


def test_nutrition_baseline_inventory():
    class Controls(HTMLParser):
        def __init__(self):
            super().__init__()
            self.ids = []

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if tag in ('button', 'a', 'input', 'select', 'textarea', 'summary') and 'id' in attrs:
                self.ids.append(attrs['id'])
    source = subprocess.check_output(['git', 'show', 'e702636:app/static/index.html'], text=True)
    parser = Controls()
    parser.feed(source.split('<section id="nutrition-panel"', 1)[1].split('<section id="', 1)[0])
    assert sorted(parser.ids) == sorted(NUTRITION_CONTROLS)


@pytest.mark.parametrize('width', [430])
def test_every_nutrition_control_reachable(fullpage, width):
    page, _, _, errors = fullpage
    from app import db, foods
    with db.connect() as conn:
        foods.insert_food(conn, {'source':'user', 'name':'Synthetic recipe oats',
                                'calories_kcal':380, 'protein_g':13,
                                'carbs_g':68, 'fat_g':7})
    seen = set()

    def collect():
        for control in NUTRITION_CONTROLS:
            if control in seen:
                continue
            node = page.locator('#' + control)
            if node.is_visible() and node.is_enabled():
                node.scroll_into_view_if_needed()
                if node.evaluate('n=>n.tagName') == 'BUTTON':
                    node.click(trial=True)
                seen.add(control)

    page.click('#nutrition-day-label')
    collect()
    page.click('#nutrition-day-label')
    for summary in page.locator('#nutrition-library details > summary').all():
        summary.click()
    page.select_option('#shopping-item-unit', '__custom__')
    page.select_option('#pantry-item-unit', '__custom__')
    page.select_option('#copy-mode', 'meal')
    collect()
    page.fill('#copy-source-date', '2026-10-01')
    page.select_option('#copy-source-meal', 'Lunch')
    page.click('#copy-preview-btn')
    expect(page.locator('#copy-confirm-btn')).to_be_visible()
    collect()
    page.fill('#save-meal-name', 'Synthetic lunch')
    page.fill('#save-meal-date', '2026-10-01')
    page.select_option('#save-meal-meal', 'Lunch')
    page.click('#save-meal-btn')
    page.click('[data-meal-action=add]')
    expect(page.locator('#apply-meal-confirm-btn')).to_be_enabled()
    collect()
    page.route('**/api/meal-templates/*/apply', lambda r: r.fulfill(status=503, json={'detail':'Synthetic failure'}))
    page.click('#apply-meal-confirm-btn')
    expect(page.locator('#apply-meal-retry-btn')).to_be_visible()
    collect()
    page.unroute('**/api/meal-templates/*/apply')
    page.click('#apply-meal-retry-btn')
    expect(page.locator('#apply-meal-panel')).to_be_hidden()
    page.fill('#recipe-name', 'Synthetic recipe')
    page.fill('#recipe-ingredient-search', 'Synthetic recipe oats')
    page.locator('[data-recipe-food-index]').first.click()
    with page.expect_response('**/api/recipes') as saved:
        page.click('#recipe-save-btn')
    assert saved.value.ok, saved.value.text()
    page.click('[data-recipe-action=edit]')
    expect(page.locator('#recipe-cancel-edit-btn')).to_be_visible()
    collect()
    page.click('#recipe-cancel-edit-btn')
    page.click('[data-recipe-action=log]')
    expect(page.locator('#recipe-log-confirm-btn')).to_be_enabled()
    collect()
    page.route('**/api/recipes/*/log', lambda r: r.fulfill(status=503, json={'detail':'Synthetic failure'}))
    page.click('#recipe-log-confirm-btn')
    expect(page.locator('#recipe-log-retry-btn')).to_be_visible()
    collect()
    page.unroute('**/api/recipes/*/log')
    page.click('#recipe-log-retry-btn')
    expect(page.locator('#recipe-log-panel')).to_be_hidden()
    # Exercise the real hydration deadline without changing any control styles.
    page.evaluate('beginNutritionInitialHydration()')
    expect(page.locator('#nutrition-hydration-retry')).to_be_visible(timeout=20000)
    collect()
    page.click('#nutrition-hydration-retry')
    expect(page.locator('#nutrition-hydration-retry')).to_be_hidden()
    assert set(NUTRITION_CONTROLS) == seen, sorted(set(NUTRITION_CONTROLS) - seen)
    assert not errors

@pytest.mark.parametrize('width',[430])
def test_today_labels_and_readiness_copy(fullpage,width):
    page,_,_,errors=fullpage
    page.click('[data-target=overview-panel]')
    page.click('#open-readiness')
    page.select_option('#readiness-pain-status','present')
    page.fill('#readiness-pain-note','Synthetic check-in')
    page.click('#save-readiness')
    expect(page.locator('#readiness-sheet')).to_be_hidden()
    expect(page.locator('#open-readiness')).to_contain_text('Check-in saved')
    expect(page.locator('#open-readiness .day-loop-action')).to_have_text('Edit')
    assert 'revision' not in page.inner_text('#today-now').lower()
    for row in page.locator('.day-loop-row').all():
        row.hover()
        styles=page.locator('#day-loop-rail .day-loop-label').evaluate_all("ns=>ns.map(n=>{const s=getComputedStyle(n);return [s.textDecorationLine,s.fontWeight,s.fontSize,s.color]})")
        # Four Log rows since S37 moved Food into the Nutrition group as "Log
        # food". Every row title is the same ink; a saved check-in says it is
        # done with the green status mark (spec §2.3), not a green title.
        assert len(styles)==4
        assert all(s==styles[0] for s in styles)
        assert styles[0][0]=='none'
    mark = page.locator('#open-readiness .today-mark')
    assert mark.evaluate("n => getComputedStyle(n).backgroundColor") == page.evaluate(
        "() => { const i = document.createElement('i'); i.style.color = 'var(--success)'; document.body.append(i); const c = getComputedStyle(i).color; i.remove(); return c; }")
    assert not errors

NUTRITION_CONTROLS = ['nutrition-hydration-retry', 'nutrition-previous-day', 'nutrition-day-label', 'nutrition-date', 'nutrition-today', 'nutrition-next-day', 'open-food-search', 'shopping-item-name', 'shopping-item-quantity', 'shopping-item-unit', 'shopping-item-custom-unit', 'shopping-item-notes', 'shopping-item-add-btn', 'pantry-item-name', 'pantry-item-category', 'pantry-item-unit', 'pantry-item-custom-unit', 'pantry-item-current', 'pantry-item-threshold', 'pantry-item-target', 'pantry-item-notes', 'pantry-item-add-btn', 'pantry-pref-animal', 'pantry-pref-beef', 'pantry-pref-organic', 'pantry-pref-notes', 'pantry-preferences-save-btn', 'copy-mode', 'copy-source-date', 'copy-source-meal', 'copy-target-date', 'copy-target-meal', 'copy-preview-btn', 'copy-confirm-btn', 'save-meal-name', 'save-meal-date', 'save-meal-meal', 'save-meal-btn', 'saved-meals-archived', 'apply-meal-date', 'apply-meal-meal', 'apply-meal-confirm-btn', 'apply-meal-retry-btn', 'apply-meal-cancel-btn', 'recipe-name', 'recipe-yield-qty', 'recipe-yield-unit', 'recipe-ingredient-search', 'recipe-notes', 'recipe-save-btn', 'recipe-cancel-edit-btn', 'recipes-archived', 'recipe-log-portions', 'recipe-log-date', 'recipe-log-meal', 'recipe-log-notes', 'recipe-log-confirm-btn', 'recipe-log-retry-btn', 'recipe-log-cancel-btn', 'copy-latest-nutrition', 'calories', 'protein-g', 'carbs-g', 'fat-g', 'fiber-g', 'nutrition-notes']
