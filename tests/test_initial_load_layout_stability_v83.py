"""PWA v83 contracts for first-load layout stability (issue #196)."""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

ROOT = Path(__file__).resolve().parent.parent
APP = (ROOT / "app/static/app.js").read_text()
INDEX = (ROOT / "app/static/index.html").read_text()
STYLES = (ROOT / "app/static/styles.css").read_text()
WORKER = (ROOT / "app/static/service-worker.js").read_text()
WORKFLOW = (ROOT / ".github/workflows/quality.yml").read_text()


def test_authenticated_first_reveal_waits_for_the_day_snapshot_not_every_read() -> None:
    """S15 moved the reveal forward one read without reintroducing a jump.

    v83 concealed Today until every read model had settled, because a visible
    card that resizes under the owner's thumb is worse than a slower reveal.
    Today is now revealed on its own status snapshot: the two read models that
    paint visible blocks leave with that snapshot rather than after it, and the
    one slot that can still arrive late — the Up next action — reserves its own
    height while it is in flight. The hydration status is still torn down only
    once everything has settled.
    """
    block = APP.split("async function loadStatus({ focusAfterRefresh = false, skipNutrition = false } = {}) {", 1)[1].split("\n    function ", 1)[0]
    assert "|| appCard.classList.contains('is-initial-hydrating');" in block
    assert "beginAppInitialHydration(auth.user.username, requestId, authViewGeneration);" in block
    assert "await Promise.allSettled([readinessLoad, ...supportingLoads]);" in block
    assert block.index("renderTodayStatus(data);") < block.index("finishAppInitialHydration();")
    # Both visible Today read models are issued before the snapshot is awaited.
    for load in ("loadTodayRecentMeals(requestId, generation, contextDate)",
                 "const planLoad = loadTodayPlan(contextDate, authViewGeneration);"):
        assert block.index(load) < block.index("const data = await api(statusPath);"), load
    # The late slot's placeholder is exactly one tap target tall, like the button
    # that replaces it, so the reveal and the arrival cost no layout shift.
    assert '<span class="today-now-cta-reserve" aria-hidden="true"></span>' in INDEX
    assert ".today-now-cta-reserve { display: block; min-height: var(--tap); }" in STYLES
    clear_now = APP.split("function clearNowCard() {", 1)[1].split("\n    }", 1)[0]
    assert 'today-now-cta-reserve' in clear_now
    assert "#overview-panel #today-now-cta .today-plan-cta { width: 100%; min-height: 44px;" in STYLES
    assert 'id="app-hydration-status" class="app-hydration-status" hidden' in INDEX
    assert 'id="app-hydration-message" role="status" tabindex="-1"></span>' in INDEX
    hydration_helpers = APP.split("function beginAppInitialHydration", 1)[1].split("function switchTab", 1)[0]
    assert "setAttribute('aria-busy'" not in hydration_helpers
    assert 'id="app-hydration-retry" class="hydration-retry"' in INDEX
    assert "#app-card.is-initial-hydrating > :not(.app-hydration-status)" in STYLES
    login = APP.split("async function handleLoginSubmit", 1)[1].split(
        "loginForm.addEventListener('submit', handleLoginSubmit);", 1
    )[0]
    assert "showApp(" not in login
    assert "await loadStatus();" in login


def test_first_nutrition_load_is_concealed_until_all_read_models_settle() -> None:
    assert 'id="nutrition-hydration-status" class="tab-hydration-status" hidden' in INDEX
    assert 'id="nutrition-hydration-message" role="status" tabindex="-1"></span>' in INDEX
    assert 'id="nutrition-hydration-retry" class="hydration-retry"' in INDEX
    assert ".tab-panel.is-initial-hydrating > :not(.tab-hydration-status) { visibility: hidden; }" in STYLES
    assert ".tab-hydration-status" in STYLES and "min-height: var(--tap)" in STYLES
    assert ".tab-panel > .tab-hydration-status" in STYLES
    assert "position: absolute" in STYLES.split(".tab-panel > .tab-hydration-status", 1)[1].split("}", 1)[0]
    block = APP.split("if (targetId === 'nutrition-panel') {", 1)[1].split("\n      if (targetId === 'settings-panel')", 1)[0]
    for load in ("loadStatus()", "loadNutritionDiary()", "loadSavedMeals()", "loadRecipes()", "loadPantry()"):
        assert load in block
    assert "Promise.allSettled(nutritionLoads)" in block
    assert block.index("Promise.allSettled(nutritionLoads)") < block.index("finishNutritionInitialHydration();")
    assert "generation !== authViewGeneration" in block
    assert APP.count("nutritionInitialHydrationComplete = false;") >= 3
    assert "hydrationRequestId !== nutritionInitialHydrationRequestId" in block


