"""Synthetic transaction tests for the post-log integrity boundary."""

import importlib.util
import json
import sqlite3

import pytest
from fastapi import HTTPException

from app import foods, nutrition_knowledge as nk
from app.db_schema import SCHEMA

NUTRIENTS = (
    "calories",
    "protein_g",
    "carbs_g",
    "fat_g",
    "fiber_g",
    "sugar_g",
    "saturated_fat_g",
    "sodium_mg",
)


@pytest.fixture
def domain():
    assert importlib.util.find_spec("app.entry_corrections"), (
        "Missing correction contract"
    )
    from app import entry_corrections as edits

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    food = {
        "id": None,
        "name": "Synthetic oats",
        "source": "user",
        "source_id": "test",
        "calories_kcal": 123,
        "protein_g": 12.3,
        "carbs_g": 23.4,
        "fat_g": 4.5,
        "fiber_g": 3.2,
        "sugar_g": 2.1,
        "saturated_fat_g": 1.2,
        "sodium_mg": 45.6,
        "serving_quantity_g": 37,
        "serving_label": "scoop",
    }
    entry_id = foods.log_food_entry(
        conn,
        entry_date="2026-09-08",
        meal="Lunch",
        food=food,
        grams=55.5,
        serving_desc="1.5 scoops",
        notes="original",
        quantity=1.5,
        unit="serving",
    )
    conn.commit()
    yield edits, conn, entry_id
    conn.close()


def row(conn, entry_id):
    result = conn.execute(
        "SELECT * FROM nutrition_entries WHERE id=?", (entry_id,)
    ).fetchone()
    return dict(result) if result else None


def request(**overrides):
    return dict(
        action="edit",
        expected_revision=0,
        date="2026-09-08",
        meal="Lunch",
        notes="original",
        quantity=1.5,
        unit="serving",
        **overrides,
    )


def save(domain, payload=None, key="correction-test-0001"):
    edits, conn, entry_id = domain
    model = edits.ChangeRequest.model_validate(payload or request())
    preview = edits.preview_change(conn, entry_id, model)
    conn.commit()
    body = edits.CommitChange.model_validate(
        dict(
            **model.model_dump(),
            idempotency_key=key,
            review_fingerprint=preview["review_fingerprint"],
        )
    )
    with conn:
        result = edits.commit_change(conn, entry_id, body)
    return result, body


def test_structured_scales_all_eight_from_frozen_basis(domain):
    _edits, conn, entry_id = domain
    result, _ = save(domain, dict(request(), quantity=3))
    assert {k: row(conn, entry_id)[k] for k in NUTRIENTS} == {
        "calories": 137,
        "protein_g": 13.7,
        "carbs_g": 26.0,
        "fat_g": 5.0,
        "fiber_g": 3.6,
        "sugar_g": 2.3,
        "saturated_fat_g": 1.3,
        "sodium_mg": 50.6,
    }
    assert result["revision"] == 1
    assert row(conn, entry_id)["source"] == "user"
    assert result["entry"]["user_corrected"] is True


def test_structured_scaling_keeps_sidecar_free_legacy_knowledge_unverified(domain):
    edits, conn, entry_id = domain
    conn.execute(
        "DELETE FROM nutrition_knowledge WHERE entity_kind='entry' AND entity_key=?",
        (str(entry_id),),
    )
    conn.commit()
    before = edits.load_state(conn, entry_id)["nutrient_knowledge"]
    assert all(before[key]["unverified_count"] == 1 for key in NUTRIENTS)
    result, _ = save(domain, dict(request(), quantity=3), key="legacy-structured-scale")
    assert all(
        result["entry"]["nutrient_knowledge"][key]["value"] is None
        and result["entry"]["nutrient_knowledge"][key]["unverified_count"] == 1
        for key in NUTRIENTS
    )
    assert edits.load_state(conn, entry_id)["nutrient_knowledge"] == nk.load(conn, "entry", entry_id)


