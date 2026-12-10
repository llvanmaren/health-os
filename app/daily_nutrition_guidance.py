"""Deterministic daily nutrition read model; no persistence or delivery side effects.

Complete nutrient values alone support target comparisons. A subtotal with any
unknown/unverified observations is evidence of coverage, not a daily total.
"""
from __future__ import annotations

NUTRIENTS = ("calories", "protein_g", "carbs_g", "fat_g", "fiber_g")


def build_guidance(*, day: str, phase: str, source: str | None, knowledge: dict,
                   goals: dict, nutrition_concern: bool) -> dict:
    if phase not in ("morning", "midday", "evening"):
        raise ValueError("invalid daily nutrition phase")
    facts = {key: dict(knowledge[key]) for key in NUTRIENTS}
    missing = []
    if source is None:
        missing.append("food_log")
    else:
        missing.extend(f"{key}_incomplete" for key in NUTRIENTS if facts[key]["value"] is None)

    # Only settings has a current snapshot, not historical revisions. The API
    # passes empty goals when its stored snapshot is later than the requested day.
    targets = {
        "calories": goals.get("calorie_target"),
        "protein_g": goals.get("protein_target_g"),
    }
    if goals.get("fat_g") is not None:
        targets["fat_g"] = goals["fat_g"]
    targets = {key: value if value is not None and value > 0 else None for key, value in targets.items()}
    if nutrition_concern:
        missing.append("nutrition_concern")
        targets = {key: None for key in targets}
    missing.extend(f"{key}_target" for key, value in targets.items() if value is None and not nutrition_concern)
    remaining = {key: round(targets[key] - facts[key]["value"], 1)
                 if targets[key] is not None and facts[key]["value"] is not None else None
                 for key in targets}
    # Optional fat goals use the existing JSON settings; no target is inferred.
    for key in ("carbs_g", "fat_g", "fiber_g"):
        remaining.setdefault(key, None)
    incomplete_primary = any(facts[key]["value"] is None for key in ("calories", "protein_g"))
    conflicting_targets = (remaining["calories"] is not None and remaining["calories"] < 0
                           and remaining["protein_g"] is not None and remaining["protein_g"] > 0)
    if incomplete_primary or conflicting_targets:
        # Retain observations and goals as evidence, but never expose a
        # one-sided or conflicting "remaining" as an intake cue.
        remaining["calories"] = remaining["protein_g"] = None

    if nutrition_concern:
        message = "You reported a nutrition or eating concern. Health OS is not giving intake advice; a qualified clinician or dietitian can help."
    elif source is None:
        message = {
            "morning": "No food recorded for this date; you can record a meal when ready.",
            "midday": "No food logged for this date; record what you know when ready.",
            "evening": "No food logged for this date; you can add it later if useful.",
        }[phase]
    elif incomplete_primary:
        message = "Some logged nutrition is incomplete; review the entries before comparing daily targets."
    elif conflicting_targets:
        message = "Logged calories exceed the stored target while logged protein is below its target. This comparison is not a meal allowance; no intake adjustment is suggested."
    elif remaining["protein_g"] is not None and remaining["protein_g"] > 0:
        message = {
            "morning": "Morning review for the selected date: logged protein is below the stored target; no intake adjustment is suggested.",
            "midday": "Midday review for the selected date: logged protein is below the stored target; no intake adjustment is suggested.",
            "evening": "Evening review for the selected date: logged protein is below the stored target; no intake adjustment is suggested.",
        }[phase]
    elif remaining["calories"] is not None and remaining["calories"] > 0:
        message = {
            "morning": "Morning review for the selected date: logged calories are below the stored target; this is not a meal allowance.",
            "midday": "Midday review for the selected date: logged calories are below the stored target; this is not a meal allowance.",
            "evening": "Evening review for the selected date: logged calories are below the stored target; this is not a meal allowance.",
        }[phase]
    else:
        message = "Your logged nutrition is available to review; no target change is suggested."
    return {
        "date": day, "phase": phase, "message": message,
        "evidence": {"source": source, "nutrients": facts, "targets": targets, "remaining": remaining},
        "missing": missing,
    }
