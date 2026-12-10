"""S51: Settings on the new look, plus a Light / Dark / System switch.

The shipped shell in a real Chromium, every ``/api/*`` call stubbed (no
server, no database, no real health data). The theme is a device preference:
``localStorage['personal-health-os-theme']`` holds ``light`` or ``dark``, and
its absence means System.
"""
from urllib.parse import urlparse

from playwright.sync_api import expect

from tests.test_browser_session_expiry_v70 import _route_api, browser, shell_server  # noqa: F401

PHONE = {"width": 430, "height": 932}
LIGHT_BG = "rgb(245, 245, 247)"
DARK_BG = "rgb(8, 8, 10)"
KEY = "personal-health-os-theme"


def _page(browser, shell_server, *, scheme="light", viewport=PHONE, init_script=None):
    phone = viewport["width"] < 1024
    page = browser.new_page(viewport=dict(viewport), color_scheme=scheme, has_touch=phone, is_mobile=phone)
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    if init_script:
        page.add_init_script(init_script)
    _route_api(page, {"expired": False})

    def contain(route, request):
        if urlparse(request.url).hostname not in ("127.0.0.1", "localhost"):
            route.abort()
        else:
            route.fallback()

    page.route("**/*", contain)
    page.goto(shell_server, wait_until="load")
    page.wait_for_selector("#app-card:not(.hidden)")
    return page, errors


def _bg(page):
    return page.evaluate("getComputedStyle(document.body).backgroundColor")


def _reload(page):
    page.reload(wait_until="load")
    page.wait_for_selector("#app-card:not(.hidden)")


