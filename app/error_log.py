"""One journal line per unhandled API exception, with nothing private in it.

The security middleware in ``app.main`` turns an unhandled ``/api/`` exception
into a bare 500 so no exception text, credential or health record can reach a
client. Before this module that was also the end of the story: the service runs
with uvicorn's access log off and nothing else wrote a line, so a failure left
no trace on the server.

``log_unhandled_api_exception`` writes exactly one ``ERROR`` line to stderr
(which systemd puts in the journal) as a JSON object:

    {"event": "unhandled_exception", "method": "PUT",
     "route": "/api/workouts/{workout_id}",
     "exception": "sqlite3.OperationalError",
     "where": ["app/main.py:1234 in update_workout", ...]}

What it deliberately leaves out: the exception *message* (it can carry a food
name, a weight or a SQL fragment with values in it), the concrete URL path and
query string (dates and record ids), request bodies, headers, cookies, tokens,
and frame locals. ``route`` is the path *template* the request matched, and
``where`` names only code locations -- the innermost frames, file:line and
function.
"""

from __future__ import annotations

import json
import logging
import sys
import traceback
from pathlib import Path

from fastapi import Request

LOGGER_NAME = "personal_health_os.errors"
MAX_FRAMES = 6

_APP_ROOT = Path(__file__).resolve().parent.parent


class _StderrHandler(logging.StreamHandler):
    """Writes to whatever ``sys.stderr`` is at emit time, not at import time."""

    @property
    def stream(self):
        return sys.stderr

    @stream.setter
    def stream(self, _value) -> None:
        pass


logger = logging.getLogger(LOGGER_NAME)
if not logger.handlers:
    # uvicorn configures only its own loggers, so without a handler here the
    # line would depend on logging's last-resort fallback. Propagation stays on
    # so test capture (and any future root configuration) still sees it.
    _handler = _StderrHandler()
    _handler.setFormatter(logging.Formatter("%(levelname)s: %(name)s %(message)s"))
    logger.addHandler(_handler)
logger.setLevel(logging.INFO)


def _location(frame: traceback.FrameSummary) -> str:
    path = Path(frame.filename)
    try:
        shown = path.resolve().relative_to(_APP_ROOT).as_posix()
    except ValueError:
        shown = path.name  # library frames: no absolute paths in the journal
    return f"{shown}:{frame.lineno} in {frame.name}"


def describe_unhandled_exception(request: Request, exc: BaseException) -> dict:
    """The fields of the log line; separate so tests can read them directly."""
    route = request.scope.get("route")
    template = getattr(route, "path", None) or "<unmatched>"
    frames = traceback.extract_tb(exc.__traceback__)[-MAX_FRAMES:]
    kind = type(exc)
    name = kind.__qualname__ if kind.__module__ == "builtins" else f"{kind.__module__}.{kind.__qualname__}"
    return {
        "event": "unhandled_exception",
        "method": request.method,
        "route": template,
        "exception": name,
        "where": [_location(frame) for frame in frames],
    }


def log_unhandled_api_exception(request: Request, exc: BaseException) -> None:
    """Write the one structured line. Never raises: logging must not mask the 500."""
    try:
        logger.error(json.dumps(describe_unhandled_exception(request, exc), separators=(",", ":")))
    except Exception:  # pragma: no cover - defensive; the client still gets its 500
        logger.error('{"event":"unhandled_exception","detail":"unloggable"}')
