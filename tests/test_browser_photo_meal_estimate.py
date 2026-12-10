"""Synthetic photo response, real authenticated diary writes; no provider traffic."""
import tempfile
import io
import json
import os
from pathlib import Path
import pytest
from PIL import Image
from playwright.sync_api import expect
from app import db
from test_browser_nutrition_desktop_composition import fullpage, lane, evidence_dir, SEEDED_DATE


def open_photo_review(page, fallback=False, evidence=None):
    page.route('**/api/nutrition/meal-photo-capability', lambda route: route.fulfill(json={
        'vision': {'state':'enabled','accepts_upload':True,'provider':'openai','reservation_cents':1}}))
    payload = dict(total_calories_kcal_low=500,total_calories_kcal_high=700,
        components=[dict(name=name,portion_amount=amount,portion_unit='g',calories_kcal=kcal,protein_g=p,carbs_g=c,fat_g=f,confidence='medium')
        for name,amount,kcal,p,c,f in [('Salmon',150,300.4,32.04,0,18.02),('Rice',120,156,3,34,0.4),('Broccoli',80,28.02,2.36,5.63,0.31)]],
        assumptions=['portion_scale','hidden_oil'],warnings=['low_confidence'])
    if evidence:
        payload['components'][0]['confidence'] = 'low'
    if fallback:
        for component in payload['components']:
            component['calories_kcal'] = None
            component['portion_amount'] = None
            component['portion_unit'] = 'unknown'
    analyses=[]
    def analyse(route):
        analyses.append(route.request.post_data_json)
        route.fulfill(json=payload)
    page.route('**/api/nutrition/meal-photo/analyze', analyse)
    writes=[]
    page.on('request',lambda request: writes.append(request.post_data_json) if request.method=='POST' and request.url.endswith('/entries') else None)
    page.click('#open-food-search')
    page.select_option('#finder-meal','Dinner')
    page.click('#finder-mode-label')
    page.get_by_role('button', name='Meal', exact=True).click()
    picture=io.BytesIO(); Image.new('RGB',(640,480),(160,170,140)).save(picture,format='JPEG')
    with page.expect_file_chooser() as chooser:
        page.click('#plate-photo-input')
    chooser.value.set_files(dict(name='synthetic.jpg',mimeType='image/jpeg',buffer=picture.getvalue()))
    page.fill('#plate-estimate-note', 'no sauce, lean beef')
    assert not analyses and not writes
    if evidence and page.viewport_size['width'] == 430:
        page.screenshot(path=str(evidence / 'phone-430-photo-picked.png'))
    page.click('#plate-analyse')
    expect(page.locator('#plate-estimate')).to_be_visible()
    assert len(analyses) == 1
    assert analyses[0]['provider_confirmed'] is True
    assert analyses[0]['note'] == 'no sauce, lean beef'
    return analyses, writes


@pytest.mark.parametrize('width,height', [(430,932),(1440,900)])
def test_review_photo_adds_one_meal(fullpage, width, height):
    page, client, provider_calls, errors = fullpage
    page.set_viewport_size(dict(width=width,height=height))
    analyses, writes = open_photo_review(page)
    expect(page.locator('#plate-estimate-total')).to_contain_text('484 kcal')
    expect(page.locator('#plate-meal-slot')).to_have_value('Dinner')
    expect(page.locator('#plate-estimate-context')).to_have_text('')
    expect(page.get_by_role('textbox',name='Portion, item 1',exact=True)).to_have_value('150 g')
    expect(page.get_by_role('spinbutton',name='kcal, item 1',exact=True)).to_have_value('300')
    expect(page.get_by_role('spinbutton',name='P (g), item 1',exact=True)).to_have_value('32')
    expect(page.get_by_role('spinbutton',name='F (g), item 2',exact=True)).to_have_value('0.4')
    assert len(analyses)==1 and not writes
    page.get_by_role('spinbutton',name='kcal, item 1',exact=True).fill('320.4')
    expect(page.locator('#plate-estimate-total')).to_contain_text('504 kcal')
    expect(page.get_by_role('spinbutton',name='kcal, item 1',exact=True)).to_have_value('320.4')
    page.get_by_role('spinbutton',name='kcal, item 1',exact=True).fill('320')
    page.get_by_role('button',name='Remove item 3',exact=True).click()
    expect(page.locator('#plate-estimate-total')).to_contain_text('476 kcal')
    page.fill('#plate-meal-name','Salmon and rice')
    assert not writes
    add_box = page.locator('#plate-add').bounding_box()
    assert 0 <= add_box['y'] and add_box['y'] + add_box['height'] <= height
    evidence=Path(os.environ.get('PHOTO_MEAL_EVIDENCE',str(Path(__file__).resolve().parents[2]/'photo-meal-evidence')))
    evidence.mkdir(parents=True,exist_ok=True)
    page.locator('#plate-estimate').evaluate("node => node.scrollIntoView({block:'start'})")
    page.screenshot(path=str(evidence/f'review-{width}x{height}.png'))
    page.locator('#finder-label-mode').evaluate('node => {node.scrollTop = node.scrollHeight;}')
    actions = page.locator('.plate-item-actions').last.bounding_box()
    footer = page.locator('.plate-meal-footer').bounding_box()
    assert actions['y'] >= 0 and actions['y'] + actions['height'] <= footer['y']
    if width == 430:
        page.screenshot(path=str(evidence/'review-430x932-bottom.png'))
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    page.locator('#plate-add').evaluate('node => {node.click(); node.click();}')
    expect(page.locator('#food-finder-modal')).to_be_hidden()
    expect(page.locator('#nutrition-diary')).to_contain_text('Salmon and rice')
    assert len(writes)==1
    assert writes[0] == dict(date=SEEDED_DATE,meal='Dinner',food_name='Salmon and rice',serving='1 meal',source='photo_estimate',
        calories=476,protein_g=35,carbs_g=34,fat_g=18.4,notes='Salmon 150 g · 320 kcal; Rice 120 g · 156 kcal')
    with db.connect() as conn:
        rows=conn.execute("SELECT * FROM nutrition_entries WHERE source='photo_estimate'").fetchall()
        assert len(rows)==1
        assert rows[0]['calories']==476
    group=page.locator('#nutrition-diary details.meal-group').filter(has_text='Salmon and rice')
    if not group.evaluate('node => node.open'): group.locator(':scope > summary').click()
    expect(group.locator('.photo-estimate-provenance')).to_have_text('Photo estimate')
    expect(group.locator('.photo-estimate-provenance')).to_be_visible()
    group.scroll_into_view_if_needed()
    page.screenshot(path=str(evidence/f'diary-{width}x{height}.png'))
    assert not provider_calls and not errors


