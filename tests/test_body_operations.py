from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.db import connect
from app.main import BodyMetric, app
from tests.test_api import auth_headers, client


def body_payload(key: str | None = "body-op-key-0001", *, revision: int | None = None, weight: float = 81.2) -> dict:
    payload = {
        "date": "2026-09-11",
        "weight_kg": weight,
        "body_fat_pct": 14.1,
        "waist_cm": 83.2,
        "notes": "synthetic operation fixture",
    }
    if key is not None:
        payload["idempotency_key"] = key
    if revision is not None:
        payload["expected_revision"] = revision
    return payload


def body_operation_counts() -> tuple[int, int, int]:
    with connect() as conn:
        return tuple(
            conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("body_metrics", "body_metric_revisions", "body_metric_operations")
        )


def body_operation_snapshot(metric_id: int) -> dict[str, tuple[tuple[object, ...], ...]]:
    with connect() as conn:
        body_rows = conn.execute(
            """
            SELECT id, date, weight_kg, body_fat_pct, waist_cm, notes, created_at
            FROM body_metrics
            WHERE id = ?
            ORDER BY id
            """,
            (metric_id,),
        ).fetchall()
        revision_rows = conn.execute(
            """
            SELECT metric_id, revision, created_at, updated_at
            FROM body_metric_revisions
            WHERE metric_id = ?
            ORDER BY metric_id
            """,
            (metric_id,),
        ).fetchall()
        operation_rows = conn.execute(
            """
            SELECT idempotency_key, request_fingerprint, operation_kind,
                   target_metric_id, result_metric_id, result_revision, protocol, created_at
            FROM body_metric_operations
            WHERE target_metric_id = ? OR result_metric_id = ?
            ORDER BY idempotency_key
            """,
            (metric_id, metric_id),
        ).fetchall()
    return {
        "body_metrics": tuple(map(tuple, body_rows)),
        "body_metric_revisions": tuple(map(tuple, revision_rows)),
        "body_metric_operations": tuple(map(tuple, operation_rows)),
    }


@pytest.fixture(autouse=True)
def clear_body_operation_rows():
    with connect() as conn:
        conn.execute("DELETE FROM body_metrics")
        for table in ("body_metric_operations", "body_metric_revisions"):
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                conn.execute(f"DELETE FROM {table}")
    yield


def test_same_key_replay_is_one_create():
    headers = auth_headers()
    first = client.post("/api/body-metrics", json=body_payload(), headers=headers)
    replay = client.post("/api/body-metrics", json=body_payload(), headers=headers)
    assert first.status_code == replay.status_code == 200
    assert replay.json()["id"] == first.json()["id"]
    assert replay.json()["revision"] == 0
    assert replay.json()["duplicate"] is True
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM body_metrics").fetchone()[0] == 1


def test_same_expected_revision_allows_only_one_edit():
    headers = auth_headers()
    created = client.post("/api/body-metrics", json=body_payload("body-op-create-01"), headers=headers).json()
    metric_id = created["id"]

    def update(pair):
        key, weight = pair
        return client.put(
            f"/api/body-metrics/{metric_id}",
            json=body_payload(key, revision=0, weight=weight),
            headers=headers,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(update, [("body-op-edit-0001", 82.0), ("body-op-edit-0002", 83.0)]))
    assert sorted(response.status_code for response in responses) == [200, 409]
    winner = next(response for response in responses if response.status_code == 200)
    assert winner.json()["revision"] == 1


def test_missing_operation_fields_return_recovery_instruction_and_do_not_write():
    headers = auth_headers()
    create_without_key = client.post("/api/body-metrics", json=body_payload(None), headers=headers)
    assert create_without_key.status_code == 428
    assert create_without_key.json()["detail"] == (
        "idempotency_key is required. Update the app, review the body measurement, and save again."
    )
    assert body_operation_counts() == (0, 0, 0)

    created = client.post("/api/body-metrics", json=body_payload("body-op-create-02"), headers=headers).json()
    baseline = body_operation_counts()
    update_without_key = body_payload(None, revision=0)
    response = client.put(f"/api/body-metrics/{created['id']}", json=update_without_key, headers=headers)
    assert response.status_code == 428
    assert response.json()["detail"] == (
        "idempotency_key is required. Update the app, review the body measurement, and save again."
    )
    assert body_operation_counts() == baseline

    update_without_revision = body_payload("body-op-edit-0003")
    response = client.put(f"/api/body-metrics/{created['id']}", json=update_without_revision, headers=headers)
    assert response.status_code == 428
    assert response.json()["detail"] == (
        "expected_revision is required. Update the app, review the body measurement, and save again."
    )
    assert body_operation_counts() == baseline


def test_malformed_operation_fields_do_not_write():
    headers = auth_headers()
    assert client.post("/api/body-metrics", json=body_payload("bad key"), headers=headers).status_code == 422
    created = client.post("/api/body-metrics", json=body_payload("body-op-create-02"), headers=headers).json()
    malformed_revision = body_payload("body-op-edit-0004") | {"expected_revision": True}
    assert client.put(f"/api/body-metrics/{created['id']}", json=malformed_revision, headers=headers).status_code == 422


