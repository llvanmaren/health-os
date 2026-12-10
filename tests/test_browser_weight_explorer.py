"""Loopback-only native application checks; every read uses synthetic SQLite."""
import os
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import date, timedelta

import pytest
from playwright.sync_api import sync_playwright
from app.clock import app_timezone, server_today
from tests.browser_bounds import bounded


@pytest.fixture(scope='module')
def weight_server(tmp_path_factory):
    out = tmp_path_factory.mktemp('weight-browser')
    env = dict(os.environ, HEALTH_OS_DB=str(out / 'app.db'), HEALTH_OS_COOKIE_SECURE='false')
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]
    log = open(out / 'server.log', 'w')
    proc = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', str(port)], env=env, stdout=log, stderr=log)
    url = f'http://127.0.0.1:{port}'
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(url + '/api/health', timeout=1).close()
                break
            except OSError:
                time.sleep(.1)
        else:
            pytest.fail('Synthetic server did not start')
        yield url, out
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        log.close()


@pytest.fixture
def weight_page(weight_server):
    url, out = weight_server
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        # The explorer windows its ranges on the *browser's* local day
        # (``today: localDateYmd`` in app.js), while the seeded measurements and
        # the expectations below are dated with the app's own zone via
        # ``server_today()``. Pin the browser to that same zone so all three
        # clocks — this process, the server subprocess and the page — name the
        # same calendar day. Left unpinned, a CI runner in UTC puts the browser
        # a day ahead of Vancouver between 00:00 and 07:00 UTC, which moved the
        # 90-day boundary past the 89-day measurement and dropped it.
        page = browser.new_page(
            viewport={'width': 390, 'height': 844}, has_touch=True,
            timezone_id=str(app_timezone()),
        )
        page.goto(url)
        login = page.request.post(url + '/api/auth/login', data={'username':'owner','password':'correct horse battery staple'})
        assert login.status == 200
        csrf = login.json()['csrf_token']
        # Use existing writes, not mocked measurements or new auth mechanisms.
        today = server_today()
        for i, days in enumerate([120, 89, 70, 50, 40, 20, 10, 5, 3, 2, 1, 0]):
            r = page.request.post(url + '/api/body-metrics', data={'date':(today-timedelta(days=days)).isoformat(), 'weight_kg':80+i/10, 'idempotency_key':f'weight-browser-{i:04}'}, headers={'X-CSRF-Token':csrf})
            assert r.status == 200
        page.reload()
        page.wait_for_selector('#app-card:not(.hidden)')
        page.click('[data-target="trends-panel"]')
        yield page, out
        browser.close()


def test_default_range_native_read_and_inspection(weight_page):
    page, out = weight_page
    page.wait_for_selector('#weight-explorer[data-state="ready"]', timeout=10000)
    assert page.get_attribute('[data-weight-days="90"]', 'aria-pressed') == 'true'
    # S40: the count moved from the sentence beside the value to the window
    # line under it, so the sentence stays one plain sentence.
    assert '11 weigh-ins' in page.text_content('#weight-explorer-window')
    assert page.locator('#weight-explorer circle').count() == 11
    page.locator('#weight-explorer circle').first.focus()
    page.keyboard.press('Enter')
    assert '80.1 kg' in page.text_content('#weight-explorer-selection')
    page.locator('#weight-explorer circle').first.tap()
    assert '80.1 kg' in page.text_content('#weight-explorer-selection')
    assert page.locator('#weight-explorer-list').is_visible()
    page.locator('#weight-explorer-list button').first.focus()
    page.keyboard.press('Enter')
    assert '81.1 kg' in page.text_content('#weight-explorer-selection')
    page.click('[data-weight-days="180"]')
    page.wait_for_function("() => document.querySelector('#weight-explorer-window').textContent.includes('12 weigh-ins')")
    page.screenshot(path=str(out / 'weight-390.png'), full_page=True)



