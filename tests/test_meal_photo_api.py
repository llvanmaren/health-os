"""Provider-neutral meal-photo (plate) capture boundary at the API edge.

Issue #25 owner boundary: no external vision provider is activated. The server
must state that plainly, must never accept image bytes, and must expose no
analysis/upload route that a stray environment variable could switch on.
"""
from fastapi.testclient import TestClient

from app import meal_photo
from app.main import app


client = TestClient(app)


def login() -> dict[str, str]:
    client.cookies.clear()
    response = client.post(
        "/api/auth/login",
        json={"username": "owner", "password": "correct horse battery staple"},
    )
    assert response.status_code == 200
    return {"X-CSRF-Token": response.json()["csrf_token"]}


def test_meal_photo_capabilities_declares_a_disabled_provider_neutral_analysis_boundary():
    client.cookies.clear()
    denied = client.get("/api/nutrition/meal-photo-capability")
    assert denied.status_code == 401
    assert denied.headers["cache-control"] == "no-store, private"

    login()
    response = client.get("/api/nutrition/meal-photo-capability")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, private"
    body = response.json()

    # No provider is selected, named, or reachable, and no image may be sent.
    assert body["state"] == "disabled"
    assert body["provider"] is None
    assert body["accepts_upload"] is False
    assert body["analysis"] == "disabled"
    assert body["reason"] == "owner_activation_required"

    # The future contract is declared now so the UI can never imply otherwise.
    assert body["estimates_are_measured"] is False
    assert body["requires_per_photo_confirmation"] is True
    assert body["requires_component_review"] is True

    # The UI quotes this copy instead of inventing its own disabled claim.
    assert "off" in body["headline"].lower()
    assert body["detail"]
    assert body["alternatives"] == ["search", "barcode", "label_photo", "manual"]


def test_the_plate_surface_is_exactly_one_capability_and_one_analyze_route():
    """Issue #143 added exactly one reviewed analyze route — and nothing else.

    No upload, estimate, extract, listing, or history surface exists, so there
    is no path that could accept or return media outside the confirmed
    single-photo analysis.
    """
    headers = login()
    image = {"file": ("plate.jpg", b"synthetic-not-a-real-photo", "image/jpeg")}
    for path in (
        "/api/nutrition/meal-photo/upload",
        "/api/nutrition/meal-photo/estimate",
        "/api/nutrition/meal-photo/extract",
        "/api/nutrition/meal-photo/history",
    ):
        response = client.post(path, headers=headers, files=image)
        assert response.status_code == 404, f"{path} must not exist"
        assert response.headers["cache-control"] == "no-store, private"

    # The analyze route exists but refuses multipart media outright: it accepts
    # only the bounded, explicitly confirmed JSON contract.
    multipart = client.post("/api/nutrition/meal-photo/analyze", headers=headers, files=image)
    assert multipart.status_code == 415
    assert multipart.headers["cache-control"] == "no-store, private"

    routes = {getattr(route, "path", "") for route in app.routes}
    meal_photo_routes = {path for path in routes if path.startswith("/api/nutrition/meal-photo")}
    assert meal_photo_routes == {
        "/api/nutrition/meal-photo-capability",
        "/api/nutrition/meal-photo/analyze",
    }, meal_photo_routes


def test_capabilities_cannot_be_switched_on_by_a_credential_or_a_stray_variable(monkeypatch):
    """A key alone must never enable transmission (owner refinement 2026-08-30).

    Issue #143 activated a reviewed OpenAI gateway, so this is now the sharpest
    version of the same rule: even the *real* ``OPENAI_API_KEY`` leaves analysis
    off until the explicit enable flag, allowlisted model, and cap are all set.
    """
    for name in (
        "OPENROUTER_API_KEY",
        "HEALTH_OS_MEAL_PHOTO_PROVIDER",
        "HEALTH_OS_MEAL_PHOTO_ENABLED",
        "HEALTH_OS_VISION_API_KEY",
        "OPENAI_API_KEY",
    ):
        monkeypatch.setenv(name, "sk-synthetic-not-a-real-key")
    for name in (
        "HEALTH_OS_OPENAI_VISION_ENABLED",
        "HEALTH_OS_OPENAI_VISION_MODEL",
        "HEALTH_OS_OPENAI_VISION_MONTHLY_CAP_CENTS",
    ):
        monkeypatch.delenv(name, raising=False)

    login()
    response = client.get("/api/nutrition/meal-photo-capability")
    body = response.json()
    assert body["state"] == "disabled"
    assert body["provider"] is None
    assert body["accepts_upload"] is False
    assert body["analysis"] == "disabled"
    assert body["vision"]["state"] == "disabled"
    assert body["vision"]["reason"] == "not_enabled"
    assert "sk-synthetic-not-a-real-key" not in response.text
    assert meal_photo.analysis_capabilities(body["vision"]).as_dict() == body


def test_plate_note_normalized_transmitted_without_retention(monkeypatch, caplog):
    import json
    import test_openai_vision_api as api
    import test_anthropic_vision as anthropic
    for provider in ("openai", "anthropic"):
        api.clear_ledger()
        api.enable(monkeypatch)
        monkeypatch.setenv("HEALTH_OS_VISION_PROVIDER", provider)
        for key, value in anthropic.env().items():
            monkeypatch.setenv(key, value)
        response = api.envelope(api.PLATE_OUTPUT) if provider == "openai" else anthropic.envelope("plate")
        fake = api.FakeTransport(response=response)
        monkeypatch.setattr("app.main.VISION_TRANSPORT", fake)
        payload = api.body("vision-note-test")
        payload["note"] = "  no\t sauce\n lean\x00 beef  "
        result = api.client.post(api.PLATE_PATH, headers=api.login(), json=payload)
        assert result.status_code == 200
        assert "no sauce lean beef" in fake.requests[0].body.decode()
        assert "no sauce" not in json.dumps(api.ledger_rows())
        assert "no sauce" not in result.text
        assert "no sauce" not in caplog.text
    api.clear_ledger()


def test_note_validation_is_plate_only_and_never_echoes():
    import test_openai_vision_api as api
    headers = api.login()
    for path, note in ((api.PLATE_PATH, "private-note-" * 20),
                       (api.LABEL_PATH, "private-note"),
                       (api.PLATE_PATH, {"private-note": "bad type"})):
        payload = api.body("vision-note-invalid")
        payload["note"] = note
        response = api.client.post(path, headers=headers, json=payload)
        assert response.status_code == 422
        assert "private-note" not in response.text


def test_plate_note_normalization_and_limit():
    from app.main import PlateVisionAnalysisRequest
    import test_openai_vision_api as api
    for note in (None, "", " \t\n\x00 "):
        assert PlateVisionAnalysisRequest(**api.body("vision-empty-note"), note=note).note is None
    assert PlateVisionAnalysisRequest(**api.body("vision-max-note"), note="x" * 200).note == "x" * 200
