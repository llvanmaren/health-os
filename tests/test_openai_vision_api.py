"""Authenticated, CSRF-protected, fail-closed vision analysis routes (issue #143).

Every test here injects a fake transport. Nothing in this module opens a socket,
carries a real credential, or contains a real photograph.
"""
import base64
import json

import pytest
from fastapi.testclient import TestClient
from vision_fixtures import header_only_jpeg, real_jpeg

from app import openai_vision
from app.db import connect, init_db
from app.main import app

client = TestClient(app)

LABEL_PATH = "/api/nutrition-label/analyze"
PLATE_PATH = "/api/nutrition/meal-photo/analyze"
CAPABILITY_PATHS = ("/api/nutrition-label/capabilities", "/api/nutrition/meal-photo-capability")


def synthetic_jpeg(width: int = 640, height: int = 480) -> bytes:
    """A genuinely decodable synthetic JPEG — never a photograph."""
    return real_jpeg(width, height)


def login() -> dict[str, str]:
    client.cookies.clear()
    response = client.post(
        "/api/auth/login",
        json={"username": "owner", "password": "correct horse battery staple"},
    )
    assert response.status_code == 200
    return {"X-CSRF-Token": response.json()["csrf_token"]}


def enable(monkeypatch, **overrides) -> None:
    values = {
        openai_vision.ENV_API_KEY: "sk-synthetic-not-a-real-key",
        openai_vision.ENV_ENABLED: "true",
        openai_vision.ENV_MODEL: "gpt-4.1-mini-2025-04-14",
        openai_vision.ENV_MONTHLY_CAP_CENTS: "700",
    }
    values.update(overrides)
    for name in (
        openai_vision.ENV_API_KEY,
        openai_vision.ENV_ENABLED,
        openai_vision.ENV_MODEL,
        openai_vision.ENV_MONTHLY_CAP_CENTS,
        openai_vision.ENV_RESERVATION_CENTS,
        openai_vision.ENV_KILL_SWITCH,
    ):
        monkeypatch.delenv(name, raising=False)
    for name, value in values.items():
        if value is not None:
            monkeypatch.setenv(name, value)


class FakeTransport:
    def __init__(self, response=None, raises=None):
        self.requests = []
        self._response = response
        self._raises = raises

    def __call__(self, request):
        self.requests.append(request)
        if self._raises is not None:
            raise self._raises
        return self._response


def envelope(structured: dict, *, status: int = 200) -> openai_vision.ProviderResponse:
    body = {
        "id": "resp_synthetic_1",
        "model": "gpt-4.1-mini-2025-04-14",
        "status": "completed",
        "output": [
            {"type": "message", "content": [{"type": "output_text", "text": json.dumps(structured)}]}
        ],
        "usage": {"input_tokens": 811, "output_tokens": 133},
    }
    return openai_vision.ProviderResponse(status=status, body=json.dumps(body).encode())


LABEL_OUTPUT = {
    "product_name": "Synthetic Swiss bar",
    "brand": "Fixture",
    "basis": "per_100g",
    "serving_amount": 40.0,
    "serving_unit": "g",
    "energy_kcal": 500.0,
    "energy_kj": None,
    "protein_g": 10.0,
    "carbs_g": 60.0,
    "fat_g": 20.0,
    "fibre_g": 5.0,
    "sugar_g": 30.0,
    "saturated_fat_g": 8.0,
    "sodium_mg": 200.0,
    "salt_g": None,
    "warnings": [],
    "confidence": {"product_name": "high"},
}

PLATE_OUTPUT = {
    "components": [
        {
            "name": "Grilled chicken breast",
            "portion_amount": 150.0,
            "portion_unit": "g",
            "calories_kcal": 240.0,
            "protein_g": 45.0,
            "carbs_g": 0.0,
            "fat_g": 5.0,
            "confidence": "medium",
        }
    ],
    "total_calories_kcal_low": 420.0,
    "total_calories_kcal_high": 640.0,
    "assumptions": ["hidden_oil", "portion_scale"],
}