def test_explorer_is_the_only_visible_weight_summary_and_training_disclosure_is_truthful(weight_page):
    page, _ = weight_page
    page.wait_for_selector('#weight-explorer[data-state="ready"]')
    assert 'weigh-ins' in page.text_content('#weight-explorer-window')
    assert 'since' in page.text_content('#weight-explorer-summary')
    assert not page.locator('#weight-trend-caption').is_visible()
    assert not page.locator('#weight-trend-heading').is_visible()
    page.locator('.coaching-details > summary').click()
    disclosure = page.locator('.trend-chart-disclosure')
    assert '12-week training detail' in disclosure.locator('summary').inner_text()
    assert 'Weight' not in disclosure.locator('summary').inner_text()
    disclosure.locator('summary').click()
    assert page.locator('#workout-activity-heading').is_visible()
    assert page.locator('#workout-activity-chart').is_visible()
    assert not page.locator('#weight-trend-heading').is_visible()
    assert not page.locator('#weight-trend-chart').is_visible()
    assert 'Body weight' not in disclosure.inner_text()
    assert page.locator('#body-entry-shortcut').is_visible()
    assert page.locator('#history-lists').count() == 1


def test_ranges_retry_navigation_and_late_response_ownership(weight_page):
    page, out = weight_page
    page.wait_for_selector('#weight-explorer[data-state="ready"]')
    held = []
    def hold(route):
        response = route.fetch()
        held.append((route, response))
    page.route('**/api/weights?**', hold)
    page.click('[data-weight-days="30"]')
    page.wait_for_selector('#weight-explorer[data-state="loading"]')
    assert page.locator('#weight-explorer circle').count() == 0
    assert '81.1' not in page.text_content('#weight-explorer-summary')
    page.unroute('**/api/weights?**', hold)
    page.click('[data-weight-days="180"]')
    page.wait_for_selector('#weight-explorer[data-state="ready"]')
    assert '12 weigh-ins' in page.text_content('#weight-explorer-window')
    for route, response in held:
        try:
            route.fulfill(response=response)
        except Exception:
            # Aborting the superseded read is permitted ownership behavior.
            pass
    assert '12 weigh-ins' in page.text_content('#weight-explorer-window')
    page.route('**/api/weights?**', lambda route: route.abort())
    page.click('[data-weight-days="365"]')
    page.wait_for_selector('#weight-explorer[data-state="error"]')
    assert page.locator('#weight-explorer circle').count() == 0
    page.unroute('**/api/weights?**')
    page.click('#weight-explorer-retry')
    page.wait_for_selector('#weight-explorer[data-state="ready"]')
    held.clear()
    page.route('**/api/weights?**', hold)
    page.click('[data-weight-days="30"]')
    page.click('[data-target="overview-panel"]')
    assert page.text_content('#weight-explorer-summary') == ''
    for route, response in held:
        try:
            route.fulfill(response=response)
        except Exception:
            pass
    assert page.text_content('#weight-explorer-summary') == ''
    page.unroute('**/api/weights?**', hold)
    page.click('[data-target="trends-panel"]')
    page.wait_for_selector('#weight-explorer[data-state="ready"]')
    page.click('[data-target="settings-panel"]')
    page.click('[data-settings-open=account]');page.click('#logout')
    page.wait_for_selector('#app-card.hidden', state='attached')
    assert page.locator('#weight-explorer circle').count() == 0
    assert page.text_content('#weight-explorer-summary') == ''


