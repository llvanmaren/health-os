"""USDA FoodData Central (FDC) adapter — generic-food text search fallback.

Deliberately small and dependency-free (stdlib ``urllib``): network fetches with
an explicit timeout and identifying User-Agent, plus defensive normalizers that
turn an untrusted FDC food into our canonical per-100 g food shape.

Design mirrors :mod:`app.off`:

* The network fetches (:func:`fetch_usda_search`, :func:`fetch_usda_food`) are the
  only functions that touch the wire and are the seams tests replace with fakes.
  No live API is ever called in tests.
* The API key comes only from ``HEALTH_OS_USDA_API_KEY`` and is used solely as a
  query parameter to api.nal.usda.gov. It is never returned to the browser, never
  put in a response body, and never logged — errors carry only generic text.
* Foundation, SR Legacy, and Survey (FNDDS) data types are surfaced: these are
  *generic* (unbranded) foods reported per 100 g, which is exactly our catalog's
  shape. FNDDS also supplies useful household portions.
  Branded Food Products are intentionally excluded here (barcode flow via Open
  Food Facts covers packaged goods).
"""
from __future__ import annotations

import json
import os
import socket
from datetime import datetime, timezone
from typing import Callable, Iterable, Mapping, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .nutrition_math import _finite_number

FDC_SEARCH_URL = "https://api.nal.usda.gov/fdc/v1/foods/search"
FDC_FOOD_URL = "https://api.nal.usda.gov/fdc/v1/food/{fdc_id}"
DEFAULT_TIMEOUT = 6.0
DEFAULT_USER_AGENT = "PersonalHealthOS/0.1 (personal-health-os; generic food search)"
# FDC requires attribution of the data source; shown in the UI next to results.
ATTRIBUTION = (
    "Source: U.S. Department of Agriculture, FoodData Central (fdc.nal.usda.gov)"
)
# Generic, per-100 g data types only. FNDDS adds common prepared foods and useful
# household portions; branded packaged foods remain covered by Open Food Facts.
ALLOWED_DATA_TYPES = ("Foundation", "SR Legacy", "Survey (FNDDS)")
# Keep result/candidate counts phone-friendly and the payload small.
DEFAULT_PAGE_SIZE = 15
MAX_PAGE_SIZE = 25
# A query must be substantive before we spend a remote call on it.
MIN_QUERY_LENGTH = 3

# FDC nutrient numbers (stable identifiers) -> our canonical per-100 g keys.
_NUTRIENT_NUMBERS = {
    "203": "protein_g",
    "204": "fat_g",
    "205": "carbs_g",
    "291": "fiber_g",
    "269": "sugar_g",
    "606": "saturated_fat_g",
    "307": "sodium_mg",  # already reported in mg
}
_ENERGY_KCAL_NUMBER = "208"
_ENERGY_KJ_NUMBER = "268"

Fetcher = Callable[[str], Mapping]
FoodFetcher = Callable[[int], Mapping]


class UsdaError(Exception):
    """Base class for USDA lookup problems."""


class UsdaNotConfigured(UsdaError):
    """No API key is configured, so remote search is unavailable."""


class UsdaNotFound(UsdaError):
    """The requested FDC food id does not exist / is not a usable generic food."""


class UsdaUnavailable(UsdaError):
    """FDC could not be reached or returned an unusable response."""


class UsdaRateLimited(UsdaError):
    """FDC returned HTTP 429 (over the API-key rate limit)."""


def _api_key() -> Optional[str]:
    """Server-only API key. Never returned to the client or logged."""
    key = os.environ.get("HEALTH_OS_USDA_API_KEY", "").strip()
    return key or None


def is_configured() -> bool:
    return _api_key() is not None


def _user_agent() -> str:
    return os.environ.get("HEALTH_OS_USDA_USER_AGENT", DEFAULT_USER_AGENT)


def is_substantive_query(query: str) -> bool:
    return len((query or "").strip()) >= MIN_QUERY_LENGTH


def _request_json(url: str, timeout: float, *, payload: Optional[Mapping] = None) -> Mapping:
    """Perform a request and parse JSON, mapping failures to UsdaError subclasses.

    The URL (which contains the api_key query parameter) is never included in any
    raised message, so the key cannot leak through logs or error responses.
    """
    headers = {"User-Agent": _user_agent(), "Accept": "application/json"}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    try:
        with urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed https host
            charset = response.headers.get_content_charset() or "utf-8"
            raw = response.read().decode(charset, errors="replace")
    except HTTPError as exc:
        if exc.code == 429:
            raise UsdaRateLimited("USDA rate limit reached") from None
        if exc.code == 404:
            raise UsdaNotFound("USDA food not found") from None
        # Deliberately drop the URL/body so the api_key can never surface.
        raise UsdaUnavailable(f"USDA returned HTTP {exc.code}") from None
    except (URLError, TimeoutError, socket.timeout):
        raise UsdaUnavailable("USDA request failed") from None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        raise UsdaUnavailable("USDA returned invalid JSON") from None


