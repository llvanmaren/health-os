"""Synthetic mobile acceptance for v95 nutrient disclosure.

All traffic is intercepted from this worktree or synthetic read-only fixtures.
No live server, credentials, private health data, or mutation endpoint is used.
"""
from __future__ import annotations

import json
import mimetypes
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import Error, Page, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
HOST = "v95-nutrients.test"
PROVENANCE_PHRASES = ("coverage is", "was not provided", "completeness was verified")
KNOWN_ROW_PROSE = "is known for all"
CONTRAST_SCRIPT = """element => {
  const parse = value => {
    const values = value.match(/[\\d.]+/g).map(Number);
    return [values[0], values[1], values[2], values.length > 3 ? values[3] : 1];
  };
  const over = (front, back) => {
    const alpha = front[3] + back[3] * (1 - front[3]);
    return [0, 1, 2].map(i => (front[i] * front[3] + back[i] * back[3] * (1 - front[3])) / alpha).concat(alpha);
  };
  const layers = []; let node = element;
  while (node) { layers.push(parse(getComputedStyle(node).backgroundColor)); node = node.parentElement; }
  let background = [255, 255, 255, 1];
  for (const layer of layers.reverse()) background = over(layer, background);
  const foreground = over(parse(getComputedStyle(element).color), background);
  const luminance = rgb => {
    const c = rgb.slice(0, 3).map(v => v / 255).map(v => v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4);
    return .2126 * c[0] + .7152 * c[1] + .0722 * c[2];
  };
  const values = [luminance(foreground), luminance(background)].sort((a, b) => b - a);
  return (values[0] + .05) / (values[1] + .05);
}"""


def _route(writes: list[str]):
    def fulfill(route) -> None:
        parsed = urlparse(route.request.url)
        if parsed.hostname != HOST:
            route.abort()
            return
        if not parsed.path.startswith("/api/"):
            file = ROOT / ("app/static/index.html" if parsed.path == "/" else "app" + parsed.path)
            if file.is_file() and file.resolve().is_relative_to(ROOT / "app/static"):
                route.fulfill(body=file.read_bytes(), content_type=mimetypes.guess_type(file)[0] or "text/plain")
            else:
                route.fulfill(status=404, body="")
            return
        if route.request.method != "GET":
            writes.append(f"{route.request.method} {parsed.path}")
            route.fulfill(status=405, json={"detail": "Synthetic acceptance is read-only"})
            return
        fixtures = {
            "/api/auth/status": {"csrf_token": "synthetic", "user": {"username": "synthetic"}},
            "/api/status": {"today": "2026-09-13", "nutrition": None, "latest_weight": None, "latest_workout": None, "goals": {}, "trends": {"workouts_7d": {"count": 0}}},
            "/api/readiness/2026-09-13": {"entry": None},
            "/api/workout-templates": {"templates": []},
            "/api/exercises": {"exercises": []},
        }
        route.fulfill(status=200, body=json.dumps(fixtures.get(parsed.path, {})), content_type="application/json", headers={"Cache-Control": "no-store, private"})

    return fulfill


def _seed_cases(page: Page) -> None:
    page.evaluate("""() => {
      const keys = Object.keys(NUTRIENT_UI);
      const fact = (knownTotal, knownCount, unknownCount = 0, unverifiedCount = 0) => ({
        known_total: knownTotal, known_count: knownCount, unknown_count: unknownCount,
        unverified_count: unverifiedCount,
        value: knownCount > 0 && unknownCount === 0 && unverifiedCount === 0 ? knownTotal : null,
      });
      const all = value => Object.fromEntries(keys.map((key, index) => [key, fact(value + index, 2)]));
      const sparse = overrides => Object.fromEntries(keys.map(key => [key, overrides[key] || fact(null, 0, 1)]));
      const base = {calories: 120, protein_g: 6, carbs_g: 18, fat_g: 3, fiber_g: 0, sugar_g: 0, saturated_fat_g: 0, sodium_mg: 8};
      const cases = {
        complete: {...base, nutrient_knowledge: all(10)},
        mixed: {...base, nutrient_knowledge: sparse({calories: fact(120, 1, 1), protein_g: fact(6, 2), sugar_g: fact(0, 2)})},
        unknown: {nutrient_knowledge: sparse({})},
        unverified: {...base, nutrient_knowledge: sparse({calories: fact(null, 0, 0, 1), protein_g: fact(null, 0, 0, 1)})},
        legacy: {...base},
      };
      window.__v95 = {keys, cases, longName: '超長い多言語食品名Énergieübersicht' + 'X'.repeat(96)};
      document.querySelector('#nutrition-panel').classList.remove('hidden');
      document.querySelector('#food-finder-modal').classList.remove('hidden');
      document.querySelector('#food-review-modal').classList.remove('hidden');
      document.querySelector('#meal-draft-panel').classList.remove('hidden');
    }""")


