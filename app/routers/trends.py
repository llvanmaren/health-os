"""Complete, read-only Trends observations in an explicit owner-calendar window."""
from contextlib import closing
from datetime import date, timedelta
import re
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from ..auth import require_user_read_only
from ..db import connect_read_only

router = APIRouter()


@router.get('/api/trends')
def trends(
    response: Response,
    user: Annotated[dict, Depends(require_user_read_only)],
    end_date: str,
    days: Annotated[int, Query(ge=1, le=365)],
) -> dict:
    """Inclusive dates, ascending observations; absent records are not imputed.

    Nutrition numeric fields are compatibility subtotals, not complete intake.
    Only nutrient_knowledge[key].value is a complete usable nutrient observation.
    Workouts contain stored sets, never estimated strength or substituted loads.
    """
    try:
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', end_date):
            raise ValueError
        end = date.fromisoformat(end_date)
        start = (end - timedelta(days=days - 1)).isoformat()
    except (ValueError, OverflowError):
        raise HTTPException(422, 'Use a real YYYY-MM-DD end_date and a 1–365 day window.')

    # Lazy import avoids a main/router import cycle; shared canonical readers are
    # deliberately unchanged so incumbent history/weekly behavior stays intact.
    from ..main import _read_canonical_nutrition_days, _read_readiness_checkins

    with closing(connect_read_only()) as conn, conn:
        conn.execute('BEGIN')  # All series and sidecars share one read snapshot.
        body = [dict(row) for row in conn.execute(
            'SELECT id,date,weight_kg,waist_cm,body_fat_pct FROM body_metrics '
            'WHERE date BETWEEN ? AND ? ORDER BY date,id', (start, end_date))]
        candidates = _read_canonical_nutrition_days(conn, start, end_date)
        entry_dates = {row['date'] for row in candidates if row['source'] == 'entries'}
        # The shared weekly reader emits both candidates; history's canonical
        # precedence excludes the legacy summary whenever diary entries exist.
        nutrition = sorted((row for row in candidates
                            if row['source'] == 'entries' or row['date'] not in entry_dates),
                           key=lambda row: row['date'])
        workouts = [dict(row) for row in conn.execute(
            'SELECT id,date,title FROM workouts WHERE date BETWEEN ? AND ? ORDER BY date,id',
            (start, end_date))]
        by_id = {row['id']: row for row in workouts}
        for row in workouts:
            row['sets'] = []
        for raw in conn.execute(
            'SELECT s.id,s.workout_id,s.exercise,s.set_index,s.reps,s.weight_kg,s.rpe '
            'FROM workout_sets s JOIN workouts w ON w.id=s.workout_id '
            'WHERE w.date BETWEEN ? AND ? ORDER BY w.date,w.id,s.set_index,s.id',
            (start, end_date)):
            item = dict(raw)
            by_id[item.pop('workout_id')]['sets'].append(item)
        for row in workouts:
            row['set_count'] = len(row['sets'])
        readiness = sorted(_read_readiness_checkins(conn, start, end_date), key=lambda row: row['date'])
    response.headers['Cache-Control'] = 'no-store, private'
    return {'start_date': start, 'end_date': end_date, 'days': days,
            'body_metrics': body, 'nutrition_days': nutrition,
            'workouts': workouts, 'readiness_checkins': readiness}
