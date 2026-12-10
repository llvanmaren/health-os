"""Synthetic browser acceptance for Astra Slice 3 nutrient truth UI.

All traffic is intercepted from this worktree or synthetic read-only fixtures.
No live server, credentials, private data, or mutation endpoint is used.
"""
from __future__ import annotations

import json
import mimetypes
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import Page, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
HOST = "slice3.test"


def _route(writes: list[str], *, offline_static_only: bool = False):
    def fulfill(route) -> None:
        parsed = urlparse(route.request.url)
        if parsed.hostname != HOST:
            route.abort()
            return
        if offline_static_only and (route.request.method != "GET" or parsed.path.startswith("/api/")):
            if route.request.method != "GET":
                writes.append(f"{route.request.method} {parsed.path}")
            route.abort()
            return
        if not parsed.path.startswith("/api/"):
            file = ROOT / ("app/static/index.html" if parsed.path == "/" else "app" + parsed.path)
            if file.is_file() and file.resolve().is_relative_to(ROOT / "app/static"):
                route.fulfill(
                    body=file.read_bytes(),
                    content_type=mimetypes.guess_type(file)[0] or "text/plain",
                )
            else:
                if offline_static_only:
                    route.abort()
                else:
                    route.fulfill(status=404, body="")
            return
        if route.request.method != "GET":
            writes.append(f"{route.request.method} {parsed.path}")
            route.fulfill(status=405, json={"detail": "Synthetic acceptance is read-only"})
            return
        fixtures = {
            "/api/auth/status": {
                "csrf_token": "synthetic",
                "user": {"username": "synthetic"},
            },
            "/api/status": {
                "today": "2026-09-12",
                "nutrition": None,
                "latest_weight": None,
                "latest_workout": None,
                "goals": {},
                "trends": {"workouts_7d": {"count": 0}},
            },
            "/api/readiness/2026-09-12": {"entry": None},
            "/api/workout-templates": {"templates": []},
            "/api/exercises": {"exercises": []},
        }
        route.fulfill(
            status=200,
            body=json.dumps(fixtures.get(parsed.path, {})),
            content_type="application/json",
            headers={"Cache-Control": "no-store, private"},
        )

    return fulfill


def _seed_rendered_cases(page: Page) -> None:
    page.evaluate(
        """() => {
          const keys = Object.keys(NUTRIENT_UI);
          const fact = (knownTotal, knownCount, unknownCount = 0, unverifiedCount = 0) => ({
            known_total: knownTotal,
            known_count: knownCount,
            unknown_count: unknownCount,
            unverified_count: unverifiedCount,
            value: knownCount > 0 && unknownCount === 0 && unverifiedCount === 0 ? knownTotal : null,
          });
          const envelope = overrides => Object.fromEntries(
            keys.map(key => [key, overrides[key] || fact(null, 0, 1)])
          );
          const knowledge = envelope({
            calories: fact(120, 1, 1),
            protein_g: fact(6, 2),
            sugar_g: fact(0, 2),
            fiber_g: fact(null, 0, 2),
          });
          const entry = {
            id: 1, food_name: 'Synthetic partial food', serving: '1 serving',
            calories: 120, protein_g: 6, sugar_g: 0, fiber_g: 0,
            nutrient_knowledge: knowledge,
          };
          const group = {entries: [entry], totals: entry, nutrient_knowledge: knowledge};
          window.__slice3 = {
            fact, envelope, knowledge, entry,
            diary: {
              date: '2026-09-12', totals: entry, nutrient_knowledge: knowledge,
              meals: {Breakfast: group},
            },
          };
          document.querySelector('#nutrition-panel').classList.remove('hidden');
          renderNutritionDiary(window.__slice3.diary);
          renderNutritionDashboard({
            nutrition: {...entry, nutrient_knowledge: knowledge},
            goals: {calorie_target: 2000, protein_target_g: 120},
          });
          renderReviewPer100({
            calories_kcal: 0, protein_g: 6, carbs_g: 10, fat_g: 2,
            fiber_g: null, sugar_g: 0, saturated_fat_g: null, sodium_mg: null,
          });
          const catalogDetails = document.querySelector('#review-catalog-details');
          catalogDetails.classList.remove('hidden');
          catalogDetails.open = true;
          document.querySelector('#food-review-modal').classList.remove('hidden');
        }"""
    )


