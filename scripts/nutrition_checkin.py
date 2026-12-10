#!/usr/bin/env python3
"""Produce an evening check-in on stdout; no delivery, initialization, or writes."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import date, datetime
import os
from pathlib import Path
import sqlite3
import sys
from zoneinfo import ZoneInfo

# Support direct invocation from any working directory without an installed package.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import pantry  # noqa: E402
from app.main import load_daily_guidance  # noqa: E402


def format_checkin(guidance: dict, protein_items: list[dict] | None = None) -> str:
    evidence = guidance["evidence"]
    if evidence["source"] is None or "nutrition_concern" in guidance["missing"]:
        return ""
    day = date.fromisoformat(guidance["date"])
    weekday = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")[day.weekday()]
    month = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")[day.month - 1]
    lines = [f"Evening check-in — {weekday} {day.day} {month}"]
    facts, targets, remaining = (evidence[key] for key in ("nutrients", "targets", "remaining"))
    # Presentation copies preserve the guidance builder's values and abstentions.
    raw_remaining = remaining
    remaining = {key: None if value is None else round(value) for key, value in remaining.items()}
    for key, label, unit in (("calories", "Calories", "kcal"), ("protein_g", "Protein", "g"),
                             ("fat_g", "Fat", "g")):
        value, target, gap = facts[key]["value"], targets.get(key), remaining[key]
        logged = "unknown" if value is None else str(round(value))
        target_text = "" if target is None else f" / {round(target)}"
        line = f"{label}: {logged}{target_text} {unit}"
        if gap is not None and key != "fat_g":
            if key == "calories":
                status = f"{gap} left" if gap > 100 else f"{-gap} over" if gap < -100 else "on target"
            else:
                status = f"{gap:g} to go" if gap > 0 else "target met"
            line += f" ({status})"
        lines.append(line)

    names = [item["name"] for item in (protein_items or [])[:3]]
    available = (names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]) if names else ""
    calories, protein = facts["calories"]["value"], facts["protein_g"]["value"]
    calorie_target, protein_target = targets["calories"], targets["protein_g"]
    protein_gap = remaining["protein_g"]
    # Guidance rounds remainders to tenths; use the observations for strict
    # thresholds, but preserve its null remainders as abstentions.
    calorie_gap_raw = calorie_target - calories if raw_remaining["calories"] is not None else None
    protein_gap_raw = protein_target - protein if raw_remaining["protein_g"] is not None else None
    if calories is None or protein is None:
        suggestion = "Some logged nutrition is incomplete; review entries before comparing targets."
    elif calorie_target is not None and round(calories - calorie_target) > 100:
        if protein_target is not None and round(protein_target - protein) > 0:
            suggestion = "Consider protein for tomorrow’s first meal; no need to compensate tonight."
        else:
            suggestion = "No need to compensate; tomorrow is a normal day."
    elif protein_gap_raw is not None and protein_gap_raw >= 20 and calorie_target is not None:
        if (remaining["calories"] is not None and remaining["calories"] >= 600) or protein_gap >= 50:
            suggestion = (f"Still room for a proper meal — build it around ~{protein_gap} g protein "
                          "(chicken, fish, eggs, tofu or Greek yogurt).")
        else:
            suggestion = ("If useful, a protein-forward snack: Greek yogurt, cottage cheese, "
                          f"or a shake with about {protein_gap} g protein.")
        if available:
            if (remaining["calories"] is not None and remaining["calories"] >= 600) or protein_gap >= 50:
                suggestion = f"Still room for a proper meal — build it around ~{protein_gap} g protein. You have {available}."
            else:
                suggestion = f"If useful, a protein-forward snack (~{protein_gap} g protein). You have {available}."
    elif calorie_gap_raw is not None and calorie_gap_raw > 150 and protein_gap_raw is not None:
        fat_gap = raw_remaining.get("fat_g")
        if fat_gap is not None and fat_gap > 0:
            foods = "peanut butter toast, nuts or avocado; fat is below target"
        else:
            foods = "peanut butter toast, nuts or cheese and crackers"
        protein_note = f", including about {protein_gap} g protein" if protein_gap > 0 else ""
        suggestion = f"Add roughly {remaining['calories']} kcal{protein_note}, with {foods}."
    elif calorie_gap_raw is not None and calorie_gap_raw <= 150 \
            and protein_gap_raw is not None and protein_gap_raw < 20:
        suggestion = ("Close enough — nothing to fix tonight." if protein_gap > 0
                      else "Targets met. Nothing to fix tonight.")
    else:
        suggestion = "Review your logged food and calorie/protein goals before choosing what to add."
    return "\n".join([*lines, suggestion])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path(os.environ.get("HEALTH_OS_DB", "health_os.db")))
    parser.add_argument("--date", type=date.fromisoformat,
                        default=datetime.now(ZoneInfo("America/Vancouver")).date())
    args = parser.parse_args(argv)
    if not args.db.exists():
        return 0
    uri = args.db.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=5.0)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        conn.execute("BEGIN")
        guidance = load_daily_guidance(conn, args.date.isoformat(), "evening")
        protein_items = pantry.protein_options(conn)
    message = format_checkin(guidance, protein_items)
    if message:
        print(message)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
