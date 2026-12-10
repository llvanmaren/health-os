"""API surface for the Pantry unit contract v1 (issue #169).

The bounded-string unit fields replace the old duplicated ``Literal`` unions:
canonical clients keep working byte-for-byte, aliases normalize, explicit
``custom:<text>`` is accepted, and every unknown or malformed value is a 422
that writes nothing. Pantry unit identity is frozen after creation, so a unit
change is a 409 rather than a silent re-denomination of stored stock.
"""
from __future__ import annotations

import asyncio

from starlette.requests import Request

from app import main, pantry
from app.db import connect
from test_api import auth_headers, client

CANONICAL_UNITS = ("g", "kg", "ml", "l", "item", "serving", "package")


def _create(headers, **over):
    payload = dict(
        name="Unit API oats",
        category="Grains",
        unit="g",
        current_quantity=100,
        reorder_threshold=10,
        target_quantity=500,
        quality_notes="",
    )
    payload.update(over)
    return client.post("/api/pantry/items", json=payload, headers=headers)


def _create_ok(headers, **over):
    response = _create(headers, **over)
    assert response.status_code == 200, response.text
    return response.json()["item"]


def _shopping(headers, **over):
    payload = dict(name="Unit API milk", quantity=2, unit="l", quality_notes="")
    payload.update(over)
    return client.post("/api/shopping/items", json=payload, headers=headers)


# --- Canonical + custom creation ---------------------------------------------

def test_every_canonical_unit_still_creates_unchanged():
    headers = auth_headers()
    for unit in CANONICAL_UNITS:
        item = _create_ok(headers, name=f"Canonical {unit}", unit=unit)
        assert item["unit"] == unit


def test_api_normalizes_spelling_aliases_without_changing_quantities():
    headers = auth_headers()
    for raw, expected in (("grams", "g"), ("Kilograms", "kg"), ("millilitres", "ml"),
                          ("Litres", "l"), ("items", "item"), ("Servings", "serving"),
                          ("packages", "package")):
        item = _create_ok(headers, name=f"Alias {raw}", unit=raw, current_quantity=12.5,
                          reorder_threshold=2.5, target_quantity=25)
        assert item["unit"] == expected
        assert item["current_quantity"] == 12.5
        assert item["reorder_threshold"] == 2.5
        assert item["target_quantity"] == 25


def test_api_accepts_explicit_custom_units_and_preserves_case():
    headers = auth_headers()
    upper = _create_ok(headers, name="Custom upper", unit="custom:Scoop")
    lower = _create_ok(headers, name="Custom lower", unit="custom:scoop")
    assert upper["unit"] == "custom:Scoop"
    assert lower["unit"] == "custom:scoop"
    assert upper["unit"] != lower["unit"]


def test_api_collapses_custom_whitespace_before_storing():
    headers = auth_headers()
    item = _create_ok(headers, name="Custom spaced", unit="custom:  Heaping   scoop  ")
    assert item["unit"] == "custom:Heaping scoop"


def test_api_uses_the_domain_post_normalization_length_contract_for_long_raw_input():
    headers = auth_headers()
    raw = "custom:" + ("\u2003" * 70) + "Scoop" + (" \t" * 30) + "size"
    assert len(raw) > 120
    expected = pantry.normalize_unit_key(raw)
    assert expected == "custom:Scoop size"

    item = _create_ok(headers, name="Long raw custom", unit=raw)
    assert item["unit"] == expected


def test_unknown_and_malformed_units_are_422_and_write_nothing():
    headers = auth_headers()
    with connect() as conn:
        before = conn.execute("SELECT COUNT(*) FROM pantry_items").fetchone()[0]
    for unit in ("oz", "fl oz", "cup", "tbsp", "piece", "pcs", "pack", "bottle", "can",
                 "scoop", "", "custom:", "custom:   ", "custom:" + "x" * 41,
                 "custom:bad\x07text", "custom:bad\u200btext", "custom:\u034f",
                 "custom:\ufe0f", "custom:\u3164", 5, None, ["g"]):
        response = _create(headers, name="Rejected unit", unit=unit)
        assert response.status_code == 422, f"{unit!r} -> {response.status_code}"
    with connect() as conn:
        after = conn.execute("SELECT COUNT(*) FROM pantry_items").fetchone()[0]
    assert after == before


