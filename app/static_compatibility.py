"""Retain the two authentic v110 URLs without replacing StaticFiles semantics."""
import hashlib
from pathlib import Path

from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException


class HistoricalStaticFiles(StaticFiles):
    def __init__(self, *, directory):
        super().__init__(directory=directory)
        self._historical = StaticFiles(directory=Path(directory).parent / 'legacy_static' / 'v110')
        self._current_queries = {
            name: b'v=165&sha256=' + hashlib.sha256((Path(directory) / name).read_bytes()).hexdigest().encode('ascii')
            for name in ('app.js', 'styles.css', 'weight-explorer.js', 'weight-explorer.css')
        }

    async def get_response(self, path, scope):
        immutable = False
        historical = None
        if path in self._current_queries:
            # Exact wire spelling: no duplicate keys, percent aliases, HTML entities,
            # extra fields or normalized traversal may select either generation.
            canonical_path = ('/static/' + path).encode('ascii')
            if scope.get('raw_path') != canonical_path:
                raise HTTPException(status_code=404)
            query = scope.get('query_string', b'')
            if query == b'v=110' and path in ('app.js', 'styles.css'):
                historical = await self._historical.get_response(path, scope)
            elif query not in (b'', self._current_queries[path]):
                raise HTTPException(status_code=404)
            # A content-addressed URL cannot change meaning, so the exact current
            # `sha256=` spelling — and nothing else, including the bare path and
            # the retained v110 generation — may be cached for a year.
            immutable = query == self._current_queries[path]
        response = historical if historical is not None else await super().get_response(path, scope)
        response.headers['cache-control'] = (
            'public, max-age=31536000, immutable' if immutable else 'no-cache'
        )
        return response
