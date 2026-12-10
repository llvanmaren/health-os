"""Real-DOM coverage for forced session expiry (Task 5).

``tests/assets/session_expiry_teardown_check.mjs`` drives the shipped
``api()``/``expireSession()``/``showLogin()`` source, but against a hand-rolled
fake DOM whose ``classList`` is a ``Set``. That proves the *logic* calls the
right things in the right order; it cannot prove the *rendered* outcome, because
no stylesheet is ever evaluated — ``.hidden { display: none !important }`` simply
does not exist in that harness. Nothing there would catch a rule that failed to
conceal the panel, or a teardown that briefly showed both surfaces at once.

So this runs the real shell in Chromium with the real stylesheet and asserts
what the user would actually see:

* the private panel is concealed and the login surface appears;
* the useful, non-sensitive expiry message is on screen;
* the in-memory CSRF token is gone;
* local photo derivatives and vision session state are cleared;
* there is no flash — the swap lands in a single synchronous DOM batch, so no
  paint can ever show private content next to the login card.

Static assets are served from disk and every ``/api/*`` call is stubbed, so the
test is hermetic and deterministic: no server, no database, no real health data.
"""

from __future__ import annotations

import functools
import http.server
import json
import threading
from pathlib import Path

import pytest
from tests.browser_bounds import bounded

playwright_api = pytest.importorskip("playwright.sync_api")
sync_playwright = playwright_api.sync_playwright


ROOT = Path(__file__).resolve().parents[1]
STATIC_DIR = ROOT / "app" / "static"

AUTH_OK = {"ok": True, "user": {"username": "synthetic"}, "csrf_token": "synthetic-csrf-token"}
# Deliberately flat, synthetic, and nutritionally meaningless.
STATUS_OK: dict = {"date": "2026-09-02", "nutrition": {}, "body": {}, "workouts": []}


class _StaticHandler(http.server.SimpleHTTPRequestHandler):
    """Serves ``app/static`` with ``/`` mapped to the shell, like FastAPI does."""

    def translate_path(self, path: str) -> str:  # noqa: D102
        clean = path.split("?", 1)[0].split("#", 1)[0]
        if clean in ("/", "/index.html"):
            return str(STATIC_DIR / "index.html")
        if clean.startswith("/static/"):
            return str(STATIC_DIR / clean[len("/static/"):])
        return str(STATIC_DIR / clean.lstrip("/"))

    def log_message(self, *args: object) -> None:  # keep pytest output clean
        return


@pytest.fixture(scope="module")
def shell_server():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _StaticHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright:
        instance = playwright.chromium.launch()
        try:
            yield instance
        finally:
            instance.close()


def _route_api(page, state: dict) -> None:
    """Serve every private API from ``state``; flip ``state['expired']`` to 401."""

    def handler(route, request):
        path = request.url.split("://", 1)[1].split("/", 1)[1]
        if state["expired"]:
            route.fulfill(
                status=401,
                content_type="application/json",
                headers={"Cache-Control": "no-store, private"},
                body=json.dumps({"detail": "Authentication required"}),
            )
            return
        body = AUTH_OK if path.startswith("api/auth/status") else STATUS_OK
        route.fulfill(
            status=200,
            content_type="application/json",
            headers={"Cache-Control": "no-store, private"},
            body=json.dumps(body),
        )

    page.route("**/api/**", handler)


def _signed_in_page(browser, shell_server):
    page = browser.new_page(viewport={"width": 390, "height": 844})
    state = {"expired": False}
    _route_api(page, state)
    page.goto(shell_server, wait_until="load")
    page.wait_for_selector("#app-card:not(.hidden)", timeout=15000)
    return page, state


def _render_update_ready(
    browser, shell_server, color_scheme: str, dialog_id="readiness-sheet", width=390
):
    page = browser.new_page(
        viewport={"width": width, "height": 844}, color_scheme=color_scheme
    )
    state = {"expired": False}
    _route_api(page, state)
    page.goto(shell_server, wait_until="load")
    page.wait_for_selector("#app-card:not(.hidden)", timeout=15000)
    page.evaluate(
        """dialogId => {
            const dialog = document.querySelector(`#${dialogId}`);
            dialog.classList.remove('hidden');
            if (dialogId === 'food-finder-modal' || dialogId === 'food-review-modal') {
                setFoodCaptureActiveModal(dialog);
            }
            const first = dialog.querySelector('button:not([disabled]), select:not([disabled]), input:not([disabled]), textarea:not([disabled])');
            if (first) first.focus();
            pwaUpdate.hadControllerAtLoad = true;
            handleServiceWorkerUpdate();
        }""",
        dialog_id,
    )
    page.wait_for_selector("#update-ready:not(.hidden)", timeout=15000)
    return page


