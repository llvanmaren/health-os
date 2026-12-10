"""Root-only revalidation; release identity is external, never embedded in HTML."""
import hashlib

import pytest
from fastapi.testclient import TestClient

from app.main import STATIC_DIR, app


@pytest.mark.parametrize("query", ["", "?release=arbitrary", "?release=" + hashlib.sha256((STATIC_DIR / "index.html").read_bytes()).hexdigest()])
def test_root_requires_revalidation_without_changing_body(query):
    # The root is gzip-encoded when the client offers it
    # (app/shell_compression.py), and Content-Length describes the
    # representation that was negotiated rather than the entity. Ask for the
    # entity to pin its length, then require the compressed representation to
    # decode to exactly those bytes under the same validator and policy.
    client = TestClient(app)
    response = client.get("/" + query, headers={"Accept-Encoding": "identity"})
    assert response.status_code == 200
    assert response.content == (STATIC_DIR / "index.html").read_bytes()
    assert response.headers["content-length"] == str(len(response.content))
    assert response.headers["etag"]
    assert "last-modified" not in response.headers
    assert response.headers.get("cache-control") == "no-cache"
    compressed = client.get("/" + query, headers={"Accept-Encoding": "gzip"})
    assert compressed.status_code == 200
    assert compressed.content == response.content
    assert compressed.headers["content-encoding"] == "gzip"
    # gzip streams the body, so only the entity declares a length.
    assert "content-length" not in compressed.headers
    assert compressed.headers["etag"] == response.headers["etag"]
    assert compressed.headers["cache-control"] == "no-cache"
    assert "last-modified" not in compressed.headers


@pytest.mark.parametrize("validator", ["If-None-Match", "If-Modified-Since"])
def test_root_conditional_get_preserves_revalidation_policy(validator):
    client = TestClient(app)
    url = "/?release=" + hashlib.sha256((STATIC_DIR / "index.html").read_bytes()).hexdigest()
    original = client.get(url)
    # Date-only validation intentionally returns a full body after this repair.
    value = original.headers["etag"] if validator == "If-None-Match" else "Fri, 01 Jan 2100 00:00:00 GMT"
    response = client.get(url, headers={validator: value})
    assert response.status_code == (304 if validator == "If-None-Match" else 200)
    assert response.content == (b"" if validator == "If-None-Match" else original.content)
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["etag"] == original.headers["etag"]
    assert "last-modified" not in response.headers
    assert client.get(url, headers={"If-None-Match": '"not-current"', "If-Modified-Since": "Fri, 01 Jan 2100 00:00:00 GMT"}).status_code == 200


def test_root_head_answers_like_get_and_a_nonmatching_validator_still_revalidates():
    """An uptime monitor probing HEAD / used to read 405 (code review #10)."""
    client = TestClient(app)
    for query in ("", "?release=arbitrary"):
        get = client.get("/" + query)
        head = client.head("/" + query)
        assert head.status_code == get.status_code == 200
        assert head.content == b""
        # The monitor reads the real validators and the real body size.
        assert head.headers["etag"] == get.headers["etag"]
        assert head.headers["cache-control"] == get.headers["cache-control"] == "no-cache"
        assert head.headers["content-length"] == str(len(get.content))
        assert "last-modified" not in head.headers
    assert client.get("/", headers={"If-None-Match": '"not-current"'}).status_code == 200


def test_root_is_static_with_or_without_an_auth_cookie():
    client = TestClient(app)
    anonymous = client.get("/")
    login = client.post("/api/auth/login", json={"username": "owner", "password": "correct horse battery staple"})
    assert login.status_code == 200
    assert "health_os_session" in client.cookies
    assert client.get("/api/status").status_code == 200
    authenticated = client.get("/?release=arbitrary")
    assert authenticated.content == anonymous.content
    assert authenticated.headers["cache-control"] == "no-cache"


def test_private_api_policy_is_not_root_policy():
    response = TestClient(app).get("/api/auth/status")
    assert response.headers["cache-control"] == "no-store, private"