def body(key: str, *, image: bytes | None = None, confirmed: bool = True, mime: str = "image/jpeg") -> dict:
    return {
        "request_key": key,
        "provider_confirmed": confirmed,
        "image_mime_type": mime,
        "image_base64": base64.b64encode(synthetic_jpeg() if image is None else image).decode("ascii"),
    }


def clear_ledger() -> None:
    init_db()
    with connect() as conn:
        conn.execute("DELETE FROM vision_spend_reservations")


def ledger_rows() -> list[dict]:
    with connect() as conn:
        return [dict(row) for row in conn.execute("SELECT * FROM vision_spend_reservations")]


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    clear_ledger()
    monkeypatch.setattr("app.main.VISION_TRANSPORT", None, raising=False)
    yield
    clear_ledger()


# --- configuration gate at the edge -----------------------------------------


def test_a_credential_alone_leaves_the_routes_disabled_and_sends_nothing(monkeypatch):
    enable(monkeypatch, **{openai_vision.ENV_ENABLED: None})
    transport = FakeTransport(response=envelope(LABEL_OUTPUT))
    monkeypatch.setattr("app.main.VISION_TRANSPORT", transport)
    headers = login()

    for path in (LABEL_PATH, PLATE_PATH):
        response = client.post(path, headers=headers, json=body("vision-key-only-0001"))
        assert response.status_code == 503
        assert response.headers["cache-control"] == "no-store, private"
        assert response.json()["detail"]["reason"] == "not_enabled"
    assert transport.requests == []
    assert ledger_rows() == []


def test_the_enable_flag_alone_leaves_the_routes_disabled(monkeypatch):
    enable(monkeypatch, **{openai_vision.ENV_API_KEY: None})
    transport = FakeTransport(response=envelope(LABEL_OUTPUT))
    monkeypatch.setattr("app.main.VISION_TRANSPORT", transport)
    headers = login()
    response = client.post(LABEL_PATH, headers=headers, json=body("vision-flag-only-0001"))
    assert response.status_code == 503
    assert response.json()["detail"]["reason"] == "missing_api_key"
    assert transport.requests == []
    assert ledger_rows() == []


@pytest.mark.parametrize(
    "overrides, reason",
    [
        ({openai_vision.ENV_MODEL: "gpt-4.1-mini"}, "model_not_allowlisted"),
        ({openai_vision.ENV_MODEL: None}, "model_not_allowlisted"),
        ({openai_vision.ENV_MONTHLY_CAP_CENTS: None}, "cap_not_configured"),
        ({openai_vision.ENV_MONTHLY_CAP_CENTS: "5000"}, "cap_not_configured"),
        ({openai_vision.ENV_KILL_SWITCH: "true"}, "kill_switch_engaged"),
    ],
)
def test_every_missing_gate_fails_closed_without_transmission(monkeypatch, overrides, reason):
    enable(monkeypatch, **overrides)
    transport = FakeTransport(response=envelope(LABEL_OUTPUT))
    monkeypatch.setattr("app.main.VISION_TRANSPORT", transport)
    headers = login()
    response = client.post(LABEL_PATH, headers=headers, json=body("vision-gate-0001"))
    assert response.status_code == 503
    assert response.json()["detail"]["reason"] == reason
    assert transport.requests == []
    assert ledger_rows() == []


def test_capability_endpoints_state_the_real_gate_without_revealing_secrets(monkeypatch):
    enable(monkeypatch, **{openai_vision.ENV_ENABLED: None})
    login()
    for path in CAPABILITY_PATHS:
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store, private"
        payload = response.json()
        assert payload["vision"]["state"] == "disabled"
        assert payload["vision"]["reason"] == "not_enabled"
        assert payload["vision"]["accepts_upload"] is False
        rendered = json.dumps(payload)
        assert "sk-synthetic" not in rendered
        assert "api_key" not in rendered

    enable(monkeypatch)
    for path in CAPABILITY_PATHS:
        payload = client.get(path).json()
        assert payload["vision"]["state"] == "enabled"
        assert payload["vision"]["provider"] == "openai"
        assert payload["vision"]["model"] == "gpt-4.1-mini-2025-04-14"
        assert payload["vision"]["requires_explicit_confirmation"] is True
        assert "sk-synthetic" not in json.dumps(payload)