def test_knowledge_survives_scaling_delete_restore_and_persisted_state(domain):
    edits, conn, entry_id = domain
    original = nk.load(conn, "entry", entry_id)
    scaled, _ = save(domain, dict(request(), quantity=3), key="truth-scale")
    scaled_row = row(conn, entry_id)
    assert {
        key: scaled["entry"]["nutrient_knowledge"][key]["value"]
        for key in NUTRIENTS
    } == {key: scaled_row[key] for key in NUTRIENTS}

    deleted, _ = save(
        domain,
        dict(request(), action="delete", expected_revision=1, quantity=3),
        key="truth-delete",
    )
    assert deleted["entry"] is None
    assert nk.load(conn, "entry", entry_id)["calories"]["value"] is None

    restored, _ = save(
        domain,
        dict(request(), action="restore", expected_revision=2, quantity=3),
        key="truth-restore",
    )
    restored_row = row(conn, entry_id)
    assert {
        key: restored["entry"]["nutrient_knowledge"][key]["value"]
        for key in NUTRIENTS
    } == {key: restored_row[key] for key in NUTRIENTS}
    assert edits.load_state(conn, entry_id)["nutrient_knowledge"] == nk.load(
        conn, "entry", entry_id
    )
    assert original["calories"]["known_count"] == 1


def test_noop_preserves_complete_row_and_portion(domain):
    _, conn, entry_id = domain
    before = row(conn, entry_id)
    portion = conn.execute("SELECT * FROM nutrition_entry_portions").fetchall()
    result, _ = save(domain)
    assert row(conn, entry_id) == before
    assert conn.execute("SELECT * FROM nutrition_entry_portions").fetchall() == portion
    assert result["revision"] == 0


@pytest.mark.parametrize("legacy", [False, True])
def test_repeated_edits_never_accumulate_rounding_drift(domain, legacy):
    _, conn, entry_id = domain
    original = row(conn, entry_id)
    if legacy:
        conn.execute("DELETE FROM nutrition_entry_portions")
        conn.commit()
    for revision, factor in enumerate([1.333, 0.271, 4.1, 1]):
        payload = dict(request(), expected_revision=revision)
        if legacy:
            payload.update(quantity=None, unit=None, multiplier=factor)
        else:
            payload["quantity"] = 1.5 * factor
        save(domain, payload, key=f"drift-key-{revision}")
    assert {k: row(conn, entry_id)[k] for k in NUTRIENTS} == {
        k: original[k] for k in NUTRIENTS
    }


def test_move_returns_both_dates_and_summary_fallback(domain):
    _, conn, entry_id = domain
    conn.execute("INSERT INTO nutrition_days(date,calories) VALUES ('2026-09-08',900)")
    conn.commit()
    result, _ = save(domain, dict(request(), date="2026-09-09"))
    assert result["contexts"]["2026-09-08"]["summary"]["calories"] == 900
    assert result["contexts"]["2026-09-08"]["summary"]["source"] == "summary"
    assert result["contexts"]["2026-09-08"]["diary"]["entries"] == []
    assert result["contexts"]["2026-09-09"]["diary"]["entries"][0]["id"] == entry_id


@pytest.mark.parametrize("action", ["edit", "delete"])
def test_stale_edit_or_delete_fails_without_mutation(domain, action):
    edits, conn, entry_id = domain
    save(domain, dict(request(), notes="corrected"))
    before = conn.total_changes
    with pytest.raises(HTTPException) as exc:
        edits.preview_change(
            conn,
            entry_id,
            edits.ChangeRequest.model_validate(dict(request(), action=action)),
        )
    assert exc.value.status_code == 409
    assert conn.total_changes == before


