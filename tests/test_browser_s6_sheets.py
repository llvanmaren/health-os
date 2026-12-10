"""S6 sheet presentation and frozen f489919 control inventory. Synthetic HTTP only."""
import re
import pytest
from playwright.sync_api import expect
from test_browser_nutrition_desktop_composition import fullpage, lane, evidence_dir, select_seeded_date
from test_browser_nutrition_review_disclosure import open_local_catalog_review
from test_browser_s5_polish import AUDIT
from tests.browser_bounds import bounded

BASELINE_CONTROLS = {'food-review-modal': ['close-food-review', 'confirm-food-review', 'label-value-basis', 'label-energy-unit', 'review-name-input', 'review-brand-input', 'review-barcode-input', 'review-cal-input', 'review-protein-input', 'review-carbs-input', 'review-fat-input', 'review-fiber-input', 'review-sugar-input', 'review-satfat-input', 'review-sodium-input', 'review-salt-input', 'review-servingg-input', 'review-serving-label-input', 'review-cnf-portion', 'review-quantity', 'review-unit', 'review-meal', 'review-date', 'review-notes-input', 'review-edit-food', 'legacy-diary-new-intent', 'review-refresh-catalog', 'review-queue-button', 'review-cancel-edit', 'review-save-edit', 'review-add-button'], 'entry-correction-modal': ['entry-correction-close', 'entry-date', 'entry-meal', 'entry-notes', 'entry-method', 'entry-quantity', 'entry-unit', 'entry-replacement-name', 'entry-replacement-serving', 'entry-replacement-calories', 'entry-replacement-protein_g', 'entry-replacement-carbs_g', 'entry-replacement-fat_g', 'entry-replacement-fiber_g', 'entry-replacement-sugar_g', 'entry-replacement-saturated_fat_g', 'entry-replacement-sodium_mg', 'entry-correction-review', 'entry-correction-save'], 'food-finder-modal': ['close-food-finder', 'finder-mode-search', 'finder-mode-scan', 'finder-mode-label', 'finder-mode-manual', 'review-meal-draft', 'meal-draft-date', 'meal-draft-meal', 'meal-draft-refresh', 'meal-draft-submit', 'meal-draft-back', 'meal-draft-discard', 'food-search-input', 'finder-meal', 'plate-photo-input', 'plate-discard', 'plate-analyse', 'plate-estimate-note', 'plate-confirm-cancel', 'plate-confirm-send', 'plate-meal-name', 'plate-meal-slot', 'start-scan', 'stop-scan', 'barcode-input', 'scan-add-custom', 'label-photo-input', 'label-discard', 'label-review-manually', 'label-analyse', 'label-confirm-cancel', 'label-confirm-send', 'plate-add'], 'repeat-review-modal': ['close-repeat-review', 'confirm-repeat-review', 'repeat-review-meal', 'repeat-review-date', 'repeat-review-add'], 'purchase-review-sheet': ['purchase-review-close', 'purchase-review-confirm'], 'body-form': ['body-date', 'weight-kg', 'body-fat-pct', 'waist-cm', 'body-notes', 'body-save', 'body-retry-save', 'body-cancel-edit'], 'readiness-sheet': ['close-readiness', 'readiness-date', 'readiness-pain-status', 'readiness-pain-note', 'readiness-available-time', 'readiness-intent', 'reload-readiness', 'discard-readiness-draft', 'save-readiness']}

# Transport-only/retired controls were already unreachable at f489919.
RETIRED_PHOTO_CONTROLS = {'label-confirm-cancel', 'label-confirm-send', 'plate-confirm-cancel', 'plate-confirm-send'}
HIDDEN_BASELINE = {'confirm-food-review', 'readiness-date'}