@pytest.mark.parametrize('enlarged', [False, True])
@pytest.mark.parametrize('width', [320,390,430])
@pytest.mark.parametrize('dark', [False,True])
def test_mobile_geometry_and_enlarged_text(weight_page, width, dark, enlarged):
    page, out = weight_page
    page.set_viewport_size({'width':width,'height':844})
    page.emulate_media(color_scheme='dark' if dark else 'light')
    page.wait_for_selector('#weight-explorer[data-state="ready"]')
    if enlarged:
        page.add_style_tag(content='html {font-size:200% !important}')
    assert page.evaluate('() => document.documentElement.scrollWidth <= innerWidth')
    page.wait_for_timeout(100)  # ResizeObserver settles after viewport/text changes.
    geometry = page.evaluate("""() => {
        const svg = document.querySelector('#weight-explorer-plot svg');
        const bounds = svg.getBoundingClientRect();
        // S40: the 44px hit circles are invisible targets and may overhang the
        // plot's edge like any touch target; every painted mark and label
        // still has to stay inside it.
        return [...svg.querySelectorAll('text, ellipse, line, polyline')].map(el => {
            const box = el.getBoundingClientRect(), m = el.getScreenCTM();
            return {tag: el.tagName, left: box.left, right: box.right,
                top: box.top, bottom: box.bottom,
                font: parseFloat(getComputedStyle(el).fontSize) * Math.hypot(m.c, m.d),
                within: box.left >= bounds.left - 1 && box.right <= bounds.right + 1
                    && box.top >= bounds.top - 1 && box.bottom <= bounds.bottom + 1};
        });
    }""")
    assert all(g['within'] for g in geometry), [g for g in geometry if not g['within']]
    assert all(g['font'] >= (20 if enlarged else 16) for g in geometry if g['tag'] == 'text'), geometry
    labels = [g for g in geometry if g['tag'] == 'text']
    for i, a in enumerate(labels):
        for b in labels[i+1:]:
            assert a['right'] <= b['left'] or b['right'] <= a['left'] or a['bottom'] <= b['top'] or b['bottom'] <= a['top']
    assert page.evaluate("""minimum => [...document.querySelectorAll('.weight-date-labels span')].every(el => {
        const r = el.getBoundingClientRect();
        return parseFloat(getComputedStyle(el).fontSize) >= minimum && r.left >= 0 && r.right <= innerWidth;
    })""", 20 if enlarged else 16)
    # Measure rendered text, not merely the hit-target boxes: at 200% the
    # inherited padding used to push 3M/6M paint outside their pills.
    text_bounds = page.evaluate("""() => [...document.querySelectorAll('[data-weight-days]')].map(button => {
        const box = button.getBoundingClientRect();
        const range = document.createRange();
        range.selectNodeContents(button);
        const text = range.getBoundingClientRect();
        return {label: button.textContent, left: text.left, right: text.right,
            top: text.top, bottom: text.bottom,
            within: text.left >= box.left + 2 && text.right <= box.right - 2
                && text.top >= box.top && text.bottom <= box.bottom};
    })""")
    assert all(item['within'] for item in text_bounds), text_bounds
    for i, a in enumerate(text_bounds):
        for b in text_bounds[i+1:]:
            assert a['right'] <= b['left'] or b['right'] <= a['left'] or a['bottom'] <= b['top'] or b['bottom'] <= a['top']
    assert page.evaluate("""() => {
        const selected = document.querySelector('.weight-ranges [aria-pressed="true"]');
        return getComputedStyle(selected).outlineStyle !== 'none';
    }""")
    for b in page.locator('[data-weight-days]').all():
        b.scroll_into_view_if_needed()
        box = b.bounding_box()
        assert box['width'] >= 44 and box['height'] >= 44
    first = page.locator('#weight-explorer circle').first
    first.focus()
    page.keyboard.press('Space')
    assert '80.1 kg' in page.text_content('#weight-explorer-selection')
    assert page.evaluate("() => getComputedStyle(document.querySelector('#weight-explorer circle:focus + ellipse')).strokeWidth === '3px'")
    page.screenshot(path=str(out / f'weight-{width}-{"dark" if dark else "light"}-{"200" if enlarged else "100"}.png'), full_page=True)
    page.locator('#weight-explorer').screenshot(path=str(out / f'weight-chart-{width}-{"dark" if dark else "light"}-{"200" if enlarged else "100"}.png'))


def test_pagehide_invalidates_held_weight_read_and_pageshow_reloads(weight_page):
    page, _ = weight_page
    page.wait_for_selector('#weight-explorer[data-state="ready"]')
    held = []
    def hold(route):
        held.append((route, route.fetch()))
    page.route('**/api/weights?**', hold)
    page.click('[data-weight-days="30"]')
    page.wait_for_function("() => document.querySelector('#weight-explorer').dataset.state === 'loading'")
    page.wait_for_timeout(100)
    page.evaluate("() => window.dispatchEvent(new PageTransitionEvent('pagehide', {persisted:true}))")
    assert page.get_attribute('#weight-explorer', 'data-state') == 'idle'
    assert page.text_content('#weight-explorer-summary') == ''
    page.unroute('**/api/weights?**', hold)
    for route, response in held:
        try:
            route.fulfill(response=response)
        except Exception:
            pass  # Abort is valid synchronous invalidation.
    assert page.text_content('#weight-explorer-summary') == ''
    page.evaluate("() => window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted:true}))")
    page.wait_for_selector('#weight-explorer[data-state="ready"]')
    page.evaluate("() => window.dispatchEvent(new PageTransitionEvent('pagehide', {persisted:true}))")
    assert page.locator('#weight-explorer circle').count() == 0


