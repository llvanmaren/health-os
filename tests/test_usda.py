import json
import os
import tempfile

TEST_DB = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
TEST_DB.close()
os.environ.setdefault("HEALTH_OS_DB", TEST_DB.name)
os.environ.setdefault("HEALTH_OS_ADMIN_USERNAME", "owner")
os.environ.setdefault(
    "HEALTH_OS_ADMIN_PASSWORD_HASH",
    "pbkdf2_sha256$120000$testsalt$c7c06b204baab0976c025ea8f0d40b6a129d7ca44418d08c7fbea2ca634032a7",
)
os.environ.setdefault("HEALTH_OS_COOKIE_SECURE", "false")

import pytest
from fastapi.testclient import TestClient

from app import usda
from app.db import connect, init_db
from app.main import app

client = TestClient(app)


def auth_headers():
    response = client.post("/api/auth/login", json={"username": "owner", "password": "correct horse battery staple"})
    assert response.status_code == 200
    return {"X-CSRF-Token": response.json()["csrf_token"]}


def foundation_food(fdc_id=171077, name="Chicken, broilers or fryers, breast"):
    return {
        "fdcId": fdc_id,
        "dataType": "Foundation",
        "description": name,
        "foodNutrients": [
            {"nutrientNumber": "208", "unitName": "kcal", "value": 165},
            {"nutrientNumber": "203", "unitName": "g", "value": 31.02},
            {"nutrientNumber": "205", "unitName": "mg", "value": 1200},
            {"nutrientNumber": "204", "unitName": "g", "value": 3.57},
            {"nutrientNumber": "307", "unitName": "g", "value": 0.074},
        ],
    }


def fndds_food(fdc_id=2707152, name="Egg, whole, raw"):
    return {
        **foundation_food(fdc_id, name),
        "dataType": "Survey (FNDDS)",
        "foodMeasures": [
            {"disseminationText": "Quantity not specified", "gramWeight": 50},
            {"disseminationText": "1 egg", "gramWeight": 50},
        ],
    }


def clear_usda():
    init_db()
    with connect() as conn:
        conn.execute("DELETE FROM nutrition_entries")
        conn.execute("DELETE FROM foods WHERE source = 'usda'")


def test_normalize_foundation_units_provenance_and_timestamp():
    food = usda.normalize_usda_food(foundation_food())
    assert food["source"] == "usda"
    assert food["source_id"] == "171077"
    assert food["calories_kcal"] == 165.0
    assert food["protein_g"] == 31.0
    assert food["carbs_g"] == 1.2  # defensive mg -> canonical grams
    assert food["sodium_mg"] == 74.0  # defensive grams -> canonical mg
    assert food["serving_quantity_g"] is None
    assert food["data_type"] == "Foundation"
    assert food["fetched_at"].endswith("+00:00")


def test_normalize_fndds_food_and_uses_human_serving():
    food = usda.normalize_usda_food(fndds_food())
    assert food is not None
    assert food["data_type"] == "Survey (FNDDS)"
    assert food["serving_quantity_g"] == 50.0
    assert food["serving_label"] == "1 egg"


def test_normalize_fndds_detail_portion_shape():
    raw = fndds_food()
    raw.pop("foodMeasures")
    raw["foodPortions"] = [
        {"portionDescription": "Quantity not specified", "gramWeight": 50},
        {"portionDescription": "1 cup", "gramWeight": 245},
    ]
    food = usda.normalize_usda_food(raw)
    assert food is not None
    assert food["serving_quantity_g"] == 245.0
    assert food["serving_label"] == "1 cup"


def test_normalize_detail_shape_kj_fallback_and_rejects_unsafe_types():
    detail = {
        "fdcId": 2,
        "dataType": "SR Legacy",
        "description": "Legacy food",
        "foodNutrients": [
            {"nutrient": {"number": "268", "unitName": "kJ"}, "amount": 418.4},
            {"nutrient": {"number": "307", "unitName": "ug"}, "amount": 2500},
            {"nutrient": {"number": "203", "unitName": "IU"}, "amount": 9},
        ],
    }
    food = usda.normalize_usda_food(detail)
    assert food["calories_kcal"] == 100.0
    assert food["sodium_mg"] == 2.5
    assert food["protein_g"] is None
    assert usda.normalize_usda_food({**detail, "dataType": "Branded"}) is None
    assert usda.normalize_usda_food({"dataType": "Foundation"}) is None


def test_search_filters_types_limit_and_never_caches():
    clear_usda()
    results = usda.search_usda_foods(
        "chicken", fetcher=lambda query: {"foods": [foundation_food(), {**foundation_food(2), "dataType": "Branded"}]}
    )
    assert [item["source_id"] for item in results] == ["171077"]
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM foods WHERE source='usda'").fetchone()[0] == 0
    assert usda.search_usda_foods("ab", fetcher=lambda _: pytest.fail("short query fetched")) == []


def test_search_passes_requested_limit_to_upstream(monkeypatch):
    seen = {}

    def fetch(query, *, page_size):
        seen.update(query=query, page_size=page_size)
        return {"foods": [foundation_food()]}

    monkeypatch.setattr(usda, "fetch_usda_search", fetch)
    results = usda.search_usda_foods("chicken", limit=usda.MAX_PAGE_SIZE)
    assert len(results) == 1
    assert seen == {"query": "chicken", "page_size": usda.MAX_PAGE_SIZE}


