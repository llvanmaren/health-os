"""Native synthetic desktop exploration; no substituted styles or API bodies."""
import hashlib
import re
from pathlib import Path
from datetime import date, timedelta
from test_browser_weight_explorer import weight_server, weight_page
from app.clock import server_today
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()


def test_current_hashed_asset_urls_match_native_source_and_worker_pins():
    static=Path(__file__).resolve().parents[1]/'app/static'
    html=(static/'index.html').read_text().replace('&amp;','&')
    worker=(static/'service-worker.js').read_text()
    assets=re.findall(fr'/static/([\w.-]+)\?v={SHELL_VERSION}&sha256=([a-f0-9]{{64}})',html)
    assert {'styles.css','app.js','trends-exploration.js','weight-explorer.js'} <= {name for name,_ in assets}
    for name,digest in assets:
        assert hashlib.sha256((static/name).read_bytes()).hexdigest()==digest
        if name in {'styles.css','app.js'}:
            assert f'/static/{name}?v={SHELL_VERSION}&sha256={digest}' in worker


def ready(page):
    page.set_viewport_size({'width':1440,'height':1080})
    page.locator('.coaching-details').evaluate('n => n.open = true')
    # S24 / B11: the exploration charts are behind their own disclosure row.
    page.locator('#trends-exploration').evaluate('n => n.open = true')
    page.wait_for_selector('#trends-exploration[data-state="ready"]', timeout=10000)


def test_desktop_explorer_range_keyboard_unknown_and_teardown(weight_page):
    page, _ = weight_page
    ready(page)
    assert page.locator('#trends-exploration').is_visible()
    assert 'complete returned window' in page.inner_text('#trends-exploration')
    assert 'Missing' in page.inner_text('#trends-exploration')
    assert page.locator('#explore-body circle[role="button"]').count() == 0
    assert page.locator('#explore-nutrition circle[role="button"]').count() == 0
    page.select_option('#explore-body-metric','weight_kg')
    page.locator('#explore-body circle[role="button"]').first.focus()
    page.keyboard.press('Enter')
    assert '80.1 kg' in page.inner_text('#explore-body-selection')
    page.click('[data-weight-days="30"]')
    page.wait_for_function("() => document.querySelector('#trends-exploration-window').textContent.includes('30 calendar days')")
    assert page.locator('#explore-body circle[role="button"]').count() == 7
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    page.click('[data-target="settings-panel"]')
    assert page.locator('#explore-body circle').count() == 0
    page.set_viewport_size({'width':390,'height':844})
    page.click('[data-target="trends-panel"]')
    assert page.locator('#trends-exploration').is_visible()


def test_complete_window_readiness_strength_and_native_captures(weight_page):
    page, _ = weight_page
    from uuid import uuid4
    base = page.url.rstrip('/')
    login = page.request.post(base+'/api/auth/login', data={'username':'owner','password':'correct horse battery staple'})
    assert login.status == 200
    headers = {'X-CSRF-Token':login.json()['csrf_token']}
    end = page.evaluate("() => { const d=new Date(); return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`; }")
    old = (date.fromisoformat(end)-timedelta(days=150)).isoformat()
    response = page.request.post(base+'/api/body-metrics', headers=headers, data={'date':old,'waist_cm':85.5,'body_fat_pct':19.2,'idempotency_key':str(uuid4())})
    assert response.status == 200, response.text()
    response = page.request.post(base+'/api/workouts', headers=headers, data={'date':old,'title':'Synthetic recorded strength','sets':[{'exercise':'Synthetic squat','set_index':1,'reps':5,'weight_kg':60,'rpe':7}]})
    assert response.status == 200, response.text()
    response = page.request.put(base+'/api/readiness', headers=headers, data={'date':old,'request_id':str(uuid4()),'sleep_quality':4,'energy':3,'pain_status':'present','pain_note':'Synthetic recorded note','available_time_minutes':0})
    assert response.status == 200, response.text()
    ready(page)
    for days in [30,90,180,365]:
        with page.expect_response(lambda r: '/api/trends?' in r.url and f'days={days}' in r.url) as result:
            page.click(f'[data-weight-days="{days}"]')
        assert result.value.status == 200
        payload = result.value.json()
        assert payload['end_date'] == end and payload['days'] == days
        ready(page)
    assert '85.5 cm' in page.text_content('#explore-body-list')
    page.select_option('#explore-readiness-metric','sleep_quality')
    assert '4 score / 5' in page.text_content('#explore-readiness-list')
    page.select_option('#explore-readiness-metric','pain_status')
    assert 'present: Synthetic recorded note' in page.text_content('#explore-readiness-list')
    assert page.locator('#explore-readiness svg').count() == 0
    page.select_option('#explore-readiness-metric','available_time_minutes')
    assert '0 minutes' in page.text_content('#explore-readiness-list')
    page.select_option('#explore-strength-exercise','Synthetic squat')
    page.locator('#explore-strength circle[role="button"]').first.focus()
    page.keyboard.press('Enter')
    assert '60 kg' in page.inner_text('#explore-strength-selection')
    assert '5 reps · RPE 7' in page.inner_text('#explore-strength-selection')
    assert date.fromisoformat(old).strftime('%-d %b %Y') in page.inner_text('#explore-strength-selection')
    page.select_option('#explore-strength-metric','reps')
    assert '5 reps' in page.text_content('#explore-strength-list')
    page.select_option('#explore-strength-metric','rpe')
    assert '7 RPE / 10' in page.text_content('#explore-strength-list')
    assert 'Zero means no logged sessions' in page.inner_text('#explore-training-summary')
    output = Path(__file__).resolve().parents[2]/'frontend-native'
    output.mkdir(exist_ok=True)
    page.screenshot(path=str(output/'trends-1440.png'), full_page=True)
    page.set_viewport_size({'width':1920,'height':1080})
    page.screenshot(path=str(output/'trends-1920.png'), full_page=True)
    page.click('[data-target="settings-panel"]')
    page.screenshot(path=str(output/'settings-1920.png'), full_page=True)