@pytest.mark.parametrize('width,case', [(430,'fallback'),(430,'partial'),(430,'pending'),(430,'discard'),(430,'today')])
def test_photo_unknowns_discard_and_pending_ownership(fullpage, width, case):
    page, client, calls, errors = fullpage
    if case == 'today':
        from test_browser_nutrition_desktop_composition import select_date
        selected = page.evaluate('localDateYmd()')
        select_date(page, selected)
    analyses, writes = open_photo_review(page, fallback=case=='fallback')
    if case == 'today':
        expect(page.locator('#plate-estimate-context')).to_have_text('')
        assert not writes
    elif case == 'fallback':
        portion = page.get_by_role('textbox', name='Portion, item 1', exact=True)
        expect(portion).to_have_value('')
        expect(portion).to_have_attribute('placeholder', 'Portion')
        expect(page.locator('#plate-estimate-total')).to_have_text('600 kcal · P — g · C — g · F — g')
        page.click('#plate-add')
        expect(page.locator('#food-finder-modal')).to_be_hidden()
        assert writes[0]['calories'] == 600
        assert not any(key in writes[0] for key in ['protein_g','carbs_g','fat_g'])
    elif case == 'partial':
        page.get_by_role('spinbutton',name='kcal, item 1',exact=True).fill('')
        expect(page.locator('#plate-add')).to_be_disabled()
        assert not writes
        page.get_by_role('button',name='Remove item 1',exact=True).click()
        expect(page.locator('#plate-estimate-total')).to_contain_text('184 kcal')
        expect(page.locator('#plate-add')).to_be_enabled()
    elif case == 'discard':
        page.click('#close-food-finder')
        page.click('#open-food-search')
        expect(page.locator('#plate-estimate')).to_be_hidden()
        assert not writes
    else:
        pending=[]
        page.route('**/api/nutrition/*/entries', lambda route: pending.append(route) if route.request.method=='POST' else route.continue_())
        page.click('#plate-add')
        page.wait_for_function("sessionStorage.getItem('health-os-legacy-diary-pending') !== null")
        receipt=page.evaluate("sessionStorage.getItem('health-os-legacy-diary-pending')")
        page.click('#close-food-finder')
        page.click('#open-food-search')
        page.click('#finder-mode-manual')
        expect(page.locator('#food-review-modal')).to_be_hidden()
        assert page.evaluate("sessionStorage.getItem('health-os-legacy-diary-pending')") == receipt
        assert len(pending)==1 and len(writes)==1
        pending[0].abort()
        expect(page.locator('#food-review-modal')).to_be_hidden()
        assert page.evaluate("sessionStorage.getItem('health-os-legacy-diary-pending')") == receipt
    assert not errors and not calls


@pytest.mark.parametrize('width,height', [(430,932),(1440,900)])
def test_plate_footer_keyboard_focus_only_when_review_active(fullpage, width, height):
    page, client, calls, errors = fullpage
    page.set_viewport_size(dict(width=width, height=height))
    analyses, writes = open_photo_review(page)
    expect(page.locator('#plate-add')).to_be_visible()
    page.locator('#close-food-finder').focus()
    page.keyboard.press('Shift+Tab')
    expect(page.locator('#plate-add')).to_be_focused()
    page.keyboard.press('Tab')
    expect(page.locator('#close-food-finder')).to_be_focused()

    page.click('#close-food-finder')
    page.click('#open-food-search')
    page.click('#finder-mode-manual')
    expect(page.locator('#plate-add')).to_be_hidden()
    expect(page.locator('#review-name-input')).to_be_focused()
    page.locator('#close-food-review').focus()
    page.keyboard.press('Shift+Tab')
    expect(page.locator('#review-add-button')).to_be_focused()
    expect(page.locator('#plate-add')).not_to_be_focused()
    page.keyboard.press('Tab')
    expect(page.locator('#close-food-review')).to_be_focused()
    assert not writes and not calls and not errors


