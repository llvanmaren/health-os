from __future__ import annotations

from contextlib import closing

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from ..auth import require_user_read_only
from ..db import connect_read_only
from .. import nutrition_knowledge as nutrient_truth

diary_router = APIRouter()
history_router = APIRouter()


def nutrition_entry_totals(rows: list[dict]) -> dict:
    return {
        "calories": int(sum(row.get("calories") or 0 for row in rows)),
        "protein_g": round(sum(row.get("protein_g") or 0 for row in rows), 1),
        "carbs_g": round(sum(row.get("carbs_g") or 0 for row in rows), 1),
        "fat_g": round(sum(row.get("fat_g") or 0 for row in rows), 1),
        "fiber_g": round(sum(row.get("fiber_g") or 0 for row in rows), 1),
        "sugar_g": round(sum(row.get("sugar_g") or 0 for row in rows), 1),
        "saturated_fat_g": round(sum(row.get("saturated_fat_g") or 0 for row in rows), 1),
        "sodium_mg": round(sum(row.get("sodium_mg") or 0 for row in rows), 1),
    }


def nutrition_entry_knowledge(rows: list[dict]) -> dict:
    """Aggregate authoritative envelopes already attached to serialized rows."""
    return nutrient_truth.aggregate(
        row.get("nutrient_knowledge", nutrient_truth.unverified(row)) for row in rows
    )


def nutrition_entries_payload(conn, entry_date: date) -> dict:
    rows = [dict(row) for row in conn.execute(
        """
        SELECT id, date, meal, food_name, serving, calories, protein_g, carbs_g, fat_g, fiber_g,
               sugar_g, saturated_fat_g, sodium_mg, food_id, source, notes, created_at
        FROM nutrition_entries
        WHERE date = ?
        ORDER BY CASE meal WHEN 'Breakfast' THEN 1 WHEN 'Lunch' THEN 2 WHEN 'Dinner' THEN 3 ELSE 4 END, id
        """,
        (str(entry_date),),
    ).fetchall()]
    # Additive metadata; historical row values stay verbatim.
    from ..entry_corrections import load_state, entry_view, UNDO_SECONDS
    import json
    import time
    for row in rows:
        view = entry_view(load_state(conn, row['id']))
        row.update(revision=view['revision'], user_corrected=view['user_corrected'])
        row["nutrient_knowledge"] = nutrient_truth.load(
            conn, "entry", row["id"], recorded_values=row
        )
    deleted = []
    for tombstone in conn.execute(
        'SELECT entry_id,revision,current_json FROM nutrition_entry_correction_state WHERE deleted_at>=?',
        (time.time() - UNDO_SECONDS,),
    ):
        old = json.loads(tombstone['current_json'])
        if old['date'] == str(entry_date):
            deleted.append(dict(id=tombstone['entry_id'], revision=tombstone['revision'], food_name=old['food_name']))
    meals = {}
    for meal in ["Breakfast", "Lunch", "Dinner", "Snacks"]:
        meal_rows = [row for row in rows if row["meal"] == meal]
        meals[meal] = {
            "entries": meal_rows,
            "totals": nutrition_entry_totals(meal_rows),
            "nutrient_knowledge": nutrition_entry_knowledge(meal_rows),
        }
    return {
        "date": str(entry_date), "entries": rows,
        "totals": nutrition_entry_totals(rows),
        "nutrient_knowledge": nutrition_entry_knowledge(rows),
        "meals": meals, "deleted_entries": deleted,
    }


@diary_router.get("/api/nutrition/{entry_date}/entries")
def get_nutrition_entries(entry_date: date, user: Annotated[dict, Depends(require_user_read_only)]) -> dict:
    with closing(connect_read_only()) as conn, conn:
        return nutrition_entries_payload(conn, entry_date)


@history_router.get("/api/history")
def history(user: Annotated[dict, Depends(require_user_read_only)], limit: Annotated[int, Query(ge=1, le=30)] = 10) -> dict:
    with closing(connect_read_only()) as conn, conn:
        # Canonical per-day nutrition, matching /api/status: a date's diary entries
        # are the source of truth when present (summed, entry-derived), and the
        # legacy nutrition_days summary is only used for dates without entries.
        # UNION ALL cannot double-count because the summary branch excludes any
        # date that already has entries. Ordering/limit apply to the merged set.
        nutrition_days = conn.execute(
            """
            WITH entry_days AS (
                SELECT date,
                       SUM(calories) AS calories,
                       ROUND(SUM(protein_g), 1) AS protein_g,
                       ROUND(SUM(carbs_g), 1) AS carbs_g,
                       ROUND(SUM(fat_g), 1) AS fat_g,
                       ROUND(SUM(fiber_g), 1) AS fiber_g,
                       MAX(created_at) AS updated_at
                FROM nutrition_entries
                GROUP BY date
            )
            SELECT date, calories, protein_g, carbs_g, fat_g, fiber_g,
                   '' AS notes, updated_at, 'entries' AS source
            FROM entry_days
            UNION ALL
            SELECT nd.date, nd.calories, nd.protein_g, nd.carbs_g, nd.fat_g, nd.fiber_g,
                   nd.notes, nd.updated_at, 'summary' AS source
            FROM nutrition_days AS nd
            WHERE NOT EXISTS (
                SELECT 1 FROM entry_days AS entries WHERE entries.date = nd.date
            )
            ORDER BY date DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        nutrition_days_payload = []
        for raw_day in nutrition_days:
            day = dict(raw_day)
            if day["source"] == "entries":
                entry_rows = [dict(row) for row in conn.execute(
                    "SELECT * FROM nutrition_entries WHERE date=? ORDER BY id",
                    (day["date"],),
                ).fetchall()]
                day["nutrient_knowledge"] = nutrient_truth.aggregate(
                    nutrient_truth.load(
                        conn, "entry", row["id"], recorded_values=row
                    )
                    for row in entry_rows
                )
            else:
                day["nutrient_knowledge"] = nutrient_truth.load(
                    conn, "day_summary", day["date"], recorded_values=day
                )
            nutrition_days_payload.append(day)
        body_metrics = conn.execute(
            """
            SELECT b.id, b.date, b.weight_kg, b.body_fat_pct, b.waist_cm, b.notes, b.created_at,
                   COALESCE(r.revision, 0) AS revision
            FROM body_metrics AS b
            LEFT JOIN body_metric_revisions AS r ON r.metric_id = b.id
            ORDER BY b.date DESC, b.id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        workouts = conn.execute(
            """
            SELECT workouts.id, workouts.date, workouts.title, workouts.notes, workouts.created_at,
                   COUNT(workout_sets.id) AS set_count
            FROM workouts
            LEFT JOIN workout_sets ON workout_sets.workout_id = workouts.id
            GROUP BY workouts.id
            ORDER BY workouts.date DESC, workouts.id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return {
        "nutrition_days": nutrition_days_payload,
        "body_metrics": [dict(row) for row in body_metrics],
        "workouts": [dict(row) for row in workouts],
    }
