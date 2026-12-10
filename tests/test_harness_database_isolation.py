"""The test suite must be unable to reach a database anyone cares about.

On 2026-11-01 a shell that had the production ``HEALTH_OS_DB`` exported ran the
full suite. ``tests/conftest.py`` bound the database with ``setdefault``, which
keeps an inherited value, so every seeding, rewriting and deleting test ran
against the owner's live health data and destroyed it. These tests pin the
fail-closed behaviour that replaced it.
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFTEST = ROOT / "tests/conftest.py"


def test_the_database_this_run_uses_is_a_temporary_file():
    from app import db

    assert str(db.DB_PATH).startswith(tempfile.gettempdir() + os.sep)


def test_the_bootstrap_overrides_the_environment_rather_than_deferring_to_it():
    source = CONFTEST.read_text()
    # setdefault fails open: an exported production path would simply be kept.
    assert 'os.environ["HEALTH_OS_DB"] = _TEST_DB.name' in source
    assert 'setdefault("HEALTH_OS_DB"' not in source
    assert 'setdefault("HEALTH_OS_ADMIN_PASSWORD_HASH"' not in source


def test_an_inherited_database_path_is_discarded_and_never_opened(tmp_path):
    """The regression itself, driven through the real bootstrap file."""
    decoy = tmp_path / "pretend-production.db"
    script = (
        "import os, pathlib;"
        f"exec(pathlib.Path({str(CONFTEST)!r}).read_text());"
        "from app import db;"
        "print(db.DB_PATH)"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        env={**os.environ, "HEALTH_OS_DB": str(decoy)},
        capture_output=True,
        text=True,
        check=True,
    )

    used = result.stdout.strip().splitlines()[-1]
    assert used != str(decoy)
    assert used.startswith(tempfile.gettempdir() + os.sep)
    # init_db() runs in the bootstrap, so an obeyed path would exist by now.
    assert not decoy.exists()
    assert "ignoring inherited HEALTH_OS_DB" in result.stdout
