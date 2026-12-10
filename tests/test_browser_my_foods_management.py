"""Exact shipped Settings workflow against synthetic real HTTP handlers."""
import json
import pytest
from playwright.sync_api import expect
from app import db, foods
from test_personal_foods import lane as base_lane, prepare, request, save
import test_browser_personal_food_first_use as native

@pytest.fixture
def evidence_dir(tmp_path, monkeypatch):
    evidence = tmp_path / 'browser'
    evidence.mkdir()
    monkeypatch.setattr(native, 'EVIDENCE', evidence)
    return evidence

@pytest.fixture
def fullpage(lane, monkeypatch, request, evidence_dir):
    generator = native.fullpage.__wrapped__(lane, monkeypatch, request)
    try:
        yield next(generator)
    finally:
        generator.close()

@pytest.fixture
def lane(tmp_path, monkeypatch):
    generator = base_lane.__wrapped__(tmp_path, monkeypatch)
    client, headers = next(generator)
    accepted, _ = save(client, headers, request(prepare(client, headers)), 'food-version-browser-seed')
    client.post('/api/nutrition/2026-10-01/log-food', json={'meal':'Lunch','food_id':accepted['accepted']['food_id'],'quantity':100,'unit':'g','expected_personal_revision':1}, headers=headers).raise_for_status()
    with db.connect() as conn:
        for i in range(22):
            foods.insert_food(conn, {'source':'user','name':f'Generic {i:02d}','protein_g':0,'calories_kcal':None})
    try:
        yield client, headers
    finally:
        try: next(generator)
        except StopIteration: pass

@pytest.mark.parametrize('width', [320, 390, 430])
@pytest.mark.parametrize('enlarged', [False, True])
def test_my_foods_readable_inline_edit(fullpage, width, enlarged, evidence_dir):
    page, client, provider_calls, errors = fullpage
    names = ['Apples gala with skin', 'Extraordinary' * 12]
    with db.connect() as conn:
        for name in names:
            foods.insert_food(conn, {'source': 'user', 'name': name, 'protein_g': 0,
                                     'calories_kcal': None})
    page.get_by_role('button', name='Settings', exact=True).click()
    page.click('[data-settings-open=myfoods]')
    expect(page.locator('#my-foods-list button')).to_have_count(20)
    page.click('#my-foods-more')
    expect(page.locator('#my-foods-list button')).to_have_count(25)
    geometry = page.evaluate('''() => {
      const rect = e => {const r=e.getBoundingClientRect(); return {
        left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width,height:r.height};};
      return {width:innerWidth,scroll:document.documentElement.scrollWidth,
        font:getComputedStyle(document.documentElement).fontSize,
        rows:[...document.querySelectorAll('.my-food-row')].filter(e =>
          ['Apples gala with skin', 'Extraordinary'.repeat(12)].includes(e.querySelector('strong').textContent)
        ).map(row => {const name=row.querySelector('strong'), text=row.firstElementChild,
          edit=row.querySelector('button'), range=document.createRange();
          range.selectNodeContents(name);
          const lines=[...range.getClientRects()].filter(r=>r.width>0);
          const er=document.createRange();er.selectNodeContents(edit);
          return {name:name.textContent,row:rect(row),text:rect(text),edit:rect(edit),
            lines:new Set(lines.map(r=>r.y)).size,
            nameRects:lines.map(r=>({left:r.left,right:r.right,top:r.top,bottom:r.bottom})),
            editRects:[...er.getClientRects()].map(r=>({left:r.left,right:r.right,top:r.top,bottom:r.bottom})),
            overflow:getComputedStyle(text).overflow, label:edit.getAttribute('aria-label')};})};
    }''')
    (evidence_dir / f'my-foods-layout-{width}-{enlarged}.json').write_text(json.dumps(geometry, indent=2))
    assert len(geometry['rows']) == 2, geometry
    assert geometry['font'] == ('32px' if enlarged else '16px'), geometry
    assert geometry['scroll'] <= width, geometry
    for item in geometry['rows']:
        text, row, edit = item['text'], item['row'], item['edit']
        assert text['width'] >= 100, item
        assert item['lines'] <= (4 if item['name'] == names[0] else 40), item
        assert edit['width'] >= 44 and edit['height'] >= 44, item
        assert row['left'] <= edit['left'] < edit['right'] <= row['right'], item
        assert text['right'] <= edit['left'] and edit['right'] <= width, item
        assert item['overflow'] == 'visible', item
        assert item['label'] == 'Edit ' + item['name'], item
        for r in item['nameRects']:
            assert text['left'] - 1 <= r['left'] <= r['right'] <= text['right'] + 1, item
            assert row['top'] <= r['top'] < r['bottom'] <= row['bottom'], item
        for r in item['editRects']:
            assert edit['left'] <= r['left'] < r['right'] <= edit['right'], item
            assert edit['top'] <= r['top'] < r['bottom'] <= edit['bottom'], item
    assert not provider_calls and not errors


