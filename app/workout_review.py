"""Deterministic workout observations from logged sets (issue #27, issue #50).

Two read-only, side-effect-free views over stored sets share one set of "compare
like with like" invariants:

* :func:`build_review` — the post-workout review (issue #27 v0): given a
  just-finished workout and each exercise's prior *logged* exposures, a
  per-exercise comparison — personal record / progress / stall / regression /
  first-time — plus a conservative, clearly-labelled next-session suggestion.
* :func:`build_targets` — the pre-workout "Suggested next" top-set target
  (issue #50 Release 1 follow-up): for each exercise about to be trained, a
  conservative target grounded only in that exercise's prior logged top sets,
  surfaced read-only after an explicit Start/Resume and never auto-filled.

Design invariants (see issue #27 boundaries and issue #50 delivery rules):

- Pure and side-effect free. Every number comes from stored sets; the FastAPI
  endpoint only reads the database and passes rows in. Nothing here mutates
  templates or historical workouts.
- Missing history is reported as "first time", never zero or failure. Data is
  never invented (no readiness/HRV/RPE guessing).
- One coherent metric per exercise. A loaded set (positive weight) is compared by
  estimated 1RM against *loaded* prior exposures only; a bodyweight / zero-load
  set is compared by reps against *bodyweight* prior exposures only. Estimated
  1RM magnitudes in kg are never compared with raw rep counts, and an explicit
  ``0 kg`` is bodyweight — never a 0.0 kg e1RM. If no compatible prior exists the
  exercise is "first time" for that metric rather than a cross-metric trend.
- Suggestions are deterministic recommendations only — the caller/UI must label
  them as such and never auto-apply them to templates.
"""

from __future__ import annotations

# How many prior exposures of an exercise to consider when deciding a PR. A PR is
# measured against the best set inside this recent window, not all of history, so
# the review stays about recent trend rather than a lifetime lookup.
MAX_PRIOR_EXPOSURES = 5

_OBSERVATIONS = ("pr", "progress", "stall", "regression", "first_time")


def estimated_one_rep_max(weight_kg, reps):
    """Epley estimated one-rep max, rounded to 0.1 kg.

    Returns None when the load or rep count cannot produce a meaningful estimate
    (missing weight, missing/zero/negative reps). This is the shared helper also
    used by ``/api/status`` exercise progression, so its contract is unchanged;
    the review module additionally gates it behind :func:`_loaded` so a 0 kg set
    is treated as bodyweight rather than an e1RM of 0.0.
    """
    if weight_kg is None or reps is None or reps <= 0:
        return None
    return round(weight_kg * (1 + reps / 30), 1)


def _loaded(weight) -> bool:
    """True only when a set carries external load (a positive weight).

    ``None`` (never entered) and an explicit ``0`` (bodyweight / no added load)
    both mean "no load", so both use the rep metric — never a 0.0 kg e1RM.
    """
    return weight is not None and weight > 0


def _fmt_num(value) -> str:
    """Trim a trailing ``.0`` so 80.0 -> "80" and 77.5 -> "77.5"."""
    number = float(value)
    if number == int(number):
        return str(int(number))
    return str(round(number, 2))


def _fmt_load(top: dict) -> str:
    if not _loaded(top["weight_kg"]):
        return "bodyweight"
    return f"{_fmt_num(top['weight_kg'])} kg"


def _fmt_set(top: dict) -> str:
    if not _loaded(top["weight_kg"]):
        return f"{top['reps']} reps"
    return f"{_fmt_num(top['weight_kg'])} kg × {top['reps']}"


def _performed(sets):
    """Performed sets only — those with a positive rep count."""
    return [item for item in sets if item.get("reps") is not None and item.get("reps") > 0]