def fetch_usda_search(query: str, *, timeout: float = DEFAULT_TIMEOUT, page_size: int = DEFAULT_PAGE_SIZE) -> Mapping:
    """Fetch a raw search document from FDC. Network seam replaced in tests."""
    key = _api_key()
    if key is None:
        raise UsdaNotConfigured("USDA API key is not configured")
    params = urlencode({"api_key": key})
    payload = {
        "query": query,
        "dataType": list(ALLOWED_DATA_TYPES),
        "pageSize": max(1, min(int(page_size), MAX_PAGE_SIZE)),
    }
    return _request_json(f"{FDC_SEARCH_URL}?{params}", timeout, payload=payload)


def fetch_usda_food(fdc_id: int, *, timeout: float = DEFAULT_TIMEOUT) -> Mapping:
    """Fetch a single raw food document from FDC. Network seam replaced in tests."""
    key = _api_key()
    if key is None:
        raise UsdaNotConfigured("USDA API key is not configured")
    params = urlencode({"api_key": key})
    return _request_json(FDC_FOOD_URL.format(fdc_id=int(fdc_id)) + f"?{params}", timeout)


def _positive(value: object) -> Optional[float]:
    number = _finite_number(value)
    if number is None or number < 0:
        return None
    return number


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _canonical_amount(key: str, amount: float, unit: str) -> Optional[float]:
    """Convert only explicitly supported FDC units to our canonical unit."""
    unit = unit.upper().replace("µ", "U")
    if key == "sodium_mg":
        if unit in ("MG", ""):
            return amount
        if unit == "G":
            return amount * 1000
        if unit in ("UG", "MCG"):
            return amount / 1000
        return None
    if unit in ("G", ""):
        return amount
    if unit == "MG":
        return amount / 1000
    if unit in ("UG", "MCG"):
        return amount / 1_000_000
    return None


def _nutrient_entries(food: Mapping) -> Iterable[tuple[str, str, Optional[float]]]:
    """Yield ``(number, unit, amount)`` for each nutrient, tolerating both shapes.

    Search responses use flat ``nutrientNumber``/``unitName``/``value`` items,
    while the food-detail response nests them under ``nutrient`` with ``amount``.
    Anything malformed is simply skipped (defensive: never trust the shape).
    """
    raw = food.get("foodNutrients")
    if not isinstance(raw, (list, tuple)):
        return
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        nested = item.get("nutrient") if isinstance(item.get("nutrient"), Mapping) else {}
        number = item.get("nutrientNumber") or nested.get("number")
        unit = item.get("unitName") or nested.get("unitName") or ""
        amount = item.get("value")
        if amount is None:
            amount = item.get("amount")
        if number is None:
            continue
        yield str(number).strip(), str(unit).strip().upper(), _positive(amount)


def _extract_per_100g(food: Mapping) -> dict[str, Optional[float]]:
    """Pull canonical per-100 g nutrients out of an FDC food (either shape)."""
    values: dict[str, Optional[float]] = {
        "calories_kcal": None,
        "protein_g": None,
        "carbs_g": None,
        "fat_g": None,
        "fiber_g": None,
        "sugar_g": None,
        "saturated_fat_g": None,
        "sodium_mg": None,
    }
    energy_kj: Optional[float] = None
    for number, unit, amount in _nutrient_entries(food):
        if amount is None:
            continue
        if number == _ENERGY_KCAL_NUMBER and unit in ("KCAL", ""):
            if values["calories_kcal"] is None:
                values["calories_kcal"] = amount
        elif number == _ENERGY_KJ_NUMBER and unit in ("KJ", ""):
            if energy_kj is None:
                energy_kj = amount
        else:
            key = _NUTRIENT_NUMBERS.get(number)
            if key is not None and values[key] is None:
                values[key] = _canonical_amount(key, amount, unit)
    # Fall back to kJ -> kcal only when no kcal figure was reported.
    if values["calories_kcal"] is None and energy_kj is not None:
        values["calories_kcal"] = energy_kj / 4.184
    return values


def _round_or_none(value: Optional[float]) -> Optional[float]:
    return None if value is None else round(value, 1)


def _food_name(food: Mapping, fdc_id: str) -> str:
    for key in ("description", "lowercaseDescription"):
        value = food.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return f"USDA food {fdc_id}"


