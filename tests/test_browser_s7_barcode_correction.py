"""Shipped review page with real routes and synthetic OFF snapshot."""
from pathlib import Path
import json
import pytest
from playwright.sync_api import expect
from app import db, off
from test_browser_nutrition_desktop_composition import fullpage, lane, evidence_dir
from test_s7_barcode_correction import ORIGINAL, BARCODE


@pytest.mark.parametrize('width', [430])
def test_first_scan_edit_save_add_and_cancel(fullpage, monkeypatch, width):
    page, client, calls, errors = fullpage
    monkeypatch.setattr(off, 'lookup_off_food', lambda *a, **kw: dict(ORIGINAL))
    page.set_viewport_size({'width': 430, 'height': 932})
    # A fresh context gives the requested native 2x screenshot scale.
    context = page.context.browser.new_context(viewport={'width': 430, 'height': 932}, device_scale_factor=2, service_workers='block')
    context.add_cookies(page.context.cookies())
    capture = context.new_page()
    capture.goto(page.url)
    page = capture
    page.click('[data-target=nutrition-panel]')
    def scan():
        page.click('#open-food-search')
        page.click('#finder-mode-scan')
        page.fill('#barcode-input', BARCODE)
        page.locator('#barcode-input').press('Enter')
        expect(page.locator('#review-food-name')).to_have_text(ORIGINAL['name'])
        expect(page.locator('#review-edit-food')).to_be_visible()
    evidence = Path('/tmp/ov-s7-evidence')
    evidence.mkdir(exist_ok=True)
    def shots(stage):
        for scheme in ('light', 'dark'):
            page.emulate_media(color_scheme=scheme)
            page.wait_for_timeout(300)  # let colour-scheme transitions settle
            page.screenshot(path=str(evidence / f's7-{stage}-{scheme}.png'), full_page=False, animations='disabled')
    scan()
    shots('1-first-scan-review')
    page.click('#review-edit-food')
    for selector, value in [('name', ORIGINAL['name']), ('brand', ORIGINAL['brand']), ('barcode', BARCODE), ('serving-label', '80 g dry'), ('cal', '500'), ('protein', '4'), ('fiber', '')]:
        expect(page.locator(f'#review-{selector}-input')).to_have_value(value)
    shots('2-edit-fields')
    page.fill('#review-name-input', 'Discarded edit')
    page.click('#review-cancel-edit')
    expect(page.locator('#review-food-name')).to_have_text(ORIGINAL['name'])
    assert page.evaluate('reviewFood.id == null')
    expect(page.locator('#review-add-button')).to_be_enabled()
    page.click('#review-edit-food')
    page.fill('#review-cal-input', '350')
    page.fill('#review-protein-input', '12')
    with db.connect() as conn:
        before = conn.execute('SELECT count(*) FROM nutrition_entries').fetchone()[0]
    page.click('#review-save-edit')
    expect(page.locator('#review-message')).to_have_text('Correction saved. Future scans will use these values.')
    expect(page.locator('#review-message')).to_be_in_viewport()
    expect(page.locator('#review-per100')).to_contain_text('350')
    # The save must leave Add to diary enabled and tappable.
    expect(page.locator('#review-add-button')).to_be_enabled()
    expect(page.locator('#review-add-button')).to_be_visible()
    shots('3-after-save')
    with db.connect() as conn:
        assert conn.execute('SELECT count(*) FROM nutrition_entries').fetchone()[0] == before
    page.select_option('#review-unit', 'g')
    page.fill('#review-quantity', '100')
    with page.expect_request(lambda req: '/log-food' in req.url and req.method == 'POST') as logging:
        page.click('#review-add-button')
    assert logging.value.post_data_json['food_id'] > 0
    expect(page.locator('#food-review-modal')).to_be_hidden()
    with db.connect() as conn:
        entry = conn.execute('SELECT * FROM nutrition_entries ORDER BY id DESC LIMIT 1').fetchone()
        assert entry['calories'] == 350 and entry['protein_g'] == 12
        snapshot = json.loads(conn.execute('SELECT snapshot_json FROM nutrition_entry_portions WHERE entry_id=?', (entry['id'],)).fetchone()[0])
        assert snapshot['food']['fiber_g'] is None
        knowledge = json.loads(conn.execute("SELECT knowledge_json FROM nutrition_knowledge WHERE entity_kind='entry' AND entity_key=?", (str(entry['id']),)).fetchone()[0])
        assert knowledge['nutrients']['fiber_g']['value'] is None
        assert knowledge['nutrients']['fiber_g']['unknown_count'] == 1
        assert knowledge['nutrients']['fiber_g']['known_count'] == 0
    context.close()
    assert not errors


# Full Nutrition/Today action reachability is covered unchanged by
# test_browser_s5_polish and test_browser_today_overhaul in the full suite.