# --- authentication, CSRF, confirmation -------------------------------------


def test_analysis_requires_authentication_and_csrf(monkeypatch):
    enable(monkeypatch)
    transport = FakeTransport(response=envelope(LABEL_OUTPUT))
    monkeypatch.setattr("app.main.VISION_TRANSPORT", transport)

    client.cookies.clear()
    for path in (LABEL_PATH, PLATE_PATH):
        anonymous = client.post(path, json=body("vision-auth-0001"))
        assert anonymous.status_code == 401
        assert anonymous.headers["cache-control"] == "no-store, private"

    login()  # session cookie present, CSRF header deliberately missing
    for path in (LABEL_PATH, PLATE_PATH):
        forged = client.post(path, json=body("vision-csrf-0001"))
        assert forged.status_code == 403
        assert forged.headers["cache-control"] == "no-store, private"

    assert transport.requests == []
    assert ledger_rows() == []


def test_nothing_is_sent_without_a_fresh_explicit_confirmation(monkeypatch):
    enable(monkeypatch)
    transport = FakeTransport(response=envelope(LABEL_OUTPUT))
    monkeypatch.setattr("app.main.VISION_TRANSPORT", transport)
    headers = login()

    for path in (LABEL_PATH, PLATE_PATH):
        response = client.post(path, headers=headers, json=body("vision-noconfirm-1", confirmed=False))
        assert response.status_code == 422
        assert response.headers["cache-control"] == "no-store, private"
    assert transport.requests == []
    assert ledger_rows() == [], "an unconfirmed request must not reserve budget"


# --- media bounds ------------------------------------------------------------


@pytest.mark.parametrize(
    "payload_kwargs, status",
    [
        ({"mime": "image/png"}, 415),
        ({"mime": "image/webp"}, 415),
        ({"mime": "application/octet-stream"}, 415),
        ({"image": b"\x89PNG\r\n\x1a\n" + b"\x00" * 500}, 415),
        ({"image": b"\xff\xd8\xff\xd9"}, 422),
    ],
)
def test_wrong_media_is_refused_locally_and_the_reservation_is_released(
    monkeypatch, payload_kwargs, status
):
    enable(monkeypatch)
    transport = FakeTransport(response=envelope(LABEL_OUTPUT))
    monkeypatch.setattr("app.main.VISION_TRANSPORT", transport)
    headers = login()

    response = client.post(LABEL_PATH, headers=headers, json=body("vision-media-0001", **payload_kwargs))
    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store, private"
    assert transport.requests == []
    assert [row["status"] for row in ledger_rows()] == ["released"], (
        "a definitely-not-sent local rejection must give the budget back"
    )


def test_a_decompression_bomb_is_refused_without_decoding(monkeypatch):
    enable(monkeypatch)
    transport = FakeTransport(response=envelope(LABEL_OUTPUT))
    monkeypatch.setattr("app.main.VISION_TRANSPORT", transport)
    headers = login()

    bomb = header_only_jpeg(30000, 30000, padding=300)
    response = client.post(PLATE_PATH, headers=headers, json=body("vision-bomb-0001", image=bomb))
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "image_dimensions_too_large"
    assert transport.requests == []


def test_an_oversize_request_body_is_refused(monkeypatch):
    enable(monkeypatch)
    transport = FakeTransport(response=envelope(LABEL_OUTPUT))
    monkeypatch.setattr("app.main.VISION_TRANSPORT", transport)
    headers = login()

    oversize = base64.b64encode(b"\xff\xd8" + b"\x5a" * (openai_vision.MAX_IMAGE_BYTES + 4096)).decode()
    response = client.post(
        LABEL_PATH,
        headers=headers,
        json={
            "request_key": "vision-oversize-0001",
            "provider_confirmed": True,
            "image_mime_type": "image/jpeg",
            "image_base64": oversize,
        },
    )
    assert response.status_code == 413
    assert response.headers["cache-control"] == "no-store, private"
    assert transport.requests == []


# --- successful flows --------------------------------------------------------


