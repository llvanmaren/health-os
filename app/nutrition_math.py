"""Serving/quantity math and nutrient normalization.

Foods in the catalog store nutrients per 100 g. Turning a food into a diary
entry is therefore a single scaling step, which we keep here as pure, well-tested
functions so the API layer stays thin and the math stays trustworthy.

Nutrient dicts use canonical keys (see ``NUTRIENT_KEYS``). A value of ``None``
means "unknown" and is preserved through scaling; only when a value is written to
a diary entry is an unknown coalesced to ``0`` so daily totals stay additive.
"""
from __future__ import annotations

import math
from typing import Mapping, Optional

# Canonical per-100 g nutrient keys shared by the catalog, serving math and diary.
# ``calories`` is stored on diary entries as an integer; the rest are grams except
# ``sodium_mg`` which is milligrams.
NUTRIENT_KEYS = (
    "calories_kcal",
    "protein_g",
    "carbs_g",
    "fat_g",
    "fiber_g",
    "sugar_g",
    "saturated_fat_g",
    "sodium_mg",
)

# Reject absurd quantities early so a typo cannot poison daily totals.
MAX_GRAMS = 100_000  # 100 kg in a single entry is already implausible.


class ServingError(ValueError):
    """Raised when a quantity/unit/serving combination cannot be resolved."""


def _finite_number(value: object) -> Optional[float]:
    """Return a finite float, or ``None`` for missing/invalid/NaN/inf input."""
    if value is None or value == "":
        return None
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def clean_per_100g(raw: Mapping[str, object]) -> dict[str, Optional[float]]:
    """Normalize an untrusted per-100 g nutrient mapping.

    Negative or non-finite nutrient values are treated as unknown (``None``)
    rather than trusted, because remote sources occasionally emit placeholder or
    corrupt numbers. Unknown stays unknown so we never fabricate data.
    """
    cleaned: dict[str, Optional[float]] = {}
    for key in NUTRIENT_KEYS:
        number = _finite_number(raw.get(key))
        if number is None or number < 0:
            cleaned[key] = None
        else:
            cleaned[key] = number
    return cleaned


def resolve_grams(quantity: object, unit: str, serving_quantity_g: object = None) -> float:
    """Resolve a user-entered quantity + unit into grams.

    ``unit='g'`` uses the quantity directly. ``unit='serving'`` multiplies by the
    food's labelled serving weight, which must be known and positive.
    """
    amount = _finite_number(quantity)
    if amount is None or amount <= 0:
        raise ServingError("Quantity must be a positive number")
    if amount > MAX_GRAMS:
        raise ServingError("Quantity is implausibly large")

    normalized_unit = (unit or "g").strip().lower()
    if normalized_unit in {"g", "gram", "grams"}:
        grams = amount
    elif normalized_unit in {"serving", "servings", "portion", "portions"}:
        serving_grams = _finite_number(serving_quantity_g)
        if serving_grams is None or serving_grams <= 0:
            raise ServingError("This food has no serving size, so log it in grams")
        grams = amount * serving_grams
    else:
        raise ServingError(f"Unsupported unit: {unit!r}")

    if grams <= 0 or grams > MAX_GRAMS:
        raise ServingError("Resolved quantity is out of range")
    return grams


def scale_nutrients(per_100g: Mapping[str, object], grams: float) -> dict[str, Optional[float]]:
    """Scale per-100 g nutrients to ``grams``. Unknown values stay ``None``.

    Calories are rounded to a whole number; other nutrients to one decimal place.
    """
    if grams < 0:
        raise ServingError("Grams cannot be negative")
    factor = grams / 100.0
    cleaned = clean_per_100g(per_100g)
    scaled: dict[str, Optional[float]] = {}
    for key, value in cleaned.items():
        if value is None:
            scaled[key] = None
            continue
        result = value * factor
        scaled[key] = round(result) if key == "calories_kcal" else round(result, 1)
    return scaled


def nutrients_for_entry(per_100g: Mapping[str, object], grams: float) -> dict[str, float]:
    """Scale nutrients for storage on a diary entry (unknown -> 0).

    Returns diary-column keys: ``calories`` (int) plus ``protein_g``,
    ``carbs_g``, ``fat_g``, ``fiber_g``, ``sugar_g``, ``saturated_fat_g`` and
    ``sodium_mg``.
    """
    scaled = scale_nutrients(per_100g, grams)
    return {
        "calories": int(scaled["calories_kcal"] or 0),
        "protein_g": float(scaled["protein_g"] or 0),
        "carbs_g": float(scaled["carbs_g"] or 0),
        "fat_g": float(scaled["fat_g"] or 0),
        "fiber_g": float(scaled["fiber_g"] or 0),
        "sugar_g": float(scaled["sugar_g"] or 0),
        "saturated_fat_g": float(scaled["saturated_fat_g"] or 0),
        "sodium_mg": float(scaled["sodium_mg"] or 0),
    }


