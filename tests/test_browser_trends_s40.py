"""S40 Trends and charts (design spec 1.8, 2.5, 2.12, 3.5): synthetic data only.

The weigh-in explorer runs on real API reads (the shared weight_page fixture:
twelve weigh-ins, 80.0 -> 81.1 kg); the weekly review uses the synthetic
payload of test_browser_cut_review.
"""
import pytest
from playwright.sync_api import expect

from test_browser_weight_explorer import weight_server, weight_page  # noqa: F401
from test_browser_nutrition_desktop_composition import evidence_dir, fullpage, lane  # noqa: F401
from test_browser_cut_review import _chart_payload
from tests.browser_bounds import bounded

TOKEN = "name => getComputedStyle(document.documentElement).getPropertyValue(name).trim()"


def _rgb(page, token):
    """A token's computed colour, as the browser serialises a used value."""
    return page.evaluate("""name => { const probe = document.createElement('span');
        probe.style.color = `var(${name})`; document.body.append(probe);
        const value = getComputedStyle(probe).color; probe.remove(); return value; }""", token)


@pytest.mark.parametrize("width,height", [(390, 200), (1440, 280)])
def test_the_weight_chart_is_one_ink_series_with_right_labels(weight_page, width, height):  # noqa: F811
    page, _ = weight_page
    page.set_viewport_size({"width": width, "height": 844 if width == 390 else 900})
    page.wait_for_selector('#weight-explorer[data-state="ready"]')
    page.wait_for_timeout(150)
    chart = page.evaluate("""() => {
        const svg = document.querySelector('#weight-explorer-plot svg');
        const line = svg.querySelector('.weight-measured-line');
        const hits = [...svg.querySelectorAll('.weight-point-hit')];
        const labels = [...svg.querySelectorAll('text')];
        const grid = [...svg.querySelectorAll('.weight-grid')];
        const css = getComputedStyle(line);
        return {height: svg.getBoundingClientRect().height,
            stroke: css.stroke, width: css.strokeWidth, fill: css.fill,
            areas: svg.querySelectorAll('polygon, linearGradient').length,
            vertical: grid.filter(l => l.getAttribute('x1') === l.getAttribute('x2')).length,
            hairlines: grid.length,
            labelsRight: Math.min(...labels.map(t => t.getBoundingClientRect().left))
                >= Math.max(...hits.map(c => +c.getAttribute('cx'))) + svg.getBoundingClientRect().left,
            labelText: labels.map(t => t.textContent),
            hitFill: getComputedStyle(hits[0]).fill};
    }""")
    assert chart["height"] == pytest.approx(height, abs=0.5), chart
    assert chart["stroke"] == _rgb(page, "--ink"), chart
    assert chart["width"] == "1.75px" and chart["fill"] == "none", chart
    assert chart["areas"] == 0, chart
    assert chart["vertical"] == 0 and 3 <= chart["hairlines"] <= 6, chart
    assert chart["labelsRight"], chart
    assert all(text.count(".") == 1 and len(text.split(".")[1]) == 1 for text in chart["labelText"]), chart
    assert chart["hitFill"] in ("transparent", "rgba(0, 0, 0, 0)"), chart
    # The value and one plain sentence above the chart; the count on the window line.
    expect(page.locator("#weight-explorer-value")).to_have_text("81.1kg")
    assert page.evaluate("() => getComputedStyle(document.querySelector('#weight-explorer-value')).fontSize") == page.evaluate(TOKEN, "--fs-h2")
    assert page.locator("#weight-explorer-summary").inner_text().startswith("Up 1")
    assert "(" not in page.locator("#weight-explorer-summary").inner_text()
    assert "11 weigh-ins" in page.locator("#weight-explorer-window").inner_text()
    # First, middle and last dates; the last is the latest, in ink at 600.
    dates = page.locator("#weight-explorer .weight-date-labels span")
    expect(dates).to_have_count(3)
    latest = dates.last
    expect(latest).to_have_class("is-latest")
    assert latest.evaluate("el => getComputedStyle(el).color") == _rgb(page, "--ink")
    assert latest.evaluate("el => getComputedStyle(el).fontWeight") == "600"
    # The latest weigh-in is the one emphasised dot: r=5 with a 2px surface ring.
    marker = page.locator("#weight-explorer .weight-point-marker.is-latest")
    expect(marker).to_have_count(1)
    assert marker.get_attribute("rx") == "5"
    assert marker.evaluate("el => getComputedStyle(el).strokeWidth") == "2px"
    assert marker.evaluate("el => getComputedStyle(el).stroke") == _rgb(page, "--surface")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_a_selected_point_gets_a_hairline_and_a_value_chip(weight_page):  # noqa: F811
    page, _ = weight_page
    page.wait_for_selector('#weight-explorer[data-state="ready"]')
    rule = page.locator("#weight-explorer .weight-selection-rule")
    assert rule.get_attribute("visibility") == "hidden"
    expect(page.locator("#weight-explorer .weight-selection-chip")).to_have_count(0)
    page.locator("#weight-explorer-list button").nth(3).click()
    assert rule.get_attribute("visibility") == "visible"
    chip = page.locator("#weight-explorer .weight-selection-chip")
    expect(chip).to_have_count(1)
    selected = page.locator("#weight-explorer .weight-point-hit.selected")
    value = selected.get_attribute("aria-label").split(": ")[1]
    expect(chip.locator("text")).to_have_text(value)
    geometry = page.evaluate("""() => {
        const svg = document.querySelector('#weight-explorer-plot svg').getBoundingClientRect();
        const chip = document.querySelector('.weight-selection-chip rect').getBoundingClientRect();
        const point = document.querySelector('.weight-point-hit.selected');
        const rule = document.querySelector('.weight-selection-rule');
        const labels = Math.min(...[...document.querySelectorAll('#weight-explorer-plot svg text')]
            .filter(t => !t.closest('.weight-selection-chip')).map(t => t.getBoundingClientRect().left));
        return {inside: chip.left >= svg.left - .5 && chip.right <= labels && chip.top >= svg.top - .5
                    && chip.bottom <= svg.bottom + .5,
                above: chip.bottom <= +point.getAttribute('cy') + svg.top,
                ruleX: +rule.getAttribute('x1'), pointX: +point.getAttribute('cx'),
                stroke: getComputedStyle(rule).stroke};
    }""")
    assert geometry["inside"], geometry
    assert geometry["ruleX"] == geometry["pointX"], geometry
    assert geometry["stroke"] == _rgb(page, "--border-strong"), geometry
    assert page.locator("#weight-explorer .weight-point-marker.selected").get_attribute("rx") == "5"