def test_fetch_uses_fixed_host_timeout_user_agent_and_does_not_leak_key(monkeypatch):
    seen = {}
    monkeypatch.setenv("HEALTH_OS_USDA_API_KEY", "super-secret-test-key")

    def fake_urlopen(request, timeout):
        seen.update(
            url=request.full_url,
            timeout=timeout,
            user_agent=request.get_header("User-agent"),
            method=request.get_method(),
            body=json.loads(request.data.decode("utf-8")) if request.data else None,
        )
        raise TimeoutError

    monkeypatch.setattr(usda, "urlopen", fake_urlopen)
    with pytest.raises(usda.UsdaUnavailable) as exc:
        usda.fetch_usda_search("oats")
    assert seen["url"].startswith(usda.FDC_SEARCH_URL + "?")
    assert "super-secret-test-key" in seen["url"]
    assert seen["timeout"] == usda.DEFAULT_TIMEOUT
    assert seen["user_agent"]
    assert seen["method"] == "POST"
    assert seen["body"]["dataType"] == list(usda.ALLOWED_DATA_TYPES)
    assert "super-secret-test-key" not in str(exc.value)


def test_usda_api_auth_graceful_fallback_cache_csrf_and_dedup(monkeypatch):
    clear_usda()
    client.cookies.clear()
    assert client.get("/api/foods/usda/search?q=oats").status_code == 401
    headers = auth_headers()

    monkeypatch.delenv("HEALTH_OS_USDA_API_KEY", raising=False)
    local_only = client.get("/api/foods/usda/search?q=oats")
    assert local_only.status_code == 200
    assert local_only.json()["reason"] == "not_configured"

    monkeypatch.setenv("HEALTH_OS_USDA_API_KEY", "test-only")
    monkeypatch.setattr(usda, "fetch_usda_search", lambda query, *, page_size=usda.DEFAULT_PAGE_SIZE: {"foods": [foundation_food()]})
    found = client.get("/api/foods/usda/search?q=chicken")
    assert found.status_code == 200
    assert found.json()["attribution"].startswith("Source: U.S. Department of Agriculture")
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM foods WHERE source='usda'").fetchone()[0] == 0

    # Selection/cache is a mutation and cannot occur without CSRF.
    assert client.post("/api/foods/usda/cache", json={"fdc_id": 171077}).status_code == 403
    monkeypatch.setattr(usda, "fetch_usda_food", lambda fdc_id: foundation_food(fdc_id))
    first = client.post("/api/foods/usda/cache", json={"fdc_id": 171077}, headers=headers)
    second = client.post("/api/foods/usda/cache", json={"fdc_id": 171077}, headers=headers)
    assert first.status_code == second.status_code == 200
    assert first.json()["food"]["id"] == second.json()["food"]["id"]
    assert first.json()["food"]["fetched_at"]


def test_cache_falls_back_to_authoritative_search_candidate_when_detail_is_stale(monkeypatch):
    clear_usda()
    headers = auth_headers()
    monkeypatch.setenv("HEALTH_OS_USDA_API_KEY", "test-only")
    monkeypatch.setattr(usda, "fetch_usda_food", lambda _: (_ for _ in ()).throw(usda.UsdaNotFound()))
    seen_queries = []

    def search(query, *, page_size=usda.DEFAULT_PAGE_SIZE):
        seen_queries.append(query)
        return {"foods": [foundation_food(748967, "Eggs, Grade A, Large, egg whole")]}

    monkeypatch.setattr(usda, "fetch_usda_search", search)
    response = client.post(
        "/api/foods/usda/cache",
        json={"fdc_id": 748967, "query": "eggs"},
        headers=headers,
    )
    assert response.status_code == 200
    assert response.json()["food"]["source_id"] == "748967"
    assert seen_queries == ["eggs"]

    missing = client.post(
        "/api/foods/usda/cache",
        json={"fdc_id": 999999, "query": "eggs"},
        headers=headers,
    )
    assert missing.status_code == 404


def test_api_rate_limit_and_offline_are_local_only(monkeypatch):
    auth_headers()
    monkeypatch.setenv("HEALTH_OS_USDA_API_KEY", "test-only")
    monkeypatch.setattr(usda, "fetch_usda_search", lambda query, **_: (_ for _ in ()).throw(usda.UsdaRateLimited()))
    assert client.get("/api/foods/usda/search?q=oats").json()["reason"] == "rate_limited"
    monkeypatch.setattr(usda, "fetch_usda_search", lambda query, **_: (_ for _ in ()).throw(usda.UsdaUnavailable()))
    response = client.get("/api/foods/usda/search?q=oats")
    assert response.status_code == 200
    assert response.json()["reason"] == "unavailable"


def test_phone_ui_escapes_remote_values_defers_cache_and_attributes_usda():
    html = client.get("/").text + "\n" + client.get("/static/app.js").text
    assert "escapeHtml(food.name)" in html
    assert "escapeHtml(food.brand)" in html
    assert "escapeHtml(data.attribution || '')" in html
    selection = html[html.index("async function selectUsdaFood"):html.index("function debounceFoodSearch")]
    assert "/api/foods/usda/cache" not in selection
    submit = html.split("async function submitReview", 1)[1].split("// >>> ENTRY_CORRECTION", 1)[0]
    assert "reviewFood.source === 'usda'" in submit
    assert "/api/foods/usda/cache" in submit
    assert "Number.isSafeInteger(fdcId)" in submit
    assert "query: reviewFood.search_query" in submit
    assert "food.search_query = q" in html