def _contrast_ratio(foreground: str, background: str) -> float:
    def luminance(rgb: str) -> float:
        rgb = rgb.replace("rgba(", "rgb(")
        channels = [
            int(value) / 255
            for value in rgb.removeprefix("rgb(").removesuffix(")").split(", ")[:3]
        ]
        linear = [
            value / 12.92
            if value <= 0.04045
            else ((value + 0.055) / 1.055) ** 2.4
            for value in channels
        ]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    light, dark = sorted(
        (luminance(foreground), luminance(background)), reverse=True
    )
    return (light + 0.05) / (dark + 0.05)


def test_forced_expiry_conceals_private_content_and_explains_itself(browser, shell_server):
    page, state = _signed_in_page(browser, shell_server)
    try:
        assert page.is_visible("#app-card"), "precondition: the private panel is on screen"
        assert not page.is_visible("#login-card")
        assert page.evaluate("csrfToken") == "synthetic-csrf-token"
        page.evaluate(
            """() => {
                editingBodyMetricId = 42;
                document.querySelector('#weight-kg').value = '81.2';
                document.querySelector('#body-notes').value = 'PRIVATE_DRAFT';
                document.querySelector('#calories').value = '2450';
                document.querySelector('#goal-notes').value = 'PRIVATE_GOAL';
                document.querySelector('#template-editor').value = 'PRIVATE TEMPLATE x3';
                document.querySelector('#exercise-picker-search').value = 'PRIVATE SEARCH';
                document.querySelector('#exercise-picker-modal').classList.remove('hidden');
                document.querySelector('#repeat-review-modal').classList.remove('hidden');
                exerciseLibrary = [{ name: 'PRIVATE EXERCISE' }];
                recipeIngredients = [{ food: { name: 'PRIVATE INGREDIENT' }, quantity: 1, unit: 'g' }];
                editingRecipeId = 73;
                activeRecipeLogId = 74;
                copyPreviewPlan = { source_date: 'PRIVATE' };
                repeatReview = { sourceId: 75, key: 'PRIVATE', submitting: false };
            }"""
        )

        # Record every DOM batch the teardown produces. A flash would show up as
        # an observed state in which private content and the login card are both
        # visible, or as private content surviving into a later batch.
        page.evaluate(
            """() => {
                window.__batches = [];
                const snapshot = () => ({
                    appVisible: !document.querySelector('#app-card').classList.contains('hidden'),
                    loginVisible: !document.querySelector('#login-card').classList.contains('hidden'),
                    signedIn: document.body.classList.contains('signed-in'),
                });
                new MutationObserver(() => window.__batches.push(snapshot()))
                    .observe(document.body, { attributes: true, subtree: true, attributeFilter: ['class'] });
            }"""
        )

        state["expired"] = True
        # Force one ordinary private read through the shared wrapper.
        page.evaluate(bounded("() => api('/api/status?date=2026-09-02').catch(() => null)"))
        page.wait_for_selector("#login-card:not(.hidden)", timeout=15000)

        # --- what the user actually sees -------------------------------------
        assert not page.is_visible("#app-card"), "private content must be concealed"
        assert page.is_visible("#login-card")
        assert page.evaluate(
            "getComputedStyle(document.querySelector('#app-card')).display"
        ) == "none", "the stylesheet must genuinely hide the private panel"

        message = page.inner_text("#login-error").strip()
        assert message, "an expired session must explain itself"
        assert "sign in" in message.lower()
        for leak in ("token", "csrf", "cookie", "401", "synthetic-csrf"):
            assert leak not in message.lower(), f"expiry copy must not mention {leak}"

        # --- private state is gone -------------------------------------------
        assert page.evaluate("csrfToken") is None, "the CSRF token must be dropped"
        assert page.evaluate("localLabelMedia.state.phase") == "idle"
        assert page.evaluate("localMealPhoto.state.phase") == "idle"
        assert page.evaluate("visionReviewSession.phase") == "idle"
        assert page.evaluate("dirtyForms.size") == 0

        # --- no flash ---------------------------------------------------------
        batches = page.evaluate("window.__batches")
        assert batches, "the teardown must actually mutate the DOM"
        both_visible = [b for b in batches if b["appVisible"] and b["loginVisible"]]
        assert not both_visible, f"private content must never paint beside the login card: {batches}"
        assert not batches[-1]["appVisible"]
        assert not batches[-1]["signedIn"]
        # Concealment and reveal land together, in one synchronous batch.
        assert all(not b["appVisible"] for b in batches), (
            f"the private panel must be hidden in the very first batch: {batches}"
        )
        page.evaluate("showApp('next-session')")
        assert page.evaluate("editingBodyMetricId") is None
        assert page.input_value("#weight-kg") == ""
        assert page.input_value("#body-notes") == ""
        assert page.input_value("#calories") == ""
        assert page.input_value("#goal-notes") == ""
        assert page.input_value("#template-editor") == ""
        assert page.input_value("#exercise-picker-search") == ""
        assert not page.is_visible("#exercise-picker-modal")
        assert not page.is_visible("#repeat-review-modal")
        assert page.evaluate("exerciseLibrary") == []
        assert page.evaluate("recipeIngredients") == []
        assert page.evaluate("editingRecipeId") is None
        assert page.evaluate("activeRecipeLogId") is None
        assert page.evaluate("copyPreviewPlan") is None
        assert page.evaluate("repeatReview") is None
        assert page.evaluate("dirtyForms.list()") == []
    finally:
        page.close()


