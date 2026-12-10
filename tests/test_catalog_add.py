"""One-item use of the existing batch contract; no second receipt infrastructure."""

import copy
import re
import sqlite3
import subprocess
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.db import connect
from test_reliable_meal_batch_domain import domain, state  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE foods SET calories_kcal=999",
        "UPDATE foods SET serving_quantity_g=99",
        "UPDATE foods SET source='off'",
        "UPDATE foods SET source_version='changed'",
    ],
)
def test_one_item_snapshot_change_is_atomic(domain, sql):
    payload, review, commit = domain
    payload["items"] = payload["items"][:1]
    reviewed = review()
    with connect() as conn:
        conn.execute(sql)
    before = state()
    with pytest.raises(HTTPException) as error:
        commit(r=reviewed)
    assert error.value.status_code == 409
    assert state() == before


def test_one_item_replay_after_delete_and_favorite_then_intentional_second_add(domain):
    payload, review, commit = domain
    payload["items"] = payload["items"][:1]
    reviewed = review()
    with connect() as conn:
        conn.execute("UPDATE foods SET is_favorite=1, use_count=3")
    # Usage/favorites are deliberately absent from the nutritional fingerprint.
    first = commit(r=reviewed)
    with connect() as conn:
        conn.execute("DELETE FROM nutrition_entries")
        conn.execute("UPDATE foods SET calories_kcal=999")
    before = state()
    replay = commit(r=reviewed)
    assert replay["ids"] == first["ids"]
    assert replay["duplicate"] and not replay["diary"]["entries"]
    assert state() == before
    changed = copy.deepcopy(payload)
    changed["items"][0]["notes"] = "changed"
    with pytest.raises(HTTPException):
        commit(changed, reviewed)
    assert state() == before
    from app.foods import get_food

    with connect() as conn:
        payload["items"][0]["catalog_fingerprint"] = get_food(
            conn, payload["items"][0]["food_id"]
        )["review_fingerprint"]
    second = commit(r=review(), key="intentional-second-add")
    assert second["ids"] != first["ids"] and not second["duplicate"]
    assert len(second["diary"]["entries"]) == 1


def test_one_item_late_receipt_failure_rolls_back_usage_portion_and_entry(domain):
    payload, review, commit = domain
    payload["items"] = payload["items"][:1]
    reviewed = review()
    before = state()
    with connect() as conn:
        conn.execute(
            "CREATE TRIGGER catalog_receipt_failure BEFORE INSERT ON nutrition_batch_operations BEGIN SELECT RAISE(ABORT, 'synthetic late failure'); END"
        )
    try:
        with pytest.raises(sqlite3.IntegrityError):
            commit(r=reviewed)
        assert state() == before
    finally:
        with connect() as conn:
            conn.execute("DROP TRIGGER catalog_receipt_failure")
    assert len(commit(r=reviewed)["ids"]) == 1


def test_catalog_add_state_and_immediate_shell_upgrade():
    for file in (
        "catalog_add_state_check.mjs",
        "catalog_add_v90_service_worker_upgrade_check.mjs",
    ):
        subprocess.run(
            ["node", str(ROOT / "tests/assets" / file)],
            cwd=ROOT,
            check=True,
            capture_output=True,
        )


def test_previous_shell_fixture_matches_exact_required_base():
    previous = subprocess.check_output(
        [
            "git",
            "show",
            "e925136c74865e0124a38acb98cb743203825cd1:app/static/service-worker.js",
        ],
        cwd=ROOT,
        text=True,
    )
    fixture = (
        ROOT / "tests/assets/catalog_add_v90_service_worker_upgrade_check.mjs"
    ).read_text()
    previous_assets = re.search(r"const APP_SHELL = \[([\s\S]*?)\];", previous)[1]
    fixture_assets = re.search(r"const oldAssets = \[([\s\S]*?)\];", fixture)[1]
    assert re.findall(r"'([^']+)'", fixture_assets) == re.findall(
        r"'([^']+)'", previous_assets
    )
    assert "personal-health-os-v89" in previous
    assert (
        "const stores = new Map([['personal-health-os-v89', new Set(oldAssets)]])"
        in fixture
    )