def _assert_truth_rendering(page: Page) -> None:
    diary = page.locator("#nutrition-diary")
    diary_text = diary.inner_text()
    assert "Calories\n120 kcal known · incomplete" in diary_text
    assert "2 of 8 nutrients complete" in diary_text
    assert "Calories coverage is incomplete" not in diary_text
    # Full provenance remains keyboard-reachable disclosure text rather than
    # color-only state, but it no longer crowds the default mobile scan path.
    disclosure = diary.locator(".diary-total .nutrient-details")
    assert disclosure.count() == 1 and not disclosure.evaluate("element => element.open")
    disclosure.locator("summary").focus()
    page.keyboard.press("Enter")
    assert "Incomplete · 1 of 2 observations known" in disclosure.inner_text()
    assert disclosure.locator(".nutrient-coverage-note[role='note']").count() == 1

    review = page.locator("#review-per100")
    review_text = review.inner_text()
    assert review.is_visible()
    calorie_row = review.locator("tr").filter(has_text="Calories").inner_text()
    sugar_row = review.locator("tr").filter(has_text="Sugar").inner_text()
    fiber_row = review.locator("tr").filter(has_text="Fiber").inner_text()
    assert "Calories" in calorie_row and "0 kcal" in calorie_row
    assert "Sugar" in sugar_row and "0 g sugar" in sugar_row
    assert "Fiber" in fiber_row and "Unknown fiber" in fiber_row
    assert "Fiber was not provided: 0 known, 1 unknown, 0 unverified." in review_text
    assert "0 g" not in fiber_row
    unknown_cell = review.locator("tr").filter(has_text="Fiber").locator("td")
    assert unknown_cell.get_attribute("aria-hidden") is None
    assert unknown_cell.locator("small").is_visible()
    page.evaluate("document.querySelector('#food-review-modal').classList.add('hidden')")

    dashboard = page.locator("#nutrition-dashboard")
    calorie_card = dashboard.locator("article").filter(has_text="Calories")
    assert "120 kcal known · incomplete" in calorie_card.inner_text()
    assert "Remaining and progress are unavailable." not in calorie_card.inner_text()
    assert calorie_card.locator(".nutrient-details").count() == 1
    assert calorie_card.locator('[role="progressbar"]').count() == 0
    assert "120 / 2000" not in calorie_card.inner_text()
    protein_card = dashboard.locator("article").filter(has_text="Protein")
    assert protein_card.locator('[role="progressbar"]').count() == 1

    page.evaluate(
        """() => renderTodayStatus({
          today: '2026-09-12',
          nutrition: {...window.__slice3.entry, nutrient_knowledge: window.__slice3.knowledge},
          latest_weight: null, latest_workout: null,
          goals: {calorie_target: 2000, protein_target_g: 120, workouts_per_week: 3},
          trends: {workouts_7d: {count: 0}},
        })"""
    )
    food_row = page.locator('[data-loop-row="food"]')
    assert "Calories\n120 kcal known · incomplete" in food_row.inner_text()
    assert "1 of 2 nutrients complete" in food_row.inner_text()
    assert "Remaining and target progress are unavailable." not in food_row.inner_text()
    assert food_row.locator("details").count() == 0
    assert "120 / 2000" not in food_row.inner_text()
    assert "is-complete" not in (food_row.get_attribute("class") or "")

    page.evaluate(
        """() => {
          document.querySelector('#status-summary').closest('details').open = true;
          renderStatus({
          nutrition: {...window.__slice3.entry, nutrient_knowledge: window.__slice3.knowledge},
          latest_weight: null, latest_workout: null,
          goals: {calorie_target: 2000, protein_target_g: 120},
          trends: {
            nutrition_7d: {days_logged: 2, incomplete_calorie_days: 1, incomplete_protein_days: 1},
            goal_adherence_7d: {calorie_pct: null, protein_pct: null},
            workouts_7d: {count: 0}, body_weight: {}, exercise_progression: [],
          },
          });
        }"""
    )
    status_text = page.locator("#status-summary").inner_text()
    assert "Verified average unavailable · 2 incomplete nutrient-day values excluded" in status_text, status_text
    assert "% kcal" not in status_text and "% protein" not in status_text


