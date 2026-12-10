"""Current diary controls and delivery; predecessors stay immutable."""
from pathlib import Path
from html.parser import HTMLParser
import subprocess

from shell_version import (
    assert_hashed_assets_match_disk,
    index_text,
    shell_version,
    worker_text,
)

ROOT = Path(__file__).resolve().parents[1]
BASE = "d656d4eaece8e141f6d47ec8b92ca3ea0bc1c3b3"

class Controls(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []
    def handle_starttag(self, tag, attrs):
        if tag in {"input", "button", "select", "textarea", "form"}:
            self.ids += [value for key, value in attrs if key == "id"]

def test_every_existing_control_is_retained_once():
    before, after = Controls(), Controls()
    before.feed(subprocess.check_output(["git", "show", BASE + ":app/static/index.html"], cwd=ROOT).decode())
    after.feed((ROOT / "app/static/index.html").read_text())
    # S42 declares one more removal: the read-only "Check workout history"
    # button of the old save lock, replaced by `workout-save-retry`.
    assert set(before.ids) - {'label-confirm-cancel', 'label-confirm-send', 'plate-confirm-cancel', 'plate-confirm-send', 'finder-manual-start', 'workout-check-history'} <= set(after.ids)
    assert 'workout-save-retry' in after.ids
    assert not {'label-confirm-cancel', 'label-confirm-send', 'plate-confirm-cancel', 'plate-confirm-send'} & set(after.ids)
    assert len(after.ids) == len(set(after.ids))

def test_delivery_pins_every_hashed_asset_to_the_bytes_on_disk():
    """What the byte ledger was really guarding, stated directly.

    This used to replay 142 byte-exact edit pairs over a 12.4 MB contract to
    prove the current assets reverse to a 2026 commit. That proved the edit
    history, not the product: it could not fail without a human having already
    changed an asset deliberately, and it cost a repin on every front-end
    commit. The guarantee that actually protects a release is that nothing
    ships pinned to bytes it no longer has — asserted here for every hashed
    asset in both the document and the worker, and derived rather than
    written down, so a cache bump does not touch this file.
    """
    index = assert_hashed_assets_match_disk(index_text(), where="index.html")
    worker = assert_hashed_assets_match_disk(worker_text(), where="service-worker.js")
    assert index >= 4 and worker >= 2
    assert f"personal-health-os-v{shell_version()}" in worker_text()