def test_exact_replay_after_later_edit_returns_current_state(domain):
    edits, conn, entry_id = domain
    first, body = save(domain, dict(request(), quantity=3))
    save(
        domain,
        dict(request(), expected_revision=1, notes="later"),
        key="later-edit-key",
    )
    with conn:
        replay = edits.commit_change(conn, entry_id, body)
    assert replay["operation_id"] == first["operation_id"]
    assert replay["entry"]["notes"] == "later"
    assert replay["revision"] == 2


def test_delete_undo_identity_metadata_and_replay_do_not_resurrect(domain):
    edits, conn, entry_id = domain
    original = row(conn, entry_id)
    portion = conn.execute(
        "SELECT snapshot_json FROM nutrition_entry_portions"
    ).fetchone()[0]
    _deleted, body = save(domain, dict(request(), action="delete"))
    assert row(conn, entry_id) is None
    with conn:
        assert edits.commit_change(conn, entry_id, body)["entry"] is None
    assert row(conn, entry_id) is None
    restored, _ = save(
        domain,
        dict(request(), action="restore", expected_revision=1),
        key="undo-test-key",
    )
    assert row(conn, entry_id) == original
    assert restored["revision"] == 2
    assert (
        conn.execute("SELECT snapshot_json FROM nutrition_entry_portions").fetchone()[0]
        == portion
    )
    with conn:
        edits.commit_change(conn, entry_id, body)
    assert row(conn, entry_id) == original


def test_ledger_cannot_be_changed_or_deleted(domain):
    _, conn, _ = domain
    save(domain, dict(request(), notes="corrected"))
    for sql in [
        "DELETE FROM nutrition_entry_corrections",
        "UPDATE nutrition_entry_corrections SET action='delete'",
    ]:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql)
        conn.rollback()


def test_atomic_late_failure_rolls_back_everything(domain):
    _, conn, entry_id = domain
    original = row(conn, entry_id)
    conn.execute(
        "CREATE TRIGGER fail_correction BEFORE INSERT ON nutrition_entry_corrections BEGIN SELECT RAISE(ABORT, 'injected'); END"
    )
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError, match="injected"):
        save(domain, dict(request(), quantity=3))
    assert row(conn, entry_id) == original
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM nutrition_entry_correction_state"
        ).fetchone()[0]
        == 0
    )


def test_catalog_never_used_to_correct_snapshot(domain):
    _, conn, entry_id = domain
    conn.execute("DROP TABLE foods")
    conn.commit()
    save(domain, dict(request(), quantity=3))
    assert row(conn, entry_id)["calories"] == 137


def test_commit_rechecks_review_under_lock(domain):
    edits, conn, entry_id = domain
    model = edits.ChangeRequest.model_validate(request())
    review = edits.preview_change(conn, entry_id, model)
    save(domain, dict(request(), notes="other tab"))
    body = edits.CommitChange.model_validate(
        dict(
            **model.model_dump(),
            idempotency_key="stale-review-key",
            review_fingerprint=review["review_fingerprint"],
        )
    )
    with conn, pytest.raises(HTTPException) as exc:
        edits.commit_change(conn, entry_id, body)
    assert exc.value.status_code == 409


def test_legacy_multiplier_does_not_parse_serving(domain):
    _, conn, entry_id = domain
    conn.execute("DELETE FROM nutrition_entry_portions")
    conn.execute(
        "UPDATE nutrition_entries SET serving='unknown 999 cups' WHERE id=?",
        (entry_id,),
    )
    conn.commit()
    before = row(conn, entry_id)
    save(domain, dict(request(), quantity=None, unit=None, multiplier=2))
    assert row(conn, entry_id)["calories"] == before["calories"] * 2


def test_repeat_rejects_intervening_correction(domain):
    from app import main

    _, conn, entry_id = domain
    preview = main.build_repeat_preview(conn, entry_id)
    save(domain, dict(request(), quantity=3))
    with conn, pytest.raises(HTTPException) as exc:
        main.confirm_repeat_nutrition_entry(
            conn,
            entry_id,
            main.RepeatEntryRequest(
                idempotency_key="repeat-race-key",
                expected_revision=preview.get("revision", 0),
            ),
        )
    assert exc.value.status_code == 409