def test_refined_measured_line_targets_and_compact_ranges(weight_page):
    page, out = weight_page
    page.wait_for_selector('#weight-explorer[data-state="ready"]')
    line = page.locator('#weight-explorer .weight-measured-line')
    assert line.count() == 1
    assert page.locator('#weight-explorer .weight-point-marker').count() == 11
    # S40 (design spec 1.8): 3-6 hairlines at nice steps, each with its one
    # label on the right; the unit lives in the value head above the chart.
    assert 3 <= page.locator('#weight-explorer-plot svg text').count() <= 6
    assert page.locator('#weight-explorer-plot svg text').count() == page.locator('#weight-explorer-plot .weight-grid').count()
    assert 'Select a point or a history row' in page.text_content('#weight-explorer-selection')
    geometry = page.evaluate("""() => {
        const svg = document.querySelector('#weight-explorer-plot svg');
        const hits = [...svg.querySelectorAll('circle')];
        const markers = [...svg.querySelectorAll('.weight-point-marker')];
        const line = svg.querySelector('.weight-measured-line');
        return {targets: hits.map(c => c.getBoundingClientRect().width),
            markers: markers.map(c => c.getBoundingClientRect().width),
            vertices: [...line.points].map(p => [p.x, p.y]),
            measured: hits.map(c => [+c.getAttribute('cx'), +c.getAttribute('cy')]),
            behind: !!(line.compareDocumentPosition(hits[0]) & Node.DOCUMENT_POSITION_FOLLOWING),
            rows: [...document.querySelectorAll('[data-weight-days]')].map(b => b.getBoundingClientRect().top)};
    }""")
    assert min(geometry['targets']) >= 44
    # S40 (design spec 1.8): 2px dots, and the latest/selected weigh-in is
    # the one 10px dot (r=5) with its ring.
    assert sorted(geometry['markers'])[-2] <= 2.5
    assert max(geometry['markers']) <= 10.5
    for vertex, measured in zip(geometry['vertices'], geometry['measured'], strict=True):
        assert vertex == pytest.approx(measured, abs=.001)
    assert geometry['behind']
    assert len(set(geometry['rows'])) == 1
    first = page.locator('#weight-explorer circle').first
    first.focus()
    page.keyboard.press('Space')
    assert page.locator('.weight-point-marker.selected').count() == 1
    assert '80.1 kg' in page.text_content('#weight-explorer-selection')
    page.set_viewport_size({'width': 320, 'height': 844})
    page.add_style_tag(content='html {font-size:200% !important}')
    page.wait_for_timeout(100)
    assert first.evaluate('(el) => document.activeElement === el')
    assert page.locator('.weight-point-marker.selected').count() == 1
    assert page.evaluate("""() => {
        const svg = document.querySelector('#weight-explorer-plot svg');
        return [...svg.querySelector('.weight-measured-line').points].every((p,i) => {
            const c = svg.querySelectorAll('circle')[i];
            return Math.abs(p.x - +c.getAttribute('cx')) < .001 && Math.abs(p.y - +c.getAttribute('cy')) < .001;
        });
    }""")


