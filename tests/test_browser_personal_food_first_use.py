"""Complete shipped-page acceptance; synthetic provider HTTP seam, real app routes."""
import io
import json
import os
import threading
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import pytest
from playwright.sync_api import sync_playwright, expect
from app import db, usda
from test_personal_foods import lane

EVIDENCE = Path(__file__).resolve().parents[2] / 'browser-first-use-evidence'
def chromium_launch_options():
    """Use installed Playwright Chromium unless a local executable is explicit."""
    options = {'headless': True}
    override = os.environ.get('HEALTH_OS_TEST_CHROMIUM_EXECUTABLE')
    if override is not None:
        executable = Path(override)
        if not executable.is_absolute() or not executable.is_file() or not os.access(executable, os.X_OK):
            raise ValueError('HEALTH_OS_TEST_CHROMIUM_EXECUTABLE must be an absolute executable file')
        options['executable_path'] = override
    return options

@pytest.fixture
def fullpage(lane, monkeypatch, request):
    client, _ = lane
    provider_calls = []
    def provider(request, **kwargs):
        provider_calls.append(request.full_url.split('?')[0])
        def food(fdc, name):
            return {'fdcId': fdc, 'description': name, 'dataType': 'Foundation', 'foodNutrients': [
                {'nutrientNumber': n, 'unitName': unit, 'value': v}
                for n, unit, v in [('208','kcal',100),('203','g',2),('204','g',0),('205','g',20),('291','g',2),('269','g',0),('606','g',0),('307','mg',5)]]}
        foods = [food(123, 'Synthetic potatoes'), food(456, 'Synthetic beef')]
        if '/foods/search' in request.full_url:
            payload = {'foods': foods}
        else:
            payload = next(f for f in foods if str(f['fdcId']) == urlparse(request.full_url).path.rsplit('/',1)[-1])
        reply = io.BytesIO(json.dumps(payload).encode()); reply.headers = Message()
        return reply
    monkeypatch.setattr(usda, 'urlopen', provider)
    class Bridge(BaseHTTPRequestHandler):
        def serve(self):
            body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
            headers = {k:v for k,v in self.headers.items() if k.lower() not in ('host','content-length','connection')}
            # Browser auth cookies and CSRF travel unchanged to actual FastAPI.
            result = client.request(self.command, self.path, content=body, headers=headers)
            self.send_response(result.status_code)
            for k,v in result.headers.multi_items():
                if k.lower() not in ('transfer-encoding','content-length','connection','content-encoding'):
                    self.send_header(k,v)
            self.send_header('Content-Length', str(len(result.content))); self.end_headers()
            try: self.wfile.write(result.content)
            except BrokenPipeError: pass
        do_GET = do_POST = do_PUT = do_DELETE = serve
        def log_message(self, *args): pass
    server = ThreadingHTTPServer(('127.0.0.1',0), Bridge)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    EVIDENCE.mkdir(exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(**chromium_launch_options())
        params = request.node.callspec.params
        width = params.get('width',393)
        page = browser.new_page(viewport={'width':width,'height':852}, service_workers='block')
        if params.get('enlarged'): page.add_init_script("addEventListener('DOMContentLoaded',()=>document.documentElement.style.setProperty('font-size','200%','important'))")
        errors = []; resources = []; consoles = []
        page.on('response', lambda r: resources.append({'url':r.url,'status':r.status}))
        page.on('console', lambda m: consoles.append(m.text))
        page.on('pageerror', lambda e: errors.append(str(e)))
        url = f'http://127.0.0.1:{server.server_port}'
        login = page.request.post(url+'/api/auth/login', data={'username':'owner','password':'correct horse battery staple'})
        assert login.status == 200
        page.goto(url)
        expect(page.locator('#app-card')).to_be_visible()
        expect(page.locator('.tab-button[aria-current="page"]')).to_have_count(1)
        (EVIDENCE/'startup.json').write_text(json.dumps({'errors':errors,'resources':resources,'console':consoles,'text':page.locator('body').inner_text(),'cookies':[{k:v for k,v in c.items() if k!='value'} for c in page.context.cookies()]},indent=2))
        page.screenshot(path=str(EVIDENCE/f'startup-{request.node.name}.png'), full_page=True)
        assert not [r for r in resources if '/static/' in r['url'] and r['status'] >= 400], resources
        assert not [c for c in consoles if 'Refused to apply style' in c or 'Refused to execute script' in c], consoles
        page.wait_for_selector('#app-card:not(.hidden)',timeout=5000)
        page.click('[data-target="nutrition-panel"]')
        try: yield page, client, provider_calls, errors
        finally:
            page.screenshot(path=str(EVIDENCE/'last-page.png'), full_page=True)
            browser.close(); server.shutdown(); server.server_close(); thread.join()

def remote(page, name):
    page.click('#open-food-search'); page.fill('#food-search-input', name)
    page.click('#usda-search-btn')
    page.locator('#usda-fallback button').filter(has_text=name).first.click()
    page.wait_for_selector('#food-review-modal:not(.hidden)')

def edit(page):
    details = page.locator('#review-catalog-details')
    if details.is_visible() and not details.get_attribute('open'):
        details.locator('summary').click()
    page.click('#review-edit-food'); expect(page.locator('#review-save-edit')).to_have_text('Review my version')

def save(page, name, protein):
    page.fill('#review-name-input', name); page.fill('#review-protein-input', str(protein))
    page.click('#review-save-edit'); expect(page.locator('#review-save-edit')).to_have_text('Save my version')
    page.click('#review-save-edit'); expect(page.locator('#personal-food-save-confirmation')).to_contain_text('Saved my version. Not added to diary.')
    # Automatic Catalog Add preview is independent from the durable Save acknowledgement.
    expect(page.locator('#review-add-button')).to_be_enabled()
    expect(page.locator('#personal-food-save-confirmation')).to_contain_text('Saved my version. Not added to diary.')
    expect(page.locator('#review-source-badge')).to_contain_text('My version · based on USDA')
    ack = page.locator('#personal-food-save-confirmation').bounding_box()
    assert ack and ack['y'] >= 0 and ack['y'] + ack['height'] <= page.viewport_size['height'], ack

@pytest.mark.parametrize('fdc,name', [(123,'Synthetic potatoes'),(456,'Synthetic beef')])
def test_complete_first_use(fullpage, fdc, name):
    page, client, calls, errors = fullpage
    remote(page, name); edit(page)
    expect(page.locator('#review-name-input')).to_have_value(name)
    page.locator('#personal-food-original summary').click()
    assert f'FDC {fdc}' in page.locator('#personal-food-source').inner_text()
    page.screenshot(path=str(EVIDENCE/f'{fdc}-original-393.png'), full_page=True)
    page.locator('#personal-food-original summary').click()
    save(page, 'My '+name, 20)
    with db.connect() as conn:
        assert conn.execute('SELECT count(*) FROM nutrition_entries').fetchone()[0] == 0
    page.screenshot(path=str(EVIDENCE/f'{fdc}-saved-393.png'), full_page=True)
    page.fill('#review-quantity','100')
    # Catalog Add has already automatically reviewed this unchanged portion.
    # One explicit click commits; a second click would target the closed dialog.
    expect(page.locator('#review-add-button')).to_have_text("Add 100 g to " + page.locator('#review-meal').input_value())
    page.click('#review-add-button')
    page.wait_for_selector('#food-review-modal.hidden', state='attached')
    with db.connect() as conn:
        assert conn.execute('SELECT count(*) FROM nutrition_entries').fetchone()[0] == 1
        assert conn.execute('SELECT protein_g FROM nutrition_entries').fetchone()[0] == 20
    # Resolve saved owner-local food through actual search, then revise it.
    page.click('#open-food-search'); page.fill('#food-search-input', 'My '+name)
    page.locator('#food-search-results button').filter(has_text='My '+name).first.click()
    edit(page); save(page,'My '+name,50)
    with db.connect() as conn:
        assert conn.execute('SELECT protein_g FROM nutrition_entries').fetchone()[0] == 20
        assert conn.execute('SELECT count(*) FROM personal_food_revisions').fetchone()[0] == 2
    assert not errors, errors

@pytest.mark.parametrize('width,enlarged',[(393,False),(320,True),(430,False)])
def test_geometry_focus_and_invalid_input(fullpage,width,enlarged):
    page,client,calls,errors = fullpage
    page.set_viewport_size({'width':width,'height':852})
    if enlarged: page.add_style_tag(content='html {font-size:200% !important}')
    remote(page,'Synthetic potatoes'); edit(page)
    page.fill('#review-protein-input','-1'); page.click('#review-save-edit')
    expect(page.locator('#review-message')).to_contain_text('valid nonnegative')
    prepared = client.get('/api/foods/usda/123/personal-version')
    assert prepared.status_code == 200, prepared.text
    assert prepared.json()['expected_revision'] == 0
    assert prepared.json()['food'] is None
    with db.connect() as conn:
        for table in ('personal_food_revisions', 'personal_food_save_operations', 'nutrition_entries'):
            assert conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 0, table
        assert conn.execute('SELECT coalesce(sum(use_count),0) FROM foods').fetchone()[0] == 0
        assert conn.execute('SELECT count(*) FROM foods WHERE last_used_at IS NOT NULL').fetchone()[0] == 0
    page.screenshot(path=str(EVIDENCE/f'editor-{width}-enlarged-{enlarged}.png'), full_page=True)
    geometry = page.evaluate('''() => ({width:innerWidth,scroll:document.documentElement.scrollWidth,
      fields:[...document.querySelectorAll('#review-custom-fields input')].filter(e=>e.getClientRects().length).map(e=>({id:e.id,left:e.getBoundingClientRect().left,right:e.getBoundingClientRect().right})),
      font:getComputedStyle(document.querySelector('#review-name-input')).fontSize})''')
    (EVIDENCE/f'geometry-{width}.json').write_text(json.dumps(geometry,indent=2))
    assert geometry['scroll'] <= width, geometry
    assert all(f['left']>=0 and f['right']<=width for f in geometry['fields']), geometry
    for _ in range(25):
        page.keyboard.press('Tab')
        assert page.evaluate("document.querySelector('#food-review-modal').contains(document.activeElement)"), page.evaluate('document.activeElement.id')
    page.keyboard.press('Escape'); expect(page.locator('#food-review-modal')).to_have_class(__import__('re').compile('.*hidden.*'))
    assert not errors, errors