def test_copy_review_binds_entry_revision(domain):
    from app import main

    _, conn, _ = domain
    p = main.CopyNutritionRequest(source_date="2026-09-08", target_date="2026-09-09")
    before = main.plan_nutrition_copy(conn, p)
    assert "review_fingerprint" in before
    save(domain, dict(request(), notes="other tab"))
    assert (
        main.plan_nutrition_copy(conn, p)["review_fingerprint"]
        != before["review_fingerprint"]
    )


def test_repeat_preserves_structured_basis(domain):
    from app import main

    _, conn, entry_id = domain
    with conn:
        result = main.confirm_repeat_nutrition_entry(
            conn,
            entry_id,
            main.RepeatEntryRequest(
                idempotency_key="repeat-portion-key", expected_revision=0
            ),
        )
    assert conn.execute(
        "SELECT snapshot_json FROM nutrition_entry_portions WHERE entry_id=?",
        (result["id"],),
    ).fetchone()


def test_recovery_window_expires(domain, monkeypatch):
    edits, _, _ = domain
    monkeypatch.setattr(edits.time, "time", lambda: 1000)
    save(domain, dict(request(), action="delete"))
    monkeypatch.setattr(edits.time, "time", lambda: 1601)
    with pytest.raises(HTTPException) as exc:
        save(
            domain,
            dict(request(), action="restore", expected_revision=1),
            key="expired-undo-key",
        )
    assert exc.value.status_code == 409


def test_reviewed_replacement_preserves_original_attribution_and_audit(domain):
    edits, conn, entry_id = domain
    original = row(conn, entry_id)
    replacement = dict(
        food_name="Reviewed replacement",
        serving="measured portion",
        **{k: 10 for k in NUTRIENTS},
    )
    save(
        domain,
        dict(
            request(),
            action="replace",
            replacement=replacement,
            quantity=None,
            unit=None,
        ),
    )
    assert row(conn, entry_id)["food_name"] == "Reviewed replacement"
    assert row(conn, entry_id)["source"] == original["source"]
    basis = json.loads(
        conn.execute(
            "SELECT basis_json FROM nutrition_entry_correction_state"
        ).fetchone()[0]
    )
    assert basis["entry"] == original
    save(
        domain,
        dict(request(), expected_revision=1, quantity=None, unit=None, multiplier=2),
        key="replacement-scale",
    )
    assert row(conn, entry_id)["calories"] == 20
    knowledge = nk.load(conn, "entry", entry_id)
    assert all(knowledge[key]["value"] == 20 for key in NUTRIENTS)
    assert edits.load_state(conn, entry_id)["nutrient_knowledge"] == knowledge


def test_correction_routes_are_protected_and_present():
    from app.main import app

    paths = app.openapi()["paths"]
    assert "/api/nutrition/entries/{entry_id}/correction" in paths
    assert "/api/nutrition/entries/{entry_id}/correction-review" in paths


def test_copy_commit_rejects_changed_review(domain):
    from app import main

    edits, conn, _ = domain
    p = main.CopyNutritionRequest(source_date="2026-09-08", target_date="2026-09-09")
    review = main.plan_nutrition_copy(conn, p)
    save(domain, dict(request(), notes="changed"))
    assert hasattr(edits, "commit_copy"), "Missing reviewed atomic copy"
    with conn, pytest.raises(HTTPException) as exc:
        edits.commit_copy(
            conn,
            main.CopyNutritionRequest(
                **p.model_dump(exclude_none=True),
                idempotency_key="copy-stale-key",
                review_fingerprint=review["review_fingerprint"],
            ),
        )
    assert exc.value.status_code == 409


