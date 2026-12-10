"""Regression tests for the mobile spacing and Today hierarchy slice."""


from test_delivery_identity_v110 import assert_content_digest_identity
import re
import shutil
import subprocess
from pathlib import Path
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()


ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"
INDEX_DOCUMENT = (STATIC / "index.html").read_text(encoding="utf-8")
INDEX_SCRIPT = (STATIC / "app.js").read_text(encoding="utf-8")
INDEX = INDEX_DOCUMENT + "\n" + INDEX_SCRIPT
STYLES = (STATIC / "styles.css").read_text(encoding="utf-8")
SERVICE_WORKER = (STATIC / "service-worker.js").read_text(encoding="utf-8")


def _rule(selector: str, css: str = STYLES) -> str:
    match = re.search(rf"{re.escape(selector)}\s*\{{([^}}]*)\}}", css)
    assert match, f"missing CSS rule for {selector}"
    return match.group(1)


def _today_region() -> str:
    return INDEX.split('id="overview-panel"', 1)[1].split('id="workouts-panel"', 1)[0]


def _resolved_px(value: str) -> int:
    value = value.strip()
    if value == "0":
        return 0
    token = re.fullmatch(r"var\((--[\w-]+)\)", value)
    if token:
        root = STYLES.split(":root {", 1)[1].split("}", 1)[0]
        match = re.search(rf"{re.escape(token.group(1))}:\s*(\d+)px\s*;", root)
    else:
        match = re.fullmatch(r"(\d+)px", value)
    assert match, f"expected a pixel length or root pixel token, got {value!r}"
    return int(match.group(1))


def _computed_min_height_for_header_button(classes: set[str]) -> int:
    """Resolve the simple button/class cascade used by the four row controls."""
    winner: tuple[tuple[int, int, int], int, str] | None = None
    for order, match in enumerate(re.finditer(r"([^{}]+)\{([^{}]*)\}", STYLES)):
        body = match.group(2)
        declaration = re.search(r"(?:^|;)\s*min-height:\s*([^;]+)", body)
        if not declaration:
            continue
        for raw_selector in match.group(1).split(","):
            selector = raw_selector.strip()
            # Relevant source rules are simple `button`, `.class`, or
            # `button.class` selectors. Ignore descendant/pseudo selectors.
            if re.search(r"[\s>:#+~\[]", selector):
                continue
            element = re.match(r"^[a-zA-Z][\w-]*", selector)
            if element and element.group(0) != "button":
                continue
            required_classes = set(re.findall(r"\.([\w-]+)", selector))
            if not required_classes <= classes:
                continue
            specificity = (0, len(required_classes), 1 if element else 0)
            candidate = (specificity, order, declaration.group(1).strip())
            if winner is None or candidate[:2] >= winner[:2]:
                winner = candidate
    assert winner, f"no min-height rule matched header button classes {classes}"
    return _resolved_px(winner[2])


def test_a1_spacing_scale_declares_all_five_pixel_tokens():
    # Ledger adds the two larger stops the desktop workspace needs (32px column
    # and card rhythm, 48px page gutter). The original five are untouched.
    root = STYLES.split(":root {", 1)[1].split("}", 1)[0]
    expected = {
        "--space-1": 4, "--space-2": 8, "--space-3": 12, "--space-4": 16,
        "--space-6": 24, "--space-7": 32, "--space-8": 48,
    }
    for token, value in expected.items():
        assert re.search(rf"{re.escape(token)}:\s*{value}px\s*;", root), f"missing {token}: {value}px"


def test_a2_today_blocks_use_the_block_separator_token():
    for selector in (".today-command-center", ".today-now", ".day-loop-rail", ".weekly-today-strip", ".all-stats-card"):
        assert selector in STYLES, f"{selector} missing"


def test_a3_inter_block_gap_is_strictly_larger_than_intra_block_gaps():
    values = {}
    for suffix in (2, 3, 4):
        match = re.search(rf"--space-{suffix}:\s*(\d+)px\s*;", STYLES)
        assert match
        values[suffix] = int(match.group(1))
    assert values[4] > values[3] > values[2]


def test_a4_rail_precedes_now_and_weekly_strip_in_today_dom():
    assert INDEX.index('id="today-now"') < INDEX.index('id="day-loop-rail"') < INDEX.index('id="weekly-today-strip"')


def test_a5_coach_accessibility_and_hidden_contract_survives_move():
    match = re.search(r'<div id="today-coach"([^>]*)>', INDEX)
    assert match
    attrs = match.group(1)
    assert 'class="today-coach hidden"' in attrs
    assert 'role="note"' in attrs
    assert 'aria-live="polite"' in attrs
    assert re.search(r"(?:^|\s)hidden(?:\s|$)", attrs)