def test_expiry_is_announced_once_however_many_requests_fail(browser, shell_server):
    page, state = _signed_in_page(browser, shell_server)
    try:
        page.evaluate(
            "() => { window.__logins = 0;"
            "  const inner = showLogin;"
            "  window.showLogin = (...a) => { window.__logins += 1; return inner(...a); }; }"
        )
        state["expired"] = True
        # Five private reads fail together, as they would on a real expiry.
        page.evaluate(
            bounded("""() => Promise.all([
                api('/api/status'), api('/api/goals'), api('/api/nutrition/2026-09-02'),
                api('/api/workouts/templates'), api('/api/coaching/profile'),
            ].map(p => p.catch(() => null)))""")
        )
        page.wait_for_selector("#login-card:not(.hidden)", timeout=15000)
        assert not page.is_visible("#app-card")
        assert page.evaluate("csrfToken") is None
        assert page.evaluate("window.__logins") == 1
    finally:
        page.close()


@pytest.mark.parametrize(
    "dialog_id",
    [
        "readiness-sheet",
        "food-finder-modal",
        "food-review-modal",
        "exercise-picker-modal",
        "repeat-review-modal",
    ],
)
@pytest.mark.parametrize("width", [320, 390])
@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_update_ready_is_visible_and_reachable_over_open_dialog(
    browser, shell_server, color_scheme, width, dialog_id
):
    page = _render_update_ready(browser, shell_server, color_scheme, dialog_id, width)
    try:
        assert page.is_visible(f"#{dialog_id}")
        assert page.is_visible("#update-ready")
        geometry = page.evaluate(
            """dialogId => {
                const banner = document.querySelector('#update-ready');
                const dialog = document.querySelector(`#${dialogId}`);
                const style = getComputedStyle(banner);
                const effectiveBackground = element => {
                    for (let current = element; current; current = current.parentElement) {
                        const color = getComputedStyle(current).backgroundColor;
                        if (color !== 'rgba(0, 0, 0, 0)' && color !== 'transparent') return color;
                    }
                    return getComputedStyle(document.body).backgroundColor;
                };
                const colors = element => ({
                    id: element.id || element.className,
                    color: getComputedStyle(element).color,
                    background: effectiveBackground(element),
                });
                return {
                    bannerZ: Number(style.zIndex),
                    dialogZ: Number(getComputedStyle(dialog).zIndex),
                    display: style.display,
                    visibility: style.visibility,
                    background: style.backgroundColor,
                    color: style.color,
                    buttons: [...banner.querySelectorAll('button')].map(button => {
                        const rect = button.getBoundingClientRect();
                        const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
                        return {
                            id: button.id,
                            width: rect.width,
                            height: rect.height,
                            hit: hit === button || button.contains(hit),
                            inert: !!button.closest('[inert]'),
                            ...colors(button),
                        };
                    }),
                    textColors: [
                        colors(banner.querySelector('.update-ready-title')),
                        colors(banner.querySelector('#update-ready-detail')),
                    ],
                };
            }""",
            dialog_id,
        )
        assert geometry["display"] != "none"
        assert geometry["visibility"] == "visible"
        assert geometry["bannerZ"] > geometry["dialogZ"]
        assert geometry["background"] not in ("rgba(0, 0, 0, 0)", "transparent")
        assert geometry["color"] not in ("rgba(0, 0, 0, 0)", "transparent")
        assert _contrast_ratio(geometry["color"], geometry["background"]) >= 4.5
        assert {button["id"] for button in geometry["buttons"]} == {
            "update-ready-apply",
            "update-ready-later",
        }
        assert all(button["width"] >= 44 and button["height"] >= 44 for button in geometry["buttons"])
        assert all(button["hit"] and not button["inert"] for button in geometry["buttons"])
        for colors in [*geometry["textColors"], *geometry["buttons"]]:
            assert _contrast_ratio(colors["color"], colors["background"]) >= 4.5, colors["id"]
        page.click("#update-ready-later")
        assert not page.is_visible("#update-ready")
    finally:
        page.close()


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_update_ready_joins_modal_keyboard_cycle_and_reload_activates(
    browser, shell_server, color_scheme
):
    page = _render_update_ready(browser, shell_server, color_scheme)
    try:
        first, last = page.eval_on_selector(
            "#readiness-sheet",
            """dialog => {
                const selector = 'button:not([disabled]), select:not([disabled]), textarea:not([disabled]), input:not([disabled]):not([type="hidden"])';
                const elements = [...dialog.querySelectorAll(selector)]
                    .filter(element => !element.closest('.hidden') && !element.closest('[inert]'));
                return [elements[0].id, elements[elements.length - 1].id];
            }""",
        )
        page.focus(f"#{first}")
        page.keyboard.press("Shift+Tab")
        assert page.evaluate("document.activeElement.id") == "update-ready-later"
        page.keyboard.press("Tab")
        assert page.evaluate("document.activeElement.id") == first
        page.focus(f"#{last}")
        page.keyboard.press("Tab")
        assert page.evaluate("document.activeElement.id") == "update-ready-apply"
        page.keyboard.press("Shift+Tab")
        assert page.evaluate("document.activeElement.id") == last

        with page.expect_navigation(wait_until="load"):
            page.click("#update-ready-apply")
        page.wait_for_selector("#app-card:not(.hidden)", timeout=15000)
    finally:
        page.close()


