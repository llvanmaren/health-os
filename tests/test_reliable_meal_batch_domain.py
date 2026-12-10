"""Transaction tests runnable without sockets; same functions used by the API."""

import copy
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.db import connect
from app.foods import insert_food


@pytest.fixture
def domain():
    from app import meal_batch

    with connect() as conn:
        conn.execute("DELETE FROM nutrition_entries")
        conn.execute("DELETE FROM nutrition_batch_operations")
        conn.execute("DELETE FROM foods")
        foods = [
            insert_food(
                conn,
                {
                    "name": f"Synthetic {i}",
                    "source": "user",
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
                },
            )
            for i in range(3)
        ]
    payload = {
        "meal": "Lunch",
        "items": [
            {
                "food_id": f["id"],
                "quantity": 1.5,
                "unit": "serving",
                "notes": "test",
                "catalog_fingerprint": f["review_fingerprint"],
            }
            for f in foods
        ],
    }

    def review(p=payload, date="2026-01-15"):
        with connect() as conn:
            return meal_batch.review_batch(
                conn, date, meal_batch.BatchReview.model_validate(p)
            )

    def commit(p=payload, r=None, key="domain-batch-0001", date="2026-01-15"):
        if r is None:
            r = review(p, date)
        with connect() as conn:
            return meal_batch.commit_batch(
                conn,
                date,
                meal_batch.BatchCommit.model_validate(
                    dict(
                        **p,
                        idempotency_key=key,
                        review_fingerprint=r["review_fingerprint"],
                    )
                ),
            )

    return payload, review, commit


def state():
    with connect() as conn:
        return tuple(
            [tuple(r) for r in conn.execute("SELECT * FROM " + table)]
            for table in (
                "nutrition_entries",
                "foods",
                "nutrition_entry_portions",
                "nutrition_batch_operations",
            )
        )


def test_review_cancel_three_rows_totals_metadata(domain):
    _p, review, commit = domain
    before = state()
    r = review()
    assert state() == before
    result = commit(r=r)
    assert len(set(result["ids"])) == 3
    assert result["diary"]["totals"] == r["totals"]
    assert r["totals"] == {
        "calories": 204,
        "protein_g": 20.4,
        "carbs_g": 39.0,
        "fat_g": 7.5,
        "fiber_g": 5.4,
        "sugar_g": 3.6,
        "saturated_fat_g": 2.1,
        "sodium_mg": 75.9,
    }
    assert len(state()[2]) == 3
    with connect() as conn:
        metadata = json.loads(
            conn.execute(
                "SELECT snapshot_json FROM nutrition_entry_portions"
            ).fetchone()[0]
        )
        assert (metadata["quantity"], metadata["unit"], metadata["grams"]) == (
            1.5,
            "serving",
            55.5,
        )
        assert metadata["food"]["source"] == "user"
        assert metadata["food"]["calories_kcal"] == 123
        assert metadata["food"]["serving_label"] == "scoop"
        assert [r[0] for r in conn.execute("SELECT use_count FROM foods")] == [1, 1, 1]


def test_replay_deleted_entry_changed_catalog(domain):
    _p, review, commit = domain
    r = review()
    first = commit(r=r)
    with connect() as conn:
        conn.execute("DELETE FROM nutrition_entries WHERE id=?", (first["ids"][0],))
        conn.execute("UPDATE foods SET calories_kcal=999")
    before = state()
    second = commit(r=r)
    assert second["ids"] == first["ids"] and second["duplicate"] is True
    assert len(second["diary"]["entries"]) == 2
    assert state() == before


@pytest.mark.parametrize(
    "change", ["order", "quantity", "notes", "meal", "snapshot", "date", "review"]
)
def test_changed_operation_conflicts(domain, change):
    p, review, commit = domain
    r = review()
    commit(r=r)
    p = copy.deepcopy(p)
    before = state()
    if change == "order":
        p["items"].reverse()
    elif change == "quantity":
        p["items"][0]["quantity"] = 2
    elif change == "notes":
        p["items"][0]["notes"] = "new"
    elif change == "meal":
        p["meal"] = "Dinner"
    elif change == "snapshot":
        p["items"][0]["catalog_fingerprint"] = "b" * 64
    elif change == "review":
        r["review_fingerprint"] = "b" * 64
    with pytest.raises(HTTPException) as error:
        commit(p, r, date="2026-01-16" if change == "date" else "2026-01-15")
    assert error.value.status_code == 409
    assert state() == before


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE foods SET calories_kcal=456",
        "UPDATE foods SET serving_quantity_g=12",
        "UPDATE foods SET source_version='changed'",
        "DELETE FROM foods",
    ],
)
def test_changed_catalog_requires_review(domain, sql):
    _p, review, commit = domain
    r = review()
    with connect() as conn:
        conn.execute(sql)
    before = state()
    with pytest.raises(HTTPException) as error:
        commit(r=r)
    assert error.value.status_code == 409
    assert state() == before


