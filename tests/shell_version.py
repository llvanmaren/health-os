"""The one place the delivered shell version and its digests are worked out.

Hashed asset URLs are content-addressed: ``/static/app.js?v=<shell>&sha256=<digest>``.
Both halves used to be hand-written literals repeated across dozens of test
modules, so publishing a shell cost a sweep through all of them and a byte
ledger to prove nothing else moved.

Nothing here is a literal. The version is *read* from the delivered
``index.html`` and the digests are computed from the files on disk, so a cache
bump is a change to the shell itself and these helpers simply re-derive. The
guarantee is unchanged and in fact wider than the one it replaces: every
hashed asset must agree, not just ``app.js`` and ``styles.css``.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "app" / "static"
INDEX = STATIC / "index.html"
WORKER = STATIC / "service-worker.js"

# /static/<name>?v=<shell>[&sha256=<digest>], as written in index.html (entity
# escaped) or in the service worker (raw).
_ASSET = re.compile(r"/static/([\w./-]+)\?v=(\d+)(?:&(?:amp;)?sha256=([a-f0-9]{64}))?")


def index_text() -> str:
    return INDEX.read_text()


def worker_text() -> str:
    return WORKER.read_text()


def shell_version() -> int:
    """The version every versioned asset URL in index.html agrees on."""
    versions = {int(version) for _, version, _ in _ASSET.findall(index_text())}
    assert len(versions) == 1, f"index.html mixes shell versions: {sorted(versions)}"
    return versions.pop()


def asset_digest(name: str) -> str:
    return hashlib.sha256((STATIC / name).read_bytes()).hexdigest()


def hashed_assets(text: str) -> list[tuple[str, int, str]]:
    """Every content-addressed reference in ``text``; unhashed ones are skipped."""
    return [(name, int(version), digest)
            for name, version, digest in _ASSET.findall(text) if digest]


def assert_hashed_assets_match_disk(text: str, *, where: str) -> int:
    """Every hashed URL in ``text`` names the current shell and real bytes."""
    shell = shell_version()
    found = hashed_assets(text)
    assert found, f"{where} pins no content-addressed asset"
    for name, version, digest in found:
        assert version == shell, f"{where} pins {name} at v{version}, shell is v{shell}"
        assert digest == asset_digest(name), (
            f"{where} pins a stale digest for {name}: a cache bump did not repin it"
        )
    return len(found)