def _best_loaded(sets):
    """Best *loaded* performed set by e1RM -> load -> reps, or None.

    Only sets with a positive weight qualify, so the representative always has a
    real estimated 1RM (never a 0.0 kg artefact from a bodyweight row).
    """
    best = None
    best_key = None
    for item in _performed(sets):
        weight = item.get("weight_kg")
        if not _loaded(weight):
            continue
        reps = item["reps"]
        e1rm = estimated_one_rep_max(weight, reps)
        key = (e1rm, weight, reps)
        if best_key is None or key > best_key:
            best_key = key
            best = {"weight_kg": weight, "reps": reps, "e1rm_kg": e1rm}
    return best


def _best_bodyweight(sets):
    """Best *bodyweight / zero-load* performed set by reps, or None.

    Weight is normalised to ``None`` so downstream formatting and the payload
    show reps / "bodyweight" rather than a misleading ``0 kg`` with an e1RM 0.0.
    """
    best = None
    best_reps = None
    for item in _performed(sets):
        if _loaded(item.get("weight_kg")):
            continue
        reps = item["reps"]
        if best_reps is None or reps > best_reps:
            best_reps = reps
            best = {"weight_kg": None, "reps": reps, "e1rm_kg": None}
    return best


def _group_exposures(rows):
    """Group flat prior rows into exposures (raw sets), most-recent-first.

    ``rows`` are dicts with ``workout_id``/``date``/``reps``/``weight_kg`` already
    ordered most-recent-first with every row of a workout contiguous. Metric
    compatibility and the recent-window cap are applied by the caller so an
    incompatible exposure never consumes a comparison slot.
    """
    grouped = []
    current_id = object()  # sentinel that never equals a real workout id
    bucket = None
    for row in rows:
        workout_id = row.get("workout_id")
        if bucket is None or workout_id != current_id:
            current_id = workout_id
            bucket = {"workout_id": workout_id, "date": row.get("date"), "sets": []}
            grouped.append(bucket)
        bucket["sets"].append(row)
    return grouped


def _compatible_exposures(rows, pick):
    """The recent prior exposures that share the current session's metric.

    ``pick`` is :func:`_best_loaded` or :func:`_best_bodyweight`; exposures with
    no matching set are skipped so e1RM is never compared against raw reps. Capped
    to the ``MAX_PRIOR_EXPOSURES`` most-recent *compatible* exposures.
    """
    exposures = []
    for entry in _group_exposures(rows):
        top = pick(entry["sets"])
        if top is None:
            continue
        exposures.append({"date": entry["date"], "workout_id": entry["workout_id"], "top": top})
        if len(exposures) >= MAX_PRIOR_EXPOSURES:
            break
    return exposures


def _count(sets, metric) -> int:
    """Performed sets that contribute to the chosen metric."""
    if metric == "e1rm":
        return sum(1 for item in _performed(sets) if _loaded(item.get("weight_kg")))
    return sum(1 for item in _performed(sets) if not _loaded(item.get("weight_kg")))


def _value(top: dict, metric: str) -> float:
    return top["e1rm_kg"] if metric == "e1rm" else float(top["reps"])


def _label(observation: str, metric: str) -> str:
    if observation == "pr":
        return "Estimated 1RM PR" if metric == "e1rm" else "Most reps yet"
    return {
        "progress": "Up vs last session",
        "stall": "Matched last session",
        "regression": "Down vs last session",
        "first_time": "First time logged",
    }[observation]


def _suggestion(observation: str, this_top: dict, prev_top) -> str:
    load = _fmt_load(this_top)
    if observation == "first_time":
        return f"First time logged. Repeat {_fmt_set(this_top)} next time to measure progress."
    if observation == "pr":
        return f"New best here. Hold {load} and build reps before adding load."
    if observation == "progress":
        return f"Up vs last time. Hold {load} and add reps before adding load."
    if observation == "stall":
        return f"Same as last time. Add one rep at {load} before adding load."
    # regression
    return f"Down vs last time. Aim to repeat {_fmt_set(prev_top)} next session."