def test_periods_are_one_segmented_control_inside_the_chart_group(weight_page):  # noqa: F811
    page, _ = weight_page
    page.wait_for_selector('#weight-explorer[data-state="ready"]')
    ranges = page.locator("#weight-explorer .trends-chart > .weight-ranges")
    expect(ranges).to_have_count(1)
    assert ranges.evaluate("el => getComputedStyle(el).backgroundColor") == page.evaluate(
        """() => { const p = document.createElement('span'); p.style.background = 'var(--surface-3)';
            document.body.append(p); const v = getComputedStyle(p).backgroundColor; p.remove(); return v; }""")
    selected = page.locator('[data-weight-days="90"]')
    assert selected.evaluate("el => getComputedStyle(el).fontWeight") == "600"
    assert selected.evaluate("el => getComputedStyle(el).color") == _rgb(page, "--ink")
    for days in ("30", "180", "365", "90"):
        page.click(f'[data-weight-days="{days}"]')
        page.wait_for_selector('#weight-explorer[data-state="ready"]')
        assert page.get_attribute(f'[data-weight-days="{days}"]', "aria-pressed") == "true"
        dense = page.locator("#weight-explorer-plot svg").evaluate("s => s.classList.contains('is-dense')")
        # 1M shows the 2px dots; 3M and longer hide them once there are more
        # than a dozen weigh-ins (this fixture has eleven or twelve).
        assert dense is False


def test_loading_is_a_skeleton_not_a_sentence(weight_page):  # noqa: F811
    page, _ = weight_page
    page.wait_for_selector('#weight-explorer[data-state="ready"]')
    held = []
    page.route("**/api/weights?**", lambda route: held.append(route))
    page.click('[data-weight-days="30"]')
    page.wait_for_selector('#weight-explorer[data-state="loading"]')
    style = page.evaluate("""() => ({
        summary: getComputedStyle(document.querySelector('#weight-explorer-summary')).color,
        plot: document.querySelector('#weight-explorer-plot').getBoundingClientRect().height,
        bar: getComputedStyle(document.querySelector('#weight-explorer-value'), '::before').backgroundColor})""")
    assert style["summary"] in ("transparent", "rgba(0, 0, 0, 0)"), style
    assert style["plot"] >= 200, style
    assert style["bar"] == page.evaluate(
        """() => { const p = document.createElement('span'); p.style.background = 'var(--surface-2)';
            document.body.append(p); const v = getComputedStyle(p).backgroundColor; p.remove(); return v; }""")
    page.unroute("**/api/weights?**")
    for route in held:
        try:
            route.abort()
        except Exception:
            pass  # A superseded read may already be settled.
    page.route("**/api/weights?**", lambda route: route.abort())
    page.click('[data-weight-days="180"]')
    page.wait_for_selector('#weight-explorer[data-state="error"]')
    expect(page.locator("#weight-explorer-retry")).to_have_text("Retry")
    expect(page.locator("#weight-explorer-retry")).to_be_visible()
    page.unroute("**/api/weights?**")