def _assert_no_inline_provenance(text: str) -> None:
    lowered = text.lower()
    for phrase in PROVENANCE_PHRASES:
        assert phrase not in lowered, (phrase, text)


def _assert_contained(page: Page, selector: str) -> None:
    result = page.locator(selector).evaluate("""root => {
      const visible = element => {
        const style = getComputedStyle(element);
        return style.display !== 'none' && style.visibility !== 'hidden' && element.getClientRects().length;
      };
      const rootRect = root.getBoundingClientRect();
      const escaped = [...root.querySelectorAll('*')].filter(visible).filter(element => {
        const rect = element.getBoundingClientRect();
        return rect.left < rootRect.left - 1 || rect.right > rootRect.right + 1;
      }).map(element => ({tag: element.tagName, className: element.className, text: (element.textContent || '').slice(0, 40), rect: element.getBoundingClientRect().toJSON()}));
      return {client: root.clientWidth, scroll: root.scrollWidth, escaped};
    }""")
    assert result["scroll"] <= result["client"] + 1, (selector, result)
    assert not result["escaped"], (selector, result["escaped"])


def _render_case(page: Page, case_name: str) -> None:
    page.evaluate("""caseName => {
      const record = window.__v95.cases[caseName];
      const entry = {...record, id: 91, food_name: window.__v95.longName, serving: '1 très grande portion 多言語', notes: 'Synthetic note ' + 'N'.repeat(72)};
      const group = {...record, entries: [entry], totals: record};
      renderTodayStatus({today: '2026-09-13', nutrition: record, latest_weight: null, latest_workout: null, goals: {calorie_target: 2000, protein_target_g: 120, workouts_per_week: 3}, trends: {workouts_7d: {count: 0}}});
      renderNutritionDashboard({nutrition: record, goals: {calorie_target: 2000, protein_target_g: 120}});
      renderNutritionDiary({...record, date: '2026-09-13', totals: record, meals: {Breakfast: group}});
      renderCatalogAdd({...record, entries: [entry], totals: record});
      mealDraft.items = [{food: {id: 91, name: window.__v95.longName, source: 'user'}, quantity: 1, unit: 'serving', notes: entry.notes}];
      renderMealDraftItems([entry]);
      document.querySelector('#meal-draft-totals').innerHTML = `<strong>Meal total</strong>${compactNutrientMarkup(record, ['calories', 'protein_g'], {statusKeys: window.__v95.keys})}${nutrientDisclosureMarkup(record, window.__v95.keys, 'Meal total nutrient details')}`;
    }""", case_name)