@pytest.mark.parametrize('width,height', [(430,932),(390,844),(1440,900)])
def test_photo_review_geometry_and_evidence(fullpage, width, height):
    page, client, calls, errors = fullpage
    page.set_viewport_size(dict(width=width, height=height))
    evidence = Path(os.environ.get('PHOTO_ONE_TAP_EVIDENCE', tempfile.mkdtemp(prefix='photo-one-tap-evidence-')))
    evidence.mkdir(parents=True, exist_ok=True)
    analyses, writes = open_photo_review(page, evidence=evidence)
    for i, name in enumerate(['Raspberry loaf cake slice', 'White icing glaze', 'Fresh raspberries'], 1):
        page.get_by_role('textbox', name=f'Food, item {i}', exact=True).fill(name)
    page.select_option('#plate-meal-slot', 'Breakfast')
    original = page.locator('.plate-item-nutrients input').evaluate_all('nodes => nodes.map(n => n.value)')
    for value in ['1234', '20.5']:
        page.locator('.plate-item-nutrients input').evaluate_all('(nodes, value) => nodes.forEach(n => { n.value = value; })', value)
        geometry = page.evaluate("""() => {
          const field = document.querySelector('#plate-meal-name').getBoundingClientRect();
          return {
            edges: [...document.querySelectorAll('.vision-component')].map(n => {
              const r = n.getBoundingClientRect(); return [Math.abs(r.left-field.left), Math.abs(r.right-field.right)];
            }),
            inputs: [...document.querySelectorAll('#plate-estimate input')].map(n => ({value:n.value, scroll:n.scrollWidth, client:n.clientWidth})),
            labels: [...document.querySelectorAll('.plate-item-nutrients label')].map(n => {
              const range=document.createRange(); range.selectNodeContents(n.firstChild);
              return range.getClientRects().length;
            })
          };
        }""")
        if width < 600:
            assert all(left <= 2 and right <= 2 for left, right in geometry['edges']), geometry
        assert all(n['scroll'] <= n['client'] for n in geometry['inputs']), geometry
        assert all(lines == 1 for lines in geometry['labels']), geometry
    page.locator('#plate-estimate').evaluate("n => n.scrollIntoView({block:'start'})")
    page.locator('.plate-item-nutrients input').evaluate_all('(nodes, values) => nodes.forEach((n,i) => {n.value=values[i];})', original)
    page.evaluate('document.activeElement.blur()')
    name = {430:'phone-430-review-top.png',390:'phone-390-review.png',1440:'desktop-1440-review.png'}[width]
    page.screenshot(path=str(evidence / name))
    page.locator('.plate-estimate-details summary').click()
    page.locator('#finder-label-mode').evaluate('n => {n.scrollTop=n.scrollHeight;}')
    bottom=page.locator('.plate-estimate-details').bounding_box()
    footer=page.locator('.plate-meal-footer').bounding_box()
    assert bottom['y'] + bottom['height'] <= footer['y']
    if width == 430:
        page.screenshot(path=str(evidence / 'phone-430-review-bottom.png'))
    assert not calls and not errors and not writes


@pytest.mark.parametrize('width', [430])
def test_label_photo_sends_on_one_tap(fullpage, width):
    page, client, calls, errors = fullpage
    page.route('**/api/nutrition-label/capabilities', lambda route: route.fulfill(json={
        'vision': {'state':'enabled','accepts_upload':True,'provider':'openai','reservation_cents':1}}))
    analyses = []
    def analyse(route):
        analyses.append(route.request.post_data_json)
        route.fulfill(json={'review_draft': {'name':'Synthetic label'}, 'warnings':[]})
    page.route('**/api/nutrition-label/analyze', analyse)
    page.click('#open-food-search')
    page.click('#finder-mode-label')
    picture=io.BytesIO(); Image.new('RGB',(640,480),(160,170,140)).save(picture,format='JPEG')
    with page.expect_file_chooser() as chooser:
        page.click('#label-photo-input')
    chooser.value.set_files(dict(name='synthetic.jpg',mimeType='image/jpeg',buffer=picture.getvalue()))
    expect(page.locator('#label-analyse')).to_be_enabled()
    assert not analyses
    expect(page.locator('#label-analyse')).to_have_text('Read label')
    page.click('#label-analyse')
    expect(page.locator('#food-review-modal')).to_be_visible()
    assert len(analyses) == 1 and analyses[0]['provider_confirmed'] is True
    assert 'note' not in analyses[0]
    expect(page.locator('#label-review-provenance')).to_be_hidden()
    assert not calls and not errors