def _review_exercise(name: str, this_sets, prior_rows) -> dict | None:
    # The current session's load status fixes the metric: any loaded set makes
    # this an estimated-1RM comparison; otherwise it is a bodyweight rep
    # comparison. We only ever compare like with like.
    loaded_top = _best_loaded(this_sets)
    if loaded_top is not None:
        metric = "e1rm"
        this_top = loaded_top
        pick = _best_loaded
    else:
        bodyweight_top = _best_bodyweight(this_sets)
        if bodyweight_top is None:
            return None  # nothing performed/comparable — omit from the review
        metric = "reps"
        this_top = bodyweight_top
        pick = _best_bodyweight

    this_session = dict(this_top, set_count=_count(this_sets, metric))
    exposures = _compatible_exposures(prior_rows or [], pick)

    if not exposures:
        # No metric-compatible history (e.g. a first loaded session, or an
        # exercise now done at bodyweight whose only prior exposures were
        # weighted). Report an honest "first time" for this metric rather than
        # inventing a cross-metric trend.
        return {
            "exercise": name,
            "observation": "first_time",
            "observation_label": _label("first_time", metric),
            "metric": metric,
            "this_session": this_session,
            "previous": None,
            "delta_kg": None,
            "delta_reps": None,
            "suggestion": _suggestion("first_time", this_top, None),
        }

    most_recent = exposures[0]
    best_prior = max(exposures, key=lambda entry: _value(entry["top"], metric))

    this_value = _value(this_top, metric)
    prev_value = _value(most_recent["top"], metric)
    best_value = _value(best_prior["top"], metric)

    if this_value > best_value:
        observation = "pr"
    elif this_value > prev_value:
        observation = "progress"
    elif this_value < prev_value:
        observation = "regression"
    else:
        observation = "stall"

    delta_kg = round(this_value - prev_value, 1) if metric == "e1rm" else None
    delta_reps = int(round(this_value - prev_value)) if metric == "reps" else None

    return {
        "exercise": name,
        "observation": observation,
        "observation_label": _label(observation, metric),
        "metric": metric,
        "this_session": this_session,
        "previous": {
            "date": most_recent["date"],
            "weight_kg": most_recent["top"]["weight_kg"],
            "reps": most_recent["top"]["reps"],
            "e1rm_kg": most_recent["top"]["e1rm_kg"],
        },
        "delta_kg": delta_kg,
        "delta_reps": delta_reps,
        "suggestion": _suggestion(observation, this_top, most_recent["top"]),
    }


def _headline(counts: dict) -> str:
    parts = []
    if counts["pr"]:
        parts.append(f"{counts['pr']} PR{'s' if counts['pr'] > 1 else ''}")
    if counts["progress"]:
        parts.append(f"{counts['progress']} up")
    if counts["stall"]:
        parts.append(f"{counts['stall']} matched")
    if counts["regression"]:
        parts.append(f"{counts['regression']} down")
    if counts["first_time"]:
        parts.append(f"{counts['first_time']} new")
    return ", ".join(parts) if parts else "No comparable exercises yet."


PROVENANCE = (
    "Computed from your logged sets. Suggestions are recommendations only and are "
    "never applied to templates automatically."
)


def build_review(workout: dict, prior_rows_by_exercise: dict) -> dict:
    """Assemble the deterministic review for one finished ``workout``.

    ``workout`` is the stored workout dict (``id``/``date``/``title``/``sets``).
    ``prior_rows_by_exercise`` maps a lowercased exercise name to that exercise's
    prior rows (strictly earlier workouts), most-recent-first.
    """
    order: list[str] = []
    grouped: dict[str, list] = {}
    display: dict[str, str] = {}
    for item in workout.get("sets") or []:
        name = (item.get("exercise") or "").strip()
        if not name:
            continue
        key = name.lower()
        if key not in grouped:
            grouped[key] = []
            display[key] = name
            order.append(key)
        grouped[key].append(item)

    exercises = []
    counts = {observation: 0 for observation in _OBSERVATIONS}
    for key in order:
        review = _review_exercise(display[key], grouped[key], prior_rows_by_exercise.get(key, []))
        if review is None:
            continue
        exercises.append(review)
        counts[review["observation"]] += 1

    return {
        "workout_id": workout.get("id"),
        "date": workout.get("date"),
        "title": workout.get("title"),
        "exercises": exercises,
        "summary": {
            "exercise_count": len(exercises),
            "counts": counts,
            "headline": _headline(counts),
        },
        "provenance": PROVENANCE,
    }