def _assert_case(page: Page, case_name: str) -> None:
    meal = page.locator('#nutrition-diary .meal-group[data-meal-key="Breakfast"]')
    assert not meal.evaluate("el => el.open")
    meal.locator(":scope > summary").focus()
    page.keyboard.press("Enter")
    assert meal.evaluate("el => el.open")
    compact_roots = (
        "#today-food-status", "#nutrition-dashboard .today-energy",
        '#nutrition-diary .meal-group[data-meal-key="Breakfast"] > summary', ".food-entry-content", "#review-totals",
        ".meal-draft-content", "#meal-draft-totals",
    )
    for selector in compact_roots:
        locator = page.locator(selector)
        assert locator.is_visible(), (case_name, selector)
        _assert_no_inline_provenance(locator.inner_text())

    today = page.locator("#today-log-food")
    assert today.locator("details").count() == 0
    assert today.locator(".nutrient-label").all_inner_texts() == ["Calories", "Protein"]
    assert today.locator(".nutrient-value").count() == 2
    # S9: complete days keep a single status line; incomplete coverage stays explicit.
    expected_coverage = "" if case_name == "complete" else (
        "Nutrient data coverage: 1 of 2 recorded nutrients known" if case_name == "mixed"
        else "Nutrient data coverage: 0 of 2 recorded nutrients known"
    )
    assert page.locator("#today-food-detail").text_content() == expected_coverage

    dashboard = page.locator("#nutrition-dashboard")
    # Design sprint slice 2 (S34): no uppercase labels -- the Ledger eyebrow
    # is sentence case now, so what the eye reads and what assistive tech
    # reads are the same word. Both halves are still asserted.
    # S39: the Nutrition summary is the one Today shows -- the number, then
    # "of 2,000 kcal"; Protein, Carbs and Fat labels in sentence case.
    target = dashboard.locator(".today-kcal-target")
    assert target.text_content().strip() == "of 2,000 kcal"
    assert target.inner_text() == "of 2,000 kcal"
    assert dashboard.locator(".today-macro-bars .today-macro-label").all_inner_texts() == ["Protein", "Carbs", "Fat"]
    # S8b: calories and protein each carry a goal bar only when that nutrient is known.
    protein_bar = 1 if case_name in {"complete", "mixed"} else 0
    assert dashboard.locator('[role="progressbar"]').count() == (1 if case_name == "complete" else 0) + protein_bar
    protein = dashboard.locator(".today-macro-bars > .today-macro").first
    assert protein.locator(".today-macro-target").inner_text() == "of 120"
    expected_protein = {
        "complete": "11", "mixed": "6", "unknown": "—",
        "unverified": "Recorded 6 g · completeness unverified",
        "legacy": "Recorded 6 g · completeness unverified",
    }
    assert protein.locator("strong").inner_text() == expected_protein[case_name]
    if case_name == "unknown":
        # The dash is what the eye reads; the sentence is what a screen reader
        # and a hover still get.
        assert protein.locator("strong").get_attribute("aria-label") == "Unknown protein"
        assert protein.locator("strong").get_attribute("title") == "Unknown protein"
    assert protein.locator('[role="progressbar"]').count() == protein_bar
    assert dashboard.locator('.today-macro-bars > .today-macro:not(:first-child) [role="progressbar"]').count() == 0
    primary = dashboard.locator(".today-ring-copy > strong").inner_text()
    expected_primary = {
        "complete": "10", "mixed": "120 kcal known · incomplete",
        "unknown": "—",
        "unverified": "Recorded 120 kcal · completeness unverified",
        "legacy": "Recorded 120 kcal · completeness unverified",
    }
    assert primary == expected_primary[case_name], (case_name, primary)
    if case_name == "unknown":
        assert primary != "0 kcal"
        assert dashboard.locator(".today-ring-copy > strong").get_attribute("aria-label") == "Unknown calories"
        assert dashboard.locator(".nutrition-uncertainty").count() == 1
    if case_name == "mixed":
        assert "120 / 2000" not in dashboard.locator(".today-energy").inner_text()
        assert dashboard.locator(".today-energy [role=progressbar]").count() == 0
    diary_details = dashboard.locator(".nutrition-day-details")
    assert diary_details.count() == 1 and not diary_details.evaluate("element => element.open")
    diary_details.locator("summary").focus()
    page.keyboard.press("Enter")
    assert diary_details.evaluate("element => element.open")
    open_text = diary_details.inner_text()
    assert diary_details.locator(".nutrient-label").all_inner_texts() == [
        "Calories", "Protein", "Carbs", "Fat", "Fiber", "Sugar", "Saturated fat", "Sodium"
    ]
    assert diary_details.locator(".daily-summary-source").inner_text() == "Daily summary · manual record"
    scope = diary_details.locator(".nutrient-coverage-scope")
    assert scope.count() == 1 and scope.get_attribute("role") == "note"
    assert scope.inner_text() == "Coverage describes recorded nutrient data, not whether every meal was logged or a goal was met."
    values = diary_details.locator(".nutrient-value").all_inner_texts()
    assert len(values) == 8
    expected_sodium = "17 mg" if case_name == "complete" else (
        "Recorded 8 mg · completeness unverified" if case_name == "legacy" else "—"
    )
    assert values[7] == expected_sodium, (case_name, values)
    if case_name == "complete":
        assert values == ["10 kcal", "11 g", "12 g", "13 g", "14 g", "15 g sugar", "16 g", "17 mg"]
    if case_name == "mixed":
        assert values == ["120 kcal known · incomplete", "6 g", "—", "—", "—", "0 g sugar", "—", "—"]
        assert diary_details.locator('.nutrient-value[title="Unknown sodium"]').count() == 1
    expected_detail = {
        "complete": "10 kcal",
        "mixed": "Incomplete · 1 of 2 observations known",
        # A dashed row carries no coverage line of its own.
        "unknown": None,
        "unverified": "Completeness unverified",
        "legacy": "Completeness unverified",
    }[case_name]
    if expected_detail is None:
        assert diary_details.locator('.nutrient-value[title="Unknown carbs"]').inner_text() == "—"
        assert diary_details.locator("li small").count() == 0
    else:
        assert expected_detail in open_text
    assert KNOWN_ROW_PROSE not in open_text.lower()
    notes = diary_details.locator(".nutrient-coverage-note")
    assert notes.count() == (0 if case_name == "complete" else 1)
    if notes.count():
        assert notes.get_attribute("role") == "note"
        assert notes.inner_text() == "Coverage counts refer to recorded observations. Missing values are unknown, not zero."

    action_box = page.locator(".food-entry > .mini-actions").bounding_box()
    content_box = page.locator(".food-entry-content").bounding_box()
    assert action_box and content_box
    # S38 (declared): "…" moved up onto the food's name line instead of a row
    # of its own under the numbers. The guard is the same: it never sits on
    # the food's text (name and serving keep a gutter for it, the numbers run
    # under it).
    covered = page.locator(".food-entry").first.evaluate(
        """row => {
          const toggle = row.querySelector('.entry-actions-toggle').getBoundingClientRect();
          const hits = [];
          for (const el of row.querySelectorAll('.food-entry-content > strong, .food-entry-content > .food-serving, .food-entry-content .nutrient-compact')) {
            const b = el.getBoundingClientRect();
            const textRight = b.right - parseFloat(getComputedStyle(el).paddingRight);
            const across = toggle.left < textRight - 1 && toggle.right > b.left + 1;
            const down = toggle.top < b.bottom - 1 && toggle.bottom > b.top + 1;
            if (across && down) hits.push(el.className || el.tagName);
          }
          return hits;
        }"""
    )
    assert not covered, covered
    # S26/B19: the row shows one overflow toggle; the three actions it reveals
    # keep the same 44 px floor once it is open.
    toggle = page.locator(".food-entry > .mini-actions > .entry-actions-toggle").first
    assert toggle.get_attribute("aria-expanded") == "false"
    box = toggle.bounding_box()
    assert box and box["height"] >= 44 and box["width"] >= 44, box
    # The review sheet this case also renders sits over the diary, so activate
    # the row's toggle directly rather than through a pointer hit test.
    toggle.dispatch_event("click")
    assert toggle.get_attribute("aria-expanded") == "true"
    revealed = page.locator(
        ".food-entry > .mini-actions > .entry-actions-menu button"
    ).all()
    assert len(revealed) == 3
    for button in revealed:
        box = button.bounding_box()
        assert box and box["height"] >= 44
    toggle.dispatch_event("click")
    assert toggle.get_attribute("aria-expanded") == "false"
    for button in page.locator(".food-entry > .mini-actions button").all():
        if button.is_visible():
            box = button.bounding_box()
            assert box and box["height"] >= 44

    for selector in ("html", "body", "#food-review-modal .food-sheet", "#meal-draft-panel", "#meal-draft-items"):
        _assert_contained(page, selector)
    # Item provenance is now inside the item's single Edit disclosure.
    for summary in page.locator(".s6-item-options > summary").all():
        summary.focus()
        page.keyboard.press("Enter")
        assert summary.locator("..").evaluate("element => element.open")
    for details in page.locator(".nutrient-details").all():
        if not details.evaluate("element => element.open"):
            details.locator(":scope > summary").focus()
            page.keyboard.press("Enter")
            assert details.evaluate("element => element.open")
    page.locator("#nutrition-day-picker > summary").focus()
    page.keyboard.press("Enter")
    page.locator("#nutrition-date").focus()
    assert page.locator("#nutrition-date").evaluate("el => el === document.activeElement")
    page.locator("#nutrition-day-picker > summary").focus()
    page.keyboard.press("Enter")
    page.locator("#review-unit").focus()
    for selector in ("html", "body", "#food-review-modal .food-sheet", "#meal-draft-panel", "#meal-draft-items"):
        _assert_contained(page, selector)
    # Close the persistent native disclosures between independent fixture cases.
    for details in (diary_details, meal):
        details.locator(":scope > summary").focus()
        page.keyboard.press("Enter")
        assert not details.evaluate("element => element.open")


