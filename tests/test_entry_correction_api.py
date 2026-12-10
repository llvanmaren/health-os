"""HTTP auth, privacy, review, and replay contracts using synthetic data only."""

import uuid

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture
def session():
    with TestClient(app) as client:
        login = client.post(
            "/api/auth/login",
            json={"username": "owner", "password": "correct horse battery staple"},
        )
        headers = {"X-CSRF-Token": login.json()["csrf_token"]}
        yield client, headers


@pytest.mark.parametrize("suffix", ["edit", "correction-review", "correction"])
def test_correction_http_auth_csrf_and_private_cache(session, suffix):
    client, _headers = session
    path = f"/api/nutrition/entries/999999/{suffix}"
    body = {
        "action": "edit",
        "expected_revision": 0,
        "date": "2026-09-08",
        "meal": "Lunch",
        "notes": "",
        "multiplier": 1,
    }
    if suffix == "correction":
        body.update(idempotency_key="unauthorized-key", review_fingerprint="a" * 64)
    if suffix != "edit":
        denied = client.post(path, json=body)
        assert denied.status_code == 403
        assert denied.headers["cache-control"] == "no-store, private"
    client.cookies.clear()
    response = client.get(path) if suffix == "edit" else client.post(path, json=body)
    assert response.status_code == 401
    assert response.headers["cache-control"] == "no-store, private"


def test_http_review_commit_stale_delete_replay_and_restore(session):
    client, headers = session
    result = client.post(
        "/api/nutrition/2026-09-08/entries",
        headers=headers,
        json={
            "date": "2026-09-08",
            "meal": "Lunch",
            "food_name": "Synthetic API entry",
            "serving": "opaque portion",
            "calories": 100,
            "protein_g": 10,
        },
    )
    entry_id = result.json()["id"]
    path = f"/api/nutrition/entries/{entry_id}"
    base = {
        "action": "edit",
        "expected_revision": 0,
        "date": "2026-09-08",
        "meal": "Lunch",
        "notes": "",
        "multiplier": 2,
    }

    def reviewed(body):
        review = client.post(path + "/correction-review", json=body, headers=headers)
        assert review.status_code == 200, review.text
        return dict(
            **body,
            review_fingerprint=review.json()["review_fingerprint"],
            idempotency_key="api-" + uuid.uuid4().hex,
        )

    body = reviewed(base)
    first = client.post(path + "/correction", json=body, headers=headers)
    assert first.status_code == 200
    assert first.json()["entry"]["calories"] == 200
    stale = client.post(
        path + "/correction-review", json=dict(base, action="delete"), headers=headers
    )
    assert stale.status_code == 409
    assert stale.headers["cache-control"] == "no-store, private"
    delete = reviewed(dict(base, action="delete", expected_revision=1))
    assert (
        client.post(path + "/correction", json=delete, headers=headers).json()["entry"]
        is None
    )
    replay = client.post(path + "/correction", json=body, headers=headers).json()
    assert replay["operation_id"] == first.json()["operation_id"]
    assert replay["entry"] is None
    undo = reviewed(dict(base, action="restore", expected_revision=2))
    restored = client.post(path + "/correction", json=undo, headers=headers)
    assert restored.status_code == 200
    assert restored.json()["entry"]["id"] == entry_id
    assert restored.json()["entry"]["calories"] == 200