def test_settings_wide_fields_remain_bounded(weight_page):
    page, _ = weight_page
    page.set_viewport_size({'width':1920,'height':1080})
    page.click('[data-target="settings-panel"]')
    assert page.locator('#settings-panel').bounding_box()['width'] > 1200
    page.click('[data-settings-open=password]')
    assert page.locator('#current-password').bounding_box()['width'] < 700
    page.locator('[data-settings-view=password] .settings-back').click()
    page.click('[data-settings-open=coaching]')
    assert page.locator('#profile-primary-goal').is_visible()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')


def test_nutrition_known_zero_is_not_unknown_and_touch_inspection(weight_page):
    page, _ = weight_page
    base=page.url.rstrip('/')
    login=page.request.post(base+'/api/auth/login',data={'username':'owner','password':'correct horse battery staple'})
    assert login.status==200
    headers={'X-CSRF-Token':login.json()['csrf_token']}
    today=server_today().isoformat()
    response=page.request.post(base+f'/api/nutrition/{today}/entries',headers=headers,data={'date':today,'meal':'Breakfast','food_name':'Synthetic calories only','calories':240})
    assert response.status==200,response.text()
    yesterday=(server_today()-timedelta(days=1)).isoformat()
    response=page.request.put(base+f'/api/nutrition/{yesterday}',headers=headers,data={'date':yesterday,'calories':0,'protein_g':0,'carbs_g':0,'fat_g':0})
    assert response.status==200,response.text()
    page.click('[data-target="settings-panel"]');page.click('[data-target="trends-panel"]');ready(page)
    assert '1 plotted · 1 unknown' in page.inner_text('#explore-nutrition-summary')
    point=page.locator('#explore-nutrition circle[role="button"]')
    assert point.count()==1
    point.tap()
    assert '0 g' in page.inner_text('#explore-nutrition-selection')
    page.select_option('#explore-nutrition-metric','calories')
    assert page.locator('#explore-nutrition circle[role="button"]').count()==2
    page.locator('#explore-nutrition details > summary').click()
    page.locator('#explore-nutrition-list button').last.click()
    assert '240 kcal' in page.inner_text('#explore-nutrition-selection')
    assert date.fromisoformat(today).strftime('%-d %b %Y') in page.inner_text('#explore-nutrition-selection')


def test_retry_and_late_native_response_cannot_repaint_after_navigation_or_logout(weight_page):
    page, _=weight_page
    ready(page)
    page.route('**/api/trends?*',lambda route:route.abort())
    page.click('[data-target="settings-panel"]');page.click('[data-target="trends-panel"]')
    page.wait_for_selector('#trends-exploration[data-state="error"]')
    assert page.locator('#explore-body circle').count()==0
    assert 'Observations unavailable' in page.inner_text('#trends-exploration-status')
    assert page.locator('#explore-training svg').count()==0
    page.unroute('**/api/trends?*')
    page.click('#trends-exploration-retry');ready(page)
    held=[]
    def hold(route):
        response=route.fetch();held.append((route,response))
    page.route('**/api/trends?*',hold)
    page.click('[data-target="settings-panel"]');page.click('[data-target="trends-panel"]')
    page.wait_for_function("() => document.querySelector('#trends-exploration').dataset.state==='loading'")
    page.wait_for_timeout(100)
    page.click('[data-target="settings-panel"]')
    for route,response in held:
        try:route.fulfill(response=response)
        except Exception:pass
    assert page.inner_text('#trends-exploration-status')==''
    assert page.locator('#trends-exploration svg').count()==0
    page.unroute('**/api/trends?*')
    page.click('[data-target="trends-panel"]');ready(page)
    page.evaluate("window.dispatchEvent(new PageTransitionEvent('pagehide'))")
    assert page.locator('#trends-exploration svg').count()==0
    page.evaluate("window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}))")
    ready(page)
    assert page.locator('#explore-training svg').count()==1
    page.click('[data-target="settings-panel"]');page.click('[data-settings-open=account]');page.click('#logout')
    page.locator('#app-card.hidden').wait_for(state='attached')
    assert page.locator('#trends-exploration svg').count()==0
    assert page.inner_text('#trends-exploration-status')==''