@pytest.mark.parametrize("field", ["weight_kg", "body_fat_pct", "waist_cm"])
@pytest.mark.parametrize("boolean", [True, False])
def test_body_metric_model_rejects_measurement_booleans(field: str, boolean: bool):
    with pytest.raises(ValidationError):
        BodyMetric.model_validate(
            body_payload(f"body-model-bool-{field}-{str(boolean).lower()}") | {field: boolean}
        )


@pytest.mark.parametrize("field", ["weight_kg", "body_fat_pct", "waist_cm"])
@pytest.mark.parametrize("boolean", [True, False])
def test_body_measurement_booleans_are_rejected_without_side_effects(field: str, boolean: bool):
    headers = auth_headers()
    invalid_create = body_payload(f"body-bool-create-{field}-{str(boolean).lower()}") | {field: boolean}
    response = client.post("/api/body-metrics", json=invalid_create, headers=headers)
    assert response.status_code == 422
    assert body_operation_counts() == (0, 0, 0)

    created = client.post(
        "/api/body-metrics",
        json=body_payload(f"body-valid-create-{field}-{str(boolean).lower()}"),
        headers=headers,
    ).json()
    baseline = body_operation_snapshot(created["id"])
    invalid_update = body_payload(
        f"body-bool-update-{field}-{str(boolean).lower()}", revision=0
    ) | {field: boolean}
    response = client.put(f"/api/body-metrics/{created['id']}", json=invalid_update, headers=headers)
    assert response.status_code == 422
    assert body_operation_snapshot(created["id"]) == baseline
    with connect() as conn:
        row = conn.execute(
            "SELECT weight_kg, body_fat_pct, waist_cm FROM body_metrics WHERE id = ?",
            (created["id"],),
        ).fetchone()
    assert tuple(row) == (81.2, 14.1, 83.2)


def test_changed_request_reusing_key_conflicts_but_different_key_may_duplicate_value():
    headers = auth_headers()
    first = client.post("/api/body-metrics", json=body_payload("body-op-create-03"), headers=headers)
    assert first.status_code == 200
    assert client.post("/api/body-metrics", json=body_payload("body-op-create-03", weight=90), headers=headers).status_code == 409
    intentional = client.post("/api/body-metrics", json=body_payload("body-op-create-04"), headers=headers)
    assert intentional.status_code == 200
    assert intentional.json()["id"] != first.json()["id"]


def test_old_receipt_replays_after_edit_and_delete_and_is_durable():
    headers = auth_headers()
    create_payload = body_payload("body-op-create-05")
    created = client.post("/api/body-metrics", json=create_payload, headers=headers).json()
    metric_id = created["id"]
    edited = client.put(
        f"/api/body-metrics/{metric_id}",
        json=body_payload("body-op-edit-0005", revision=0, weight=84),
        headers=headers,
    )
    assert edited.status_code == 200 and edited.json()["revision"] == 1
    replay = client.post("/api/body-metrics", json=create_payload, headers=headers).json()
    assert replay["id"] == metric_id and replay["revision"] == 0 and replay["duplicate"] is True
    assert replay["current_record"]["body_metric"]["revision"] == 1
    review = client.get(f"/api/body-metrics/{metric_id}/delete-review", headers=headers)
    assert review.status_code == 200
    correction = client.post(
        f"/api/body-metrics/{metric_id}/correction",
        json={
            "action": "delete",
            "expected_revision": review.json()["revision"],
            "review_fingerprint": review.json()["review_fingerprint"],
            "idempotency_key": "body-op-delete-0005",
        },
        headers=headers,
    )
    assert correction.status_code == 200
    with TestClient(app) as fresh:
        login = fresh.post("/api/auth/login", json={"username": "owner", "password": "correct horse battery staple"})
        durable = fresh.post("/api/body-metrics", json=create_payload, headers={"X-CSRF-Token": login.json()["csrf_token"]})
    assert durable.status_code == 200
    assert durable.json()["id"] == metric_id and durable.json()["duplicate"] is True
    assert durable.json()["current_record"] == {"state": "deleted", "body_metric": None}


def test_auth_csrf_and_history_revision_contract():
    payload = body_payload("body-op-create-06")
    client.cookies.clear()
    assert client.post("/api/body-metrics", json=payload).status_code == 401
    login = client.post("/api/auth/login", json={"username": "owner", "password": "correct horse battery staple"})
    assert client.post("/api/body-metrics", json=payload).status_code == 403
    headers = {"X-CSRF-Token": login.json()["csrf_token"]}
    created = client.post("/api/body-metrics", json=payload, headers=headers)
    assert created.status_code == 200
    history = client.get("/api/history").json()
    assert history["body_metrics"][0]["revision"] == 0