def _assert_legacy_and_empty(page: Page) -> None:
    page.evaluate(
        """() => renderNutritionDiary({
          date: '2026-09-11', calories: 87, protein_g: 4,
          meals: {Breakfast: {entries: [{
            id: 2, food_name: 'Synthetic legacy row', serving: '1 serving',
            calories: 87, protein_g: 4,
          }]}}
        })"""
    )
    legacy_text = page.locator("#nutrition-diary").inner_text()
    assert "Recorded 87 kcal · completeness unverified" in legacy_text
    assert "Recorded 4 g · completeness unverified" in legacy_text
    assert "87 kcal /" not in legacy_text

    page.evaluate("renderNutritionDiary({date: '2026-09-10', meals: {}, totals: {}})")
    empty_text = page.locator("#nutrition-diary").inner_text()
    assert "No food logged" in empty_text
    assert "0 kcal" not in empty_text
    assert "Daily total\nNo food logged" in empty_text


def _exercise(browser, viewport: dict[str, int], theme: str, scale: str) -> dict[str, object]:
    writes: list[str] = []
    context = browser.new_context(
        viewport=viewport,
        color_scheme=theme,
        service_workers="block",
    )
    context.route("**/*", _route(writes))
    page = context.new_page()
    page.set_default_timeout(10_000)
    if scale == "200%":
        page.add_init_script(
            "document.addEventListener('DOMContentLoaded', () => { document.documentElement.style.fontSize = '200%'; })"
        )
    page.goto(f"http://{HOST}/", wait_until="domcontentloaded")
    page.locator("#app-card:not(.hidden)").wait_for()
    page.locator("#app-hydration-status").wait_for(state="hidden")
    _seed_rendered_cases(page)
    _assert_truth_rendering(page)
    _assert_legacy_and_empty(page)
    assert writes == [], writes
    result = {
        "width": viewport["width"],
        "height": viewport["height"],
        "theme": theme,
        "text_scale": scale,
        "passed": True,
    }
    context.close()
    return result


def _native_page_offline(session, page: Page) -> dict[str, bool]:
    """Apply native state using the scenario-owned session, retained through checks.

    Context offline owns network denial; this session owns navigator state.
    Detaching resets its native override, so only the scenario may end its lifetime.
    """
    before = page.evaluate("navigator.onLine")
    session.send("Network.overrideNetworkState", {
        "offline": True, "latency": 0,
        "downloadThroughput": -1, "uploadThroughput": -1,
    })
    after = page.evaluate("navigator.onLine")
    assert after is False, {"before_page_override": before, "after_page_override": after}
    return {"before_page_override": before, "after_page_override": after}