# --------------------------------------------------------------------------- #
# All-time personal records for a stored session (S25 / backlog B8)
# --------------------------------------------------------------------------- #


def _rep_best_at_or_above(rep_bests, reps):
    """The heaviest load ever carried for ``reps`` reps *or more*, or None.

    An exercise with no recorded rep bests has nothing to beat, which is "not
    known" rather than zero, so a first loaded exposure is never a rep record.
    """
    if not rep_bests:
        return None
    return max(
        [float(load) for count, load in rep_bests.items() if int(count) >= reps],
        default=0.0,
    )


def session_records(sets, prior_bests) -> list[dict]:
    """Which exercises in one stored session beat *every* strictly-earlier set.

    ``prior_bests`` maps a lowercased exercise name to that exercise's whole
    earlier history in the shape ``main.prior_exercise_bests`` returns, so the
    caller decides what "earlier" means — the sets before this workout, or the
    sets before a reviewed week.

    The three loaded claims are exactly the ones the live session badge makes,
    so a set that lit up during the workout is the set a history row tags
    afterwards: the heaviest load yet, the heaviest load yet *for this many
    reps or more* (the volume day the two all-time numbers can never catch),
    and the best estimated 1RM. A bodyweight session is compared by reps with
    bodyweight history only; metrics are never crossed.

    An exercise with no compatible prior history is a *first time*, never a
    personal best, so a first exposure is never announced as one. This is a
    stricter claim than the post-workout review's ``pr`` observation, which
    only looks back ``MAX_PRIOR_EXPOSURES`` sessions.
    """
    records = []
    order: list[str] = []
    grouped: dict[str, list] = {}
    display: dict[str, str] = {}
    for item in sets or []:
        name = (item.get("exercise") or "").strip()
        if not name:
            continue
        key = name.lower()
        if key not in grouped:
            grouped[key] = []
            display[key] = name
            order.append(key)
        grouped[key].append(item)
    for key in order:
        rows = _performed(grouped[key])
        best = (prior_bests or {}).get(key) or {}
        top = _best_loaded(rows)
        if top is not None:
            if best.get("e1rm_kg") is None or best.get("weight_kg") is None:
                continue  # no loaded history to beat
            claims = []
            loaded_rows = [row for row in rows if _loaded(row.get("weight_kg"))]
            heaviest = max(row["weight_kg"] for row in loaded_rows)
            rep_record = False
            for row in loaded_rows:
                rep_best = _rep_best_at_or_above(best.get("rep_bests"), row["reps"])
                if rep_best is not None and row["weight_kg"] > rep_best:
                    rep_record = True
            if heaviest > best["weight_kg"]:
                # The heaviest load yet is the heaviest at every rep count too,
                # so only the claim that was earned on its own is printed.
                claims.append("load")
            elif rep_record:
                claims.append("reps")
            if top["e1rm_kg"] > best["e1rm_kg"]:
                claims.append("e1rm")
            if not claims:
                continue
            records.append({
                "exercise": display[key], "metric": "e1rm", "claims": claims,
                "weight_kg": top["weight_kg"], "reps": top["reps"], "e1rm_kg": top["e1rm_kg"],
                "previous_best": best["e1rm_kg"],
            })
            continue
        top = _best_bodyweight(rows)
        if top is None or best.get("reps") is None or top["reps"] <= best["reps"]:
            continue
        records.append({
            "exercise": display[key], "metric": "reps", "claims": ["reps"],
            "weight_kg": None, "reps": top["reps"], "e1rm_kg": None,
            "previous_best": int(best["reps"]),
        })
    return records


