"""S6b presentation contracts; synthetic authenticated HTTP only."""
import pytest
from playwright.sync_api import expect
from test_browser_nutrition_desktop_composition import fullpage, lane, evidence_dir, select_seeded_date
from test_browser_nutrition_review_disclosure import open_local_catalog_review
from tests.browser_bounds import bounded

MODES = ["search", "scan", "label"]

def rounded(page, root):
    result = page.locator(root).evaluate("""root => [...root.querySelectorAll('input,select,textarea')]
      .filter(n => n.checkVisibility()).map(n => {
        const round = e => parseFloat(getComputedStyle(e).borderRadius) > 0;
        let grouped = false;
        for(let p=n.parentElement;p && root.contains(p);p=p.parentElement)
          if(round(p) && ['hidden','clip'].includes(getComputedStyle(p).overflow)) grouped=true;
        return [n.id, round(n) || grouped];
      })""")
    assert all(ok for _, ok in result), result

def no_overflow(page, root):
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    assert page.locator(root).evaluate('n=>n.scrollWidth <= n.clientWidth')

@pytest.mark.parametrize('width,height', [(430,932),(1440,900),(160,932)])
def test_fixed_modes_rounding_photo_and_results(fullpage, width, height):
    page, client, calls, errors = fullpage
    page.set_viewport_size(dict(width=width,height=height))
    page.click('[data-target=nutrition-panel]'); select_seeded_date(page)
    page.click('#open-food-search')
    heights=[]
    for mode in MODES:
        page.click('#finder-mode-'+mode)
        heights.append(page.locator('#food-finder-modal > div').bounding_box()['height'])
        rounded(page,'#food-finder-modal'); no_overflow(page,'#food-finder-modal')
    assert max(heights)-min(heights)<=1, heights
    print('S6b heights',width,dict(zip(MODES,heights)))
    page.click('#finder-mode-search')
    expect(page.locator('#plate-reference')).to_be_hidden()
    expect(page.locator('#food-search-results')).not_to_contain_text(__import__('re').compile(r'revision \d+',__import__('re').I))
    page.wait_for_load_state('networkidle')
    page.evaluate("""() => { clearTimeout(foodSearchTimer); finderSearchGuard.invalidate(); renderFoodResults([{id:999,name:'Synthetic <food>',source:'user',calories_kcal:100,is_favorite:true,personal_version:{revision:7}}]); }""")
    expect(page.locator('#food-search-results')).to_contain_text('My version · based on USDA')
    expect(page.locator('#food-search-results')).not_to_contain_text(__import__('re').compile(r'revision \d+',__import__('re').I))
    expect(page.locator('#food-search-results strong')).to_have_text('Synthetic <food>')
    star=page.locator('#food-search-results .favorite-toggle')
    box=star.bounding_box()
    assert box['width']>=44 and box['height']>=44
    expect(star).to_have_attribute('aria-label','Remove Synthetic <food> from favourites')
    page.click('#finder-mode-label')
    expect(page.locator('#finder-mode-label')).to_have_text('Photo')
    page.get_by_role('button',name='Meal',exact=True).click()
    expect(page.locator('#plate-photo-input')).to_be_visible()
    expect(page.locator('#plate-analysis-headline')).to_contain_text('off')
    rounded(page,'#food-finder-modal'); no_overflow(page,'#food-finder-modal')
    page.get_by_role('button',name='Label',exact=True).click()
    expect(page.locator('#label-photo-input')).to_be_visible()
    assert not errors

