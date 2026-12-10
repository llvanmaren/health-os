"""Synthetic design study only. No shipped-app/network-denied acceptance."""
import functools
import hashlib
import http.server
import json
from pathlib import Path
import sys
import threading
from hosted_sandbox_pilot import run, validate_evidence, sandbox_diagnostic, EXPECTED_ROWS

ROOT = Path(__file__).resolve().parents[1] / 'synthetic-demo/health-os'
OUT = Path('prototype-artifact')
FILES = ('index.html', 'styles.css', 'app.mjs', 'state.mjs')
CAPTURES = tuple(f'{name}-{width}.png' for width in (390, 1440)
                 for name in ('nutrition', 'review', 'workout', 'nutrition-viewport', 'review-viewport', 'workout-viewport', 'workout-scrolled-viewport'))


def verify_source():
    manifest = json.loads((ROOT / 'sha256.json').read_text())
    assert set(manifest) == set(FILES)
    assert all(hashlib.sha256((ROOT / name).read_bytes()).hexdigest() == manifest[name] for name in FILES)
    return manifest


def validate_artifacts():
    paths = list(OUT.iterdir())
    assert all(p.name in (*CAPTURES, 'result.json') and p.is_file() and not p.is_symlink() for p in paths)
    assert len(paths) <= len(CAPTURES) + 1
    assert sum(p.stat().st_size for p in paths) <= 8 * 1024 * 1024
    assert all(p.stat().st_size <= 1024 * 1024 for p in paths)


class Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path.split('?')[0] not in ('/', *('/' + name for name in FILES)):
            self.send_error(404)
            return
        super().do_GET()