def _assert_mobile_grid(page: Page) -> None:
    dashboard = page.locator("#nutrition-dashboard")
    # S39: the shared summary's macro row is Today's 1.25fr / 1fr / 1fr track.
    first = dashboard.locator(".today-energy").bounding_box()
    details = dashboard.locator(".nutrition-day-details").bounding_box()
    boxes = [box.bounding_box() for box in dashboard.locator(".today-macro-bars > .today-macro").all()]
    assert first and details and len(boxes) == 3 and all(boxes), boxes
    assert abs(details["width"] - first["width"]) <= 1, (first, details)
    for box in boxes:
        assert abs(box["y"] - boxes[0]["y"]) <= 1, boxes
        assert box["x"] >= first["x"] - 1 and box["x"] + box["width"] <= first["x"] + first["width"] + 1, boxes
    assert boxes[0]["width"] >= boxes[1]["width"] - 1 and abs(boxes[1]["width"] - boxes[2]["width"]) <= 1, boxes
    for left, right in zip(boxes, boxes[1:]):
        assert left["x"] + left["width"] <= right["x"] + 1, boxes
    for label in dashboard.locator(".today-kcal-target, .today-macro-label, .nutrient-label").all():
        assert label.evaluate("element => getComputedStyle(element).wordBreak !== 'break-all'")


