"""Pure, side-effect-free Current split audit v1 read-model policy."""
from __future__ import annotations

import json
import math
import re
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Any

from pydantic import Field, TypeAdapter, ValidationError

_TEMPLATE_SETS = TypeAdapter(Annotated[int, Field(ge=1, le=12)])

UNKNOWN_FIELDS = [
    "planned_weekly_schedule", "planned_weekly_frequency", "planned_weekly_sets",
    "declared_progression_method", "muscle_groups", "movement_patterns",
    "direct_indirect_sets", "rir", "tempo", "range_of_motion", "technique",
]


def server_utc_today() -> date:
    return datetime.now(timezone.utc).date()


def _date(value: Any) -> date:
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or len(value) != 10:
        raise ValueError("invalid date")
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("invalid date")
    return parsed


def resolve_date(value: Any, *, server_today: date) -> date:
    if value is None:
        raise ValueError("date is required")
    parsed = _date(value)
    if abs((parsed - server_today).days) > 1:
        raise ValueError("date outside browser-local skew")
    return parsed


def evidence_window(as_of: date | str) -> dict:
    current = _date(as_of)
    monday = current - timedelta(days=current.weekday())
    start = monday - timedelta(days=21)
    weeks = []
    for offset in (0, 7, 14):
        week_start = start + timedelta(days=offset)
        weeks.append({
            "start": week_start.isoformat(),
            "end": (week_start + timedelta(days=6)).isoformat(),
        })
    return {
        "kind": "three_complete_monday_sunday_weeks",
        "start": weeks[0]["start"], "end": weeks[-1]["end"], "weeks": weeks,
    }