# --------------------------------------------------------------------------- #
# Pre-workout "Suggested next" top-set targets (issue #50 Release 1 follow-up)
# --------------------------------------------------------------------------- #

TARGET_PROVENANCE = (
    "Targets come from your own logged top sets. They are suggestions to aim for, "
    "never auto-filled into a set and never saved to templates or history."
)


def _target_metric_and_pick(exposures):
    """Choose the metric from the most recent exposure that has a performed top set.

    Loaded work takes precedence within an exposure (matching the review), so an
    exercise most recently done under load is targeted by weight × reps, and one
    most recently done at bodyweight is targeted by reps. Exposures with nothing
    performed are skipped. Returns ``(metric, pick)`` or ``(None, None)`` when no
    exposure has a comparable top set.
    """
    for entry in exposures:
        if _best_loaded(entry["sets"]) is not None:
            return "e1rm", _best_loaded
        if _best_bodyweight(entry["sets"]) is not None:
            return "reps", _best_bodyweight
    return None, None


def _exposure_set_payload(top: dict) -> dict:
    return {"weight_kg": top["weight_kg"], "reps": top["reps"], "e1rm_kg": top["e1rm_kg"]}


def _target_rationale(anchor: dict, best_top: dict, target_top: dict, is_at_best: bool) -> str:
    if is_at_best:
        return f"Aim for {_fmt_set(target_top)}: the same load as your latest top set, plus exactly one rep."
    return f"Repeat your latest top set of {_fmt_set(anchor)} to rebuild toward your best of {_fmt_set(best_top)}."


def _unavailable_target(name: str) -> dict:
    return {
        "exercise": name,
        "available": False,
        "metric": None,
        "target": None,
        "target_display": None,
        "rationale": "No comparable history yet — log a set to start tracking.",
        "source": None,
        "best": None,
        "history_count": 0,
    }


def _target_for_exercise(name: str, prior_rows) -> dict:
    # Fix the metric from the most recent performed exposure, then compare only
    # metric-compatible exposures — never an e1RM against raw reps. With no
    # comparable history the target is honestly "unavailable", never guessed.
    exposures_all = _group_exposures(prior_rows or [])
    metric, pick = _target_metric_and_pick(exposures_all)
    if metric is None:
        return _unavailable_target(name)

    exposures = _compatible_exposures(prior_rows or [], pick)
    most_recent = exposures[0]
    best = max(exposures, key=lambda entry: _value(entry["top"], metric))
    anchor = most_recent["top"]
    is_at_best = _value(anchor, metric) >= _value(best["top"], metric)
    target_top = dict(anchor)
    if is_at_best:
        target_top["reps"] = anchor["reps"] + 1
        target_top["e1rm_kg"] = (
            estimated_one_rep_max(anchor["weight_kg"], target_top["reps"])
            if metric == "e1rm" else None
        )

    return {
        "exercise": name,
        "available": True,
        "kind": "progress" if is_at_best else "rebuild",
        "metric": metric,
        # Progress only by one rep at a performed load; never invent a heavier
        # load. Below the recent best, repeat the latest real compatible set.
        "target": {"weight_kg": target_top["weight_kg"], "reps": target_top["reps"]},
        "target_display": _fmt_set(target_top),
        "rationale": _target_rationale(anchor, best["top"], target_top, is_at_best),
        "source": dict(_exposure_set_payload(anchor), date=most_recent["date"]),
        "best": dict(_exposure_set_payload(best["top"]), date=best["date"]),
        "history_count": len(exposures),
    }