def _measure_known_detail_distillation(page: Page) -> dict[str, float]:
    _render_case(page, "complete")
    details = page.locator("#nutrition-dashboard .nutrition-day-details")
    details.locator(":scope > summary").focus()
    page.keyboard.press("Enter")
    assert details.evaluate("element => element.open")
    distilled_height = details.evaluate("element => element.getBoundingClientRect().height")
    baseline_height = details.evaluate("""element => {
      const clone = element.cloneNode(true);
      clone.open = true;
      clone.style.position = 'absolute';
      clone.style.visibility = 'hidden';
      clone.style.width = `${element.getBoundingClientRect().width}px`;
      clone.querySelectorAll('li').forEach((row, index) => {
        const status = document.createElement('small');
        status.textContent = `${row.querySelector('.nutrient-label').textContent} is known for all 2 recorded observations.`;
        row.append(status);
      });
      document.body.append(clone);
      const height = clone.getBoundingClientRect().height;
      clone.remove();
      return height;
    }""")
    assert baseline_height - distilled_height >= 120, (distilled_height, baseline_height)
    assert distilled_height / baseline_height <= 0.72, (distilled_height, baseline_height)
    return {"distilled_height": distilled_height, "screenshot_pattern_height": baseline_height}


def _exercise(browser, engine: str, width: int, theme: str) -> dict[str, object]:
    writes: list[str] = []
    context = browser.new_context(viewport={"width": width, "height": 844}, color_scheme=theme, is_mobile=True, has_touch=True, service_workers="block")
    context.route("**/*", _route(writes))
    page = context.new_page()
    page.set_default_timeout(10_000)
    page.goto(f"http://{HOST}/", wait_until="domcontentloaded")
    page.locator("#app-card:not(.hidden)").wait_for()
    page.locator("#app-hydration-status").wait_for(state="hidden")
    _seed_cases(page)
    for case_name in ("complete", "mixed", "unknown", "unverified", "legacy"):
        _render_case(page, case_name)
        _assert_case(page, case_name)
    _assert_mobile_grid(page)
    density = _measure_known_detail_distillation(page)
    _render_case(page, "mixed")
    for selector in (".nutrient-label", ".nutrient-value", ".nutrient-status", ".nutrient-details summary",
                     ".nutrient-coverage-note", ".daily-nutrient-coverage"):
        for locator in page.locator(selector).all()[:6]:
            ratio = locator.evaluate(CONTRAST_SCRIPT)
            assert ratio >= 4.5, (engine, width, theme, selector, locator.inner_text(), ratio)
    assert writes == [], writes
    context.close()
    return {"engine": engine, "width": width, "theme": theme, "passed": True, **density}


def main() -> None:
    results: list[dict[str, object]] = []
    with sync_playwright() as playwright:
        engines = []
        for name, browser_type in (("chromium", playwright.chromium), ("webkit", playwright.webkit)):
            try:
                engines.append((name, browser_type.launch(headless=True, timeout=10_000)))
            except Error as error:
                if name != "webkit":
                    raise RuntimeError(f"Playwright {name} is required for the v95 mobile gate but is unavailable: {error}") from error
                print(f"BLOCKED webkit: {error}")
        try:
            for engine, browser in engines:
                for width in (320, 390, 430):
                    for theme in ("light", "dark"):
                        results.append(_exercise(browser, engine, width, theme))
        finally:
            for _, browser in engines:
                browser.close()
    print(json.dumps({"scenarios": results, "count": len(results)}))


if __name__ == "__main__":
    main()