def _serving_portion(food: Mapping) -> tuple[Optional[float], str]:
    """Return the first useful USDA household portion as ``(grams, label)``.

    Search responses expose ``foodMeasures``/``disseminationText`` while detail
    responses expose ``foodPortions``/``portionDescription``. Generic placeholder
    portions are ignored so the UI never calls an unspecified quantity a serving.
    """
    for collection, label_key in (
        ("foodMeasures", "disseminationText"),
        ("foodPortions", "portionDescription"),
    ):
        portions = food.get(collection)
        if not isinstance(portions, (list, tuple)):
            continue
        for portion in portions:
            if not isinstance(portion, Mapping):
                continue
            grams = _positive(portion.get("gramWeight"))
            label = portion.get(label_key)
            if grams is None or grams <= 0 or not isinstance(label, str):
                continue
            label = label.strip()
            if not label or label.casefold() == "quantity not specified":
                continue
            return round(grams, 1), label
    return None, ""


def normalize_usda_food(food: Mapping) -> Optional[dict]:
    """Normalize one FDC food into our canonical per-100 g dict, or ``None``.

    Returns ``None`` when the food has no id or is not an allowed generic data
    type. All nutrient parsing is defensive: anything missing/malformed becomes
    ``None`` (unknown) rather than a fabricated value. Allowed generic foods are
    reported per 100 g. When USDA supplies a human-readable household portion,
    its gram weight and label are retained for the existing serving selector.
    """
    if not isinstance(food, Mapping):
        return None
    fdc_id = food.get("fdcId")
    if fdc_id is None:
        return None
    data_type = str(food.get("dataType", "")).strip()
    if data_type not in ALLOWED_DATA_TYPES:
        return None
    fdc_id = str(fdc_id).strip()
    nutrients = _extract_per_100g(food)
    serving_quantity_g, serving_label = _serving_portion(food)
    brand = food.get("brandOwner") or food.get("brandName") or ""
    if not isinstance(brand, str):
        brand = ""
    return {
        "source": "usda",
        "source_id": fdc_id,
        "barcode": "",
        "name": _food_name(food, fdc_id),
        "brand": brand.strip(),
        "calories_kcal": _round_or_none(nutrients["calories_kcal"]),
        "protein_g": _round_or_none(nutrients["protein_g"]),
        "carbs_g": _round_or_none(nutrients["carbs_g"]),
        "fat_g": _round_or_none(nutrients["fat_g"]),
        "fiber_g": _round_or_none(nutrients["fiber_g"]),
        "sugar_g": _round_or_none(nutrients["sugar_g"]),
        "saturated_fat_g": _round_or_none(nutrients["saturated_fat_g"]),
        "sodium_mg": _round_or_none(nutrients["sodium_mg"]),
        "serving_quantity_g": serving_quantity_g,
        "serving_label": serving_label,
        "verified": 0,
        "fetched_at": _now(),
        "data_type": data_type,
    }


def search_usda_foods(query: str, *, fetcher: Optional[Fetcher] = None, limit: int = DEFAULT_PAGE_SIZE) -> list[dict]:
    """Search FDC for generic foods and return normalized candidates.

    ``fetcher`` is injectable for tests. Nothing here is cached: candidates are
    surfaced for review only; a food is stored locally only once explicitly
    selected (see :func:`lookup_usda_food`).
    """
    query = (query or "").strip()
    if not is_substantive_query(query):
        return []
    requested_limit = max(1, min(int(limit), MAX_PAGE_SIZE))
    raw = fetcher(query) if fetcher is not None else fetch_usda_search(query, page_size=requested_limit)
    foods = raw.get("foods") if isinstance(raw, Mapping) else None
    if not isinstance(foods, (list, tuple)):
        return []
    results: list[dict] = []
    for item in foods:
        normalized = normalize_usda_food(item)
        if normalized is not None:
            results.append(normalized)
        if len(results) >= requested_limit:
            break
    return results


def lookup_usda_food(fdc_id: int, *, fetcher: Optional[FoodFetcher] = None) -> dict:
    """Fetch and normalize a single FDC food by id (for caching on selection).

    Re-fetching by id server-side keeps provenance authoritative: the client only
    sends an fdcId, never nutrient values, so cached data cannot be spoofed.
    """
    raw = (fetcher or fetch_usda_food)(int(fdc_id))
    food = raw.get("food") if isinstance(raw, Mapping) and "food" in raw else raw
    normalized = normalize_usda_food(food if isinstance(food, Mapping) else {})
    if normalized is None:
        raise UsdaNotFound(f"USDA food {fdc_id} is not a usable generic food")
    return normalized


def lookup_usda_search_candidate(fdc_id: int, query: str, *, fetcher: Optional[Fetcher] = None) -> dict:
    """Re-run an authoritative search and recover an exact candidate by FDC id.

    FoodData Central can retain retired Foundation ids in search results after
    the food-detail endpoint starts returning 404. Re-running the original query
    keeps this fallback server-authoritative without accepting browser-supplied
    nutrient values.
    """
    wanted = str(int(fdc_id))
    for candidate in search_usda_foods(query, fetcher=fetcher, limit=MAX_PAGE_SIZE):
        if candidate.get("source_id") == wanted:
            return candidate
    raise UsdaNotFound(f"USDA food {fdc_id} is not present in the authoritative search")