def test_duplicate_of_corrected_duplicate_retains_scaling_basis(domain):
    from app import main

    edits, conn, entry_id = domain
    save(domain, dict(request(), quantity=3))
    with conn:
        one = main.confirm_repeat_nutrition_entry(
            conn,
            entry_id,
            main.RepeatEntryRequest(
                idempotency_key="duplicate-first", expected_revision=1
            ),
        )
    with conn:
        two = main.confirm_repeat_nutrition_entry(
            conn,
            one["id"],
            main.RepeatEntryRequest(
                idempotency_key="duplicate-second", expected_revision=0
            ),
        )
    assert (
        edits.entry_view(edits.load_state(conn, two["id"]))["amount"]["quantity"] == 3
    )


def test_copy_replay_after_deletion_never_recreates(domain):
    from app import main

    edits, conn, _ = domain
    payload = main.CopyNutritionRequest(
        source_date="2026-09-08", target_date="2026-09-09"
    )
    review = main.plan_nutrition_copy(conn, payload)
    body = main.CopyNutritionRequest(
        **payload.model_dump(exclude_none=True),
        review_fingerprint=review["review_fingerprint"],
        idempotency_key="copy-replay-key",
    )
    conn.commit()  # End the read-only preview before the independent write request.
    with conn:
        first = edits.commit_copy(conn, body)
    conn.execute("DELETE FROM nutrition_entries")
    conn.commit()
    with conn:
        replay = edits.commit_copy(conn, body)
    assert replay["ids"] == first["ids"]
    assert conn.execute("SELECT COUNT(*) FROM nutrition_entries").fetchone()[0] == 0


def test_additive_exact_v88_schema_rehearsal():
    import ast
    import subprocess

    source = subprocess.check_output(
        ["git", "show", "88edec06fccd1d60b3544a594091366da24754f9:app/db_schema.py"],
        text=True,
    )
    schema = next(
        ast.literal_eval(node.value)
        for node in ast.parse(source).body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "SCHEMA" for t in node.targets)
    )
    conn = sqlite3.connect(":memory:")
    conn.executescript(schema)
    conn.execute(
        "INSERT INTO nutrition_entries(date,meal,food_name,serving) VALUES ('2026-09-08','Lunch','Legacy','opaque text')"
    )
    before = conn.execute("SELECT * FROM nutrition_entries").fetchall()
    conn.executescript(SCHEMA)
    conn.executescript(SCHEMA)
    assert conn.execute("SELECT * FROM nutrition_entries").fetchall() == before
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM nutrition_entry_correction_state"
        ).fetchone()[0]
        == 0
    )
    assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    conn.close()


@pytest.mark.parametrize("kind", ["copy", "repeat"])
def test_reuse_preview_owns_one_database_snapshot(domain, kind):
    from app import main

    _, conn, entry_id = domain
    assert not conn.in_transaction
    if kind == "repeat":
        main.build_repeat_preview(conn, entry_id)
    else:
        main.plan_nutrition_copy(
            conn,
            main.CopyNutritionRequest(
                source_date="2026-09-08", target_date="2026-09-09"
            ),
        )
    assert conn.in_transaction, "Nutrients and revision must be read in one snapshot"


