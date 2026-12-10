"""Global test environment bootstrap.

Two jobs, both load-bearing.

**1. One isolated database for the whole run.** ``app.db`` binds ``DB_PATH``
from ``HEALTH_OS_DB`` **at import time**, so whichever test module first imports
``app.*`` fixes the database path for the whole run. Individual test files set
this env var at their own module top, which makes a focused run (e.g.
``pytest -q tests/test_workout_review.py``) depend on import order. pytest
imports this ``conftest.py`` before collecting any test module, so setting the
environment here fixes the path regardless of collection order.

**2. The suite must never be able to reach a real database.** This block used
to use ``setdefault``, which fails *open*: a shell that already exported the
production ``HEALTH_OS_DB`` — a deploy shell, a service environment file sourced
into an operator session, an agent runner — silently pointed the whole suite at
the live data, and the suite seeds, rewrites and deletes rows freely. On
2026-11-01 that happened and destroyed the owner's live health data. These
assignments are therefore unconditional overrides with no opt-out: there is no
legitimate reason to run the test suite against a database someone cares about,
so an inherited value is always wrong and is always discarded. The credential
variables go the same way, for the same reason and because a leaked real hash
turns every authenticated test into a 401.
"""

import os
import tempfile

_TEST_DB = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_TEST_DB.close()

_INHERITED_DB = os.environ.get("HEALTH_OS_DB")

# Unconditional, not setdefault. See the module docstring.
os.environ["HEALTH_OS_DB"] = _TEST_DB.name
os.environ["HEALTH_OS_ADMIN_USERNAME"] = "owner"
os.environ["HEALTH_OS_ADMIN_PASSWORD_HASH"] = (
    "pbkdf2_sha256$120000$testsalt$c7c06b204baab0976c025ea8f0d40b6a129d7ca44418d08c7fbea2ca634032a7"
)
os.environ["HEALTH_OS_COOKIE_SECURE"] = "false"

if _INHERITED_DB and _INHERITED_DB != _TEST_DB.name:
    # Not a failure: the run is already safe. But an operator who believes the
    # suite is exercising a particular database has to be told it is not.
    print(
        "conftest: ignoring inherited HEALTH_OS_DB and using an isolated "
        f"temporary database instead ({_TEST_DB.name}).",
        flush=True,
    )

# The whole guarantee in one line, checked before a single test runs.
assert os.environ["HEALTH_OS_DB"].startswith(tempfile.gettempdir() + os.sep), (
    "the test suite refuses to run against a database outside the temporary "
    f"directory: {os.environ['HEALTH_OS_DB']}"
)

# Production initializes schema through FastAPI lifespan. Most legacy tests use
# module-level TestClient objects (which intentionally do not run lifespan), so
# initialize the isolated synthetic database explicitly once for the test run.
from app.db import init_db  # noqa: E402

init_db()


# --- Public showcase copy -------------------------------------------------------------------
from pathlib import Path  # noqa: E402

try:
    _TESTS_DIR = Path(__file__).resolve().parent
except NameError:  # exec'd from the repo root by tests/test_harness_database_isolation.py
    _TESTS_DIR = Path.cwd() / "tests"
# Some tests diff against commits that exist only in the private repository's history. They are
# listed in tests/history_dependent.txt and skipped here with that reason; nothing else is skipped.
_HISTORY_DEPENDENT = {
    line.strip()
    for line in (_TESTS_DIR / "history_dependent.txt").read_text(encoding="utf-8").splitlines()
    if line.strip() and not line.startswith("#")
}
collect_ignore = [entry.split("/", 1)[1] for entry in _HISTORY_DEPENDENT if "::" not in entry]


def pytest_collection_modifyitems(config, items):
    import pytest

    skip = pytest.mark.skip(reason="needs the private repository's git history (tests/history_dependent.txt)")
    for item in items:
        if item.nodeid.split("[", 1)[0] in _HISTORY_DEPENDENT:
            item.add_marker(skip)