def build_targets(exercise_names, prior_rows_by_exercise: dict) -> dict:
    """Deterministic pre-workout "Suggested next" top-set target per exercise.

    For each requested exercise (case-insensitive, de-duplicated, order
    preserved) produce a conservative target grounded only in that exercise's
    strictly-prior logged top sets: match the most recent compatible top set and
    add a rep, or — when the most recent is below the recent-window best — build
    back toward it. Loaded and bodyweight histories never mix (same invariant as
    the review), and an exercise with no compatible history is reported as
    unavailable rather than guessed. Pure and side-effect free: the caller reads
    the database and passes rows in; nothing here is auto-filled or written.
    """
    targets = []
    seen: set[str] = set()
    for name in exercise_names:
        clean = (name or "").strip()
        if not clean:
            continue
        key = clean.lower()
        if key in seen:
            continue
        seen.add(key)
        targets.append(_target_for_exercise(clean, prior_rows_by_exercise.get(key, [])))
    return {"targets": targets, "provenance": TARGET_PROVENANCE}


# How many sessions one history read may return (S52). The sheet asks for five;
# the Trends strength chart asks for a year's worth in one read.
EXERCISE_HISTORY_MAX_LIMIT = 200


def build_exercise_history(name: str, rows, *, limit: int = 5, offset: int = 0) -> dict:
    """One lift's logged sessions, newest first, with best sets and e1RM (S52).

    ``rows`` are every stored set of one exercise (already matched trimmed and
    case-folded by the caller), ordered newest session first -- date, then
    workout id, both descending -- and by set order inside a session. Only
    performed sets (a positive rep count) are listed, and a session with none
    is left out, the same rule the review uses.

    Each session's ``best_set`` and ``e1rm_kg`` come from :func:`_best_loaded`,
    so the estimate is :func:`estimated_one_rep_max` of that set; a session with
    no load reports its most reps and no estimate (:func:`_best_bodyweight`),
    never a 0 kg 1RM. The overall ``best_set`` is chosen by the same rule over
    the whole history, not the returned page, and the first session to reach it
    keeps it. Pure, read-only and derived: nothing here is stored.
    """
    sessions: list[dict] = []
    by_workout: dict = {}
    display = (name or "").strip()
    for row in rows:
        workout_id = row["workout_id"]
        session = by_workout.get(workout_id)
        if session is None:
            if not sessions:
                # The name the owner last logged this lift under.
                display = (row["exercise"] or "").strip() or display
            session = {"workout_id": workout_id, "date": row["date"], "title": row["title"], "sets": []}
            by_workout[workout_id] = session
            sessions.append(session)
        if row["reps"] is not None and row["reps"] > 0:
            session["sets"].append({
                "set_index": row["set_index"], "weight_kg": row["weight_kg"],
                "reps": row["reps"], "rpe": row["rpe"],
            })
    sessions = [session for session in sessions if session["sets"]]
    best_overall = None
    best_key = None
    for session in sessions:
        best = _best_loaded(session["sets"]) or _best_bodyweight(session["sets"])
        session["best_set"] = best
        session["e1rm_kg"] = best["e1rm_kg"] if best else None
    loaded = [session for session in sessions if session["e1rm_kg"] is not None]
    for session in reversed(loaded or sessions):
        best = session["best_set"]
        key = (best["e1rm_kg"], best["weight_kg"], best["reps"]) if loaded else (best["reps"],)
        if best_key is None or key > best_key:
            best_key = key
            best_overall = dict(best, date=session["date"], workout_id=session["workout_id"])
    page = sessions[offset:offset + limit]
    return {
        "exercise": display,
        "sessions": page,
        "limit": limit,
        "offset": offset,
        "total_sessions": len(sessions),
        "has_more": offset + len(page) < len(sessions),
        "best_set": best_overall,
        "estimated_1rm_kg": best_overall["e1rm_kg"] if best_overall else None,
    }