@pytest.mark.parametrize("kind", ["copy", "repeat"])
def test_real_intervening_writer_cannot_mix_preview_nutrients_and_revision(
    domain, tmp_path, kind
):
    from app import main

    edits, seed, entry_id = domain
    path = tmp_path / "synthetic-race.db"
    writer = sqlite3.connect(path)
    writer.row_factory = sqlite3.Row
    seed.backup(writer)
    writer.execute("PRAGMA journal_mode=WAL")
    payload = edits.ChangeRequest.model_validate(dict(request(), quantity=3))
    review = edits.preview_change(writer, entry_id, payload)
    body = edits.CommitChange.model_validate(
        dict(
            **payload.model_dump(),
            review_fingerprint=review["review_fingerprint"],
            idempotency_key="racing-edit-key",
        )
    )

    class InterleavedReader(sqlite3.Connection):
        fired = False

        def execute(self, sql, parameters=()):
            if (
                not self.fired
                and "SELECT * FROM nutrition_entry_correction_state" in sql
            ):
                self.fired = True
                with writer:
                    edits.commit_change(writer, entry_id, body)
            return super().execute(sql, parameters)

    reader = sqlite3.connect(path, factory=InterleavedReader)
    reader.row_factory = sqlite3.Row
    if kind == "repeat":
        reviewed = main.build_repeat_preview(reader, entry_id)
        assert reviewed["totals"]["calories"] == 68
        assert reviewed["revision"] == 0
        with writer, pytest.raises(HTTPException) as exc:
            main.confirm_repeat_nutrition_entry(
                writer,
                entry_id,
                main.RepeatEntryRequest(
                    expected_revision=reviewed["revision"],
                    idempotency_key="racing-repeat",
                ),
            )
        assert exc.value.status_code == 409
    else:
        copy = main.CopyNutritionRequest(
            source_date="2026-09-08", target_date="2026-09-09"
        )
        reviewed = main.plan_nutrition_copy(reader, copy)
        assert reviewed["totals"]["calories"] == 68
        with writer, pytest.raises(HTTPException) as exc:
            edits.commit_copy(
                writer,
                main.CopyNutritionRequest(
                    **copy.model_dump(exclude_none=True),
                    review_fingerprint=reviewed["review_fingerprint"],
                    idempotency_key="racing-copy-key",
                ),
            )
        assert exc.value.status_code == 409
    reader.close()
    writer.close()


@pytest.mark.parametrize("same_key", [True, False])
def test_concurrent_corrections_serialize_without_partial_or_duplicate_writes(
    domain, tmp_path, same_key
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    edits, seed, entry_id = domain
    path = tmp_path / "concurrent-correction.db"
    with sqlite3.connect(path) as target:
        seed.backup(target)
        target.execute("PRAGMA journal_mode=WAL")
    payload = edits.ChangeRequest.model_validate(dict(request(), quantity=3))
    review = edits.preview_change(seed, entry_id, payload)
    barrier = Barrier(2)

    def submit(index):
        conn = sqlite3.connect(path, timeout=5)
        conn.row_factory = sqlite3.Row
        body = edits.CommitChange.model_validate(
            dict(
                **payload.model_dump(),
                review_fingerprint=review["review_fingerprint"],
                idempotency_key=f"concurrent-key-{0 if same_key else index}",
            )
        )
        barrier.wait(timeout=5)
        try:
            with conn:
                return edits.commit_change(conn, entry_id, body)
        except HTTPException as error:
            return error.status_code
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, [0, 1]))
    if same_key:
        assert results[0]["operation_id"] == results[1]["operation_id"]
        assert sorted(r["duplicate"] for r in results) == [False, True]
    else:
        assert 409 in results
    with sqlite3.connect(path) as conn:
        assert (
            conn.execute("SELECT COUNT(*) FROM nutrition_entry_corrections").fetchone()[
                0
            ]
            == 1
        )
        assert (
            conn.execute(
                "SELECT calories FROM nutrition_entries WHERE id=?", (entry_id,)
            ).fetchone()[0]
            == 137
        )


def test_copy_source_removal_is_explicit_stale_review(domain):
    from app import main

    edits, conn, _ = domain
    payload = main.CopyNutritionRequest(
        source_date="2026-09-08", target_date="2026-09-09"
    )
    review = main.plan_nutrition_copy(conn, payload)
    conn.commit()
    conn.execute("DELETE FROM nutrition_entries")
    conn.commit()
    with conn, pytest.raises(HTTPException) as exc:
        edits.commit_copy(
            conn,
            main.CopyNutritionRequest(
                **payload.model_dump(exclude_none=True),
                review_fingerprint=review["review_fingerprint"],
                idempotency_key="removed-copy-source",
            ),
        )
    assert exc.value.status_code == 409