@pytest.mark.parametrize("status", [200, 500])
@pytest.mark.parametrize("transition", ["invalidate", "show-login"])
def test_api_rejects_session_that_changes_during_body_parse(
    browser, shell_server, status, transition
):
    page, _state = _signed_in_page(browser, shell_server)
    try:
        page.evaluate(
            """status => {
                window.__bodyRelease = null;
                window.__staleOutcome = null;
                const originalFetch = window.fetch.bind(window);
                window.fetch = (path, options) => {
                    if (path !== '/api/delayed-private') return originalFetch(path, options);
                    return Promise.resolve({
                        status,
                        ok: status < 400,
                        json: () => new Promise(resolve => {
                            window.__bodyRelease = () => resolve(
                                status < 400
                                    ? { private_marker: 'OLD_SESSION_PAYLOAD' }
                                    : { detail: 'OLD_PRIVATE_ERROR' }
                            );
                        }),
                    });
                };
                api('/api/delayed-private')
                    .then(value => { window.__staleOutcome = { resolved: value }; })
                    .catch(error => { window.__staleOutcome = { stale: error.staleSession, message: error.message }; });
            }""",
            status,
        )
        page.wait_for_function("typeof window.__bodyRelease === 'function'")
        page.evaluate(
            """transition => {
                if (transition === 'show-login') showLogin('Password changed. Please sign in again.');
                else sessionExpiry.invalidate();
                window.__bodyRelease();
            }""",
            transition,
        )
        page.wait_for_function("window.__staleOutcome !== null")
        outcome = page.evaluate("window.__staleOutcome")
        assert outcome["stale"] is True
        assert "OLD_SESSION_PAYLOAD" not in str(outcome)
        assert "OLD_PRIVATE_ERROR" not in str(outcome)
    finally:
        page.close()