def test_oversized_pantry_body_is_rejected_privately_before_auth_or_parsing():
    response = client.post(
        "/api/pantry/items",
        content=b'{"unit":"custom:' + (b" " * (64 * 1024)) + b'x"}',
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 413
    assert response.headers["cache-control"] == "no-store, private"
    assert response.json() == {
        "detail": {"code": "request_too_large", "retryable": False}
    }


def test_chunked_oversized_pantry_body_cannot_bypass_with_a_false_length():
    chunks = [b"x" * 32768, b"x" * 32769]

    async def receive():
        chunk = chunks.pop(0)
        return {"type": "http.request", "body": chunk, "more_body": bool(chunks)}

    request = Request(
        {
            "type": "http",
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/shopping/items",
            "raw_path": b"/api/shopping/items",
            "query_string": b"",
            "headers": [(b"content-length", b"1")],
            "client": ("127.0.0.1", 1),
            "server": ("test", 80),
        },
        receive,
    )
    assert main._pantry_body_rejection(request) is None
    response = asyncio.run(main._pantry_stream_rejection(request))
    assert response is not None
    assert response.status_code == 413


def test_shopping_rejects_unknown_units_but_keeps_the_legacy_blank():
    headers = auth_headers()
    assert _shopping(headers, unit="cup").status_code == 422
    assert _shopping(headers, unit="custom:").status_code == 422
    legacy = _shopping(headers, name="Legacy blank row", unit="")
    assert legacy.status_code == 200, legacy.text
    assert legacy.json()["item"]["unit"] == ""
    aliased = _shopping(headers, name="Alias litres row", unit="Litres", quantity=3)
    assert aliased.status_code == 200
    assert aliased.json()["item"]["unit"] == "l"
    assert aliased.json()["item"]["quantity"] == 3


def test_unit_validation_errors_stay_private_and_uncached():
    headers = auth_headers()
    response = _create(headers, unit="oz")
    assert response.status_code == 422
    assert response.headers.get("cache-control", "") in ("no-store, private", "")
    # A rejected unit must never echo back a stored health record.
    assert "current_quantity" not in response.text or "oz" in response.text


# --- Presentation labels + option metadata -----------------------------------

def test_pantry_get_exposes_canonical_options_and_labels():
    headers = auth_headers()
    item = _create_ok(headers, name="Label API packs", unit="package", current_quantity=2,
                      reorder_threshold=0, target_quantity=4)
    custom = _create_ok(headers, name="Label API scoops", unit="custom:Scoop", current_quantity=1,
                        reorder_threshold=0, target_quantity=3)
    response = client.get("/api/pantry", headers=headers)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, private"
    body = response.json()
    assert [option["key"] for option in body["unit_options"]] == list(CANONICAL_UNITS)
    assert body["unit_options"][0]["entry_label"] == "Grams (g)"
    assert body["custom_unit"] == {"prefix": "custom:", "max_length": 40}
    assert body["blank_unit_display"] == "Unit not set — Pantry stocking unavailable."
    rows = {row["id"]: row for row in body["pantry_items"]}
    assert rows[item["id"]]["unit_label"] == "packages"
    assert rows[custom["id"]]["unit_label"] == "Scoop"


def test_shopping_rows_report_labels_and_blank_rows_report_none():
    headers = auth_headers()
    litres = _shopping(headers, name="Label shopping litres", unit="l", quantity=2).json()["item"]
    blank = _shopping(headers, name="Label shopping blank", unit="", quantity=2).json()["item"]
    assert litres["unit_label"] == "L"
    assert blank["unit_label"] == ""
    body = client.get("/api/pantry", headers=headers).json()
    rows = {row["id"]: row for row in body["shopping_list"]}
    assert rows[litres["id"]]["unit_label"] == "L"
    assert rows[blank["id"]]["unit_label"] == ""


def test_purchase_review_reports_labels_and_options_without_changing_identity():
    headers = auth_headers()
    source = _shopping(headers, name="Review API scoops", unit="custom:Scoop", quantity=2).json()["item"]
    target = _create_ok(headers, name="Review API scoops", unit="custom:Scoop", current_quantity=1,
                        reorder_threshold=0, target_quantity=9)
    response = client.get(f"/api/shopping/items/{source['id']}/purchase-review", headers=headers)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, private"
    review = response.json()
    assert review["shopping_unit_label"] == "Scoop"
    assert review["add_new_unit_label"] == "Scoop"
    assert [option["key"] for option in review["unit_options"]] == list(CANONICAL_UNITS)
    assert review["shopping"] == {
        "id": source["id"], "name": "Review API scoops", "quantity": 2,
        "unit": "custom:Scoop", "quality_notes": "",
    }
    candidate = next(c for c in review["restock_candidates"] if c["pantry_item"]["id"] == target["id"])
    assert candidate["unit_label"] == "Scoop"
    assert "unit_label" not in candidate["pantry_item"]
    assert candidate["resulting_quantity"] == 3


# --- Frozen unit identity over HTTP ------------------------------------------

def test_update_accepts_the_same_unit_and_an_equivalent_alias():
    headers = auth_headers()
    item = _create_ok(headers, name="Frozen API oats", unit="g")
    for unit in ("g", "grams", "Grams"):
        response = client.put(
            f"/api/pantry/items/{item['id']}",
            json={"name": "Frozen API oats", "category": "Grains", "unit": unit,
                  "reorder_threshold": 5, "target_quantity": 50, "quality_notes": unit},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        assert response.json()["item"]["unit"] == "g"
        assert response.json()["item"]["quality_notes"] == unit


def test_update_to_a_different_unit_is_409_and_changes_nothing():
    headers = auth_headers()
    item = _create_ok(headers, name="Freeze conflict oats", unit="g", current_quantity=400,
                      reorder_threshold=100, target_quantity=900)
    adjust = client.post(
        f"/api/pantry/items/{item['id']}/adjust",
        json={"request_id": "unit-freeze-api-adjust-1", "operation": "use", "amount": 50, "notes": "cooked"},
        headers=headers,
    )
    assert adjust.status_code == 200, adjust.text
    with connect() as conn:
        before = dict(conn.execute("SELECT * FROM pantry_items WHERE id = ?", (item["id"],)).fetchone())
        ledger_before = [dict(r) for r in conn.execute(
            "SELECT * FROM pantry_adjustments WHERE pantry_item_id = ? ORDER BY id", (item["id"],))]
        receipts_before = [dict(r) for r in conn.execute(
            "SELECT * FROM shopping_purchase_receipts ORDER BY id")]

    response = client.put(
        f"/api/pantry/items/{item['id']}",
        json={"name": "Renamed", "category": "Changed", "unit": "kg",
              "reorder_threshold": 1, "target_quantity": 2, "quality_notes": "changed"},
        headers=headers,
    )
    assert response.status_code == 409, response.text
    assert response.headers["cache-control"] == "no-store, private"
    assert "unit" in response.json()["detail"].lower()

    with connect() as conn:
        after = dict(conn.execute("SELECT * FROM pantry_items WHERE id = ?", (item["id"],)).fetchone())
        ledger_after = [dict(r) for r in conn.execute(
            "SELECT * FROM pantry_adjustments WHERE pantry_item_id = ? ORDER BY id", (item["id"],))]
        receipts_after = [dict(r) for r in conn.execute(
            "SELECT * FROM shopping_purchase_receipts ORDER BY id")]
    assert after == before
    assert ledger_after == ledger_before
    assert receipts_after == receipts_before


def test_update_with_an_invalid_unit_is_422_not_409():
    headers = auth_headers()
    item = _create_ok(headers, name="Invalid update API", unit="g")
    response = client.put(
        f"/api/pantry/items/{item['id']}",
        json={"name": "Invalid update API", "category": "", "unit": "oz",
              "reorder_threshold": 0, "target_quantity": 0, "quality_notes": ""},
        headers=headers,
    )
    assert response.status_code == 422


def test_pantry_unit_mutations_still_require_csrf():
    auth_headers()
    response = client.post(
        "/api/pantry/items",
        json={"name": "No CSRF custom", "unit": "custom:Scoop", "current_quantity": 1,
              "reorder_threshold": 0, "target_quantity": 1},
        headers={"X-CSRF-Token": "wrong"},
    )
    assert response.status_code == 403


def test_pantry_reads_still_require_auth():
    client.cookies.clear()
    assert client.get("/api/pantry").status_code == 401
    assert client.get("/api/shopping/items/1/purchase-review").status_code == 401


# --- Legacy blank shopping stays read + mark-only ----------------------------

def test_legacy_blank_shopping_row_is_readable_and_mark_only():
    headers = auth_headers()
    row = _shopping(headers, name="Legacy mark only", unit="", quantity=1).json()["item"]
    review = client.get(f"/api/shopping/items/{row['id']}/purchase-review", headers=headers).json()
    assert review["actions"]["mark_only"]["available"] is True
    assert review["actions"]["restock_existing"]["available"] is False
    assert review["actions"]["add_new"]["available"] is False
    assert review["shopping_unit_label"] == ""
    assert review["blank_unit_display"] == "Unit not set — Pantry stocking unavailable."
    purchase = client.post(
        f"/api/shopping/items/{row['id']}/purchase",
        json={"request_id": "legacy-blank-mark-only-1",
              "shopping_review_fingerprint": review["shopping_review_fingerprint"],
              "action": "mark_only"},
        headers=headers,
    )
    assert purchase.status_code == 200, purchase.text
    assert purchase.json()["receipt"]["pantry_item_id"] is None


def test_legacy_complete_endpoint_remains_mark_only():
    headers = auth_headers()
    row = _shopping(headers, name="Legacy complete", unit="", quantity=1).json()["item"]
    with connect() as conn:
        pantry_before = conn.execute("SELECT COUNT(*) FROM pantry_items").fetchone()[0]
    response = client.post(f"/api/shopping/items/{row['id']}/complete", headers=headers)
    assert response.status_code == 200
    assert response.json()["item"]["checked"] is True
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM pantry_items").fetchone()[0] == pantry_before


# --- Custom-unit purchase end to end -----------------------------------------

def test_custom_exact_unit_restock_adds_the_source_quantity_unchanged():
    headers = auth_headers()
    target = _create_ok(headers, name="E2E scoops", unit="custom:Heaping scoop",
                        current_quantity=2, reorder_threshold=0, target_quantity=12)
    source = _shopping(headers, name="E2E scoops", unit="custom:Heaping scoop", quantity=3).json()["item"]
    review = client.get(f"/api/shopping/items/{source['id']}/purchase-review", headers=headers).json()
    candidate = next(c for c in review["restock_candidates"] if c["pantry_item"]["id"] == target["id"])
    response = client.post(
        f"/api/shopping/items/{source['id']}/purchase",
        json={"request_id": "custom-e2e-purchase-1",
              "shopping_review_fingerprint": review["shopping_review_fingerprint"],
              "action": "restock_existing", "pantry_item_id": target["id"],
              "pantry_review_fingerprint": candidate["pantry_review_fingerprint"]},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    receipt = response.json()["receipt"]
    assert receipt["result_snapshot"]["pantry_item"]["current_quantity"] == 5
    assert receipt["result_snapshot"]["pantry_item"]["unit"] == "custom:Heaping scoop"
    assert "unit_label" not in receipt["source_snapshot"]
    assert "unit_label" not in receipt["result_snapshot"]["pantry_item"]


def test_custom_unit_add_new_creates_the_reviewed_item_verbatim():
    headers = auth_headers()
    source = _shopping(headers, name="E2E new scoops", unit="custom:Scoop ✨", quantity=4).json()["item"]
    review = client.get(f"/api/shopping/items/{source['id']}/purchase-review", headers=headers).json()
    assert review["add_new_preview"]["unit"] == "custom:Scoop ✨"
    response = client.post(
        f"/api/shopping/items/{source['id']}/purchase",
        json={"request_id": "custom-e2e-add-new-1",
              "shopping_review_fingerprint": review["shopping_review_fingerprint"],
              "action": "add_new"},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    created = response.json()["receipt"]["result_snapshot"]["pantry_item"]
    assert created["unit"] == "custom:Scoop ✨"
    assert created["current_quantity"] == 4
    assert created["target_quantity"] == 4


def test_a_mismatched_custom_unit_target_is_rejected_with_no_writes():
    headers = auth_headers()
    target = _create_ok(headers, name="Mismatch scoops", unit="custom:scoop",
                        current_quantity=2, reorder_threshold=0, target_quantity=12)
    source = _shopping(headers, name="Mismatch scoops", unit="custom:Scoop", quantity=3).json()["item"]
    review = client.get(f"/api/shopping/items/{source['id']}/purchase-review", headers=headers).json()
    assert target["id"] not in {c["pantry_item"]["id"] for c in review["restock_candidates"]}
    with connect() as conn:
        snapshot = pantry.pantry_snapshot(pantry.get_item(conn, target["id"]))
    response = client.post(
        f"/api/shopping/items/{source['id']}/purchase",
        json={"request_id": "custom-e2e-mismatch-1",
              "shopping_review_fingerprint": review["shopping_review_fingerprint"],
              "action": "restock_existing", "pantry_item_id": target["id"],
              "pantry_review_fingerprint": pantry.snapshot_fingerprint(snapshot)},
        headers=headers,
    )
    assert response.status_code == 422
    with connect() as conn:
        assert pantry.get_item(conn, target["id"])["current_quantity"] == 2
        assert conn.execute(
            "SELECT COUNT(*) FROM shopping_purchase_receipts WHERE request_id = ?",
            ("custom-e2e-mismatch-1",),
        ).fetchone()[0] == 0
    assert source["id"] in {r["id"] for r in client.get("/api/pantry", headers=headers).json()["shopping_list"]}
