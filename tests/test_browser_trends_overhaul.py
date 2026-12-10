"""S2 selected metrics retain native reads, missingness and narrow geometry."""
from test_browser_weight_explorer import weight_server, weight_page
from datetime import date, timedelta
import re
from app.clock import server_today


def test_selected_metric_and_coaching_are_phone_accessible(weight_page):
    page, _ = weight_page
    page.wait_for_selector('#weight-explorer[data-state=ready]')
    # S52 adds the fourth, Strength (one lift's estimated 1RM per session).
    assert page.locator('[data-trends-metric]').count() == 4
    assert page.locator('#weight-explorer-list').is_visible()
    page.locator('[data-trends-metric=training]').click()
    assert page.locator('#weight-explorer').get_attribute('data-metric') == 'training'
    assert 'weigh-in' not in page.inner_text('#weight-explorer-summary')
    page.locator('[data-trends-metric=nutrition]').click()
    assert page.locator('[data-trends-metric=nutrition]').get_attribute('aria-pressed') == 'true'
    assert not page.locator('#trends-exploration').is_visible()
    page.locator('.coaching-details > summary').click()
    assert page.locator('#trends-exploration').is_visible()
    assert not re.search(r'\b\d{4}-\d{2}-\d{2}\b', page.locator('.coaching-details').inner_text())
    page.set_viewport_size({'width':160, 'height':932})
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')


def test_recorded_series_missingness_and_teardown(weight_page):
    page, _ = weight_page
    base = page.url.rstrip('/')
    login = page.request.post(base + '/api/auth/login', data={'username':'owner','password':'correct horse battery staple'})
    headers = {'X-CSRF-Token':login.json()['csrf_token']}
    today = server_today().isoformat()
    yesterday = (server_today()-timedelta(days=1)).isoformat()
    response = page.request.post(base+f'/api/nutrition/{today}/entries', headers=headers,
        data={'date':today,'meal':'Lunch','food_name':'Synthetic unknown protein','calories':100})
    assert response.ok
    response = page.request.put(base+f'/api/nutrition/{yesterday}', headers=headers,
        data={'date':yesterday,'calories':0,'protein_g':0,'carbs_g':0,'fat_g':0})
    assert response.ok
    response = page.request.post(base+'/api/workouts', headers=headers,
        data={'date':today,'title':'Synthetic <session>','sets':[{'exercise':'Synthetic row','set_index':1,'reps':8,'weight_kg':30}]})
    assert response.ok
    page.locator('[data-target=settings-panel]').click()
    page.locator('[data-target=trends-panel]').click()
    page.wait_for_function("() => document.querySelector('#trends-exploration').dataset.state === 'ready'")
    page.locator('[data-trends-metric=nutrition]').click()
    assert page.locator('#weight-explorer .weight-point-hit').count() == 1
    assert '0 g' in page.locator('#weight-explorer-list').inner_text()
    assert 'Protein not fully recorded' in page.locator('#weight-explorer-list').inner_text()
    assert 'Protein recorded on 1 day' in page.locator('#weight-explorer-summary').inner_text()
    page.locator('[data-trends-metric=training]').click()
    assert page.locator('#weight-explorer .weight-point-hit').count() == 1
    assert '1 recorded session in the last 90 days' in page.locator('#weight-explorer-summary').inner_text()
    page.locator('#weight-explorer .weight-point-hit').focus()
    page.keyboard.press('Enter')
    assert '1 sets' in page.locator('#weight-explorer-selection').inner_text()
    assert 'Synthetic <session>' in page.locator('#weight-explorer-selection').inner_text()
    assert page.locator('#weight-explorer session').count() == 0
    page.evaluate("window.dispatchEvent(new PageTransitionEvent('pagehide'))")
    assert page.locator('#weight-explorer-selection').inner_text() == ''
    assert page.locator('#weight-explorer-list').inner_text() == ''
    assert page.locator('#weight-explorer-summary').inner_text() == ''


def test_history_selection_keeps_edit_delete_and_undo_reachable(weight_page):
    page, _ = weight_page
    page.wait_for_selector('#weight-explorer[data-state=ready]')
    page.wait_for_function("() => document.querySelector('#body-history').children.length > 0")
    assert page.locator('#weight-explorer-list button').first.is_visible()
    page.locator('#weight-explorer-list button').first.click()
    page.locator('#weight-explorer-selection').get_by_role('button', name='Edit', exact=True).click()
    assert page.locator('#body-cancel-edit').is_visible()
    assert page.locator('#body-metric-entry').evaluate('n=>n.open')
    assert page.locator('#weight-kg').input_value() == '81.1'
    page.locator('#body-cancel-edit').click()
    page.locator('#weight-explorer-list button').first.click()
    page.locator('#weight-explorer-selection').get_by_role('button', name='Delete', exact=True).click()
    page.locator('#body-delete-review:not(.hidden)').wait_for()
    page.locator('#body-delete-confirm').click()
    page.wait_for_selector('#body-undo-region:not(.hidden)')
    page.locator('.coaching-details').evaluate('n=>n.open=false')
    page.locator('#body-metric-entry').evaluate('n=>n.open=false')
    assert page.locator('#body-undo').is_visible()
    page.locator('#body-undo').click()
    page.locator('#body-undo-region.hidden').wait_for(state='attached')
    page.wait_for_selector('#weight-explorer[data-state=ready]')
    assert '81.1 kg' in page.locator('#weight-explorer-list button').first.inner_text()