def identity(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped.casefold() if stripped else None


def parse_template_snapshot(row: Any) -> dict:
    base = {
        "source": "saved_app_setting",
        "temporal_scope": "current_snapshot_not_historical",
        "template_count": 0, "templates": [],
    }
    if row is None:
        return {"status": "not_saved", **base}
    try:
        raw = row["value"] if not isinstance(row, dict) else row.get("value")
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError
        templates = payload.get("templates")
        if not isinstance(templates, list) or not 1 <= len(templates) <= 8:
            raise ValueError
        clean = []
        seen_keys = set()
        for template in templates:
            if not isinstance(template, dict):
                raise ValueError
            key = template.get("key")
            title = template.get("title")
            exercises = template.get("exercises", [])
            if (
                not isinstance(key, str)
                or not re.fullmatch(r"[a-z0-9_-]{1,32}", key)
                or key in seen_keys
                or not isinstance(title, str)
                or not 1 <= len(title) <= 48
                or not title.strip()
                or not isinstance(exercises, list)
                or len(exercises) > 30
            ):
                raise ValueError
            seen_keys.add(key)
            clean_exercises = []
            for exercise in exercises:
                if not isinstance(exercise, dict):
                    raise ValueError
                ex_name = exercise.get("name")
                if (
                    not isinstance(ex_name, str)
                    or not 1 <= len(ex_name) <= 80
                    or not ex_name.strip()
                ):
                    raise ValueError
                sets = _TEMPLATE_SETS.validate_python(exercise.get("sets", 3))
                clean_exercises.append({"name": ex_name.strip(), "sets": sets})
            clean.append({
                "key": key, "title": title.strip(), "exercises": clean_exercises,
            })
        return {"status": "known", **base, "template_count": len(clean), "templates": clean}
    except (KeyError, TypeError, ValueError, ValidationError, json.JSONDecodeError):
        return {"status": "invalid", **base}


def unavailable_template_snapshot() -> dict:
    snapshot = parse_template_snapshot(None)
    snapshot["status"] = "storage_unavailable"
    return snapshot


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def progression_lane(sets: list[dict], *, loaded: bool) -> dict:
    by_session: dict[int, list[dict]] = {}
    for item in sets:
        try:
            session_id = item["session_id"]
            when = _date(item["date"])
        except (KeyError, TypeError, ValueError):
            continue
        reps = _finite_number(item.get("reps"))
        load = _finite_number(item.get("weight_kg"))
        if not isinstance(session_id, int) or isinstance(session_id, bool) or session_id <= 0 or reps is None or reps <= 0:
            continue
        compatible = load is not None and load > 0 if loaded else load is None or load == 0
        if not compatible:
            continue
        score = load * (1 + reps / 30) if loaded else reps
        if not math.isfinite(score):
            continue
        by_session.setdefault(session_id, []).append({
            "date": when.isoformat(), "reps": reps, "weight_kg": load, "score": score,
        })
    exposures = []
    for session_id, candidates in by_session.items():
        top = max(candidates, key=lambda x: (x["score"], x["reps"], x["weight_kg"] or 0))
        exposures.append({"session_id": session_id, **top})
    exposures.sort(key=lambda x: (x["date"], x["session_id"]))
    def evidence(item):
        if item is None:
            return None
        result = {"date": item["date"], "reps": item["reps"]}
        if loaded:
            result.update({"weight_kg": item["weight_kg"], "e1rm_kg": round(item["score"], 4)})
        return result
    relation = "insufficient"
    if len(exposures) >= 2:
        first, last = exposures[0]["score"], exposures[-1]["score"]
        relation = "same" if math.isclose(first, last, rel_tol=1e-9, abs_tol=1e-9) else ("up" if last > first else "down")
    return {
        "compatible_exposures": len(exposures),
        "earliest_top_set": evidence(exposures[0] if exposures else None),
        "latest_top_set": evidence(exposures[-1] if exposures else None),
        "relation": relation,
    }


def build_audit(*, as_of: date, template_snapshot: dict, sessions: list[dict], safety: dict) -> dict:
    window = evidence_window(as_of)
    weeks = window["weeks"]
    template_map: dict[str, dict] = {}
    if template_snapshot.get("status") == "known":
        for template in template_snapshot.get("templates", []):
            for exercise in template.get("exercises", []):
                key = identity(exercise.get("name"))
                if key is None:
                    continue
                entry = template_map.setdefault(key, {"display": exercise["name"].strip(), "occurrences": 0, "sets": 0})
                entry["occurrences"] += 1
                entry["sets"] += exercise["sets"]

    valid_sessions = []
    observed: dict[str, dict] = {}
    for session in sessions:
        try:
            sid, when = session["id"], _date(session["date"])
        except (KeyError, TypeError, ValueError):
            continue
        if not isinstance(sid, int) or isinstance(sid, bool) or sid <= 0 or not (window["start"] <= when.isoformat() <= window["end"]):
            continue
        stored_sets = session.get("sets")
        if not isinstance(stored_sets, list) or not stored_sets:
            continue
        valid_sessions.append({"id": sid, "date": when.isoformat(), "sets": stored_sets})
        seen = set()
        for set_row in stored_sets:
            if not isinstance(set_row, dict):
                continue
            reps = _finite_number(set_row.get("reps"))
            key = identity(set_row.get("exercise"))
            if key is None or reps is None or reps <= 0:
                continue
            rec = observed.setdefault(key, {"display": set_row["exercise"].strip(), "sets": [], "sessions": set(), "weeks": [{"sessions": set(), "sets": 0} for _ in weeks]})
            rec["sets"].append({**set_row, "date": when.isoformat(), "session_id": sid})
            rec["sessions"].add(sid)
            seen.add(key)
            for index, week in enumerate(weeks):
                if week["start"] <= when.isoformat() <= week["end"]:
                    rec["weeks"][index]["sets"] += 1
        for key in seen:
            for index, week in enumerate(weeks):
                if week["start"] <= when.isoformat() <= week["end"]:
                    observed[key]["weeks"][index]["sessions"].add(sid)

    coverage = []
    for key in sorted(set(template_map) | set(observed)):
        template, obs = template_map.get(key), observed.get(key)
        display = template["display"] if template else obs["display"]
        weekly = []
        for index, week in enumerate(weeks):
            wk = obs["weeks"][index] if obs else {"sessions": set(), "sets": 0}
            weekly.append({**week, "sessions": len(wk["sessions"]), "performed_sets": wk["sets"]})
        sets = obs["sets"] if obs else []
        active_weeks = sum(1 for item in weekly if item["sessions"] > 0)
        coverage.append({
            "display_name": display,
            "coverage_state": "template_and_observed" if template and obs else ("template_only" if template else "observed_only"),
            "template_occurrences": template["occurrences"] if template else 0,
            "template_sets_per_rotation": template["sets"] if template else 0,
            "planned_weekly_frequency": None, "planned_weekly_sets": None,
            "observed_by_week": weekly,
            "observed_sessions_total": len(obs["sessions"]) if obs else 0,
            "observed_performed_sets_total": len(sets), "active_week_count": active_weeks,
            "progression": {
                "external_load_e1rm": progression_lane(sets, loaded=True),
                "bodyweight_reps": progression_lane(sets, loaded=False),
            },
            "declared_progression_method": None,
        })
    valid_sessions.sort(key=lambda x: (x["date"], x["id"]))
    sessions_by_week = []
    for week in weeks:
        in_week = [s for s in valid_sessions if week["start"] <= s["date"] <= week["end"]]
        sessions_by_week.append({**week, "sessions": len(in_week), "days_with_session": len({s["date"] for s in in_week})})
    performed = sum(1 for s in valid_sessions for row in s["sets"] if isinstance(row, dict) and identity(row.get("exercise")) and (_finite_number(row.get("reps")) or 0) > 0)
    unknowns = list(UNKNOWN_FIELDS)
    if any(not any((_finite_number(row.get("reps")) or 0) > 0 for row in s["sets"] if isinstance(row, dict)) for s in valid_sessions):
        unknowns.append("stored_session_without_performed_exercise_sets")
    safety_unknown = safety.get("state") == "unknown" or any(
        code in {
            "current_profile_safety_unknown",
            "safety_storage_unavailable",
            "safety_storage_malformed",
        }
        for code in safety.get("reason_codes", [])
    )
    if safety_unknown:
        unknowns.append("current_safety_unknown")
    state = "ready" if (
        template_snapshot.get("status") == "known" and not safety_unknown
    ) else (
        "unavailable" if template_snapshot.get("status") == "storage_unavailable"
        else "partial"
    )
    return {
        "schema_version": 1, "state": state, "as_of_date": as_of.isoformat(),
        "evidence_window": window, "template_snapshot": template_snapshot,
        "observed": {
            "completed_sessions": len(valid_sessions),
            "days_with_session": len({s["date"] for s in valid_sessions}),
            "performed_sets": performed, "sessions_by_week": sessions_by_week,
            "exercises": [{"display_name": row["display_name"], "sessions": row["observed_sessions_total"], "performed_sets": row["observed_performed_sets_total"]} for row in coverage if row["observed_sessions_total"]],
        },
        "coverage": {"identity_rule": "trim_casefold_exercise_name_v1", "exercises": coverage},
        "unknowns": unknowns, "safety": safety,
        "provenance": {
            "templates": "current_saved_app_settings_snapshot",
            "sessions": "canonical_workout_rows_with_at_least_one_stored_set",
            "performed_sets": "stored_workout_sets_with_positive_reps",
            "progression": "metric_separated_earliest_latest_top_set_v1",
        },
    }
