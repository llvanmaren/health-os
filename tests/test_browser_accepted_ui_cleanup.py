"""Bounded accepted-layout cleanup: native renderer, shipped bytes, synthetic API."""
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect
from test_browser_nutrition_desktop_composition import evidence_dir, fullpage, lane  # noqa: F401


def assert_actual_assets(page):
    root = Path(__file__).resolve().parents[1] / 'app'
    for url in page.locator('link[rel="stylesheet"],script[src]').evaluate_all(
        'nodes => nodes.map(n => n.getAttribute("href") || n.getAttribute("src"))'
    ):
        response = page.request.get(page.url.rstrip('/') + url)
        assert response.status == 200
        assert response.body() == (root / urlsplit(url).path.lstrip('/')).read_bytes()
        if 'sha256=' in url:
            assert hashlib.sha256(response.body()).hexdigest() in url


@pytest.mark.parametrize('width', [390, 1440])
def test_today_short_date_stays_whole_and_log_keeps_destination(fullpage, width, evidence_dir):
    page, client, calls, errors = fullpage
    assert_actual_assets(page)
    page.clock.install(time=datetime(2026, 10, 17, 8, tzinfo=timezone.utc))
    page.reload()
    page.get_by_role('button', name='Today', exact=True).click()
    target = page.locator('#today-food-target')
    expect(target).to_have_text('Log food')
    before = page.evaluate('localDateYmd()')
    expect(page.locator('#today-log-food')).to_have_accessible_name('Food, Log food · breakfast · Sat 17 Oct')
    expect(page.locator('#today-food-draft')).to_be_hidden()
    date_label = page.locator('#page-date')
    expect(date_label).to_have_text(re.compile(r'[A-Za-z]{3} \d{1,2} [A-Za-z]{3}'))
    assert not re.search(r'\b\d{4}-\d{2}-\d{2}\b', page.inner_text('#overview-panel'))
    geometry = date_label.evaluate(r'''node => {
      const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
      let text, offset = 0, all = node.textContent, rects = [];
      while (text = walker.nextNode()) {
        for (let i = 0; i < text.length; i++) {
          const r = document.createRange(); r.setStart(text,i); r.setEnd(text,i+1);
          rects.push(...[...r.getClientRects()].map(x=>({top:x.top,left:x.left,right:x.right})));
        }
        offset += text.length;
      }
      return {text:all,rects,owner:node.getBoundingClientRect().toJSON()};
    }''')
    page.screenshot(path=str(evidence_dir / f'today-{width}.png'), full_page=True)
    (evidence_dir / f'today-{width}.json').write_text(json.dumps(geometry, indent=2))
    assert len({round(r['top'], 1) for r in geometry['rects']}) == 1, geometry
    assert all(geometry['owner']['left']-1 <= r['left'] <= r['right'] <= geometry['owner']['right']+1 for r in geometry['rects'])
    page.locator('#today-log-food').click()
    expect(page.locator('#nutrition-date')).to_have_value(before)
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    assert not calls and not errors


@pytest.mark.parametrize('width', [390, 1440])
def test_template_disclosure_cue_tracks_native_keyboard_and_pointer(fullpage, width, evidence_dir):
    page, client, calls, errors = fullpage
    assert_actual_assets(page)
    page.get_by_role('button', name='Workouts', exact=True).click()
    details = page.locator('.template-editor-card')
    summary = details.locator(':scope > summary')
    assert details.evaluate('n => n.tagName') == 'DETAILS'
    assert summary.evaluate('n => n.tagName') == 'SUMMARY'
    assert summary.get_attribute('role') is None
    assert summary.bounding_box()['height'] >= 44
    cue = lambda: summary.evaluate('n => getComputedStyle(n,"::after").content')
    closed = cue()
    page.screenshot(path=str(evidence_dir / f'workouts-closed-{width}.png'), full_page=True)
    assert closed.strip('"') == '+', closed
    session = page.context.new_cdp_session(page)
    def expanded():
        nodes = session.send('Accessibility.getFullAXTree')['nodes']
        node = next(n for n in nodes if n.get('role', {}).get('value') == 'DisclosureTriangle'
                    and n.get('name', {}).get('value', '').startswith('Manage templates'))
        return next(p['value']['value'] for p in node['properties'] if p['name'] == 'expanded')
    assert expanded() is False
    summary.focus()
    page.keyboard.press('Enter')
    expect(details).to_have_attribute('open', '')
    assert cue().strip('"') == '−'
    assert expanded() is True
    expect(page.locator('#template-builder')).to_be_visible()
    page.screenshot(path=str(evidence_dir / f'workouts-open-{width}.png'), full_page=True)
    page.keyboard.press('Space')
    expect(details).not_to_have_attribute('open', '')
    summary.click()
    expect(details).to_have_attribute('open', '')
    summary.click()
    expect(details).not_to_have_attribute('open', '')
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    assert not calls and not errors


@pytest.mark.parametrize('width', [390, 1440])
def test_nutrition_calorie_caption_has_inline_breathing_room(fullpage, width, evidence_dir):
    page, client, calls, errors = fullpage
    assert_actual_assets(page)
    page.locator('#nutrition-day-picker > summary').click()
    page.fill('#nutrition-date', '2026-10-13')
    page.locator('#nutrition-date').dispatch_event('change')
    # S39: the Nutrition summary is the one Today shows: "500" then "of ... kcal".
    expect(page.locator('#nutrition-dashboard .today-ring-copy > strong')).to_have_text('500')
    geometry = page.locator('#nutrition-dashboard .today-ring-copy').evaluate("""n => {
      const value=n.querySelector('strong').getBoundingClientRect(),
        caption=n.querySelector('span').getBoundingClientRect();
      return {text:n.textContent, gap:caption.left-value.right,
        value:value.toJSON(), caption:caption.toJSON()};
    }""")
    (evidence_dir / f'nutrition-spacing-{width}.json').write_text(json.dumps(geometry, indent=2))
    page.screenshot(path=str(evidence_dir / f'nutrition-spacing-{width}.png'), full_page=True)
    assert geometry['gap'] >= 6, geometry
    # Keep the accepted inline baseline rather than stacking or redesigning the summary.
    assert geometry['value']['top'] <= geometry['caption']['top'] < geometry['value']['bottom']
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    assert not calls and not errors
