"""Real HTTP correction ownership regressions; never fabricate API responses."""
import json
import time
import pytest
from playwright.sync_api import expect
from test_browser_nutrition_desktop_composition import fullpage, lane, evidence_dir, select_seeded_date
from test_browser_nutrition_review_disclosure import open_local_catalog_review


# Observe the original listener's whole promise, not just fetch/requestfinished:
# response parsing and the ownership continuation must finish before equality.
SAVE_COMPLETION_PROBE = """(() => {
  const add = EventTarget.prototype.addEventListener;
  const state = window.__nutritionSaveCompletion = {started: 0, settled: 0};
  EventTarget.prototype.addEventListener = function(type, listener, options) {
    if (this.id === 'review-save-edit' && type === 'click') {
      EventTarget.prototype.addEventListener = add;
      return add.call(this, type, function(event) {
        state.started++;
        return listener.call(this, event).finally(() => { state.settled++; });
      }, options);
    }
    return add.call(this, type, listener, options);
  };
})()"""


def wait_for_save_state(page, ready, diagnostic, phase, timeout_ms=10000):
    """Bounded condition wait that pumps Playwright's routed-response callbacks."""
    deadline = time.monotonic() + timeout_ms / 1000
    while not ready():
        remaining_ms = (deadline - time.monotonic()) * 1000
        assert remaining_ms > 0, f'{phase} timed out: {json.dumps(diagnostic(), sort_keys=True)}'
        page.wait_for_timeout(min(25, remaining_ms))

@pytest.mark.parametrize('width', [390])
@pytest.mark.parametrize('completion', ['success', 'error'])
@pytest.mark.parametrize('destination', ['closed', 'new-edit', 'cancelled', 'logout'])
def test_retired_generic_save_cannot_displace_review(fullpage, evidence_dir, width, completion, destination):
    page, client, calls, errors = fullpage
    # Install before the shipped app registers its listener; no app function,
    # request, response body, or ownership decision is replaced.
    page.add_init_script(SAVE_COMPLETION_PROBE)
    page.reload()
    expect(page.locator('#app-card')).to_be_visible()
    page.click('[data-target="nutrition-panel"]')
    select_seeded_date(page)
    open_local_catalog_review(page)
    page.locator('#review-notes-details > summary').click()
    page.locator('#review-notes-input').fill('First owner only')
    page.locator('#review-edit-food').click()
    held = []
    capture = {'methods': [], 'phase': 'not-entered', 'status': None, 'error': None}
    def hold(route):
        capture['methods'].append(route.request.method)
        if route.request.method != 'PUT':
            route.continue_(); return
        capture['phase'] = 'fetching'
        try:
            response = route.fetch(timeout=5000)
            capture['status'] = response.status
            assert response.status == 200
            held.append((route, response))
            capture['phase'] = 'held'
        except Exception as error:
            capture.update(phase='fetch-error', error=str(error))
            raise AssertionError(f'real PUT capture failed: {json.dumps(capture, sort_keys=True)}') from error
    def diagnostic():
        return {**capture, 'held': len(held),
                'save': page.evaluate('window.__nutritionSaveCompletion')}
    page.route('**/api/foods/*', hold)
    page.locator('#review-save-edit').click()
    expect(page.locator('#review-message')).to_contain_text('Saving correction')
    wait_for_save_state(page, lambda: bool(held), diagnostic, 'real PUT capture')
    assert len(held) == 1
    assert page.evaluate('window.__nutritionSaveCompletion') == {'started': 1, 'settled': 0}
    if destination == 'logout':
        # Exercise the real logout handler while the review owns a private draft.
        page.locator('#logout').evaluate('node => node.click()')
        expect(page.locator('#food-review-modal')).to_be_hidden()
        expect(page.locator('#review-notes-input')).to_have_value('')
    elif destination == 'cancelled':
        page.locator('#review-cancel-edit').click()
        expect(page.locator('#review-add-button')).to_be_enabled()
        # S46: Add is live before the review returns; snapshot the reviewed state.
        expect(page.locator('#review-totals')).to_contain_text('Reviewed portion')
    else:
        page.locator('#close-food-review').click()
    if destination == 'new-edit':
        page.get_by_role('button', name='Add food', exact=True).click()
        page.get_by_role('searchbox', name='Search foods').fill('All-zero nutrient fixture')
        page.locator('#food-search-results .food-result').filter(has_text='All-zero nutrient fixture').first.click()
        expect(page.locator('#review-add-button')).to_be_enabled()
        page.locator('#review-notes-details > summary').click()
        page.locator('#review-notes-input').fill('Second owner only')
        page.locator('#review-edit-food').click()
    before = page.evaluate("""() => ({hidden:document.querySelector('#food-review-modal').classList.contains('hidden'),food:document.querySelector('#review-food-name').textContent,note:document.querySelector('#review-notes-input').value,message:document.querySelector('#review-message').textContent,editing:!document.querySelector('#review-custom-fields').classList.contains('hidden')})""")
    assert page.evaluate('window.__nutritionSaveCompletion') == {'started': 1, 'settled': 0}
    route, response = held.pop()
    if completion == 'success':
        route.fulfill(response=response)
    else:
        route.abort('failed')
    capture['phase'] = 'released-' + completion
    wait_for_save_state(page, lambda: page.evaluate('window.__nutritionSaveCompletion.settled === 1'),
                        diagnostic, 'released save completion')
    assert page.evaluate('window.__nutritionSaveCompletion') == {'started': 1, 'settled': 1}
    assert not held
    after = page.evaluate("""() => ({hidden:document.querySelector('#food-review-modal').classList.contains('hidden'),food:document.querySelector('#review-food-name').textContent,note:document.querySelector('#review-notes-input').value,message:document.querySelector('#review-message').textContent,editing:!document.querySelector('#review-custom-fields').classList.contains('hidden')})""")
    (evidence_dir / f'lifecycle-{destination}-{completion}.json').write_text(json.dumps({'before':before,'after':after}, indent=2))
    assert after == before
    if destination == 'new-edit':
        page.locator('#review-cancel-edit').click()
        expect(page.locator('#review-food-name')).to_have_text('All-zero nutrient fixture')
        expect(page.locator('#review-notes-input')).to_have_value('Second owner only')
    assert not calls
    assert not errors