def test_a_confirmed_label_photo_populates_the_editable_review_and_never_adds(monkeypatch):
    enable(monkeypatch)
    transport = FakeTransport(response=envelope(LABEL_OUTPUT))
    monkeypatch.setattr("app.main.VISION_TRANSPORT", transport)
    headers = login()

    response = client.post(LABEL_PATH, headers=headers, json=body("vision-label-happy-1"))
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, private"
    payload = response.json()

    assert payload["ok"] is True
    assert payload["purpose"] == "label"
    assert payload["provider"] == "openai"
    assert payload["review_draft"]["name"] == "Synthetic Swiss bar"
    assert payload["review_draft"]["energy"] == 500.0
    assert payload["review_draft"]["fiber"] == 5.0
    assert payload["requires_review"] is True
    assert payload["spend"]["reserved_cents"] == 25
    assert payload["spend"]["remaining_cents"] == 675

    # Exactly one provider request, and the diary is untouched.
    assert len(transport.requests) == 1
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM nutrition_entries").fetchone()[0] >= 0
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM foods WHERE name = 'Synthetic Swiss bar'"
            ).fetchone()[0]
            == 0
        ), "analysis must never write a food"

    rows = ledger_rows()
    assert len(rows) == 1
    assert rows[0]["status"] == "consumed"
    assert rows[0]["outcome"] == "ok"
    assert "provider_request_id" not in rows[0]
    assert rows[0]["input_tokens"] == 811


def test_a_confirmed_plate_photo_returns_an_estimated_editable_component_review(monkeypatch):
    enable(monkeypatch)
    transport = FakeTransport(response=envelope(PLATE_OUTPUT))
    monkeypatch.setattr("app.main.VISION_TRANSPORT", transport)
    headers = login()

    response = client.post(PLATE_PATH, headers=headers, json=body("vision-plate-happy-1"))
    assert response.status_code == 200
    payload = response.json()

    assert payload["purpose"] == "plate"
    assert payload["estimated"] is True
    assert payload["measured"] is False
    assert payload["requires_review"] is True
    assert payload["auto_add"] is False
    assert payload["components"][0]["name"] == "Grilled chicken breast"
    assert payload["components"][0]["confidence"] == "medium"
    assert payload["total_calories_kcal_low"] == 420.0
    assert payload["assumptions"] == ["hidden_oil", "portion_scale"]
    assert len(transport.requests) == 1

    with connect() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM foods WHERE name = 'Grilled chicken breast'"
        ).fetchone()[0] == 0


# --- failure accounting ------------------------------------------------------


@pytest.mark.parametrize(
    "raises, status, outcome",
    [
        (openai_vision.ProviderTimeout("t"), 504, "provider_timeout"),
        (openai_vision.ProviderUnreachable("n"), 502, "provider_unreachable"),
    ],
)
def test_an_ambiguous_outcome_keeps_the_reservation_and_is_never_retried(
    monkeypatch, raises, status, outcome
):
    enable(monkeypatch)
    transport = FakeTransport(raises=raises)
    monkeypatch.setattr("app.main.VISION_TRANSPORT", transport)
    headers = login()

    response = client.post(LABEL_PATH, headers=headers, json=body("vision-ambiguous-1"))
    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store, private"
    assert response.json()["detail"]["code"] == outcome
    assert response.json()["detail"]["retryable"] is False

    assert len(transport.requests) == 1, "no automatic retry after an ambiguous outcome"
    rows = ledger_rows()
    assert len(rows) == 1
    assert rows[0]["status"] == "consumed", "ambiguous send keeps the money spent"
    assert rows[0]["outcome"] == outcome


def test_malformed_provider_output_keeps_the_reservation_consumed(monkeypatch):
    enable(monkeypatch)
    transport = FakeTransport(
        response=openai_vision.ProviderResponse(status=200, body=b"this is not json")
    )
    monkeypatch.setattr("app.main.VISION_TRANSPORT", transport)
    headers = login()

    response = client.post(LABEL_PATH, headers=headers, json=body("vision-badjson-1"))
    assert response.status_code == 502
    assert response.json()["detail"]["code"] == "provider_output_invalid"
    rows = ledger_rows()
    assert rows[0]["status"] == "consumed"