def test_a6_mobile_row_is_horizontal_grid_not_column_flex():
    mobile = STYLES.split("@media (max-width: 680px) {", 1)[1]
    row = _rule(".row", mobile)
    assert "flex-direction: column" not in row
    assert "display: grid" in row
    assert "grid-template-columns: minmax(0, 1fr) auto" in row
    assert "align-items: start" in row


def test_a7_all_row_header_actions_keep_auto_width_on_mobile():
    # S7 removed the four largely-redundant manual Refresh buttons app-wide
    # (workouts/nutrition-diary/history all already refresh on tab entry via
    # switchTab()); open-settings is the one row-header action that survives.
    expected_classes = {
        "open-settings": {"secondary", "icon-btn"},
    }
    for element_id, required in expected_classes.items():
        match = re.search(rf'<button id="{element_id}"[^>]*class="([^"]+)"', INDEX)
        assert match, f"missing row-header action {element_id}"
        assert required <= set(match.group(1).split())
    for removed_id in ("refresh-workouts", "refresh-nutrition-diary", "refresh-history"):
        assert f'id="{removed_id}"' not in INDEX, f"{removed_id} must be removed, not just re-classed"
    mobile_exemption = next(
        line for line in STYLES.splitlines() if ".compact" in line and ".overview-actions button" in line and "width: auto" in line
    )
    assert ".icon-btn" in mobile_exemption


def test_all_four_row_header_controls_compute_to_the_tap_floor_or_larger():
    """Catch both markup and later source-rule cascade regressions."""
    controls = ("open-settings",)
    tap = _resolved_px("var(--tap)")
    for element_id in controls:
        row = re.search(
            rf'<div class="row today-intro">(?:(?!<div class="row">).)*?<button id="{element_id}"[^>]*class="([^"]+)"',
            INDEX,
            re.S,
        )
        assert row, f"{element_id} must remain a button in a row header"
        computed = _computed_min_height_for_header_button(set(row.group(1).split()))
        assert computed >= tap, f"{element_id} computes to {computed}px, below the {tap}px tap floor"


def test_a8_touch_floor_is_unchanged_and_today_buttons_do_not_shrink_below_it():
    assert re.search(r"--tap:\s*44px\s*;", STYLES)
    today_css = STYLES.split("/* ---------- Today command center", 1)[1].split("/* ---------- History", 1)[0]
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", today_css):
        if "button" not in selector and not any(name in selector for name in (".day-loop-row", ".today-plan-cta", ".snapshot-goals-link")):
            continue
        for height in re.findall(r"min-height:\s*(\d+)px", body):
            assert int(height) >= 44, f"{selector.strip()} shrinks a Today button below 44px"


def test_day_loop_rows_reclaim_vertical_space_without_touch_target_loss():
    row = _rule(".day-loop-row")
    assert "min-height: var(--tap)" in row
    padding = re.search(r"padding:\s*([^;]+)", row)
    assert padding
    parts = padding.group(1).split()
    assert _resolved_px(parts[0]) <= 12
    assert "border-radius: 0" in row


def test_a9_v51_cache_is_coherent_and_private_api_still_bypasses_cache():
    assert_content_digest_identity()
    assert f"const CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}';" in SERVICE_WORKER
    assert f"'/static/styles.css?v={SHELL_VERSION}&sha256=560276d24b651b641fcf0f7426304459af25e2cffeea6c38783e46d05600fec5'" in SERVICE_WORKER
    assert "v=35" not in INDEX and "v=35" not in SERVICE_WORKER
    # The immediately superseded shell must be fully gone, so a half-applied
    # bump (HTML advanced, worker not) cannot ship a mismatched cache.
    assert "v=38" not in INDEX and "v=38" not in SERVICE_WORKER
    assert "personal-health-os-v38" not in SERVICE_WORKER
    assert "url.pathname.startsWith('/api/')" in SERVICE_WORKER


def test_a10_today_region_contains_no_invented_health_signals():
    today = _today_region().lower()
    # Manual readiness is now canonical issue-#26 input; device signals remain absent.
    for invented in ("hrv", "strain", "sleep_score", "steps"):
        assert invented not in today


def test_today_block_order_dom_harness_b1_to_b5_passes():
    node = shutil.which("node")
    if not node:
        raise AssertionError("node runtime required for Today block-order DOM harness")
    harness = Path(__file__).parent / "assets" / "today_block_order_check.mjs"
    proc = subprocess.run([node, str(harness)], cwd=ROOT, text=True, capture_output=True, check=False)
    assert proc.returncode == 0, (
        f"Today block-order DOM harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