def offline_sheet_geometry(browser, evidence: Path) -> list[dict]:
    """Rendering-only synthetic fixtures; never online/Save/auth acceptance.

    Call inside an externally network-disabled, credential-free sandbox. Reuse
    shipped assets, route-all fixtures and production rendering functions.
    """
    results = []
    evidence.mkdir(parents=True, exist_ok=True)
    for width in (320, 430):
        for scale in (100, 200):
            writes = []
            context = browser.new_context(viewport={"width": width, "height": 560}, service_workers="block")
            try:
                context.set_offline(True)
                context.route("**/*", _route(writes, offline_static_only=True))
                page = context.new_page()
                session = context.new_cdp_session(page)
                pre_navigation_state = _native_page_offline(session, page)
                response = page.goto(f"http://{HOST}/", wait_until="domcontentloaded")
                assert response is not None and response.status == 200
                assert response.body() == (ROOT / "app/static/index.html").read_bytes()
                offline_state = _native_page_offline(session, page)
                offline_state["pre_navigation"] = pre_navigation_state
                assert page.evaluate("navigator.onLine") is False
                page.wait_for_timeout(300)
                page.evaluate("""scale => {
                  document.documentElement.style.fontSize = scale + '%';
                  document.querySelector('#app-card').classList.remove('hidden');
                  openReview({name:'Synthetic layout fixture', source:'user'}, {custom:true});
                  renderReviewPer100({calories_kcal:0, protein_g:6, fiber_g:null});
                  const details=document.querySelector('#review-catalog-details');
                  details.classList.remove('hidden'); details.open=true;
                  document.querySelector('#review-per100').classList.remove('hidden');
                  document.querySelector('#review-custom-fields').classList.remove('hidden');
                  document.querySelector('#review-edit-actions').classList.remove('hidden');
                  document.querySelector('#review-commit-action').classList.add('hidden');
                  document.querySelector('#review-message').textContent = 'Synthetic rendering-only instruction: Review my version, then explicitly Save my version. Saving does not add anything to the diary. Unknown values remain unknown. Retry preserves the same operation.';
                  document.querySelector('#personal-food-original').classList.remove('hidden');
                  document.querySelector('#personal-food-source').textContent = 'Synthetic USDA original; personal changes are not USDA-verified.';
                }""", scale)
                geometry = page.evaluate("""() => {
                  const box = e => {const r=e.getBoundingClientRect();return {top:r.top,bottom:r.bottom,left:r.left,right:r.right,height:r.height}};
                  const range = e => {const r=document.createRange();r.selectNodeContents(e);return box({getBoundingClientRect:()=>r.getBoundingClientRect()})};
                  const body=document.querySelector('.review-body'), footer=document.querySelector('#review-edit-actions');
                  const message=document.querySelector('#review-message'), disclosure=document.querySelector('#personal-food-original');
                  const unknown=document.querySelector('#review-per100 small');
                  let separation=null;
                  if(unknown){const prev=unknown.previousSibling;const r=document.createRange();r.selectNode(prev);separation={value:box({getBoundingClientRect:()=>r.getBoundingClientRect()}), explanation:range(unknown),display:getComputedStyle(unknown).display};}
                  body.scrollTop=body.scrollHeight;
                  const messageBox=range(message), disclosureBox=range(disclosure.querySelector('summary'));
                  const samples=[];
                  for(const id of [...document.querySelectorAll('#review-custom-fields input')].filter(e=>e.getClientRects().length).map(e=>e.id)) {
                    const e=document.getElementById(id);e.scrollIntoView({block:'center'});e.focus({preventScroll:true});
                    const r=e.getBoundingClientRect(), hit=document.elementFromPoint(r.left+r.width/2,r.top+r.height/2);
                    samples.push({id,box:box(e),body:box(body),footer:box(footer),header:box(document.querySelector('#food-review-modal header')),hit:hit?.id,focused:document.activeElement===e});
                  }
                  return {width:innerWidth,scrollWidth:document.documentElement.scrollWidth,separation,messageBox,disclosureBox,footerOutside:!body.contains(footer),footerLabels:[...footer.querySelectorAll('button')].map(e=>({box:box(e),text:range(e)})),samples,online:navigator.onLine};
                }""")
                failures = []
                sep = geometry['separation']
                if not sep or sep['explanation']['height'] <= 0:
                    failures.append('unknown explanation not rendered')
                if sep and sep['explanation']['top'] < sep['value']['bottom'] - 1:
                    failures.append('unknown value/explanation concatenation')
                if geometry['messageBox']['bottom'] > geometry['disclosureBox']['top'] + 1:
                    failures.append('message Range/disclosure overlap')
                for sample in geometry['samples']:
                    b, f, h = sample['box'], sample['footer'], sample['header']
                    if (not sample['focused'] or sample['hit'] != sample['id'] or b['bottom'] > f['top'] + 1
                            or b['top'] < h['bottom'] - 1 or b['left'] < 0 or b['right'] > width
                            or f['bottom'] > 560 + 1 or h['top'] < 0):
                        failures.append('field/footer/header hit bounds: ' + sample['id'])
                for label in geometry['footerLabels']:
                    if label['text']['left'] < label['box']['left'] or label['text']['right'] > label['box']['right']:
                        failures.append('footer label text overflow')
                if not geometry['footerOutside']:
                    failures.append('editor footer is inside scroll body')
                if geometry['scrollWidth'] > width:
                    failures.append('horizontal overflow')
                # Native control author-box coverage is not WebKit value-paint evidence.
                dates = page.evaluate("""() => {
                  const box=e=>{const r=e.getBoundingClientRect();return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,height:r.height}};
                  const measure=id=>{
                    const e=document.getElementById(id); e.value='2026-10-13';
                    e.scrollIntoView({block:'center'}); e.focus({preventScroll:true});
                    const r=e.getBoundingClientRect(), label=e.closest('label'), card=e.closest('.food-sheet');
                    const range=document.createRange(); range.selectNodeContents(label);
                    return {id,type:e.type,value:e.value,box:box(e),label:box(label),card:box(card),labelRange:box({getBoundingClientRect:()=>range.getBoundingClientRect()}),hit:document.elementFromPoint(r.left+r.width/2,r.top+r.height/2)?.id,focused:document.activeElement===e,overflow:getComputedStyle(e).overflow};
                  };
                  const review=measure('review-date');
                  document.querySelector('#food-review-modal').classList.add('hidden');
                  const entryModal=document.querySelector('#entry-correction-modal');
                  // openReview made sibling dialogs inert; restore this static fixture
                  // before measuring, rather than mislabel inertness as date paint.
                  entryModal.removeAttribute('inert'); entryModal.classList.remove('hidden');
                  const entry=measure('entry-date');
                  document.querySelector('#entry-correction-modal').classList.add('hidden');
                  document.querySelector('#food-review-modal').classList.remove('hidden');
                  return [review,entry];
                }""")
                for date in dates:
                    b, label, card = date['box'], date['label'], date['card']
                    if (date['type'] != 'date' or date['value'] != '2026-10-13' or b['height'] <= 0
                            or b['left'] < label['left'] - 1 or b['right'] > label['right'] + 1
                            or b['left'] < card['left'] - 1 or b['right'] > card['right'] + 1
                            or date['hit'] != date['id'] or not date['focused']):
                        failures.append('native date label/card/focus/hit containment: ' + date['id'])
                page.screenshot(path=str(evidence / f'date-review-{width}-{scale}.png'))
                # Actual offline prepare/error event path, then synthetic owners through
                # shipped syncPersonalEditor. No successful Save/Review is simulated.
                modes = page.evaluate("""async () => {
                  clearPersonalFoodEditor();
                  openReview({name:'Synthetic USDA fixture',source:'usda',source_id:123});
                  await startPersonalFoodEdit();
                  const out=[];
                  const capture=mode=>{
                    const body=document.querySelector('.review-body'), footer=document.querySelector('#review-edit-actions');
                    const e=document.querySelector('#review-serving-label-input'); e.scrollIntoView({block:'center'});
                    // Deliberately reveal the entire field, not just its center in a
                    // short remaining scroll viewport with enlarged action labels.
                    const initial=e.getBoundingClientRect(), bounds=body.getBoundingClientRect();
                    if(initial.bottom>bounds.bottom) body.scrollTop+=initial.bottom-bounds.bottom;
                    if(e.getBoundingClientRect().top<bounds.top) body.scrollTop-=bounds.top-e.getBoundingClientRect().top;
                    const r=e.getBoundingClientRect(), f=footer.getBoundingClientRect();
                    const labels=[...footer.querySelectorAll('button')].filter(e=>e.getClientRects().length).map(e=>{
                      const b=e.getBoundingClientRect(),range=document.createRange();range.selectNodeContents(e);const t=range.getBoundingClientRect();
                      const s=getComputedStyle(e);
                      return {text:e.textContent,disabled:e.disabled,onlineRequired:e.hasAttribute('data-online-required'),left:b.left,right:b.right,top:b.top,bottom:b.bottom,height:b.height,textLeft:t.left,textRight:t.right,textTop:t.top,textBottom:t.bottom,fontSize:s.fontSize,lineHeight:s.lineHeight,padding:s.padding,minHeight:s.minHeight,width:s.width,overflowWrap:s.overflowWrap};
                    });
                    const fs=getComputedStyle(footer); e.focus({preventScroll:true});
                    out.push({mode,fixture:mode==='offline-prepare-error'||mode==='legacy-correction'?'actual event path with synthetic catalog':'synthetically seeded editor state',footerOutside:!body.contains(footer),fieldTop:r.top,fieldBottom:r.bottom,bodyTop:bounds.top,bodyBottom:bounds.bottom,fieldDisabled:e.disabled,focused:document.activeElement===e,footerTop:f.top,footerBottom:f.bottom,footerHeight:f.height,footerComputed:{display:fs.display,columns:fs.gridTemplateColumns,rows:fs.gridTemplateRows,padding:fs.padding,gap:fs.gap},hit:document.elementFromPoint(r.left+r.width/2,r.top+r.height/2)?.id,labels,online:navigator.onLine});
                  };
                  capture('offline-prepare-error');
                  for(const [mode,busy,submitted,review,stale] of [
                    ['ready',false,null,null,false],['reviewed',false,null,{},false],
                    ['checking',true,null,null,false],['saving',true,'synthetic frozen operation',{},false],
                    ['uncertain-retry',false,'synthetic frozen operation',{},false],['stale',false,null,null,true]]) {
                    Object.assign(personalFoodEditor,{busy,submitted,review,stale});syncPersonalEditor();capture(mode);
                  }
                  // Preserve online-required click admission: a disabled synthetic
                  // checking button cannot dispatch a mutation or bypass the guard.
                  Object.assign(personalFoodEditor,{busy:true,submitted:null,stale:false});syncPersonalEditor();
                  document.querySelector('#review-save-edit').click();
                  clearPersonalFoodEditor();
                  openReview({id:123,name:'Synthetic legacy catalog',source:'user'});
                  startFoodEdit();capture('legacy-correction');
                  return out;
                }""")
                for mode in modes:
                    if (not mode['footerOutside'] or mode['fieldBottom'] > mode['footerTop'] + 1
                            or mode['fieldTop'] < mode['bodyTop'] - 1
                            or mode['fieldBottom'] > mode['bodyBottom'] + 1
                            or (not mode['fieldDisabled'] and not mode['focused'])
                            or mode['hit'] != 'review-serving-label-input'
                            or mode['footerBottom'] > 561 or mode['online']):
                        failures.append('editor mode footer containment: ' + mode['mode'])
                    for label in mode['labels']:
                        if (label['textLeft'] < label['left'] - 1 or label['textRight'] > label['right'] + 1
                                or label['textTop'] < label['top'] - 1 or label['textBottom'] > label['bottom'] + 1
                                or label['height'] < 44 or label['right'] - label['left'] < 44):
                            failures.append('editor mode footer label overflow: ' + mode['mode'])
                    save = mode['labels'][-1]
                    if not save['onlineRequired']:
                        failures.append('online admission attribute lost: ' + mode['mode'])
                    if mode['mode'] in ('offline-prepare-error', 'checking', 'saving', 'stale') and not save['disabled']:
                        failures.append('blocked state enabled: ' + mode['mode'])
                assert not writes, writes
                record = {'fixture':'synthetic rendering only', 'width':width, 'height':560, 'scale':scale, 'native_offline':offline_state, 'geometry':geometry, 'dates':dates, 'modes':modes, 'failures':failures}
                results.append(record)
                page.screenshot(path=str(evidence / f'sheet-{width}-{scale}.png'))
            finally:
                import sys
                primary = sys.exc_info()[1]
                try:
                    context.close()
                except Exception as cleanup:
                    print(json.dumps({'phase': 'cleanup-failure', 'owner': 'context',
                                      'error_type': type(cleanup).__name__}), file=sys.stderr, flush=True)
                    if primary is None:
                        raise
    (evidence / 'geometry.json').write_text(json.dumps(results, indent=2))
    assert all(not row['failures'] for row in results), results
    return results