LAYOUT_PROPERTIES = (
    "width", "height", "margin", "padding", "top", "left", "right", "bottom",
    "inset", "font-size", "border-width", "display", "visibility",
)

# The once-only whitelist: a selector that can hold an `animation:` because
# something takes the class off again (a panel entrance, the owner's own tap)
# or because the element only exists while it is on screen (a sheet, a menu,
# an expanding row).
ONCE_ONLY_SELECTOR_TOKENS = (
    ".is-entering", ".just-done", ".sheet", ".menu", ".workout-options", ".detail",
    # Ledger slice 4. The plates strip is `hidden` in the markup and only the
    # owner's tap on "Plates" reveals it, which is the same category as a
    # sheet: an element that does not exist on screen until it is asked for,
    # so its entrance cannot re-run on a render it is not part of.
    ".plates-strip",
    # Ledger slice 6. A history row's body fade is scoped to `.just-opened`,
    # which only the owner's own toggle adds and an animationend removes, so a
    # background history refresh that restores open rows animates nothing.
    ".just-opened",
    # Ledger slice 7. The diary entry's actions menu is `hidden` until the
    # owner taps "…", so its scale-fade cannot run on a render it is not part
    # of -- the same category as `.sheet` and `.plates-strip`.
    ".entry-actions-menu",
    # S32. The docked session strip's 16px rise is scoped to `.is-arriving`,
    # which setWorkoutActive adds on the one transition from no session to a
    # session with the Workouts tab already on screen, and removes when the
    # session ends. The strip's element is static markup that is never
    # re-created, so no render re-runs it -- and a draft restored during
    # hydration paints in place because the tab is still behind Today.
    ".is-arriving",
    # S50. The rest-end ripple is scoped to `.rest-flash`, which only a rest
    # running out in front of the lifter adds (flashRestDock) and a 2.4 s
    # timer, the next rest, Skip/Clear or the session's end removes.
    ".rest-flash",
)


def _keyframe_bodies() -> dict:
    bodies = {}
    for match in re.finditer(r"@keyframes\s+([\w-]+)\s*\{", STYLES):
        depth, index = 1, match.end()
        while depth and index < len(STYLES):
            if STYLES[index] == "{":
                depth += 1
            elif STYLES[index] == "}":
                depth -= 1
            index += 1
        bodies[match.group(1)] = STYLES[match.end():index - 1]
    return bodies


def test_no_keyframe_animates_a_layout_property() -> None:
    """The CLS-safe motion rule, enforced on the source rather than by eye.

    Ledger adds colour and motion to every screen. The budget that keeps
    `initial_load_layout_shift_check.py` under 0.01 is not a measurement to
    re-run hopefully: a keyframe may only touch transform, opacity, colour,
    box-shadow/filter and SVG stroke-dashoffset. Anything that appears to
    grow is a scale on a box that already has its final size.
    """
    bodies = _keyframe_bodies()
    assert bodies, "styles.css must declare the Ledger keyframes"
    for name, body in bodies.items():
        for declaration in re.findall(r"(?:^|[;{])\s*([a-z-]+)\s*:", body):
            assert declaration not in LAYOUT_PROPERTIES, (
                f"@keyframes {name} animates the layout property {declaration!r}"
            )