@pytest.mark.parametrize(
    ("form_id", "input_id", "first_value", "second_value", "path_prefix", "success_body"),
    [
        ("body-form", "weight-kg", "80", "81", "/api/body-metrics", {}),
        ("nutrition-form", "calories", "2000", "2100", "/api/nutrition/", {}),
        ("goals-form", "goal-calories", "2200", "2300", "/api/goals", {"goals": {}}),
    ],
)
def test_form_stays_dirty_until_current_visible_revision_is_acknowledged(
    browser,
    shell_server,
    form_id,
    input_id,
    first_value,
    second_value,
    path_prefix,
    success_body,
):
    page, _state = _signed_in_page(browser, shell_server)
    try:
        page.evaluate(
            """({ pathPrefix, successBody }) => {
                window.__mutationRelease = null;
                window.__mutationBodiesRead = 0;
                window.__mutationPaths = [];
                const originalFetch = window.fetch.bind(window);
                window.fetch = (path, options) => {
                    if (!String(path).startsWith(pathPrefix)) return originalFetch(path, options);
                    window.__mutationPaths.push({ path: String(path), method: options && options.method });
                    return new Promise(resolve => {
                        window.__mutationRelease = status => resolve({
                            status,
                            ok: status < 400,
                            json: async () => {
                                window.__mutationBodiesRead += 1;
                                return status < 400 ? successBody : { detail: 'Synthetic save failure' };
                            },
                        });
                    });
                };
            }""",
            {"pathPrefix": path_prefix, "successBody": success_body},
        )

        def edit(value):
            page.eval_on_selector(
                f"#{input_id}",
                "(input, value) => { input.value = value; input.dispatchEvent(new Event('input', { bubbles: true })); }",
                value,
            )

        def submit():
            page.eval_on_selector(
                f"#{form_id}",
                "form => form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))",
            )
            page.wait_for_function("typeof window.__mutationRelease === 'function'")

        edit(first_value)
        if form_id == "body-form":
            page.evaluate("editingBodyMetricId = 42")
        submit()
        assert page.evaluate("dirtyForms.list()") == [form_id]
        edit(second_value)
        page.evaluate("window.__mutationRelease(200)")
        page.wait_for_function("window.__mutationBodiesRead >= 1")
        assert page.evaluate("dirtyForms.list()") == [form_id]
        assert page.input_value(f"#{input_id}") == second_value
        if form_id == "body-form":
            assert page.evaluate("editingBodyMetricId") == 42

        page.evaluate("window.__mutationRelease = null")
        submit()
        if form_id == "body-form":
            assert page.evaluate("window.__mutationPaths.at(-1).path") == "/api/body-metrics/42"
        page.evaluate("window.__mutationRelease(500)")
        page.wait_for_function("window.__mutationBodiesRead >= 2")
        assert page.evaluate("dirtyForms.list()") == [form_id]

        page.evaluate("window.__mutationRelease = null")
        if form_id == "body-form":
            page.eval_on_selector(
                "#body-retry-save",
                "button => button.dispatchEvent(new Event('click', { bubbles: true }))",
            )
            page.wait_for_function("typeof window.__mutationRelease === 'function'")
        else:
            submit()
        page.evaluate("window.__mutationRelease(200)")
        page.wait_for_function("window.__mutationBodiesRead >= 3")
        page.wait_for_function(f"dirtyForms.list().length === 0")
    finally:
        page.close()