@pytest.mark.parametrize('width,scale', [(390, 1), (320, .8)])
def test_native_pointer_picks_nearest_crowded_measurement(weight_page, width, scale):
    page, _ = weight_page
    page.wait_for_selector('#weight-explorer[data-state="ready"]')
    page.set_viewport_size({'width': width, 'height': 844})
    if scale != 1:
        page.add_style_tag(content=f'#weight-explorer-plot svg {{transform:scale({scale});transform-origin:top left}}')
    page.locator('#weight-explorer-plot svg').scroll_into_view_if_needed()
    page.wait_for_timeout(100)  # Settle native ResizeObserver layout before measuring.
    page.evaluate("""() => {
        window.pointEvents = [];
        for (const type of ['pointerdown', 'click']) document.querySelector('#weight-explorer-plot svg').addEventListener(type, e => {
            window.pointEvents.push({type, x:e.clientX, y:e.clientY, scroll:scrollY});
        });
    }""")
    centers = page.locator('#weight-explorer circle').evaluate_all("""circles => circles.map(c => {
        const p = new DOMPoint(c.cx.baseVal.value, c.cy.baseVal.value).matrixTransform(c.getScreenCTM());
        return {x:p.x, y:p.y};
    })""")
    # These real API fixture rows are distinct visible markers, but their 44px
    # transparent hit circles overlap. Native input must not trust paint order.
    for index, days, weight in [(5, 10, '80.6'), (6, 5, '80.7'),
                                (7, 3, '80.8'), (8, 2, '80.9'), (9, 1, '81')]:
        center, neighbor = centers[index], centers[index + 1]
        distance = ((center['x'] - neighbor['x']) ** 2 + (center['y'] - neighbor['y']) ** 2) ** .5
        assert 0 < distance < 22 * scale, (center, neighbor)
        expected_date = (server_today() - timedelta(days=days)).strftime('%-d %b')
        for fraction in (0, .3):
            # Both the exact visible center and a nearby position closer to
            # this row than its neighbor use browser-native pointer events.
            x = center['x'] + fraction * (neighbor['x'] - center['x'])
            y = center['y'] + fraction * (neighbor['y'] - center['y'])
            page.mouse.click(x, y)
            actual = page.text_content('#weight-explorer-selection')
            assert actual.startswith(f'{expected_date} · {weight} kg'), (actual, center, neighbor, x, y, page.evaluate('pointEvents'))
            assert page.locator('#weight-explorer circle').nth(index).get_attribute('aria-pressed') == 'true'
    # A zero-detail programmatic click addresses its row, not screen (0,0).
    page.locator('#weight-explorer circle').nth(7).evaluate('(c) => c.dispatchEvent(new MouseEvent("click", {bubbles:true, detail:0}))')
    assert page.text_content('#weight-explorer-selection').startswith(
        f'{(server_today() - timedelta(days=3)).strftime("%-d %b")} · 80.8 kg')


def test_single_constant_and_dense_native_svg_geometry(weight_page):
    page, _ = weight_page
    page.wait_for_selector('#weight-explorer[data-state="ready"]')
    # Explicit synthetic edge series exercise the incumbent native renderer,
    # separately from the real authenticated API reads in the other tests.
    results = page.evaluate(bounded("""async () => {
        const original = document.querySelector('#weight-explorer');
        const root = original.cloneNode(true);
        original.replaceWith(root);
        const today = new Date().toISOString().slice(0,10);
        let measurements;
        const explorer = createWeightExplorer({root, today:() => today,
            generation:() => 1, active:() => true,
            read:async url => {
                const q = new URL(url, location.origin).searchParams;
                return {complete:true, start:q.get('start'), end:q.get('end'), measurements};
            }});
        const results = [];
        for (const count of [1, 8, 90]) {
            measurements = Array.from({length:count}, (_,i) => {
                const d = new Date(today + 'T12:00:00Z');
                d.setUTCDate(d.getUTCDate() - count + i + 1);
                return {id:i+1, date:d.toISOString().slice(0,10), weight_kg:80};
            });
            await explorer.load();
            const svg = root.querySelector('svg');
            results.push({count, hits:svg.querySelectorAll('circle').length,
                markers:svg.querySelectorAll('ellipse').length,
                vertices:svg.querySelector('polyline').points.length,
                finite:[...svg.querySelector('polyline').points].every(p => Number.isFinite(p.x) && Number.isFinite(p.y)),
                sameY:new Set([...svg.querySelector('polyline').points].map(p => p.y)).size,
                targets:[...svg.querySelectorAll('circle')].every(c => Math.abs(c.getBoundingClientRect().width - 44) < .001)});
        }
        explorer.clear();
        return results;
    }"""))
    for result in results:
        assert result['hits'] == result['markers'] == result['vertices'] == result['count']
        assert result['finite'] and result['targets']
        assert result['sameY'] == 1