def test_every_animation_declaration_is_scoped_to_a_once_only_selector() -> None:
    """Nothing re-animates on a data refresh.

    A render that inserts a card with a running entrance is the defect this
    guards: the owner's thumb is already on the screen. Every `animation:`
    outside the reduced-motion block therefore has to sit behind a class that
    something removes, or on an element that only exists while visible.
    """
    reduced = STYLES.split("@media (prefers-reduced-motion: reduce) {", 1)
    sheet = reduced[0] + "".join(part.split("\n}\n", 1)[1] for part in reduced[1:])
    offenders = []
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", sheet):
        if not re.search(r"(?:^|[;{\s])animation(?:-name)?\s*:", body):
            continue
        if "@keyframes" in selector or "none" in body.split("animation", 1)[1][:40]:
            continue
        if not any(token in selector for token in ONCE_ONLY_SELECTOR_TOKENS):
            offenders.append(selector.strip())
    assert not offenders, f"animations outside the once-only whitelist: {offenders}"


def test_reduced_motion_is_one_global_block_not_five_per_section_copies() -> None:
    global_block = STYLES.split("@media (prefers-reduced-motion: reduce) {", 1)[1].split("\n}\n", 1)[0]
    assert "*, *::before, *::after" in global_block
    assert "animation: none !important" in global_block
    assert "transition: none !important" in global_block
    # The count-up swap: the pseudo element goes and the real value comes back.
    assert ".count::after { display: none; }" in global_block
    assert "color: inherit !important" in global_block
    for retired in ("#overview-panel *, #overview-panel *::before",
                    "#nutrition-panel * { transition: none; }",
                    ".meal-group > summary::after { transition: none; }"):
        assert retired not in STYLES, f"per-section reduced-motion copy survives: {retired}"


def _run_node_harness(name: str, success_text: str) -> None:
    node = shutil.which("node")
    assert node
    harness = ROOT / f"tests/assets/{name}"
    completed = subprocess.run([node, str(harness)], cwd=ROOT, text=True, capture_output=True, check=False)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert success_text in completed.stdout


def test_nutrition_reentry_race_harness_passes() -> None:
    _run_node_harness("layout_stability_v83_reentry_check.mjs", "Nutrition hydration re-entry race contract passed")


def test_nutrition_latest_render_harness_passes() -> None:
    _run_node_harness("layout_stability_v83_latest_render_check.mjs", "Nutrition latest-render race contract passed")


def test_hydration_retry_focus_harness_passes() -> None:
    _run_node_harness("layout_stability_v83_focus_check.mjs", "hydration retry focus contract passed")


def test_app_retry_request_ownership_harness_passes() -> None:
    _run_node_harness("layout_stability_v83_app_retry_race_check.mjs", "overlapping app-Retry ownership contract passed")


def test_hydration_recovery_harness_passes() -> None:
    _run_node_harness("layout_stability_v83_hydration_recovery_check.mjs", "hydration recovery contract passed")
    assert "HYDRATION_RECOVERY_DELAY_MS = 8000" in APP
    assert "$('#app-hydration-retry').addEventListener('click', retryAppInitialHydration)" in APP
    assert "$('#nutrition-hydration-retry').addEventListener('click'" in APP


def test_layout_shift_gate_runs_in_ci() -> None:
    assert "python tests/quality/initial_load_layout_shift_check.py" in WORKFLOW


def test_v83_shell_and_cache_are_coherent() -> None:
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in WORKER
    for asset in ("styles.css", "label-capture.js", "meal-photo.js", "four-week-training-proposal.js", "vision-review.js", "shared-primitives.js", "app.js"):
        assert f"/static/{asset}?v={SHELL_VERSION}" in INDEX
        assert f"'/static/{asset}?v={SHELL_VERSION}" in WORKER
    assert "?v=82" not in INDEX
    assert "?v=82" not in WORKER
    assert WORKER.index(f"'/static/shared-primitives.js?v={SHELL_VERSION}'") < WORKER.index(f"'/static/app.js?v={SHELL_VERSION}&sha256=fdf9223d6e5432d53adf00ea200477fe02f5b8a4e1757842f61125c27cb40c59'")
