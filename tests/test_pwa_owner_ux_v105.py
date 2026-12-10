"""Keep installed shell assets on one generation."""
from pathlib import Path
from shell_version import shell_version

# The delivered shell version, derived from index.html rather than written down.
SHELL_VERSION = shell_version()

ROOT = Path(__file__).resolve().parents[1] / "app/static"


def test_v108_shell_generation_is_coherent():
    html = (ROOT / "index.html").read_text()
    worker = (ROOT / "service-worker.js").read_text()
    assert f"personal-health-os-v{SHELL_VERSION}" in worker
    for name in ("styles.css", "label-capture.js", "meal-photo.js", "four-week-training-proposal.js", "vision-review.js", "shared-primitives.js", "app.js"):
        assert f"/static/{name}?v={SHELL_VERSION}" in html
        assert f"'/static/{name}?v={SHELL_VERSION}" in worker