@pytest.mark.parametrize('width', [430,160])
def test_readiness_contrast_and_sheet_fields(fullpage, width):
    page, client, calls, errors = fullpage
    page.set_viewport_size(dict(width=width,height=932))
    page.click('[data-target=overview-panel]');page.click('#open-readiness')
    page.click('#readiness-energy button[data-value="3"]')
    colors=[]
    for scheme in ['light','dark']:
        page.emulate_media(color_scheme=scheme)
        values=page.locator('#readiness-energy').evaluate(r"""n=>{
          const a=getComputedStyle(n.querySelector('[aria-pressed=true]'));
          const b=getComputedStyle(n.querySelector('[aria-pressed=false]'));
          const lum=c=>c.match(/[\d.]+/g).slice(0,3).map(Number).map(v=>{v/=255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4}).reduce((s,v,i)=>s+v*[.2126,.7152,.0722][i],0);
          const ratio=(x,y)=>(Math.max(lum(x),lum(y))+.05)/(Math.min(lum(x),lum(y))+.05);
          return {bg:a.backgroundColor,text:a.color,pill:ratio(a.backgroundColor,b.backgroundColor),contrast:ratio(a.backgroundColor,a.color)};
        }""")
        assert values['pill']>=3 and values['contrast']>=4.5,values
        colors.append(values['bg']);print('S6b contrast',scheme,values)
        rounded(page,'#readiness-sheet');no_overflow(page,'#readiness-sheet')
        box=page.locator('#readiness-energy legend').bounding_box()
        button=page.locator('#readiness-energy .readiness-values').bounding_box()
        assert box['y']+box['height']+7<=button['y']
    assert colors[0]!=colors[1]
    page.select_option('#readiness-pain-status','present');rounded(page,'#readiness-sheet')
    page.click('#close-readiness');page.click('[data-target=nutrition-panel]');select_seeded_date(page)
    open_local_catalog_review(page)
    rounded(page,'#food-review-modal');no_overflow(page,'#food-review-modal')
    page.click('#review-edit-food');rounded(page,'#food-review-modal')
    page.click('#close-food-review')
    page.evaluate(bounded("async()=>{const d=await api('/api/nutrition/2026-10-14/entries');await openEntryCorrection(d.entries[0].id)}"))
    rounded(page,'#entry-correction-modal');no_overflow(page,'#entry-correction-modal')
    assert page.locator('#entry-quantity').evaluate("n=>n.closest('.sheet-field-group').contains(document.querySelector('#entry-unit'))")
    page.select_option('#entry-method','replace')
    rounded(page,'#entry-correction-modal');no_overflow(page,'#entry-correction-modal')
    page.click('#entry-correction-close');page.click('[data-target=trends-panel]')
    page.locator('#body-metric-entry').evaluate('n=>n.open=true')
    rounded(page,'#body-form');no_overflow(page,'#body-form')
    assert not errors

@pytest.mark.parametrize('width', [430])
def test_complete_coverage_moves_but_unknown_warning_stays(fullpage, width):
    page, client, calls, errors = fullpage
    page.set_viewport_size(dict(width=width,height=932))
    page.click('[data-target=nutrition-panel]');select_seeded_date(page)
    for name, complete in [('Complete nutrient fixture',True),('Unknown nutrient fixture',False)]:
        page.click('#open-food-search')
        page.fill('#food-search-input',name)
        page.locator('#food-search-results .food-result').filter(has_text=name).first.click()
        expect(page.locator('#review-add-button')).to_be_enabled()
        # S26/B10: the coverage sentence belongs to the one "Nutrient facts &
        # source" disclosure once everything is known, and stays in the quoted
        # line only while something is still unknown.
        quoted=page.locator('#review-totals .nutrient-status')
        inside=page.locator('#review-facts-body .nutrient-status')
        if complete:
            expect(quoted).to_have_count(0)
            expect(page.locator('#review-totals > .nutrient-compact .nutrient-status')).to_have_count(0)
            expect(inside).to_be_hidden()
            page.locator('#review-catalog-details > summary').click()
            expect(inside).to_be_visible()
            expect(inside).to_have_text('Nutrient data coverage: complete')
            page.locator('#review-catalog-details > summary').click()
        else:
            expect(quoted).to_be_visible()
            expect(quoted).not_to_have_text('Nutrient data coverage: complete')
            expect(page.locator('#review-totals > .nutrient-compact .nutrient-status')).to_have_count(1)
            expect(inside).to_have_count(0)
        page.click('#close-food-review')
    assert not errors


@pytest.mark.parametrize('width', [430])
def test_photo_component_search_preserves_review(fullpage, width):
    from test_browser_photo_meal_estimate import open_photo_review
    page, client, calls, errors = fullpage
    page.set_viewport_size(dict(width=width,height=932))
    analyses, writes = open_photo_review(page)
    page.get_by_role('spinbutton', name='kcal, item 1', exact=True).fill('320')
    page.get_by_role('button', name='Find this food', exact=True).first.click()
    expect(page.locator('#finder-search-mode')).to_be_visible()
    expect(page.locator('#food-search-input')).to_have_value('Salmon')
    expect(page.locator('#food-search-input')).to_be_focused()
    expect(page.locator('#finder-mode-search')).to_have_attribute('aria-selected','true')
    page.click('#finder-mode-label')
    expect(page.locator('#plate-estimate')).to_be_visible()
    expect(page.get_by_role('spinbutton', name='kcal, item 1', exact=True)).to_have_value('320')
    expect(page.locator('#plate-add')).to_be_enabled()
    expect(page.locator('#plate-meal-name')).to_be_focused()
    page.click('#finder-mode-manual')
    expect(page.locator('#review-name-input')).to_be_visible()
    page.click('#close-food-review'); page.click('#open-food-search')
    page.click('#finder-mode-label')
    expect(page.locator('#plate-estimate')).to_be_hidden()
    assert len(analyses)==1 and not writes and not errors
