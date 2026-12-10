from __future__ import annotations

import hashlib
import importlib

from app import db

SCHEMA_SHA256 = "d966320a806c188c55664bce06454cb196cebef304fba722dbf59c2c0053e047"


def test_task8_database_schema_has_a_dedicated_owner() -> None:
    db_schema = importlib.import_module("app.db_schema")
    assert db_schema.SCHEMA is db.SCHEMA


def test_task8_database_schema_bytes_are_unchanged() -> None:
    db_schema = importlib.import_module("app.db_schema")
    from pathlib import Path
    additions = (Path(__file__).parent / 'contracts/personal_food_schema_additions.sql').read_text()
    # S22 moved this digest once, inside the S17 cardio block: one nullable
    # `idempotency_key` column, last in the table, plus its bounds and the
    # comment that says why (code review N7). The predecessor digest below did
    # not move, which is the proof the change is additive and touched no
    # pre-existing table.
    #
    # S27 moved it again, appending three blocks and nothing else: the three
    # read indexes the code review named (`body_metrics(date)`,
    # `workouts(date)`, `workout_sets(workout_id)`), each `CREATE INDEX IF NOT
    # EXISTS`. The predecessor digest below again did not move, which is the
    # proof no table definition, column, check or trigger changed.
    assert hashlib.sha256(additions.encode()).hexdigest() == '248638652e83a3bf277d51ba09f750a5eec038ba6a10d3c1164edb82fae71532'
    predecessor = db_schema.SCHEMA
    for block in additions.split('\n-- ADDITIVE BLOCK BOUNDARY --\n'):
        assert predecessor.count(block) == 1
        predecessor = predecessor.replace(block, '', 1)
    assert hashlib.sha256(predecessor.encode()).hexdigest() == SCHEMA_SHA256