def test_programmatic_nutrition_copy_is_protected_as_unsaved_work(browser, shell_server):
    page, _state = _signed_in_page(browser, shell_server)
    try:
        page.evaluate(
            """() => {
                window.__copyRelease = null;
                const originalFetch = window.fetch.bind(window);
                window.fetch = (path, options) => {
                    if (path !== '/api/history?limit=8') return originalFetch(path, options);
                    return new Promise(resolve => {
                        window.__copyRelease = () => resolve({
                            status: 200,
                            ok: true,
                            json: async () => ({
                                nutrition_days: [{
                                    date: '2026-09-01', calories: 1999, protein_g: 150,
                                    carbs_g: 200, fat_g: 70, fiber_g: 30, notes: 'copied'
                                }],
                                body_metrics: [], workouts: []
                            })
                        });
                    });
                };
            }"""
        )
        page.evaluate("() => { copyLatestNutritionToForm(); }")
        page.wait_for_function("typeof window.__copyRelease === 'function'")
        page.eval_on_selector(
            "#calories",
            "input => { input.value = '2450'; input.dispatchEvent(new Event('input', { bubbles: true })); }",
        )
        page.evaluate("window.__copyRelease()")
        page.wait_for_function(
            "document.querySelector('#nutrition-message').textContent.includes('Copy skipped')"
        )
        assert page.input_value("#calories") == "2450"
        assert page.evaluate("dirtyForms.list()") == ["nutrition-form"]

        page.evaluate("window.__copyRelease = null")
        page.evaluate("() => { copyLatestNutritionToForm(); }")
        page.wait_for_function("typeof window.__copyRelease === 'function'")
        page.evaluate("window.__copyRelease()")
        page.wait_for_function("document.querySelector('#calories').value === '1999'")
        assert "form:nutrition-form" in page.evaluate("collectUpdateBlockers()")
    finally:
        page.close()


def test_template_mutations_defer_updates_until_current_revision_is_saved(
    browser, shell_server
):
    page, _state = _signed_in_page(browser, shell_server)
    try:
        page.evaluate(
            """() => {
                workoutTemplates = [{
                    key: 'push', title: 'Push',
                    exercises: [{ name: 'Bench', sets: 3 }]
                }];
                selectWorkoutTemplate('push');
            }"""
        )
        page.eval_on_selector(
            "#template-builder [data-template-action='sets-up']",
            "button => button.click()",
        )
        assert page.evaluate("templateBuilderExercises[0].sets") == 4
        assert page.evaluate("dirtyForms.list()") == ["template-editor"]
        assert "form:template-editor" in page.evaluate("collectUpdateBlockers()")

        page.evaluate(
            """() => {
                window.__templateRelease = null;
                window.__templateBodiesRead = 0;
                const originalFetch = window.fetch.bind(window);
                window.fetch = (path, options) => {
                    if (path !== '/api/workout-templates') return originalFetch(path, options);
                    const submitted = JSON.parse(options.body);
                    return new Promise(resolve => {
                        window.__templateRelease = () => resolve({
                            status: 200, ok: true,
                            json: async () => {
                                window.__templateBodiesRead += 1;
                                return submitted;
                            }
                        });
                    });
                };
            }"""
        )
        page.eval_on_selector("#save-template", "button => button.click()")
        page.wait_for_function("typeof window.__templateRelease === 'function'")
        page.eval_on_selector(
            "#template-builder [data-template-action='sets-up']",
            "button => button.click()",
        )
        assert page.evaluate("templateBuilderExercises[0].sets") == 5
        page.evaluate("window.__templateRelease()")
        page.wait_for_function("window.__templateBodiesRead >= 1")
        assert page.evaluate("templateBuilderExercises[0].sets") == 5
        assert page.evaluate("dirtyForms.list()") == ["template-editor"]

        page.evaluate("window.__templateRelease = null")
        page.eval_on_selector("#save-template", "button => button.click()")
        page.wait_for_function("typeof window.__templateRelease === 'function'")
        page.evaluate("window.__templateRelease()")
        page.wait_for_function("window.__templateBodiesRead >= 2")
        page.wait_for_function("dirtyForms.list().length === 0")
    finally:
        page.close()