# --- Recipe scaling ---------------------------------------------------------
#
# A recipe's nutrition is the sum of its ingredients. Each ingredient carries a
# per-100 g snapshot plus its resolved grams in the *whole* recipe, so the whole
# recipe's nutrients are a fixed base. Logging a chosen portion is then a single
# multiplication by a fraction of that base, which keeps the math auditable and
# means catalog edits never retroactively change a recipe or a logged entry.

YIELD_UNITS = ("serving", "g")

# A recipe portion cannot represent an implausible multiple of the whole recipe.
# Grams are already bounded by ``MAX_GRAMS`` inside ``resolve_grams``; this bounds
# the servings case (and any fractional multiplier) so totals cannot be inflated.
MAX_PORTION_MULTIPLIER = 1_000


def normalize_yield_unit(unit: object) -> str:
    """Collapse a yield-unit spelling to ``'serving'`` or ``'g'``.

    Raises :class:`ServingError` for anything else so a recipe can only ever be
    yielded in servings/portions or grams.
    """
    normalized = str(unit or "").strip().lower()
    if normalized in {"serving", "servings", "portion", "portions"}:
        return "serving"
    if normalized in {"g", "gram", "grams"}:
        return "g"
    raise ServingError("Yield unit must be servings or grams")


def positive_finite(value: object) -> float:
    """Return a strictly-positive finite float or raise :class:`ServingError`."""
    number = _finite_number(value)
    if number is None or number <= 0:
        raise ServingError("Value must be a positive number")
    return number


def recipe_nutrient_totals(ingredients) -> dict[str, float]:
    """Sum raw (unrounded) per-nutrient totals across recipe ingredients.

    Each ingredient is a mapping with per-100 g nutrient keys (see
    ``NUTRIENT_KEYS``) plus a ``grams`` amount. Unknown nutrient values count as
    ``0`` so totals stay additive; summing raw (before rounding) avoids
    accumulating per-ingredient rounding error.
    """
    totals = {key: 0.0 for key in NUTRIENT_KEYS}
    for ingredient in ingredients:
        grams = _finite_number(ingredient.get("grams"))
        if grams is None or grams <= 0:
            continue
        factor = grams / 100.0
        cleaned = clean_per_100g(ingredient)
        for key in NUTRIENT_KEYS:
            value = cleaned[key]
            if value is not None:
                totals[key] += value * factor
    return totals


def portion_fraction(portions: object, total_yield: object) -> float:
    """Fraction of the whole recipe represented by ``portions`` of ``total_yield``.

    Both are in the recipe's yield unit (servings or grams). Rejects
    non-positive/non-finite inputs and implausibly large multiples.
    """
    amount = positive_finite(portions)
    whole = positive_finite(total_yield)
    fraction = amount / whole
    if fraction > MAX_PORTION_MULTIPLIER:
        raise ServingError("That is too many portions for this recipe")
    return fraction


def scale_totals_for_entry(raw_totals: Mapping[str, object], fraction: float) -> dict[str, float]:
    """Scale raw recipe totals by ``fraction`` into diary-entry columns.

    Calories round to a whole number; other nutrients to one decimal place.
    Mirrors :func:`nutrients_for_entry` so recipe portions and single foods land
    in the diary at the same precision.
    """
    if fraction < 0:
        raise ServingError("Fraction cannot be negative")

    def _scaled(key: str) -> float:
        base = _finite_number(raw_totals.get(key)) or 0.0
        return base * fraction

    return {
        "calories": int(round(_scaled("calories_kcal"))),
        "protein_g": round(_scaled("protein_g"), 1),
        "carbs_g": round(_scaled("carbs_g"), 1),
        "fat_g": round(_scaled("fat_g"), 1),
        "fiber_g": round(_scaled("fiber_g"), 1),
        "sugar_g": round(_scaled("sugar_g"), 1),
        "saturated_fat_g": round(_scaled("saturated_fat_g"), 1),
        "sodium_mg": round(_scaled("sodium_mg"), 1),
    }