@pytest.mark.parametrize("width", [390, 1440])
def test_the_weekly_review_reads_as_spec(fullpage, width):  # noqa: F811
    page, client, _calls, errors = fullpage
    page.set_viewport_size({"width": width, "height": 844 if width == 390 else 900})
    payload = _chart_payload(client)
    page.route("**/api/coaching/weekly-review?*", lambda route: route.fulfill(json=payload))
    page.click('[data-target="trends-panel"]')
    page.evaluate(bounded("() => loadWeeklyReview()"))
    headline = page.locator(".cut-review-headline")
    expect(headline).to_be_visible()
    assert headline.evaluate("el => getComputedStyle(el).fontSize") == page.evaluate(TOKEN, "--fs-h2")
    # "How this is worked out" is a row of at least 44px with a CSS chevron.
    summary = page.locator("#cut-review-card .cut-explainer > summary").first
    assert summary.bounding_box()["height"] >= 44
    chevron = summary.evaluate("el => { const s = getComputedStyle(el, '::after'); return [s.content, s.borderRightStyle, s.width]; }")
    assert chevron == ['""', "solid", "8px"], chevron
    # The weigh-ins are the ink line; the average is the thinner ink-3 line.
    line = page.locator(".cut-review-chart-line")
    expect(line).to_have_count(1)
    assert line.evaluate("el => getComputedStyle(el).stroke") == _rgb(page, "--ink")
    trend = page.locator(".cut-review-chart-trend")
    assert trend.evaluate("el => getComputedStyle(el).stroke") == _rgb(page, "--ink-3")
    assert trend.evaluate("el => getComputedStyle(el).strokeWidth") == "1.25px"
    # The band names itself inside the chart; Y labels sit right of the plot.
    expect(page.locator(".cut-review-chart-week-label")).to_have_text("Reviewed week")
    geometry = page.evaluate("""() => {
        const area = document.querySelector('.cut-review-plot-area').getBoundingClientRect();
        const band = document.querySelector('.cut-review-chart-week').getBoundingClientRect();
        const label = document.querySelector('.cut-review-chart-week-label').getBoundingClientRect();
        const ys = [...document.querySelectorAll('.cut-review-chart-y > span')].map(s => s.getBoundingClientRect());
        const dot = document.querySelector('.cut-review-chart-latest').getBoundingClientRect();
        return {labelInBand: label.bottom <= band.bottom + .5 && label.right <= band.right + .5 && label.top >= band.top,
            yRight: ys.every(r => r.left >= area.right), ys: ys.length, plot: area.height,
            round: Math.abs(dot.width - dot.height) < .01 && Math.abs(dot.width - 10) < .01};
    }""")
    assert geometry["labelInBand"] and geometry["yRight"] and geometry["round"], geometry
    assert 3 <= geometry["ys"] <= 6 and geometry["plot"] == pytest.approx(200, abs=.01), geometry
    xs = page.locator(".cut-review-chart-x span")
    expect(xs).to_have_count(3)
    assert xs.last.evaluate("el => getComputedStyle(el).color") == _rgb(page, "--ink")
    # Adherence dots are 10px: green with a check at goal, a ring when nothing was logged.
    marks = page.locator(".cut-review-day-mark")
    expect(marks).to_have_count(7)
    for i in range(7):
        box = marks.nth(i).bounding_box()
        assert box["width"] == pytest.approx(10, abs=.01) and box["height"] == pytest.approx(10, abs=.01), box
    met = page.locator(".cut-review-days .is-goal-met .cut-review-day-mark").first
    assert met.evaluate("el => getComputedStyle(el).backgroundColor") == _rgb(page, "--success")
    expect(met.locator("svg path")).to_have_count(1)
    none = page.locator(".cut-review-days .is-unlogged .cut-review-day-mark").first
    assert none.evaluate("el => getComputedStyle(el).backgroundColor") in ("transparent", "rgba(0, 0, 0, 0)")
    # Sparklines: 56 x 20, ink-3, 1.5px, no dot.
    spark = page.locator(".cut-review-spark").first
    box = spark.bounding_box()
    assert box["width"] == pytest.approx(56, abs=.01) and box["height"] == pytest.approx(20, abs=.01), box
    expect(spark.locator("circle")).to_have_count(0)
    stroke = spark.locator(".cut-review-spark-line").evaluate(
        "el => [getComputedStyle(el).stroke, getComputedStyle(el).strokeWidth]")
    assert stroke == [_rgb(page, "--ink-3"), "1.5px"], stroke
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors
