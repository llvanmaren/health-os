"""A deadline for browser waits that Playwright leaves unbounded.

Playwright's ``evaluate`` has no timeout. When the JavaScript returns a
promise -- an ``api()`` read (the app's fetch wrapper sets no deadline), an
async loader such as ``loadWeeklyReview()``, or ``Animation.finished`` -- the
Python call waits for it for ever. In CI that showed up as a silent stall at
``[12%]`` that ran into the job's time cap with no test name and no stack.

``bounded(fn)`` wraps a JavaScript *function* source so the promise it returns
loses a race against a timer: a stuck wait now raises a Playwright error naming
the deadline inside the test that issued it, and the run moves on. The wrapped
function receives exactly the arguments the original would have (a locator's
element first, then the ``arg``), and its resolved value is returned unchanged.
"""

from __future__ import annotations

import re

#: Generous for one synthetic-database read or a CSS transition; far below the
#: per-test ``faulthandler_timeout`` backstop in pyproject.toml.
DEFAULT_TIMEOUT_MS = 15_000

_FUNCTION_SOURCE = re.compile(r"^\s*(async\b|function\b|\(|[A-Za-z_$][\w$]*\s*=>)")


def bounded(fn: str, timeout_ms: int = DEFAULT_TIMEOUT_MS) -> str:
    """Return ``fn`` (a JS function source) with a ``timeout_ms`` deadline on its result."""
    if not _FUNCTION_SOURCE.match(fn):
        raise ValueError("bounded() takes a JavaScript function source, e.g. '() => loadStatus()'")
    if not isinstance(timeout_ms, int) or timeout_ms <= 0:
        raise ValueError("timeout_ms must be a positive integer")
    return (
        "async (...args) => {"
        " let timer;"
        " const deadline = new Promise((_, reject) => {"
        f" timer = setTimeout(() => reject(new Error('browser wait did not settle within {timeout_ms} ms')),"
        f" {timeout_ms}); }});"
        f" try {{ return await Promise.race([Promise.resolve(({fn}\n)(...args)), deadline]); }}"
        " finally { clearTimeout(timer); }"
        " }"
    )
