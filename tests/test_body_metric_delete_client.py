import subprocess
from pathlib import Path
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

ROOT = Path(__file__).resolve().parents[1]


def test_review_undo_shell_contract_and_v101_are_coherent():
    html = (ROOT / "app/static/index.html").read_text()
    js = (ROOT / "app/static/app.js").read_text()
    css = (ROOT / "app/static/styles.css").read_text()
    sw = (ROOT / "app/static/service-worker.js").read_text()

    for element_id in (
        "body-delete-review", "body-delete-review-fields", "body-delete-cancel",
        "body-delete-confirm", "body-delete-retry", "body-undo-region",
        "body-undo", "body-undo-retry", "body-correction-status",
    ):
        assert f'id="{element_id}"' in html
    for name in (
        "openBodyDeleteReview", "closeBodyDeleteReview", "bodyCorrectionRequest",
        "attemptBodyCorrection", "finishBodyCorrection", "undoBodyMetric",
        "clearBodyCorrection", "handleBodyDeleteDialogKeydown",
    ):
        assert f"function {name}(" in js or f"async function {name}(" in js
    assert "bodyCorrectionOperation" in js and "bodyUndoState" in js
    assert "operation:body-correction-" in js
    assert "blocked-body-correction" in js
    assert "BODY_CORRECTION_UNCERTAIN_MS" in js
    assert "attemptStartedAt" in js
    assert "operation:body-undo-active" in js
    assert "blocked-body-undo" in js
    assert "authGeneration" in js and "scrollY" in js
    assert "localStorage" not in js[js.index("// >>> BODY_DELETE_UNDO"):js.index("// <<< BODY_DELETE_UNDO")]
    assert "body-delete-review-sheet" in css
    assert js.count("item.body_fat_pct != null ?") >= 2
    assert "item.waist_cm != null ?" in js

    assert f'app.js?v={SHELL_VERSION}' in html and f'styles.css?v={SHELL_VERSION}' in html
    assert f"CACHE_NAME = 'personal-health-os-v{SHELL_VERSION}'" in sw
    for asset in ("styles.css", "label-capture.js", "meal-photo.js", "four-week-training-proposal.js", "vision-review.js", "shared-primitives.js", "app.js"):
        assert f"'/static/{asset}?v={SHELL_VERSION}" in sw


def test_node_frozen_retry_and_teardown_harness():
    result = subprocess.run(
        ["node", str(ROOT / "tests/assets/body_delete_undo_check.mjs")],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "frozen correction retry" in result.stdout


def test_immutable_v100_to_v101_service_worker_upgrade():
    result = subprocess.run(
        [
            "node",
            str(
                ROOT
                / "tests/assets/body_delete_v100_service_worker_upgrade_evidence.mjs"
            ),
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "immutable v100 to v101 upgrade: 12 shell assets passed" in result.stdout