@pytest.mark.parametrize(
    "invalid",
    [
        "empty",
        "oversize",
        "quantity",
        "unit",
        "missing",
        "spoof",
        "fingerprint",
        "nan",
        "bool",
    ],
)
def test_invalid_batch_atomic(domain, invalid):
    p, _review, commit = domain
    p = copy.deepcopy(p)
    if invalid == "empty":
        p["items"] = []
    elif invalid == "oversize":
        p["items"] *= 7
    elif invalid == "quantity":
        p["items"][-1]["quantity"] = 0
    elif invalid == "unit":
        p["items"][-1]["unit"] = "cups"
    elif invalid == "missing":
        p["items"][-1]["food_id"] = 999999
    elif invalid == "spoof":
        p["items"][-1]["calories"] = 1
    elif invalid == "nan":
        p["items"][-1]["quantity"] = float("nan")
    elif invalid == "bool":
        p["items"][-1]["quantity"] = True
    else:
        p["items"][-1]["catalog_fingerprint"] = "b" * 64
    before = state()
    with pytest.raises((HTTPException, ValidationError)):
        commit(p, {"review_fingerprint": "a" * 64})
    assert state() == before


def test_late_failure_and_retry(domain):
    p, review, commit = domain
    r = review()
    before = state()
    with connect() as conn:
        conn.execute(
            f"CREATE TRIGGER meal_domain_failure BEFORE INSERT ON nutrition_entries WHEN NEW.food_id={p['items'][-1]['food_id']} BEGIN SELECT RAISE(ABORT, 'injected'); END"
        )
    try:
        import sqlite3

        with pytest.raises(sqlite3.IntegrityError):
            commit(r=r)
        assert state() == before
    finally:
        with connect() as conn:
            conn.execute("DROP TRIGGER meal_domain_failure")
    assert len(commit(r=r)["ids"]) == 3


def test_concurrent_deliberate_duplicates_and_second_operation(domain):
    p, review, commit = domain
    p["items"] = [p["items"][0]] * 3
    r = review()
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: commit(r=r), range(2)))
    assert results[0]["ids"] == results[1]["ids"]
    assert len(set(results[0]["ids"])) == 3
    assert len(state()[0]) == 3
    commit(r=r, key="operation-two")
    assert len(state()[0]) == 6


def test_legacy_metadata_absent_and_new_single_snapshot(domain):
    from app.foods import get_food, log_food_entry

    p, _, _ = domain
    with connect() as conn:
        conn.execute(
            "INSERT INTO nutrition_entries(date,meal,food_name,serving) VALUES ('2020-01-01','Lunch','Legacy','unknown')"
        )
        assert (
            conn.execute("SELECT count(*) FROM nutrition_entry_portions").fetchone()[0]
            == 0
        )
        food = get_food(conn, p["items"][0]["food_id"])
        entry = log_food_entry(
            conn,
            entry_date="2026-01-15",
            meal="Lunch",
            food=food,
            grams=37,
            serving_desc="1 scoop",
            quantity=1,
            unit="serving",
        )
        metadata = json.loads(
            conn.execute(
                "SELECT snapshot_json FROM nutrition_entry_portions WHERE entry_id=?",
                (entry,),
            ).fetchone()[0]
        )
        conn.execute("UPDATE foods SET calories_kcal=999")
        assert (
            json.loads(
                conn.execute(
                    "SELECT snapshot_json FROM nutrition_entry_portions WHERE entry_id=?",
                    (entry,),
                ).fetchone()[0]
            )
            == metadata
        )
        assert metadata["food"]["calories_kcal"] == 123
        assert (
            conn.execute(
                "SELECT calories FROM nutrition_entries WHERE food_name='Legacy'"
            ).fetchone()[0]
            == 0
        )


def test_additive_schema_rehearsal_preserves_exact_base_legacy_rows():
    import ast
    import sqlite3
    import subprocess

    from app.db_schema import SCHEMA

    source = subprocess.run(
        ["git", "show", "2fe0d75a7c601b35348ff9c4d2461ad46c78f7a9:app/db_schema.py"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    old_schema = next(
        ast.literal_eval(node.value)
        for node in ast.parse(source).body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "SCHEMA" for t in node.targets)
    )
    with sqlite3.connect(":memory:") as conn:
        conn.executescript(old_schema)
        conn.execute(
            "INSERT INTO nutrition_entries(date,meal,food_name,serving,calories) VALUES ('2020-01-01','Lunch','Synthetic legacy','original serving text',0)"
        )
        before = conn.execute("SELECT * FROM nutrition_entries").fetchall()
        conn.executescript(SCHEMA)
        conn.executescript(SCHEMA)
        assert conn.execute("SELECT * FROM nutrition_entries").fetchall() == before
        assert (
            conn.execute("SELECT count(*) FROM nutrition_entry_portions").fetchone()[0]
            == 0
        )
        assert (
            conn.execute("SELECT count(*) FROM nutrition_batch_operations").fetchone()[
                0
            ]
            == 0
        )
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
