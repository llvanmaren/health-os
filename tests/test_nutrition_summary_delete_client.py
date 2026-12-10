import subprocess
from pathlib import Path
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

ROOT = Path(__file__).resolve().parents[1]


def test_summary_shell_owners_scope_and_lifecycle():
    js = (ROOT / "app/static/app.js").read_text()
    html = (ROOT / "app/static/index.html").read_text()
    for owner in (
        "nutritionSummaryDeleteReview",
        "nutritionSummaryCorrectionOperation",
        "nutritionSummaryUndoState",
    ):
        assert f"let {owner} = null;" in js
    for name in (
        "delete-review",
        "delete-review-fields",
        "delete-review-knowledge",
        "delete-review-message",
        "delete-cancel",
        "delete-confirm",
        "delete-retry",
        "undo-region",
        "undo",
        "undo-retry",
        "correction-status",
    ):
        assert html.count(f'id="nutrition-summary-{name}"') == 1
    assert (
        "Only this manually entered summary will be deleted. No diary entries will be deleted."
        in html
    )
    assert ">Delete summary</button>" in js
    assert "item.source === 'summary'" in js
    assert (
        "method: 'DELETE'"
        not in js[
            js.index("if (action === 'delete-nutrition'") : js.index(
                "historyLists.addEventListener"
            )
        ]
    )
    assert js.count("clearNutritionSummaryCorrection({ authTeardown: true })") == 2
    for blocker in (
        "operation:nutrition-summary-correction-",
        "operation:nutrition-summary-undo-active",
        "blocked-nutrition-summary-correction",
        "blocked-nutrition-summary-undo",
        "dialog:nutrition-summary-delete-review",
    ):
        assert blocker in js
    assert f"app.js?v={SHELL_VERSION}" in html
    assert (
        f"CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}'"
        in (ROOT / "app/static/service-worker.js").read_text()
    )


def test_node_summary_ownership():
    r = subprocess.run(
        ["node", "tests/assets/nutrition_summary_delete_undo_check.mjs"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stdout + r.stderr