@pytest.mark.parametrize('width',[320,390])
def test_settings_generic_and_usda_save(fullpage, width, evidence_dir):
    page, client, provider_calls, errors = fullpage
    cdp = page.context.new_cdp_session(page)
    try:
        cdp.send('Runtime.enable')
        network=[]
        page.on('request', lambda r: network.append({'method':r.method,'url':r.url,'body':r.post_data}))
        with db.connect_read_only() as conn:
            history = [tuple(r) for r in conn.execute('SELECT * FROM nutrition_entries')]
            originals = [tuple(r) for r in conn.execute('SELECT * FROM usda_source_snapshots')]
            food_count = conn.execute('SELECT count(*) FROM foods').fetchone()[0]
        settings = page.get_by_role('button', name='Settings', exact=True)
        expect(settings).to_be_visible()
        settings.click()
        expect(page.locator('#settings-panel')).to_be_visible()
        page.click('[data-settings-open=myfoods]')
        expect(page.locator('#my-foods-list button')).to_have_count(20)
        page.click('#my-foods-more')
        expect(page.locator('#my-foods-list button')).to_have_count(23)
        geometry=page.evaluate('''() => ({scroll:document.documentElement.scrollWidth,width:innerWidth,targets:[...document.querySelectorAll('#my-foods-list button')].map(e=>e.getBoundingClientRect().height)})''')
        assert geometry['scroll'] <= width and min(geometry['targets']) >= 44, geometry
        page.fill('#my-foods-search','Generic 00')
        page.locator('#my-foods-search').press('Enter')
        expect(page.locator('#my-foods-list button')).to_have_count(1)
        page.locator('#my-foods-list button').click()
        expect(page.locator('#review-protein-input')).to_have_value('0')
        expect(page.locator('#review-cal-input')).to_have_value('')
        page.keyboard.press('Escape')
        assert page.evaluate("document.activeElement.matches('[data-my-food]')")
        page.locator('#my-foods-list button').click()
        page.fill('#review-name-input','Generic 00 revised')
        page.click('#review-save-edit')
        expect(page.locator('#food-review-modal')).to_be_hidden()
        assert page.evaluate("document.querySelector('#settings-panel').classList.contains('hidden') === false")
        page.fill('#my-foods-search','My potatoes')
        page.locator('#my-foods-search').press('Enter')
        expect(page.locator('#my-foods-list button')).to_have_count(1)
        page.locator('#my-foods-list button').click()
        page.fill('#review-name-input','My potatoes revised')
        page.click('#review-save-edit')
        expect(page.locator('#review-save-edit')).to_have_text('Save my version')
        page.click('#review-save-edit')
        expect(page.locator('#food-review-modal')).to_be_hidden()
        with db.connect_read_only() as conn:
            assert [tuple(r) for r in conn.execute('SELECT * FROM nutrition_entries')] == history
            assert [tuple(r) for r in conn.execute('SELECT * FROM usda_source_snapshots')] == originals
            assert conn.execute('SELECT count(*) FROM foods').fetchone()[0] == food_count
            assert conn.execute('SELECT count(*) FROM personal_food_revisions').fetchone()[0] == 2
        assert not provider_calls and not errors
        assert any(r['method']=='PUT' and '/api/foods/' in r['url'] for r in network)
        assert not any(r['method']=='POST' and '/api/nutrition/' in r['url'] for r in network)
        (evidence_dir / f'management-{width}.json').write_text(json.dumps({'geometry':geometry,'requests':network},indent=2))
    finally:
        cdp.detach()
