"""Real root responses must not validate a newer body after backward-mtime rollback."""
import hashlib
import os
from email.utils import formatdate

import pytest
from fastapi.testclient import TestClient
import app.main as main


@pytest.mark.parametrize("query", ["", "?release=arbitrary", "?release=" + "a" * 64])
def test_new_date_cannot_validate_older_root(tmp_path, monkeypatch, query):
    shell = tmp_path / "index.html"
    monkeypatch.setattr(main, "STATIC_DIR", tmp_path)
    new_body = b"<!doctype html><title>NEW synthetic root</title>"
    old_body = b"<!doctype html><title>OLD synthetic rollback root</title>"
    shell.write_bytes(new_body)
    os.utime(shell, (1800000100, 1800000100))
    client = TestClient(main.app)
    new = client.get("/" + query)
    assert new.status_code == 200 and new.content == new_body
    new_date = formatdate(shell.stat().st_mtime, usegmt=True)
    shell.write_bytes(old_body)
    os.utime(shell, (1800000000, 1800000000))
    old = client.get("/" + query)
    assert old.status_code == 200 and old.content == old_body
    assert old.headers["etag"] != new.headers["etag"]
    for headers in [
        {"If-Modified-Since": new_date},
        {"If-Modified-Since": new_date, "Cache-Control": "no-cache"},
        {"If-Modified-Since": new_date, "If-None-Match": new.headers["etag"]},
        {"If-Modified-Since": new_date, "If-None-Match": ""},
    ]:
        response = client.get("/" + query, headers=headers)
        assert response.status_code == 200
        assert response.content == old_body
        assert response.headers["cache-control"] == "no-cache"
        assert "last-modified" not in response.headers
    assert "last-modified" not in new.headers
    assert "last-modified" not in old.headers
    for tag in [old.headers["etag"], "W/" + old.headers["etag"], "*", " \t*\t "]:
        response = client.get("/" + query, headers={"If-None-Match": tag, "If-Modified-Since": new_date})
        assert response.status_code == 304 and response.content == b""
        assert response.headers["etag"] == old.headers["etag"]
        assert response.headers["cache-control"] == "no-cache"
        assert "last-modified" not in response.headers