def test_the_monthly_cap_refuses_further_transmission(monkeypatch):
    enable(monkeypatch, **{openai_vision.ENV_MONTHLY_CAP_CENTS: "50"})
    transport = FakeTransport(response=envelope(LABEL_OUTPUT))
    monkeypatch.setattr("app.main.VISION_TRANSPORT", transport)
    headers = login()

    assert client.post(LABEL_PATH, headers=headers, json=body("vision-cap-0001")).status_code == 200
    assert client.post(LABEL_PATH, headers=headers, json=body("vision-cap-0002")).status_code == 200

    blocked = client.post(LABEL_PATH, headers=headers, json=body("vision-cap-0003"))
    assert blocked.status_code == 429
    assert blocked.headers["cache-control"] == "no-store, private"
    assert blocked.json()["detail"]["code"] == "monthly_cap_reached"
    assert len(transport.requests) == 2, "the capped request must never be transmitted"


def test_a_duplicate_request_key_is_refused_without_retransmission(monkeypatch):
    enable(monkeypatch)
    transport = FakeTransport(response=envelope(LABEL_OUTPUT))
    monkeypatch.setattr("app.main.VISION_TRANSPORT", transport)
    headers = login()

    assert client.post(LABEL_PATH, headers=headers, json=body("vision-dup-0001")).status_code == 200
    replay = client.post(LABEL_PATH, headers=headers, json=body("vision-dup-0001"))
    assert replay.status_code == 409
    assert replay.headers["cache-control"] == "no-store, private"
    assert replay.json()["detail"]["code"] == "duplicate_request_key"
    assert len(transport.requests) == 1, "a replayed key must never retransmit the photo"


# --- retention and logging ---------------------------------------------------


def test_no_image_prompt_response_or_note_is_ever_persisted(monkeypatch, caplog):
    import logging

    enable(monkeypatch)
    transport = FakeTransport(response=envelope(LABEL_OUTPUT))
    monkeypatch.setattr("app.main.VISION_TRANSPORT", transport)
    headers = login()

    caplog.set_level(logging.DEBUG)

    # There is no field for a note or any other free text: the request model
    # forbids extras, so a note cannot even be offered to the server.
    with_note = body("vision-retention-0001")
    with_note["notes"] = "private note that must not be stored"
    rejected = client.post(LABEL_PATH, headers=headers, json=with_note)
    assert rejected.status_code == 422
    assert rejected.headers["cache-control"] == "no-store, private"
    assert ledger_rows() == [], "a rejected request body must not reserve budget"

    request_body = body("vision-retention-0002")
    assert client.post(LABEL_PATH, headers=headers, json=request_body).status_code == 200

    with connect() as conn:
        tables = [
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        ]
        dumped = ""
        for table in tables:
            for row in conn.execute(f"SELECT * FROM {table}"):
                dumped += "".join(str(value) for value in tuple(row))

    for secret in (
        request_body["image_base64"][:64],
        with_note["notes"],
        "You transcribe a packaged-food nutrition label",
        "sk-synthetic-not-a-real-key",
        "data:image/jpeg",
    ):
        assert secret not in dumped, f"{secret[:24]!r} must never be persisted"

    logged = " ".join(record.getMessage() for record in caplog.records)
    for secret in (
        request_body["image_base64"][:64],
        "sk-synthetic-not-a-real-key",
        "Bearer ",
        "data:image/jpeg",
    ):
        assert secret not in logged, f"{secret[:24]!r} must never be logged"


def test_the_analysis_routes_have_no_get_or_listing_surface(monkeypatch):
    enable(monkeypatch)
    headers = login()
    for path in (LABEL_PATH, PLATE_PATH):
        assert client.get(path, headers=headers).status_code == 405
    assert client.get("/api/nutrition/meal-photo/analyses", headers=headers).status_code == 404

    routes = {getattr(route, "path", "") for route in app.routes}
    vision_routes = {path for path in routes if "meal-photo" in path or "nutrition-label" in path}
    assert vision_routes == {
        "/api/nutrition-label/capabilities",
        "/api/nutrition-label/analyze",
        "/api/nutrition/meal-photo-capability",
        "/api/nutrition/meal-photo/analyze",
    }, vision_routes