@pytest.mark.parametrize(
    ("mutation", "expected_names"),
    [
        ("add", ["Bench", "Row", "Squat"]),
        ("remove", ["Bench"]),
        ("reorder", ["Row", "Bench"]),
    ],
)
def test_each_template_mutation_survives_an_older_save_response(
    browser, shell_server, mutation, expected_names
):
    page, _state = _signed_in_page(browser, shell_server)
    try:
        page.evaluate(
            """() => {
                workoutTemplates = [{
                    key: 'push', title: 'Push',
                    exercises: [{ name: 'Bench', sets: 3 }, { name: 'Row', sets: 3 }]
                }];
                selectWorkoutTemplate('push');
                document.querySelector("#template-builder [data-template-action='sets-up']").click();
                window.__templateRelease = null;
                const originalFetch = window.fetch.bind(window);
                window.fetch = (path, options) => {
                    if (path !== '/api/workout-templates') return originalFetch(path, options);
                    const submitted = JSON.parse(options.body);
                    return new Promise(resolve => {
                        window.__templateRelease = () => resolve({
                            status: 200, ok: true, json: async () => submitted
                        });
                    });
                };
                saveActiveTemplate();
            }"""
        )
        page.wait_for_function("typeof window.__templateRelease === 'function'")
        if mutation == "add":
            page.evaluate("addTemplateExercise('Squat')")
        elif mutation == "remove":
            page.eval_on_selector(
                "#template-builder [data-index='1'] [data-template-action='remove']",
                "button => button.click()",
            )
        else:
            page.eval_on_selector(
                "#template-builder [data-index='0'] [data-template-action='move-down']",
                "button => button.click()",
            )
        assert page.evaluate("templateBuilderExercises.map(item => item.name)") == expected_names
        assert page.evaluate("dirtyForms.list()") == ["template-editor"]
        assert "form:template-editor" in page.evaluate("collectUpdateBlockers()")
        page.evaluate("window.__templateRelease()")
        page.wait_for_function(
            "document.querySelector('#workout-message').textContent.includes('Newer edits remain unsaved')"
        )
        assert page.evaluate("templateBuilderExercises.map(item => item.name)") == expected_names
        assert page.evaluate("dirtyForms.list()") == ["template-editor"]
    finally:
        page.close()


def test_template_renames_are_serialized_and_block_updates(browser, shell_server):
    page, _state = _signed_in_page(browser, shell_server)
    try:
        page.evaluate(
            """() => {
                workoutTemplates = [{
                    key: 'push', title: 'Push', exercises: [{ name: 'Bench', sets: 3 }]
                }];
                exerciseLibrary = [{ name: 'Bench' }];
                selectWorkoutTemplate('push');
                window.__renamePrompts = 0;
                window.prompt = () => (++window.__renamePrompts === 1 ? 'X' : 'Y');
                window.__renameRequests = 0;
                window.__renameRelease = null;
                const originalFetch = window.fetch.bind(window);
                window.fetch = (path, options) => {
                    if (path !== '/api/exercises/rename') return originalFetch(path, options);
                    window.__renameRequests += 1;
                    return new Promise(resolve => {
                        window.__renameRelease = () => resolve({
                            status: 200, ok: true,
                            json: async () => ({
                                templates: [{
                                    key: 'push', title: 'Push', exercises: [{ name: 'X', sets: 3 }]
                                }]
                            })
                        });
                    });
                };
                renameExerciseEverywhere('Bench');
                renameExerciseEverywhere('Bench');
            }"""
        )
        page.wait_for_function("typeof window.__renameRelease === 'function'")
        assert page.evaluate("window.__renamePrompts") == 1
        assert page.evaluate("window.__renameRequests") == 1
        assert page.evaluate("templateMutationPending") is True
        assert "form:template-editor" in page.evaluate("collectUpdateBlockers()")
        page.evaluate("window.__renameRelease()")
        page.wait_for_function("templateMutationPending === false")
        assert page.evaluate("templateBuilderExercises[0].name") == "X"
        assert page.evaluate("workoutTemplates[0].exercises[0].name") == "X"
        assert page.evaluate("dirtyForms.list()") == []
    finally:
        page.close()


def test_successful_body_save_marks_the_form_clean(browser, shell_server):
    page, _state = _signed_in_page(browser, shell_server)
    try:
        page.evaluate(
            """() => {
                const input = document.querySelector('#weight-kg');
                input.value = '80';
                input.dispatchEvent(new Event('input', { bubbles: true }));
            }"""
        )
        assert page.evaluate("dirtyForms.list()") == ["body-form"]
        page.evaluate(
            "document.querySelector('#body-form').dispatchEvent("
            "new Event('submit', { bubbles: true, cancelable: true }))"
        )
        page.wait_for_function(
            "document.querySelector('#body-message').textContent.includes('Saved body metric.')"
        )
        assert page.evaluate("dirtyForms.list()") == []
    finally:
        page.close()