def diagnose_offline_navigation(evidence: Path) -> None:
    """One synthetic navigation; observational only, never geometry acceptance."""
    import sys
    import time
    from importlib.metadata import version

    evidence.mkdir(parents=True, exist_ok=True)
    records = []
    started = time.monotonic()
    context = browser = None
    baseline = False
    corrected = False
    session = None

    def emit(phase, **fields):
        record = {"phase": phase, "elapsed_ms": round((time.monotonic() - started) * 1000), **fields}
        records.append(record)
        print(json.dumps(record), file=sys.stderr, flush=True)
        (evidence / "diagnostic.json").write_text(json.dumps(records, indent=2))

    def safe_url(url):
        return url if url in ("about:blank", f"http://{HOST}/") else "redacted-non-root-url"

    def snapshot(phase, session, page):
        target = session.send("Target.getTargetInfo")["targetInfo"]
        frame = session.send("Page.getFrameTree")["frameTree"]["frame"]
        native = page.evaluate("navigator.onLine")
        emit(phase, session="retained-page-session", url=safe_url(page.url), online=native,
             target={k: target.get(k) for k in ("targetId", "type")},
             frame={k: frame.get(k) for k in ("id", "parentId", "loaderId")},
             target_url=safe_url(target.get("url", "")), frame_url=safe_url(frame.get("url", "")),
             events=page.evaluate("window.__offlineDiagnosticEvents || []"))
        return native

    try:
        emit("start", diagnostic_only=True, width=320, height=560, scale=100,
             playwright_version=version("playwright"))
        with sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch(headless=True)
                emit("browser", browser_version=browser.version)
                context = browser.new_context(viewport={"width": 320, "height": 560}, service_workers="block")
                context.set_offline(True)
                writes = []
                context.route("**/*", _route(writes, offline_static_only=True))
                page = context.new_page()
                page.set_default_timeout(15_000)
                page.add_init_script("""(() => {
                  window.__offlineDiagnosticEvents = [];
                  for (const type of ['online', 'offline']) addEventListener(type, () => {
                    window.__offlineDiagnosticEvents.push({type, online:navigator.onLine, elapsed_ms:performance.now()});
                  });
                })();""")
                # Passive callbacks never call back into synchronous browser APIs.
                page.on("framenavigated", lambda frame: emit("frame-navigation", url=safe_url(frame.url)))
                page.on("close", lambda _page: emit("page-close"))
                session = context.new_cdp_session(page)
                session.on("close", lambda: emit("session-close", session="retained-page-session"))
                pre_state = _native_page_offline(session, page)
                emit("pre-navigation-bootstrap", **pre_state)
                before = snapshot("pre-navigation-bootstrap-after", session, page)
                assert before is False, "native pre-navigation offline prerequisite"
                snapshot("before-goto", session, page)
                response = page.goto(f"http://{HOST}/", wait_until="domcontentloaded", timeout=15_000)
                after = snapshot("after-goto", session, page)
                baseline = after is False
                emit("baseline", native_offline=baseline, qualification=False)
                state = _native_page_offline(session, page)
                emit("post-navigation-bootstrap", **state)
                rescued = snapshot("post-navigation-bootstrap-after", session, page)
                corrected = rescued is False
                emit("recovery", observed_after_goto=after, online=rescued,
                     baseline_native_offline=baseline, qualification=False)
                assert response is not None and response.status == 200
                assert response.body() == (ROOT / "app/static/index.html").read_bytes()
                assert not writes
                emit("static-bytes", exact=True, mutation_count=len(writes), qualification=False)
                assert rescued is False, "corrected native post-navigation offline prerequisite"
                emit("pass", corrected_native_offline=corrected, qualification=False)
                # Final destructive probe only: all acceptance observations are done.
                retained = snapshot("before-final-detach", session, page)
                session.detach()
                session = None
                detached = page.evaluate("navigator.onLine")
                emit("after-final-detach", online=detached, retained_online=retained,
                     same_page=True, qualification=False)
            finally:
                import sys
                primary = sys.exc_info()[1]
                cleanup_failure = None
                try:
                    if context is not None:
                        context.close()
                except Exception as cleanup:
                    cleanup_failure = cleanup
                    print(json.dumps({'phase': 'cleanup-failure', 'owner': 'context',
                                      'error_type': type(cleanup).__name__}), file=sys.stderr, flush=True)
                    records.append({'phase': 'cleanup-failure', 'owner': 'context', 'error_type': type(cleanup).__name__})
                finally:
                    try:
                        if browser is not None:
                            browser.close()
                    except Exception as cleanup:
                        if cleanup_failure is None:
                            cleanup_failure = cleanup
                        print(json.dumps({'phase': 'cleanup-failure', 'owner': 'browser',
                                          'error_type': type(cleanup).__name__}), file=sys.stderr, flush=True)
                        records.append({'phase': 'cleanup-failure', 'owner': 'browser', 'error_type': type(cleanup).__name__})
                if primary is None and cleanup_failure is not None:
                    raise cleanup_failure
    except Exception as exc:
        # Do not serialize browser exception text: it can contain URLs or inputs.
        try:
            emit("failure", error_type=type(exc).__name__, baseline_native_offline=baseline)
        except Exception as cleanup:
            print(json.dumps({'phase': 'cleanup-failure', 'owner': 'failure-receipt',
                              'error_type': type(cleanup).__name__}), file=sys.stderr, flush=True)
        raise SystemExit(1) from None
    finally:
        import sys
        primary = sys.exc_info()[1]
        try:
            emit("final", diagnostic_only=True, baseline_native_offline=baseline, corrected_native_offline=corrected, qualification=False)
            print(json.dumps({"diagnostic_only": True, "records": records}), flush=True)
        except Exception as cleanup:
            print(json.dumps({'phase': 'cleanup-failure', 'owner': 'final-receipt',
                              'error_type': type(cleanup).__name__}), file=sys.stderr, flush=True)
            if primary is None:
                raise


def main() -> None:
    variants = [
        ({"width": 320, "height": 720}, "dark", "200%"),
        ({"width": 1024, "height": 900}, "light", "100%"),
    ]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        results = [_exercise(browser, viewport, theme, scale) for viewport, theme, scale in variants]
        browser.close()
    print(json.dumps({"scenarios": results, "count": len(results)}))


if __name__ == "__main__":
    import sys
    if len(sys.argv) == 3 and sys.argv[1] == '--diagnose-offline-navigation':
        diagnose_offline_navigation(Path(sys.argv[2]))
    elif len(sys.argv) == 3 and sys.argv[1] == '--offline-sheet-render':
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            results = offline_sheet_geometry(browser, Path(sys.argv[2]))
            browser.close()
        print(json.dumps({'synthetic_rendering_only': True, 'scenarios': results}))
    else:
        main()