def main():
    OUT.mkdir(exist_ok=True)
    result = {'passed': False, 'scope': 'synthetic-prototype-only',
              'network_denied_acceptance': False, 'shipped_app_acceptance': False,
              'viewports': [], 'checks': {}}
    state = {'checks': {}}
    server = None
    contexts = []
    try:
        manifest = verify_source()
        result['source_sha256'] = manifest
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Handler, directory=str(ROOT)))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f'http://127.0.0.1:{server.server_port}'

        def exercise(browser):
            for width, height in ((390, 844), (1440, 1000)):
                record = {'width': width, 'height': height, 'stage': 'load', 'passed': False}
                result['viewports'].append(record)
                ctx = browser.new_context(viewport={'width': width, 'height': height}, reduced_motion='reduce', service_workers='block')
                contexts.append(ctx)  # Keep actual prototype renderers alive for /proc checks.
                page = ctx.new_page()
                page.set_default_timeout(10000)
                errors = []
                page.on('pageerror', lambda e: errors.append('pageerror'))
                page.on('console', lambda m: errors.append('console-error') if m.type == 'error' else None)
                page.on('response', lambda r: errors.append('http-error') if r.status >= 400 else None)
                ctx.route('**/*', lambda route: route.continue_() if route.request.url.startswith(base + '/') else route.abort())

                def geometry():
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    assert page.locator('#sheet').evaluate('(e) => !e.open || e.scrollWidth <= e.clientWidth')
                    assert not errors

                def capture(name):
                    geometry()
                    page.screenshot(path=str(OUT / f'{name}-viewport-{width}.png'), full_page=False)
                    page.screenshot(path=str(OUT / f'{name}-{width}.png'), full_page=True)

                with page.expect_response(lambda r: r.url == base + '/styles.css') as delivery:
                    assert page.goto(base + '/').status == 200
                css = delivery.value
                assert css.status == 200 and 'text/css' in css.headers['content-type']
                assert hashlib.sha256(css.body()).hexdigest() == manifest['styles.css']
                page.get_by_role('heading', name='Nutrition', exact=True).wait_for()
                assert page.locator('link[rel=stylesheet]').evaluate('(e) => !!e.sheet && e.sheet.cssRules.length > 0')
                capture('nutrition')
                record['stylesheet_hash'] = True
                record['stage'] = 'nutrition'
                page.get_by_role('button', name='Add food', exact=True).click()
                page.get_by_role('searchbox').fill('banana')
                assert page.locator('#results button').count() == 1
                page.get_by_role('button', name='Banana', exact=False).click()
                page.locator('#portion').fill('1.5')
                assert page.locator('#review-macros strong').first.inner_text() == '158'
                capture('review')
                page.get_by_role('button', name='Add to diary', exact=True).click()
                assert page.locator('.energy-value').inner_text().startswith('1,528')
                page.get_by_role('button', name='Undo', exact=True).click()
                assert page.locator('.energy-value').inner_text().startswith('1,370')
                page.get_by_role('button', name='Review demo photo').click()
                page.get_by_role('heading', name='Review your meal').wait_for()
                page.keyboard.press('Escape')
                assert page.locator('dialog[open]').count() == 0
                record['nutrition_search_review_portion_add_undo'] = True
                record['stage'] = 'workout'
                page.get_by_role('link', name='Workout', exact=True).click()
                page.locator('#load').fill('72.5')
                page.locator('#reps').fill('8')
                page.get_by_role('button', name='Log set 1', exact=True).click()
                assert page.locator('#rest-clock').inner_text() in ('1:30', '1:29')
                clock = page.locator('#rest-clock').evaluate("e => {const s=getComputedStyle(e),r=e.getBoundingClientRect();return {font:parseFloat(s.fontSize),line:parseFloat(s.lineHeight),tracking:parseFloat(s.letterSpacing),width:r.width,height:r.height}}")
                assert clock['font'] >= 47 and clock['tracking'] >= -1
                assert clock['height'] >= clock['font'] and clock['width'] >= 100
                record['countdown_geometry'] = clock
                capture('workout')
                last = page.locator('.queue-item').last
                last.scroll_into_view_if_needed()
                reach = last.evaluate("e => {const r=e.getBoundingClientRect(),n=document.querySelector('.topbar nav').getBoundingClientRect();return {bottom:r.bottom,navTop:n.top,reachable:r.bottom<=n.top || n.bottom<=r.top,hit:e.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))}}")
                record['queue_reachability'] = reach
                assert reach['hit'] and reach['reachable']
                page.screenshot(path=str(OUT / f'workout-scrolled-viewport-{width}.png'), full_page=False)
                page.get_by_role('button', name='Pause workout', exact=True).click()
                assert page.get_by_role('button', name='Log set 2').is_disabled()
                page.get_by_role('button', name='Resume workout', exact=True).click()
                page.get_by_role('button', name='Undo last set', exact=True).click()
                assert page.get_by_role('button', name='Log set 1', exact=True).is_enabled()
                assert page.locator('#rest-clock').inner_text() == 'Ready'
                page.reload()
                page.get_by_role('button', name='Log set 1', exact=True).wait_for()
                page.get_by_role('button', name='Finish workout', exact=True).click()
                page.get_by_role('button', name='Finish session', exact=True).click()
                assert page.get_by_role('heading', name='Session complete').is_visible()
                page.locator('#reset').click()
                page.locator('#confirm-reset').click()
                assert page.get_by_role('button', name='Log set 1', exact=True).is_enabled()
                geometry()
                record.update(workout_set_rest_pause_undo_reload_finish_reset=True, overflow=False,
                              error_count=len(errors), passed=True, stage='complete')

        run(state, exercise)
        result['checks'] = state['checks']
        result['sandbox_status'] = state.get('sandbox_status', {})
        result['passed'] = validate_evidence(state['checks']) and len(result['viewports']) == 2 and all(r['passed'] for r in result['viewports'])
    except Exception as exc:
        result['error_class'] = type(exc).__name__ if type(exc).__name__ in ('AssertionError', 'TimeoutError', 'Error', 'RuntimeError') else 'Other'
        result['checks'] = state['checks']
        result['sandbox_status'] = state.get('sandbox_status', {})
    finally:
        if server:
            server.shutdown()
            server.server_close()
        (OUT / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
        validate_artifacts()
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