def _theme_meta(page):
    return page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('meta[name="theme-color"]')]
        .map(m => [m.content, m.media]))""")


def test_theme_choice_overrides_the_system_both_ways_and_persists(browser, shell_server):
    # System Light, choose Dark.
    page, errors = _page(browser, shell_server, scheme="light")
    page.click("[data-target=settings-panel]")
    system = page.locator("[data-theme-choice=system]")
    expect(system).to_have_attribute("aria-pressed", "true")
    assert _bg(page) == LIGHT_BG
    page.click("[data-theme-choice=dark]")
    expect(page.locator("[data-theme-choice=dark]")).to_have_attribute("aria-pressed", "true")
    expect(system).to_have_attribute("aria-pressed", "false")
    assert _bg(page) == DARK_BG
    assert page.evaluate(f"localStorage.getItem('{KEY}')") == "dark"
    # The browser chrome follows the forced theme, not the system one.
    assert _theme_meta(page) == {"#f5f5f7": "not all", "#08080a": "all"}
    _reload(page)
    assert _bg(page) == DARK_BG
    page.click("[data-target=settings-panel]")
    expect(page.locator("[data-theme-choice=dark]")).to_have_attribute("aria-pressed", "true")
    # Back to System: the key is gone and the OS setting drives it again, live.
    page.click("[data-theme-choice=system]")
    assert page.evaluate(f"localStorage.getItem('{KEY}')") is None
    assert _bg(page) == LIGHT_BG
    assert _theme_meta(page) == {"#f5f5f7": "(prefers-color-scheme: light)", "#08080a": "(prefers-color-scheme: dark)"}
    page.emulate_media(color_scheme="dark")
    assert _bg(page) == DARK_BG
    assert not errors
    page.context.close()

    # System Dark, choose Light.
    page, errors = _page(browser, shell_server, scheme="dark")
    assert _bg(page) == DARK_BG
    page.click("[data-target=settings-panel]")
    page.click("[data-theme-choice=light]")
    assert _bg(page) == LIGHT_BG
    assert _theme_meta(page) == {"#f5f5f7": "all", "#08080a": "not all"}
    _reload(page)
    assert _bg(page) == LIGHT_BG
    assert page.evaluate("document.documentElement.dataset.theme") == "light"
    assert page.evaluate("getComputedStyle(document.documentElement).colorScheme") == "light"
    assert not errors
    page.context.close()


def test_a_forced_theme_is_in_place_before_the_body_is_parsed(browser, shell_server):
    # theme.js runs from <head>, after the stylesheets and before <body>: when
    # the body element is first inserted, the forced dark tokens already apply.
    probe = f"""
    (() => {{
      localStorage.setItem('{KEY}', 'dark');
      window.__s51 = null;
      const seen = new MutationObserver(() => {{
        if (!document.body || window.__s51) return;
        window.__s51 = {{
          theme: document.documentElement.getAttribute('data-theme'),
          bg: getComputedStyle(document.documentElement).getPropertyValue('--bg').trim(),
        }};
        seen.disconnect();
      }});
      seen.observe(document, {{ childList: true, subtree: true }});
    }})();
    """
    page, errors = _page(browser, shell_server, scheme="light", init_script=probe)
    assert page.evaluate("window.__s51") == {"theme": "dark", "bg": "#08080a"}
    # The script is the one blocking script, it sits after both stylesheets,
    # and every other script still defers.
    order = page.evaluate("""() => [...document.head.children]
        .filter(n => n.matches('link[rel=stylesheet], script')).map(n => n.outerHTML)""")
    assert "theme.js" in order[-1] and " defer" not in order[-1], order
    assert all("stylesheet" in tag for tag in order[:-1]), order
    assert not errors
    page.context.close()


def test_settings_children_use_the_chevron_header_not_an_underlined_link(browser, shell_server):
    page, errors = _page(browser, shell_server)
    page.click("[data-target=settings-panel]")
    assert page.locator(".settings-back").count() == 6
    for view in ("goals", "coaching", "myfoods", "account", "password", "checklist"):
        row = page.locator(f"[data-settings-open={view}]").first
        row.scroll_into_view_if_needed()
        row.click()
        child = page.locator(f"[data-settings-view={view}]")
        back = child.locator(".settings-back")
        title = child.locator(".settings-child-head h2")
        expect(title).to_be_focused()
        facts = back.evaluate("""b => { const r = b.getBoundingClientRect(), cs = getComputedStyle(b);
            return {deco: cs.textDecorationLine, text: b.innerText.trim(), svg: !!b.querySelector('svg.sheet-icon'),
                    label: b.getAttribute('aria-label'), w: r.width, h: r.height}; }""")
        assert facts == {"deco": "none", "text": "", "svg": True, "label": "Back to Settings",
                         "w": 44, "h": 44}, (view, facts)
        # The title sits centred in the header, like a sheet's.
        centre = page.evaluate("""v => { const h = document.querySelector(`[data-settings-view=${v}] .settings-child-head`);
            const t = h.querySelector('h2').getBoundingClientRect(), b = h.getBoundingClientRect();
            return [t.left + t.width / 2, b.left + b.width / 2]; }""", view)
        assert abs(centre[0] - centre[1]) <= 1, (view, centre)
        back.click()
        expect(row).to_be_focused()
    assert not errors
    page.context.close()


def test_settings_groups_rows_and_toggles_are_on_the_new_look(browser, shell_server):
    page, errors = _page(browser, shell_server)
    page.click("[data-target=settings-panel]")
    groups = page.evaluate("""() => [...document.querySelectorAll('#settings-panel .settings-group')].map(g => ({
        title: g.querySelector('h2').textContent.trim(),
        rows: [...g.querySelectorAll('.list-row-label strong, .workout-unit-row > span, .settings-rest-row > span')]
          .map(n => n.textContent.trim())}))""")
    assert [g["title"] for g in groups] == ["Goals", "Workout", "Nutrition", "Appearance", "Data & privacy"]
    workout = next(g for g in groups if g["title"] == "Workout")
    assert {"Workout weight unit", "Rest timer", "Sound at end of rest"} <= set(workout["rows"]), workout
    assert next(g for g in groups if g["title"] == "Appearance")["rows"] == ["Theme"]
    rows = page.evaluate("[...document.querySelectorAll('#settings-panel .settings-row')].map(r => r.getBoundingClientRect().height)")
    assert min(rows) >= 56 and rows.count(56) >= 4, rows
    toggles = page.evaluate("""() => [...document.querySelectorAll('#settings-panel .workout-unit-toggle')].map(t => {
        const on = t.querySelector('[aria-pressed=true]'), cs = getComputedStyle(on);
        const sizes = [...t.querySelectorAll('button')].map(b => b.getBoundingClientRect());
        return {id: t.id, track: getComputedStyle(t).backgroundColor, border: getComputedStyle(t).borderTopWidth,
                deco: cs.textDecorationLine, chip: cs.backgroundColor,
                small: sizes.filter(r => r.width < 44 || r.height < 44).length}; })""")
    assert [t["id"] for t in toggles] == ["workout-weight-units", "rest-default-choices", "rest-sound-choices", "theme-choices"]
    for toggle in toggles:
        assert toggle["deco"] == "none" and toggle["border"] == "0px" and toggle["small"] == 0, toggle
        assert toggle["track"] not in ("rgba(0, 0, 0, 0)", toggle["chip"]), toggle
    for width in (375, 320):
        page.set_viewport_size({"width": width, "height": 800})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
    assert not errors
    page.context.close()


def test_settings_is_centred_at_1920_with_the_other_tabs_width(browser, shell_server):
    page, errors = _page(browser, shell_server, viewport={"width": 1920, "height": 1080})
    today = page.evaluate("document.querySelector('#overview-panel').getBoundingClientRect().width")
    page.click("[data-target=settings-panel]")
    box = page.evaluate("""() => { const r = document.querySelector('#settings-panel').getBoundingClientRect();
        const nav = document.querySelector('#app-card > .tab-nav').getBoundingClientRect();
        return {left: r.left - nav.right, right: document.documentElement.clientWidth - r.right, width: r.width}; }""")
    assert abs(box["left"] - box["right"]) <= 2, box
    assert abs(box["width"] - today) <= 1, (box, today)
    page.locator("[data-settings-open=goals]").first.click()
    child = page.evaluate("""() => { const r = document.querySelector('[data-settings-view=goals]').getBoundingClientRect();
        const nav = document.querySelector('#app-card > .tab-nav').getBoundingClientRect();
        return [r.left - nav.right, document.documentElement.clientWidth - r.right]; }""")
    assert abs(child[0] - child[1]) <= 2, child
    assert not errors
    page.context.close()