def audit_sheet(page, selector, primary=None):
    root=page.locator(selector)
    expect(root).to_be_visible()
    assert not re.search(r'\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4}',root.inner_text())
    for date in root.locator('input[type=date]').all():
        if date.is_visible():
            assert date.evaluate('n=>getComputedStyle(n).opacity') == '0'
            assert date.locator('..').inner_text()
            date.click(trial=True)
    geometry=root.evaluate("""n => ({width:n.clientWidth,scroll:n.scrollWidth,
      inputs:[...n.querySelectorAll('input,select,textarea')].filter(e=>e.checkVisibility()).map(e=>[e.id,parseFloat(getComputedStyle(e).fontSize)]),
      buttons:[...n.querySelectorAll('button')].filter(e=>e.checkVisibility()).map(e=>[e.id,e.getBoundingClientRect().height])})""")
    assert geometry['scroll']<=geometry['width'],geometry
    assert all(size>=16 for _,size in geometry['inputs']),geometry
    assert all(size>=44 for _,size in geometry['buttons']),geometry
    if primary:
        root.evaluate(bounded('n=>Promise.allSettled(n.getAnimations({subtree:true}).filter(a=>a.effect.getComputedTiming().iterations!==Infinity).map(a=>a.finished))'))
        solid=root.evaluate("""n => [...n.querySelectorAll('button')].filter(e=>e.checkVisibility() && !e.matches('[role=tab],[data-readiness-scale],[data-portion-amount][aria-pressed=true]') && getComputedStyle(e).backgroundColor===getComputedStyle(n).color).map(e=>e.id)""")
        assert len(solid)==1,solid
        # S8b: portion presets are a segmented control; at most one option is selected.
        assert root.locator('[data-portion-amount][aria-pressed=true]').count()<=1
        button=page.locator(primary)
        button.scroll_into_view_if_needed()
        box=button.bounding_box()
        assert box['y']>=0 and box['y']+box['height']<=page.viewport_size['height'],box
        button.click(trial=True)

@pytest.mark.parametrize('width',[430])
def test_sheet_themes_geometry_and_controls(fullpage,width):
    page,client,calls,errors=fullpage
    for ids in BASELINE_CONTROLS.values():
        for id in ids: expect(page.locator('#'+id)).to_have_count(0 if id in RETIRED_PHOTO_CONTROLS else 1)
    page.click('[data-target=nutrition-panel]');select_seeded_date(page)
    review=open_local_catalog_review(page)
    page.locator('#review-catalog-details').evaluate('n=>n.open=true')
    for scheme in ['light','dark']:
        page.emulate_media(color_scheme=scheme)
        page.evaluate(bounded('() => Promise.all(document.getAnimations().map(a=>a.finished))'))
        audit_sheet(page,'#food-review-modal','#review-add-button')
        audit=page.evaluate(AUDIT.replace("#nutrition-panel","#food-review-modal"))
        assert audit['texts']
        assert min(t['ratio'] for t in audit['texts'])>=4.5,audit['texts']
        print('food review',scheme,'contrast',min(t['ratio'] for t in audit['texts']))
    expect(page.locator('#review-per100')).to_be_visible()
    page.click('#review-notes-details > summary')
    expect(page.locator('#review-notes-input')).to_be_visible()
    page.click('#review-edit-food')
    audit_sheet(page,'#food-review-modal','#review-save-edit')
    for id in ['review-name-input','review-brand-input','review-cal-input','review-protein-input','review-carbs-input','review-fat-input','review-fiber-input','review-sugar-input','review-satfat-input','review-sodium-input','review-servingg-input','review-serving-label-input']:
        expect(page.locator('#'+id)).to_be_visible();expect(page.locator('#'+id)).to_be_enabled()
    page.click('#close-food-review')
    page.evaluate(bounded("async () => { const d=await api('/api/nutrition/2026-10-14/entries'); await openEntryCorrection(d.entries[0].id); }"))
    for scheme in ['light','dark']:
        page.emulate_media(color_scheme=scheme)
        page.evaluate(bounded('() => Promise.all(document.getAnimations().map(a=>a.finished))'))
        audit_sheet(page,'#entry-correction-modal','#entry-correction-review')
        audit=page.evaluate(AUDIT.replace('#nutrition-panel','#entry-correction-modal'))
        assert min(t['ratio'] for t in audit['texts'])>=4.5,audit['texts']
        print('entry correction',scheme,'contrast',min(t['ratio'] for t in audit['texts']))
    page.click('.s6-source > summary')
    expect(page.locator('#entry-correction-source')).to_be_visible()
    page.select_option('#entry-method','replace')
    for id in BASELINE_CONTROLS['entry-correction-modal']:
        if id in ['entry-quantity','entry-unit','entry-correction-save']:continue
        expect(page.locator('#'+id)).to_be_visible();expect(page.locator('#'+id)).to_be_enabled()
    page.select_option('#entry-method','portion')
    page.click('#entry-correction-review');expect(page.locator('#entry-correction-save')).to_be_enabled()
    audit_sheet(page,'#entry-correction-modal','#entry-correction-save')
    page.click('#entry-correction-close')
    page.evaluate(bounded("async () => { const d=await api('/api/nutrition/2026-10-14/entries'); await openRepeatReview(d.entries[0].id); }"))
    audit_sheet(page,'#repeat-review-modal','#repeat-review-add')
    for id in BASELINE_CONTROLS['repeat-review-modal']:
        expect(page.locator('#'+id)).to_be_visible();expect(page.locator('#'+id)).to_be_enabled()
    page.click('#close-repeat-review')
    page.click('[data-target=overview-panel]');page.click('#open-readiness')
    audit_sheet(page,'#readiness-sheet','#save-readiness')
    page.select_option('#readiness-pain-status','present')
    expect(page.locator('#readiness-pain-note')).to_be_visible()
    page.click('#close-readiness');page.click('[data-target=trends-panel]')
    page.locator('#body-metric-entry').evaluate('n=>n.open=true')
    audit_sheet(page,'#body-form','#body-save')
    page.set_viewport_size({'width':160,'height':932})
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
    assert not errors


@pytest.mark.parametrize('width', [430])
def test_finder_capture_and_multi_food_sheet(fullpage, width):
    page, client, calls, errors = fullpage
    page.click('[data-target=nutrition-panel]');select_seeded_date(page)
    page.click('#open-food-search')
    for id in ['close-food-finder','finder-mode-search','finder-mode-scan','finder-mode-label','finder-mode-manual','food-search-input','finder-meal']:
        expect(page.locator('#'+id)).to_be_visible();expect(page.locator('#'+id)).to_be_enabled()
    audit_sheet(page,'#food-finder-modal')
    page.click('#finder-mode-scan')
    for id in ['barcode-input','scan-add-custom']:
        expect(page.locator('#'+id)).to_be_visible();expect(page.locator('#'+id)).to_be_enabled()
    audit_sheet(page,'#food-finder-modal','#barcode-manual-form button[type=submit]')
    page.click('#finder-mode-manual')
    expect(page.locator('#review-name-input')).to_be_visible()
    audit_sheet(page,'#food-review-modal','#review-add-button')
    expect(page.locator('#review-barcode-input')).to_be_visible()
    page.click('#close-food-review')
    page.click('#open-food-search');page.click('#finder-mode-label')
    import io
    from PIL import Image
    picture=io.BytesIO();Image.new('RGB',(640,480),(160,170,140)).save(picture,format='JPEG')
    with page.expect_file_chooser() as chooser:
        page.click('#label-photo-input')
    chooser.value.set_files(dict(name='synthetic.jpg',mimeType='image/jpeg',buffer=picture.getvalue()))
    expect(page.locator('#label-review-manually')).to_be_enabled()
    expect(page.locator('#label-discard')).to_be_enabled()
    audit_sheet(page,'#food-finder-modal','#label-review-manually')
    page.click('#label-review-manually')
    for id in ['label-value-basis','label-energy-unit','review-salt-input']:
        expect(page.locator('#'+id)).to_be_visible();expect(page.locator('#'+id)).to_be_enabled()
    audit_sheet(page,'#food-review-modal')
    page.click('#close-food-review')
    for name in ['Synthetic acceptance 390','Complete nutrient fixture','All-zero nutrient fixture']:
        if not page.locator('#food-finder-modal').is_visible():page.click('#open-food-search')
        page.click('#finder-mode-search')
        page.fill('#food-search-input',name)
        page.locator('#food-search-results .food-result').filter(has_text=name).first.click()
        page.click('#review-queue-button')
    page.click('#review-meal-draft')
    expect(page.locator('#meal-draft-submit')).to_be_enabled()
    audit_sheet(page,'#food-finder-modal','#meal-draft-submit')
    for id in ['meal-draft-date','meal-draft-meal','meal-draft-refresh','meal-draft-submit','meal-draft-back','meal-draft-discard']:
        expect(page.locator('#'+id)).to_be_visible();expect(page.locator('#'+id)).to_be_enabled()
    panel=page.locator('#meal-draft-panel')
    panel.evaluate('n=>n.scrollTop=n.scrollHeight')
    last=page.locator('.meal-draft-item').last.bounding_box()
    footer=page.locator('.s6-meal-footer').bounding_box()
    assert last['y']+last['height']<=footer['y'],(last,footer)
    page.locator('.s6-item-options > summary').last.click()
    page.locator('[data-meal-remove]').last.click(trial=True)
    page.locator('[data-meal-edit]').last.click()
    expect(page.locator('#review-queue-button')).to_have_text('Save portion to list')
    page.click('#review-queue-button');page.click('#review-meal-draft')
    expect(page.locator('#meal-draft-submit')).to_be_enabled()
    page.set_viewport_size({'width':430,'height':520})
    audit_sheet(page,'#food-finder-modal','#meal-draft-submit')
    page.set_viewport_size({'width':160,'height':932})
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
    assert not errors


@pytest.mark.parametrize('width',[430])
def test_purchase_sheet(fullpage,width):
    page,client,calls,errors=fullpage
    page.click('[data-target=nutrition-panel]')
    for summary in page.locator('#nutrition-library details > summary').all():summary.click()
    page.fill('#shopping-item-name','Synthetic oats')
    page.fill('#shopping-item-quantity','1')
    page.select_option('#shopping-item-unit','g')
    page.click('#shopping-item-add-btn')
    page.locator('[data-shopping-op=purchase]').first.click()
    expect(page.locator('#purchase-review-content')).to_be_visible()
    page.check('input[name=purchase-action][value=mark_only]')
    for id in BASELINE_CONTROLS['purchase-review-sheet']:
        expect(page.locator('#'+id)).to_be_visible();expect(page.locator('#'+id)).to_be_enabled()
    audit_sheet(page,'#purchase-review-sheet','#purchase-review-confirm')
    assert not errors

@pytest.fixture(autouse=True)
def s6_viewport(fullpage):
    fullpage[0].set_viewport_size({'width': 430, 'height': 932})


@pytest.mark.parametrize('width', [430])
def test_frozen_inventory_and_conditional_reachability(fullpage, width):
    """Every baseline ID, including recovery and camera/consent states, is exercised."""
    import subprocess
    import io
    from PIL import Image
    page, client, calls, errors = fullpage
    source = subprocess.check_output(['git', 'show', 'f489919:app/static/index.html'], text=True)
    actual = page.evaluate("""({source, roots}) => {
      const doc = new DOMParser().parseFromString(source, 'text/html');
      return Object.fromEntries(roots.map(id => [id, [...doc.getElementById(id).querySelectorAll('button[id],a[id],input[id],select[id],textarea[id],summary[id]')].map(n=>n.id)]));
    }""", {'source': source, 'roots': list(BASELINE_CONTROLS)})
    assert actual['food-finder-modal'].count('finder-manual-start') == 1
    actual['food-finder-modal'].remove('finder-manual-start')
    expect(page.locator('#finder-manual-start')).to_have_count(0)
    assert actual == BASELINE_CONTROLS
    seen = set()
    required = set(sum(BASELINE_CONTROLS.values(), [])) - HIDDEN_BASELINE - RETIRED_PHOTO_CONTROLS

    def collect():
        for id in sorted(required - seen):
            node = page.locator('#' + id)
            if node.is_visible() and node.is_enabled():
                node.scroll_into_view_if_needed()
                node.click(trial=True)
                seen.add(id)

    page.click('[data-target=nutrition-panel]'); select_seeded_date(page)
    open_local_catalog_review(page)
    page.locator('#review-catalog-details > summary').click()
    page.locator('#review-notes-details > summary').click()
    collect()
    page.click('#review-edit-food'); collect()
    page.click('#review-cancel-edit')
    page.evaluate("Object.defineProperty(navigator, 'onLine', {configurable:true, value:false}); dispatchEvent(new Event('offline'))")
    page.fill('#review-quantity', '2')
    # S46: the server review follows typing after a pause; offline it ends on
    # "Review again" once that pause is over.
    expect(page.locator('#review-refresh-catalog')).to_be_visible()
    page.evaluate("Object.defineProperty(navigator, 'onLine', {configurable:true, value:true}); dispatchEvent(new Event('online'))")
    collect(); page.click('#review-refresh-catalog')
    expect(page.locator('#review-add-button')).to_be_enabled()
    page.click('#review-queue-button'); collect()
    page.click('#review-meal-draft')
    expect(page.locator('#meal-draft-submit')).to_be_enabled(); collect()
    page.click('#close-food-finder')
    page.evaluate("() => { sessionStorage.setItem(LEGACY_DIARY_PENDING, 'pending'); openReview({name:'Synthetic manual',source:'user'}, {custom:true}); }")
    collect(); page.click('#legacy-diary-new-intent')
    page.evaluate("openReview({name:'Synthetic label',source:'user'}, {custom:true,fromLabel:true})")
    collect(); page.click('#close-food-review')
    candidate = dict(reference_food_id=2, food_code=10, name_en='Synthetic reference', name_fr='',
                     attribution='Synthetic attribution', source_url='https://example.test/cnf', licence_url='https://example.test/licence',
                     nutrients={'calories_kcal':52}, portions=[dict(portion_id=100,label_en='1 medium',label_fr='',gram_weight=182)],
                     addable=False, missing_requirements=['sugar_g'], review_fingerprint='a'*64)
    page.evaluate("c=>openReview({name:c.name_en,source:'cnf',cnf_candidate:c},{cnf:true})", candidate)
    collect(); page.click('#close-food-review')
    if page.locator('#food-finder-modal').is_visible(): page.click('#close-food-finder')
    page.evaluate(bounded("async()=>{const d=await api('/api/nutrition/2026-10-14/entries');await openEntryCorrection(d.entries[0].id)}"))
    collect(); page.select_option('#entry-method','replace'); collect()
    page.select_option('#entry-method','portion'); page.click('#entry-correction-review')
    expect(page.locator('#entry-correction-save')).to_be_enabled(); collect(); page.click('#entry-correction-close')
    page.evaluate(bounded("async()=>{const d=await api('/api/nutrition/2026-10-14/entries');await openRepeatReview(d.entries[0].id)}"))
    collect(); page.click('#close-repeat-review')
    page.click('[data-target=overview-panel]'); page.click('#open-readiness')
    page.select_option('#readiness-pain-status','present'); collect()
    page.route('**/api/readiness', lambda r: r.fulfill(status=409,json={'detail':'Readiness changed elsewhere'}) if r.request.method=='PUT' else r.continue_())
    page.click('#save-readiness')
    expect(page.locator('#reload-readiness')).to_be_visible(); collect()
    page.click('#discard-readiness-draft'); page.click('#close-readiness')
    page.click('[data-target=trends-panel]'); page.locator('#body-metric-entry').evaluate('n=>n.open=true')
    collect()
    page.fill('#weight-kg','79')
    page.route('**/api/body-metrics', lambda r:r.fulfill(status=503,json={'detail':'Synthetic uncertain save'}) if r.request.method=='POST' else r.continue_())
    page.click('#body-save'); expect(page.locator('#body-retry-save')).to_be_visible(); collect()
    page.unroute('**/api/body-metrics'); page.click('#body-retry-save')
    expect(page.locator('#body-retry-save')).to_be_hidden()
    page.locator('#body-history details').first.locator('summary').click()
    page.locator('#body-history [data-action=edit-body]').first.click(); collect()
    page.click('#body-cancel-edit')
    page.click('[data-target=nutrition-panel]')
    for summary in page.locator('#nutrition-library details > summary').all(): summary.click()
    page.fill('#shopping-item-name','Synthetic purchase');page.fill('#shopping-item-quantity','1')
    page.select_option('#shopping-item-unit','g');page.click('#shopping-item-add-btn')
    page.locator('[data-shopping-op=purchase]').first.click()
    page.check('input[name=purchase-action][value=mark_only]');collect();page.click('#purchase-review-close')
    capability={'vision':{'state':'enabled','accepts_upload':True,'provider':'openai','reservation_cents':1}}
    page.route('**/api/nutrition-label/capabilities',lambda r:r.fulfill(json=capability))
    page.route('**/api/nutrition/meal-photo-capability',lambda r:r.fulfill(json=capability))
    page.click('#open-food-search');collect()
    page.click('#finder-mode-scan');collect()
    # Synthetic camera boundary: exercise the actual scanner UI state, no device access.
    page.evaluate("() => { HealthOSScanner.start = options => options.onStatus('scanning'); }")
    page.click('#start-scan');collect();page.click('#stop-scan')
    page.click('#finder-mode-manual');collect()
    expect(page.locator('#review-name-input')).to_be_visible()
    page.click('#close-food-review')
    if not page.locator('#food-finder-modal').is_visible(): page.click('#open-food-search')
    page.click('#finder-mode-label');collect()
    picture=io.BytesIO();Image.new('RGB',(640,480),(160,170,140)).save(picture,format='JPEG')
    upload=dict(name='synthetic.jpg',mimeType='image/jpeg',buffer=picture.getvalue())
    with page.expect_file_chooser() as chooser: page.click('#label-photo-input')
    chooser.value.set_files(upload)
    expect(page.locator('#label-analyse')).to_be_enabled();collect()
    audit_sheet(page, '#food-finder-modal', '#label-analyse')
    page.click('#finder-mode-label');page.get_by_role('button', name='Meal', exact=True).click();collect()
    with page.expect_file_chooser() as chooser: page.click('#plate-photo-input')
    chooser.value.set_files(upload)
    expect(page.locator('#plate-analyse')).to_be_enabled();collect()
    page.get_by_role('button', name='Meal', exact=True).click()
    expect(page.locator('#plate-estimate-note')).to_be_visible()
    audit_sheet(page, '#food-finder-modal', '#plate-analyse')
    page.route('**/api/nutrition/meal-photo/analyze',lambda r:r.fulfill(json=dict(
        total_calories_kcal_low=90,total_calories_kcal_high=110,
        components=[dict(name='Synthetic oats',portion_amount=100,portion_unit='g',calories_kcal=100,protein_g=3,carbs_g=20,fat_g=1,confidence='medium')],
        assumptions=[],warnings=[])))
    page.click('#plate-analyse')
    expect(page.locator('#plate-estimate')).to_be_visible()
    expect(page.locator('#plate-add')).to_be_visible()
    expect(page.locator('#plate-add')).to_be_enabled();collect()
    assert required == seen, sorted(required - seen)
    assert not errors
