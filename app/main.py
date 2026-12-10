from __future__ import annotations

from . import personal_foods

import unicodedata
import base64
import binascii
import json
import math
import os
import re
import sqlite3
from contextlib import asynccontextmanager, closing
from datetime import date, timedelta
from pathlib import Path
from typing import Annotated, Literal, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from .shell_compression import ShellCompression
from .static_compatibility import HistoricalStaticFiles
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from .auth import ChangePasswordRequest, LoginRequest, require_csrf, require_user_read_only, validate_production_config
from .clock import server_today
from .db import connect, connect_read_only, init_db
from .error_log import log_unhandled_api_exception
from .body_operations import BodyOperationError, execute_body_operation
from . import body_metric_corrections
from . import workout_corrections
from . import nutrition_day_corrections
from .routers import nutrition_history, system_auth
from .routers.nutrition_history import diary_router as nutrition_diary_router, history_router as nutrition_history_router
from .routers.system_auth import router as system_auth_router
from . import cnf
from . import foods as food_catalog
from . import label_capture
from . import meal_photo
from . import meal_batch
from . import off
from . import openai_vision, anthropic_vision, anthropic_note
from . import pantry
from . import recipes as recipe_store
from . import nutrition_reuse_operations as reuse_operations
from . import vision_ledger
from . import coaching_note, coaching_note_ledger
from . import maintenance_estimate
from . import usda
from .nutrition_math import ServingError, normalize_yield_unit, resolve_grams
from .workout_review import (
    EXERCISE_HISTORY_MAX_LIMIT,
    build_exercise_history,
    build_review,
    build_targets,
    estimated_one_rep_max,
    session_records,
)
from .coaching import build_context
from . import activity_calendar
from . import coaching_profile
from . import coaching_eligibility
from . import current_split_audit
from . import four_week_training_proposal
from . import readiness
from . import recommendation_evaluation
from . import recommendation_followthrough
from . import recommendation_outcomes
from . import coaching_suggestion
from . import weekly_review
from . import weekly_training_recommendation as wtr
from . import nutrition_knowledge as nutrient_truth
from . import daily_nutrition_guidance
from .today_plan import build_plan, next_session
from . import export as data_export
from . import cardio
from . import checklist
from . import sleep as sleep_log


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Initialize and validate the database once before serving requests."""
    init_db()
    validate_production_config()
    yield


# The route inventory is private: nothing outside this process needs the schema,
# and /docs and /redoc only exist to render it. ``app.openapi()`` still builds the
# document in-process, so the pinned API contract tests are unaffected.
app = FastAPI(
    title="Personal Health OS",
    version="0.1.0",
    lifespan=lifespan,
    openapi_url=None,
    docs_url=None,
    redoc_url=None,
)
# The shell document and its assets are the whole critical path of the
# signed-out root that the Lighthouse gate measures; the private API is
# deliberately left uncompressed. See app/shell_compression.py for why this
# is an allowlist and what compressing the root does and does not change.
app.add_middleware(ShellCompression)
STATIC_DIR = Path(__file__).parent / "static"
app.mount("/static", HistoricalStaticFiles(directory=STATIC_DIR), name="static")


def _json_safe(value):
    """Recursively replace non-finite floats so a value can be JSON-encoded.

    Starlette renders JSON responses with ``allow_nan=False``. A rejected
    ``Infinity``/``NaN`` (which ``json.loads`` accepts on the way in) would
    otherwise appear in the echoed validation-error ``input`` and crash the 422
    response with a 500. Stringifying non-finite floats keeps rejections clean.
    """
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _is_vision_path(path: str) -> bool:
    return path.startswith(("/api/nutrition-label", "/api/nutrition/meal-photo"))


def _is_credential_path(path: str) -> bool:
    return path.startswith("/api/auth/")


def _field_locations(exc: RequestValidationError) -> list[str]:
    return sorted(
        {".".join(str(part) for part in error.get("loc", ())[1:]) or "body" for error in exc.errors()}
    )[:12]


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    if _is_vision_path(request.url.path) or _is_credential_path(request.url.path):
        # The default body echoes ``input``, which for a missing-field error is
        # the *entire* request model input — including the base64 photo, or the
        # submitted password. A validation message is never worth sending a
        # health photo or a credential back over the wire, so these paths get
        # field locations and nothing else.
        return JSONResponse(
            status_code=422,
            content={"detail": {"code": "invalid_request", "fields": _field_locations(exc), "retryable": False}},
            headers={"Cache-Control": "no-store, private"},
        )
    return JSONResponse(status_code=422, content=_json_safe(jsonable_encoder({"detail": exc.errors()})))


MEAL_OPTIONS = {"Breakfast", "Lunch", "Dinner", "Snacks"}


class NutritionDay(BaseModel):
    date: date
    calories: int = Field(ge=0)
    protein_g: float = Field(ge=0)
    carbs_g: float = Field(ge=0)
    fat_g: float = Field(ge=0)
    fiber_g: float = Field(default=0, ge=0)
    notes: str = ""


def normalize_meal(value: str) -> str:
    value = value.strip().title()
    if value not in MEAL_OPTIONS:
        raise ValueError("Meal must be Breakfast, Lunch, Dinner, or Snacks")
    return value


class NutritionEntry(BaseModel):
    source: Literal["manual", "photo_estimate"] = "manual"
    date: date
    meal: str = Field(min_length=1, max_length=24)
    food_name: str = Field(min_length=1, max_length=120)
    serving: str = Field(default="", max_length=80)
    calories: int = Field(ge=0)
    protein_g: float = Field(default=0, ge=0)
    carbs_g: float = Field(default=0, ge=0)
    fat_g: float = Field(default=0, ge=0)
    fiber_g: float = Field(default=0, ge=0)
    sugar_g: float = Field(default=0, ge=0)
    saturated_fat_g: float = Field(default=0, ge=0)
    sodium_mg: float = Field(default=0, ge=0)
    notes: str = Field(default="", max_length=500)

    @field_validator("meal")
    @classmethod
    def validate_meal(cls, value: str) -> str:
        return normalize_meal(value)

    @field_validator("food_name", "serving", "notes")
    @classmethod
    def clean_text(cls, value: str) -> str:
        return value.strip()


class FoodPayload(BaseModel):
    """A canonical per-100 g food, as reviewed in the confirmation sheet.

    ``allow_inf_nan=False`` rejects Infinity/NaN so nutrient and serving values
    are always finite as well as nonnegative; a corrupt number can never be
    stored on a food or scaled into a diary total.
    """

    model_config = ConfigDict(allow_inf_nan=False)

    source: str = Field(default="user", max_length=24)
    source_id: str = Field(default="", max_length=64)
    barcode: str = Field(default="", max_length=32)
    name: str = Field(min_length=1, max_length=120)
    brand: str = Field(default="", max_length=120)
    calories_kcal: Optional[float] = Field(default=None, ge=0)
    protein_g: Optional[float] = Field(default=None, ge=0)
    carbs_g: Optional[float] = Field(default=None, ge=0)
    fat_g: Optional[float] = Field(default=None, ge=0)
    fiber_g: Optional[float] = Field(default=None, ge=0)
    sugar_g: Optional[float] = Field(default=None, ge=0)
    saturated_fat_g: Optional[float] = Field(default=None, ge=0)
    sodium_mg: Optional[float] = Field(default=None, ge=0)
    serving_quantity_g: Optional[float] = Field(default=None, gt=0)
    serving_label: str = Field(default="", max_length=80)
    verified: bool = False

    @field_validator("name", "brand", "serving_label", "source_id")
    @classmethod
    def clean_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("barcode")
    @classmethod
    def clean_barcode(cls, value: str) -> str:
        return value.strip()


class LogFoodRequest(BaseModel):
    """Log a catalog food (by id) or a reviewed custom food into the diary."""

    meal: str = Field(min_length=1, max_length=24)
    quantity: float = Field(gt=0)
    unit: str = Field(default="g", max_length=16)
    food_id: Optional[int] = Field(default=None, ge=1)
    expected_personal_revision: Annotated[int, Field(strict=True, gt=0)] | None = None
    food: Optional[FoodPayload] = None
    notes: str = Field(default="", max_length=500)

    @field_validator("meal")
    @classmethod
    def validate_meal(cls, value: str) -> str:
        return normalize_meal(value)

    @field_validator("notes")
    @classmethod
    def clean_notes(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def check_food_reference(self) -> "LogFoodRequest":
        if (self.food_id is None) == (self.food is None):
            raise ValueError("Provide exactly one of food_id or food")
        return self


class LabelAddRequest(BaseModel):
    """Explicit reviewed label mutation; media is never accepted by this model."""

    model_config = ConfigDict(allow_inf_nan=False)

    schema_version: int = Field(default=1, ge=1, le=1)
    idempotency_key: str = Field(min_length=8, max_length=200)
    meal: str = Field(min_length=1, max_length=24)
    quantity: float = Field(gt=0, le=10000)
    unit: str = Field(default="g", max_length=16)
    notes: str = Field(default="", max_length=500)
    label: dict

    @field_validator("idempotency_key")
    @classmethod
    def validate_key(cls, value: str) -> str:
        value = value.strip()
        if not _IDEMPOTENCY_KEY_RE.fullmatch(value) or not value.startswith("label-"):
            raise ValueError("idempotency_key must be a URL-safe label operation key")
        return value

    @field_validator("meal")
    @classmethod
    def validate_label_meal(cls, value: str) -> str:
        return normalize_meal(value)

    @field_validator("unit")
    @classmethod
    def validate_unit(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in {"g", "serving"}:
            raise ValueError("unit must be g or serving")
        return value

    @field_validator("notes")
    @classmethod
    def clean_label_notes(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def validate_reviewed_label(self) -> "LabelAddRequest":
        normalized = label_capture.normalize_label(self.label, require_complete=True)
        if not normalized["name"]:
            raise ValueError("A reviewed food name is required")
        self.label = normalized
        return self


class FavoriteFoodRequest(BaseModel):
    is_favorite: bool


class OffReviewedFoodRequest(BaseModel):
    """Persist the exact OFF candidate shown in review and accepted by the user."""

    food: FoodPayload

    @model_validator(mode="after")
    def validate_reviewed_food(self) -> "OffReviewedFoodRequest":
        if self.food.source != "off" or self.food.verified:
            raise ValueError("Only unverified Open Food Facts candidates may be cached")
        barcode = self.food.barcode.strip()
        source_id = self.food.source_id.strip()
        if not off.is_valid_barcode(barcode) or source_id != barcode:
            raise ValueError("OFF source_id must match a valid 8–14 digit barcode")
        return self


class OffLogFoodRequest(OffReviewedFoodRequest):
    model_config = ConfigDict(allow_inf_nan=False)

    meal: str = Field(min_length=1, max_length=24)
    quantity: float = Field(gt=0)
    unit: str = Field(default="g", max_length=16)
    notes: str = Field(default="", max_length=500)

    @field_validator("meal")
    @classmethod
    def validate_meal(cls, value: str) -> str:
        return normalize_meal(value)

    @field_validator("notes")
    @classmethod
    def clean_notes(cls, value: str) -> str:
        return value.strip()


class UsdaCacheRequest(BaseModel):
    """Select one USDA generic food (by FDC id) to cache locally for review.

    Only the FDC id and original search query cross the wire; nutrient values are
    re-fetched server-side so provenance stays authoritative and cannot be spoofed
    by the client. The query is used only when FDC's stale search index returns a
    candidate whose detail endpoint has already disappeared.
    """

    fdc_id: int = Field(ge=1)
    query: str = Field(default="", max_length=80)


class CopyNutritionRequest(BaseModel):
    """Copy historical diary entries into another day/meal without overwriting.

    ``mode`` is ``"day"`` (copy every entry from ``source_date`` into
    ``target_date``, preserving each entry's original meal) or ``"meal"`` (copy a
    single ``source_meal`` from ``source_date`` into ``target_meal`` on
    ``target_date``). ``target_date`` defaults to today (the diary's default
    date). Copies are always appended; nothing is deleted or overwritten.
    """

    review_fingerprint: Optional[str] = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    idempotency_key: Optional[str] = Field(default=None, pattern=r"^[A-Za-z0-9._-]{8,200}$")
    mode: str = Field(default="day")
    source_date: date
    target_date: Optional[date] = None
    source_meal: Optional[str] = None
    target_meal: Optional[str] = None

    @field_validator("mode")
    @classmethod
    def validate_mode(cls, value: str) -> str:
        value = (value or "").strip().lower()
        if value not in {"day", "meal"}:
            raise ValueError("Mode must be 'day' or 'meal'")
        return value

    @field_validator("source_meal", "target_meal")
    @classmethod
    def validate_optional_meal(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return normalize_meal(value)


# A repeat idempotency key is an opaque, client-generated token (a UUID in
# practice). Bound its length and charset so a buggy/hostile client can never
# store control characters or an unbounded string as a primary key.
_IDEMPOTENCY_KEY_RE = re.compile(r"[A-Za-z0-9._-]{8,200}")


class RepeatEntryRequest(BaseModel):
    """Confirm one reviewed "log this food again" repeat of a diary entry.

    The repeat is only written on this explicit confirm — never on preview.
    ``idempotency_key`` makes the confirm safe to retry: replaying the same key
    returns the original result instead of appending a duplicate row. Target
    date/meal are optional and default to the source entry's own date/meal; the
    reviewed sheet sends the currently displayed diary date and the chosen meal
    so the write target is always explicit and visible before confirmation.
    """

    expected_revision: int = Field(default=0, strict=True, ge=0)
    idempotency_key: str = Field(min_length=8, max_length=200)
    target_date: Optional[date] = None
    target_meal: Optional[str] = None

    @field_validator("idempotency_key")
    @classmethod
    def validate_key(cls, value: str) -> str:
        value = (value or "").strip()
        if not _IDEMPOTENCY_KEY_RE.fullmatch(value):
            raise ValueError("idempotency_key must be 8-200 URL-safe characters")
        return value

    @field_validator("target_meal")
    @classmethod
    def validate_optional_meal(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return normalize_meal(value)


class SaveMealTemplateRequest(BaseModel):
    """Save one previously logged meal as a named, reusable template.

    The template is built from the diary entries on ``source_date``/``source_meal``
    at save time. Their nutrient/serving/source/food_id values are snapshotted so
    the template stays immutable even if those diary entries later change.
    """

    name: str = Field(min_length=1, max_length=80)
    source_date: date
    source_meal: str = Field(min_length=1, max_length=24)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Template name cannot be empty")
        return value

    @field_validator("source_meal")
    @classmethod
    def validate_source_meal(cls, value: str) -> str:
        return normalize_meal(value)


class UpdateMealTemplateRequest(BaseModel):
    """Rename and/or archive a template without touching its snapshot items.

    Both fields are optional; at least one must be provided. Neither operation
    changes historical diary entries or the template's item snapshots/past uses.
    """

    name: Optional[str] = Field(default=None, max_length=80)
    is_archived: Optional[bool] = None

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("Template name cannot be empty")
        return value

    @model_validator(mode="after")
    def require_change(self) -> "UpdateMealTemplateRequest":
        if self.name is None and self.is_archived is None:
            raise ValueError("Provide a new name and/or archived state")
        return self


class ApplyMealTemplateRequest(BaseModel):
    """Append a reviewed template snapshot into an explicit destination."""

    target_meal: str = Field(min_length=1, max_length=24)
    target_date: Optional[date] = None
    review_fingerprint: Optional[str] = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    idempotency_key: Optional[str] = Field(default=None, pattern=r"^[A-Za-z0-9._-]{8,200}$")

    @field_validator("target_meal")
    @classmethod
    def validate_target_meal(cls, value: str) -> str:
        return normalize_meal(value)


class RecipeIngredientInput(BaseModel):
    """One ingredient in a recipe. Exactly one reference must be supplied:

    - ``ingredient_id`` — an existing ingredient row of the recipe being edited.
      Its stored per-100 g snapshot is preserved verbatim, so re-saving an
      unchanged recipe never silently re-reads (possibly changed) catalog
      nutrients. Only the amount/unit may change.
    - ``food_id`` — a catalog food, snapshotted from the catalog now (new/replaced
      ingredient).
    - ``food`` — an inline custom food (new ingredient).

    ``allow_inf_nan=False`` guarantees the quantity is finite; the grams are then
    resolved server-side so a corrupt number can never enter a recipe total.
    """

    model_config = ConfigDict(allow_inf_nan=False)

    ingredient_id: Optional[int] = Field(default=None, ge=1)
    expected_personal_revision: Annotated[int, Field(strict=True, gt=0)] | None = None
    food_id: Optional[int] = Field(default=None, ge=1)
    food: Optional[FoodPayload] = None
    quantity: float = Field(gt=0)
    unit: str = Field(default="g", max_length=16)

    @model_validator(mode="after")
    def check_reference(self) -> "RecipeIngredientInput":
        provided = sum(ref is not None for ref in (self.ingredient_id, self.food_id, self.food))
        if provided != 1:
            raise ValueError("Each ingredient needs exactly one of ingredient_id, food_id, or food")
        return self


class RecipeInput(BaseModel):
    """Create or replace a recipe from catalog foods and explicit quantities.

    A recipe records a positive, finite, bounded total yield in servings or grams
    so a chosen number/amount of portions can be scaled at log time.
    ``allow_inf_nan=False`` plus the ``le`` bound reject NaN/Infinity and
    exponent-overflow yields (e.g. JSON ``1e309``) before they reach SQLite. The
    ingredient list is bounded so a single recipe stays reviewable.
    """

    model_config = ConfigDict(allow_inf_nan=False)

    name: str = Field(min_length=1, max_length=80)
    yield_quantity: float = Field(gt=0, le=recipe_store.MAX_YIELD_QUANTITY)
    yield_unit: str = Field(default="serving", max_length=16)
    notes: str = Field(default="", max_length=500)
    ingredients: list[RecipeIngredientInput] = Field(min_length=1, max_length=recipe_store.MAX_INGREDIENTS)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Recipe name cannot be empty")
        return value

    @field_validator("notes")
    @classmethod
    def clean_notes(cls, value: str) -> str:
        return value.strip()

    @field_validator("yield_unit")
    @classmethod
    def validate_yield_unit(cls, value: str) -> str:
        try:
            return normalize_yield_unit(value)
        except ServingError as exc:
            raise ValueError(str(exc))


class UpdateRecipeRequest(BaseModel):
    """Rename and/or archive a recipe without touching ingredients or history.

    Both fields are optional; at least one must be provided. Neither operation
    changes historical diary entries or the recipe's ingredient snapshots.
    """

    name: Optional[str] = Field(default=None, max_length=80)
    is_archived: Optional[bool] = None

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("Recipe name cannot be empty")
        return value

    @model_validator(mode="after")
    def require_change(self) -> "UpdateRecipeRequest":
        if self.name is None and self.is_archived is None:
            raise ValueError("Provide a new name and/or archived state")
        return self


class LogRecipeRequest(BaseModel):
    """Log a reviewed recipe portion into an explicit destination."""

    model_config = ConfigDict(allow_inf_nan=False)

    meal: str = Field(min_length=1, max_length=24)
    portions: float = Field(gt=0)
    target_date: Optional[date] = None
    notes: str = Field(default="", max_length=500)
    review_fingerprint: Optional[str] = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    idempotency_key: Optional[str] = Field(default=None, pattern=r"^[A-Za-z0-9._-]{8,200}$")

    @field_validator("meal")
    @classmethod
    def validate_meal(cls, value: str) -> str:
        return normalize_meal(value)

    @field_validator("notes")
    @classmethod
    def clean_notes(cls, value: str) -> str:
        return value.strip()


# Unit contract v1 (issue #169). The old duplicated ``Literal`` unions could
# only ever list the seven canonical keys, so every explicit ``custom:<text>``
# unit was a schema error before the domain could even see it. The wire type is
# plain text validated by the single authoritative domain helper: canonical
# clients are unaffected, aliases normalize, and anything unknown or malformed
# is still a 422 with a message that names the real rule. Request-body size is
# bounded globally; there is no inequivalent pre-normalization character cap.
PantryUnit = str
ShoppingUnit = str


def _validated_unit(value: str, *, allow_blank: bool) -> str:
    try:
        return pantry.normalize_unit_key(value, allow_blank=allow_blank)
    except pantry.PantryValidation as exc:
        # Pydantic only turns ValueError/AssertionError into a 422 field error.
        raise ValueError(str(exc)) from exc


class PantryItemCreateRequest(BaseModel):
    """A new pantry item, including its starting stock.

    After creation, ``current_quantity`` only ever moves through the separate
    idempotent ``/adjust`` endpoint (restock/use/set) — never through an item
    edit — so a plain rename/threshold change can never silently change how
    much is on hand.
    """

    model_config = ConfigDict(allow_inf_nan=False)

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    category: Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)] = ""
    unit: PantryUnit
    current_quantity: float = Field(default=0, ge=0, le=pantry.MAX_QUANTITY)
    reorder_threshold: float = Field(default=0, ge=0, le=pantry.MAX_QUANTITY)
    target_quantity: float = Field(default=0, ge=0, le=pantry.MAX_QUANTITY)
    quality_notes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""
    food_id: Optional[int] = Field(default=None, gt=0)

    @field_validator("unit")
    @classmethod
    def _canonical_unit(cls, value: str) -> str:
        return _validated_unit(value, allow_blank=False)

    @model_validator(mode="after")
    def _target_at_least_threshold(self) -> "PantryItemCreateRequest":
        if self.target_quantity < self.reorder_threshold:
            raise ValueError("target_quantity must be greater than or equal to reorder_threshold")
        return self


class PantryItemUpdateRequest(BaseModel):
    """Edit everything about a pantry item except its current stock."""

    model_config = ConfigDict(allow_inf_nan=False)

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    category: Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)] = ""
    unit: PantryUnit
    reorder_threshold: float = Field(default=0, ge=0, le=pantry.MAX_QUANTITY)
    target_quantity: float = Field(default=0, ge=0, le=pantry.MAX_QUANTITY)
    quality_notes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""
    food_id: Optional[int] = Field(default=None, gt=0)

    @field_validator("unit")
    @classmethod
    def _canonical_unit(cls, value: str) -> str:
        # Normalized here only so the domain can compare like with like; the
        # domain still owns the freeze decision and raises the 409.
        return _validated_unit(value, allow_blank=False)

    @model_validator(mode="after")
    def _target_at_least_threshold(self) -> "PantryItemUpdateRequest":
        if self.target_quantity < self.reorder_threshold:
            raise ValueError("target_quantity must be greater than or equal to reorder_threshold")
        return self


class PantryAdjustRequest(BaseModel):
    """One explicit, idempotent restock/use/set correction to on-hand stock.

    Health OS never infers usage from the nutrition diary in v1: every
    quantity change is a confirmed action the user took here.
    """

    model_config = ConfigDict(allow_inf_nan=False)

    request_id: Annotated[str, StringConstraints(pattern=pantry.REQUEST_ID_PATTERN)]
    operation: Literal["restock", "use", "set"]
    amount: float = Field(ge=0, le=pantry.MAX_QUANTITY)
    notes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""

    @model_validator(mode="after")
    def _amount_matches_operation(self) -> "PantryAdjustRequest":
        if self.operation in ("restock", "use") and self.amount <= 0:
            raise ValueError("amount must be greater than 0 for restock/use")
        return self


class ShoppingItemRequest(BaseModel):
    """A manually typed shopping-list row (distinct from the derived low-stock list)."""

    model_config = ConfigDict(allow_inf_nan=False)

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    quantity: float = Field(default=1, gt=0, le=pantry.MAX_QUANTITY)
    unit: ShoppingUnit = ""
    quality_notes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""

    @field_validator("unit")
    @classmethod
    def _canonical_unit(cls, value: str) -> str:
        # Blank stays legal for legacy clients: such a row is readable and
        # mark-only, and can never be used to stock the Pantry.
        return _validated_unit(value, allow_blank=True)


class ShoppingPurchaseRequest(BaseModel):
    """Only reviewed identifiers/fingerprints; add-new values stay server-owned."""

    model_config = ConfigDict(allow_inf_nan=False, extra="forbid")

    request_id: Annotated[str, StringConstraints(pattern=pantry.REQUEST_ID_PATTERN)]
    shopping_review_fingerprint: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    action: Literal["restock_existing", "add_new", "mark_only"]
    pantry_item_id: Optional[int] = Field(default=None, gt=0)
    pantry_review_fingerprint: Optional[Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]] = None

    @model_validator(mode="after")
    def _target_matches_action(self) -> "ShoppingPurchaseRequest":
        has_target = self.pantry_item_id is not None or self.pantry_review_fingerprint is not None
        if self.action == "restock_existing":
            if self.pantry_item_id is None or self.pantry_review_fingerprint is None:
                raise ValueError("restock_existing requires one explicitly reviewed pantry target")
        elif has_target:
            raise ValueError("pantry target fields are only valid for restock_existing")
        return self


class PantryShoppingPreferencesRequest(BaseModel):
    """Purchasing-quality defaults only — no nutrition or ethical claims are made."""

    animal_product_preference: Literal["standard", "prefer_pasture_raised", "require_pasture_raised"] = "standard"
    beef_preference: Literal["standard", "prefer_grass_fed", "require_grass_fed"] = "standard"
    organic_preference: Literal["standard", "when_value_makes_sense", "prefer", "require"] = "standard"
    notes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""


class BodyMetric(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    date: date
    weight_kg: Optional[float] = Field(default=None, strict=True, gt=0)
    body_fat_pct: Optional[float] = Field(default=None, strict=True, ge=0, le=100)
    waist_cm: Optional[float] = Field(default=None, strict=True, gt=0)
    notes: str = ""
    idempotency_key: Optional[str] = Field(default=None, min_length=8, max_length=200, pattern=r"^[A-Za-z0-9._~-]+$")
    expected_revision: Optional[int] = Field(default=None, strict=True, ge=0)


class WorkoutSet(BaseModel):
    exercise: str = Field(min_length=1, max_length=80)
    set_index: int = Field(ge=1)
    reps: int = Field(ge=0)
    weight_kg: Optional[float] = Field(default=None, ge=0)
    rpe: Optional[float] = Field(default=None, ge=0, le=10)
    notes: str = ""


class Workout(BaseModel):
    date: date
    title: str
    notes: str = ""
    sets: list[WorkoutSet] = []
    idempotency_key: Optional[str] = Field(
        default=None, min_length=8, max_length=200, pattern=r"^[A-Za-z0-9._~-]+$"
    )
    expected_revision: Optional[int] = Field(default=None, strict=True, ge=0)


class CardioSession(BaseModel):
    """One logged cardio session: only values the owner actually entered.

    There is deliberately no field for calories burned, heart rate, pace or a
    device: the server would have to invent them, and an invented number in a
    health record is indistinguishable from a measured one once it is stored.
    ``effort`` and ``distance_km`` stay genuinely optional — '' and ``None``
    mean "not answered", never an assumed middle value.

    ``idempotency_key`` is the one field that is not about the session: it is
    the client's own name for one intended save, shaped exactly like the
    workout one, so a double-tapped Save logs one walk (code review N7). It is
    optional, because a client that does not send it is logging a session, not
    failing to.
    """

    model_config = ConfigDict(allow_inf_nan=False, extra="forbid")

    date: date
    activity: Literal["walk", "run", "bike", "row", "other"]
    duration_min: float = Field(strict=False, gt=0, le=1440)
    distance_km: Optional[float] = Field(default=None, strict=False, gt=0, le=1000)
    effort: Literal["", "easy", "moderate", "hard"] = ""
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""
    idempotency_key: Optional[str] = Field(
        default=None, min_length=8, max_length=200, pattern=r"^[A-Za-z0-9._~-]+$"
    )


class ChecklistItemRequest(BaseModel):
    """One checklist item as the owner wrote it, and whether it still counts.

    The name is the whole item: there is no schedule, weekday mask, target
    count or category, because S19 gives the owner no way to express any of
    them and a field the server fills in by itself is not the owner's list.
    ``archived`` is the only other thing an edit can change, and it is a plain
    boolean in both directions so putting an item back is the same operation
    as taking it off.
    """

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(
        strip_whitespace=True, min_length=1, max_length=checklist.NAME_MAX_LENGTH)]
    archived: bool = False


class ChecklistMoveRequest(BaseModel):
    """One step up or down the owner's own order. Never an absolute index."""

    model_config = ConfigDict(extra="forbid")

    direction: Literal["up", "down"]


class ChecklistCheckRequest(BaseModel):
    """A tick, or an untick, for one item on one day the owner is looking at."""

    model_config = ConfigDict(extra="forbid")

    date: date
    done: bool


class SleepNight(BaseModel):
    """One logged night: the two clock times, and nothing derived from them.

    There is deliberately no field for a duration, a sleep score, stages, an
    HRV reading or a device. The duration is computed from ``bed_time`` and
    ``wake_time`` wherever it is shown, so it cannot be submitted, overridden
    or stored out of step with the times it is supposed to describe; the rest
    are not observed here at all, and an invented number in a health record is
    indistinguishable from a measured one once it is stored.

    ``quality`` stays ``None`` for "not answered" rather than an assumed 3.
    """

    model_config = ConfigDict(allow_inf_nan=False, extra="forbid")

    wake_date: date
    bed_time: Annotated[str, StringConstraints(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]
    wake_time: Annotated[str, StringConstraints(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]
    quality: Optional[int] = Field(default=None, strict=True, ge=1, le=5)
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""

    @model_validator(mode="after")
    def _times_describe_a_night(self) -> "SleepNight":
        # Equal times are the one pair the wrap-around arithmetic cannot read:
        # they are either no night or a whole day, and neither was slept. The
        # table refuses them too, so this is a clear 422 instead of a 500.
        if self.bed_time == self.wake_time:
            raise ValueError("bedtime and wake time cannot be the same")
        return self


class DuplicateWorkoutRequest(BaseModel):
    date: date


class ExerciseRenameRequest(BaseModel):
    old_name: str = Field(min_length=1, max_length=80)
    new_name: str = Field(min_length=1, max_length=80)

    @field_validator("old_name", "new_name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Exercise name cannot be empty")
        return value


class WorkoutTemplateExercise(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    sets: int = Field(default=3, ge=1, le=12)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Exercise name cannot be empty")
        return value


class WorkoutTemplate(BaseModel):
    key: str = Field(min_length=1, max_length=32, pattern=r"^[a-z0-9_-]+$")
    title: str = Field(min_length=1, max_length=48)
    exercises: list[WorkoutTemplateExercise] = Field(default_factory=list, max_length=30)

    @field_validator("key", "title")
    @classmethod
    def validate_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Template key/title cannot be empty")
        return value


class WorkoutTemplatesPayload(BaseModel):
    templates: list[WorkoutTemplate] = Field(default_factory=list, min_length=1, max_length=8)

    @field_validator("templates")
    @classmethod
    def validate_unique_keys(cls, value: list[WorkoutTemplate]) -> list[WorkoutTemplate]:
        keys = [template.key for template in value]
        if len(keys) != len(set(keys)):
            raise ValueError("Template keys must be unique")
        return value


DEFAULT_WORKOUT_TEMPLATES = [
    WorkoutTemplate(
        key="chest",
        title="Chest",
        exercises=[
            WorkoutTemplateExercise(name="Incline Bench Press (Dumbbell)"),
            WorkoutTemplateExercise(name="Bench Press (Barbell)"),
            WorkoutTemplateExercise(name="Incline Bench Press (Smith Machine)"),
        ],
    ),
    WorkoutTemplate(
        key="back",
        title="Back",
        exercises=[
            WorkoutTemplateExercise(name="Lat Pulldown"),
            WorkoutTemplateExercise(name="Seated Cable Row"),
            WorkoutTemplateExercise(name="One-arm DB Row"),
        ],
    ),
    WorkoutTemplate(
        key="arms",
        title="Arms",
        exercises=[
            WorkoutTemplateExercise(name="Cable Curl"),
            WorkoutTemplateExercise(name="Triceps Pressdown"),
            WorkoutTemplateExercise(name="Hammer Curl"),
        ],
    ),
    WorkoutTemplate(
        key="legs",
        title="Legs",
        exercises=[
            WorkoutTemplateExercise(name="Squat"),
            WorkoutTemplateExercise(name="Romanian Deadlift"),
            WorkoutTemplateExercise(name="Leg Press"),
        ],
    ),
]


class Goals(BaseModel):
    fat_g: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    calorie_target: Optional[int] = Field(default=None, ge=0)
    protein_target_g: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    body_weight_target_kg: Optional[float] = Field(default=None, gt=0, allow_inf_nan=False)
    workouts_per_week: Optional[int] = Field(default=None, ge=0, le=14)
    notes: str = ""


class CoachingProfileRequest(BaseModel):
    """One complete coaching-profile snapshot (issue #74).

    Every save is a full snapshot, never a patch: an omitted field means "not
    answered" (unknown), not "keep the previous answer". That keeps each stored
    revision independently readable as the profile in effect on its date.

    ``expected_revision_id`` is optimistic concurrency. When the key is present
    in the request body it is asserted against the current newest revision —
    including an explicit ``null``, which asserts "no revision existed when I
    loaded this form". Omitting the key entirely skips the assertion, so a
    scripted/Hermes save does not have to read first.
    """

    request_id: Annotated[str, StringConstraints(pattern=coaching_profile.REQUEST_ID_PATTERN)]
    effective_date: date
    expected_revision_id: Optional[int] = None
    primary_goal: Optional[Literal[
        "strength", "hypertrophy", "strength_hypertrophy", "body_recomposition", "other"
    ]] = None
    timeline_kind: Literal["unknown", "ongoing", "target_date"] = "unknown"
    target_date: Optional[date] = None
    training_age_months: Optional[int] = Field(
        default=None,
        ge=coaching_profile.MIN_TRAINING_AGE_MONTHS,
        le=coaching_profile.MAX_TRAINING_AGE_MONTHS,
    )
    available_days_per_week: Optional[int] = Field(
        default=None,
        ge=coaching_profile.MIN_AVAILABLE_DAYS_PER_WEEK,
        le=coaching_profile.MAX_AVAILABLE_DAYS_PER_WEEK,
    )
    session_duration_minutes: Optional[int] = Field(
        default=None,
        ge=coaching_profile.MIN_SESSION_DURATION_MINUTES,
        le=coaching_profile.MAX_SESSION_DURATION_MINUTES,
    )
    # None = not answered (unknown); [] = explicitly reviewed and none.
    equipment: Optional[list[str]] = Field(default=None, max_length=100)
    exercise_preferences: Optional[list[str]] = Field(default=None, max_length=100)
    constraints: Optional[list[str]] = Field(default=None, max_length=100)
    weight_direction: Literal["unknown", "lose", "maintain", "gain"] = "unknown"
    # The owner's own weekly target. Optional and separate from the direction:
    # None means not answered, and no default is ever substituted.
    target_rate_kg_per_week: Optional[float] = Field(
        default=None,
        allow_inf_nan=False,
        ge=coaching_profile.MIN_TARGET_RATE_KG_PER_WEEK,
        le=coaching_profile.MAX_TARGET_RATE_KG_PER_WEEK,
    )
    goal_weight_kg: Optional[float] = Field(
        default=None,
        allow_inf_nan=False,
        ge=coaching_profile.MIN_GOAL_WEIGHT_KG,
        le=coaching_profile.MAX_GOAL_WEIGHT_KG,
    )
    pain_injury_status: Literal["unknown", "none", "present"] = "unknown"
    pain_injury_note: str = ""
    nutrition_safety_status: Literal["unknown", "no_concern", "concern"] = "unknown"
    nutrition_safety_note: str = ""

    @model_validator(mode="after")
    def check_conditional_fields(self):
        if self.timeline_kind == "target_date":
            if self.target_date is None:
                raise ValueError("target_date is required when timeline_kind is 'target_date'")
        else:
            # Never store a dangling target date from a superseded answer.
            self.target_date = None
        # A note only exists for the affirmative state that justifies it, so a
        # stale note can never outlive the concern it described.
        self.pain_injury_note = coaching_profile.normalize_note(
            self.pain_injury_note, keep=self.pain_injury_status == "present"
        )
        self.nutrition_safety_note = coaching_profile.normalize_note(
            self.nutrition_safety_note, keep=self.nutrition_safety_status == "concern"
        )
        return self


class WeeklySuggestionDecisionRequest(BaseModel):
    """The owner's Approve / Not now on one weekly coaching suggestion (S13).

    The client sends only what it saw: the browser-local date it loaded the
    review with, the reviewed week that date resolved to, the id of the exact
    suggestion on screen, and the decision. Every number comes from the server,
    which recomputes the suggestion for that week and refuses a mismatch — so a
    client can never choose a calorie step, or approve a suggestion the
    deterministic rule table did not actually make.
    """

    model_config = ConfigDict(extra="forbid")

    request_id: Annotated[str, StringConstraints(pattern=coaching_profile.REQUEST_ID_PATTERN)]
    date: date
    week_start: date
    suggestion_id: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{16}$")]
    decision: Literal["approved", "not_now"]


class WeeklyNoteRequest(BaseModel):
    """A request for the optional weekly note on one reviewed week (S13 step 2).

    The client sends only what it rendered: the browser-local date it loaded the
    review with, the reviewed week that date resolved to, and the id of the
    suggestion on screen. There is no field for a prompt, a model, a style or
    any text, because the only thing a provider is ever shown is the numbers the
    server itself already computed for that suggestion.
    """

    model_config = ConfigDict(extra="forbid")

    date: date
    week_start: date
    suggestion_id: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{16}$")]


class ReadinessRequest(BaseModel):
    """One complete append-only readiness snapshot for one logical date."""
    model_config = ConfigDict(extra="forbid")

    request_id: Annotated[str, StringConstraints(pattern=readiness.REQUEST_ID_PATTERN)]
    date: date
    expected_revision_id: Optional[int] = Field(default=None, strict=True, ge=1)
    sleep_quality: Optional[int] = Field(default=None, strict=True, ge=1, le=5)
    energy: Optional[int] = Field(default=None, strict=True, ge=1, le=5)
    soreness: Optional[int] = Field(default=None, strict=True, ge=1, le=5)
    hunger: Optional[int] = Field(default=None, strict=True, ge=1, le=5)
    stress: Optional[int] = Field(default=None, strict=True, ge=1, le=5)
    pain_status: Optional[Literal["none", "present"]] = None
    pain_note: str = Field(default="", max_length=500)
    available_time_minutes: Optional[int] = Field(default=None, strict=True, ge=0, le=600)
    intent: Optional[Literal["train", "rest", "unsure"]] = None

    @model_validator(mode="after")
    def validate_snapshot(self):
        if self.pain_status != "present":
            self.pain_note = ""
        else:
            self.pain_note = self.pain_note.strip()
        values = [getattr(self, field) for field in readiness.READINESS_FIELDS]
        if all(value is None for value in values):
            raise ValueError("At least one readiness answer is required")
        return self


class RecommendationRequest(BaseModel):
    """One frozen, inert recommendation snapshot (issue #29).

    The whole payload is validated and canonicalized here, before any SQL runs,
    so an unbounded or self-contradictory snapshot never reaches storage. The
    server fixes ``producer_type`` and the content schema version: a client
    cannot claim that a model or provider produced this, and it cannot store a
    recommendation that is already marked as reviewed.
    """

    model_config = ConfigDict(extra="forbid")

    request_id: Annotated[str, StringConstraints(pattern=recommendation_outcomes.REQUEST_ID_PATTERN)]
    # Correction lineage only. A new observation window or a genuinely new
    # proposal is a new recommendation, not a correction of an old one.
    supersedes_recommendation_revision_id: Optional[int] = Field(default=None, strict=True, ge=1)
    as_of_date: date
    domain: Literal["training", "nutrition", "recovery", "body_composition", "general"]
    policy_id: str = Field(max_length=recommendation_outcomes.MAX_POLICY_ID_LENGTH)
    policy_version: str = Field(max_length=recommendation_outcomes.MAX_POLICY_VERSION_LENGTH)
    observation: dict
    recommendation: dict
    evidence: list

    @model_validator(mode="after")
    def validate_snapshot(self):
        self.policy_id = self.policy_id.strip()
        self.policy_version = self.policy_version.strip()
        if not self.policy_id or not self.policy_version:
            raise ValueError("policy_id and policy_version must not be blank")
        # This identity is produced only by the dedicated deterministic weekly
        # endpoint. Generic storage ingress must not mint content that the
        # weekly read/evaluation topology could mistake for policy output.
        if self.policy_id == wtr.POLICY_ID:
            raise ValueError("weekly training policy identity is server-owned")
        # Every date inside the snapshot is bounded by the day it reasons about.
        self.observation = recommendation_outcomes.normalize_observation(
            self.observation, as_of=self.as_of_date
        )
        self.recommendation = recommendation_outcomes.normalize_recommendation(self.recommendation)
        self.evidence = recommendation_outcomes.normalize_evidence(
            self.evidence, as_of=self.as_of_date
        )
        serialized = (
            ("observation", self.observation, recommendation_outcomes.MAX_OBSERVATION_JSON_LENGTH),
            ("recommendation", self.recommendation, recommendation_outcomes.MAX_RECOMMENDATION_JSON_LENGTH),
            ("evidence", self.evidence, recommendation_outcomes.MAX_EVIDENCE_JSON_LENGTH),
        )
        for label, value, limit in serialized:
            if len(recommendation_outcomes.canonical_json(value)) > limit:
                raise ValueError(f"{label} exceeds its canonical storage limit")
        return self


class RecommendationDecisionRequest(BaseModel):
    """One append-only decision on a stored recommendation.

    ``expected_decision_revision_id`` is required — including an explicit
    ``null`` for the first decision — so a client can never append on top of a
    decision it never saw. Saving one records feedback and applies nothing.
    """

    model_config = ConfigDict(extra="forbid")

    request_id: Annotated[str, StringConstraints(pattern=recommendation_outcomes.REQUEST_ID_PATTERN)]
    expected_decision_revision_id: Annotated[Optional[int], Field(strict=True, ge=1)]
    decision: Literal["accept", "modify", "reject", "keep", "discuss"]
    modification: Optional[dict] = None
    reason: str = Field(default="", max_length=recommendation_outcomes.MAX_REASON_LENGTH)

    @model_validator(mode="after")
    def validate_decision(self):
        if self.decision == "modify":
            if self.modification is None:
                raise ValueError("a 'modify' decision requires a bounded modification summary")
            self.modification = recommendation_outcomes.normalize_modification(self.modification)
        elif self.modification is not None:
            # A stale alternative must never outlive the state that described it.
            raise ValueError(f"a '{self.decision}' decision must not carry a modification")
        self.reason = self.reason.strip()
        return self


class RecommendationFollowthroughRequest(BaseModel):
    """One append-only follow-through confirmation on a stored recommendation.

    The client supplies only what it can honestly know: which of the four
    controlled states describes what it did, an optional bounded note, and the
    head it observed. Everything else — the outcome window, the observed
    evidence, the source, and the content schema version — is fixed by the
    server from the recommendation's own immutable snapshot, so a client can
    neither redate the window it is answering about nor invent what the logs
    showed.

    ``expected_followthrough_revision_id`` is required — including an explicit
    ``null`` for the first confirmation — so a correction can never be appended
    on top of a confirmation it never saw. Recording one is observation and
    applies nothing.
    """

    model_config = ConfigDict(extra="forbid")

    request_id: Annotated[
        str, StringConstraints(pattern=recommendation_followthrough.REQUEST_ID_PATTERN)
    ]
    expected_followthrough_revision_id: Annotated[Optional[int], Field(strict=True, ge=1)] = None
    # Required and non-null: a confirmation without an actionable decision to
    # answer about is not a weaker answer, it is a different (invalid) one.
    expected_decision_revision_id: Annotated[int, Field(strict=True, ge=1)]
    reported_status: Literal["followed", "partially_followed", "not_followed", "unknown"]
    note: str = Field(default="", max_length=recommendation_followthrough.MAX_NOTE_LENGTH)
    # The browser's local date, clamped server-side to real timezone skew.
    date: Optional[str] = None

    @model_validator(mode="after")
    def validate_followthrough(self):
        self.note = recommendation_followthrough.normalize_note(self.note)
        if self.date is not None:
            # Parsed here so a malformed date is a 422 contract error rather
            # than a surprise inside the write transaction.
            recommendation_followthrough.resolve_local_today(
                self.date, server_today=server_today()
            )
        return self


READINESS_COLUMNS = (
    "id, request_id, date, sleep_quality, energy, soreness, hunger, stress, "
    "pain_status, pain_note, available_time_minutes, intent, source, created_at"
)


def read_readiness_row(conn, as_of: str, *, exact=False):
    operator = "=" if exact else "<="
    try:
        return conn.execute(
            f"SELECT {READINESS_COLUMNS} FROM readiness_checkin_revisions "
            f"WHERE date {operator} ? ORDER BY date DESC, id DESC LIMIT 1", (as_of,),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return None
        raise


def read_readiness_head_id(conn, signal_date: str):
    row = conn.execute(
        "SELECT id FROM readiness_checkin_revisions WHERE date=? ORDER BY id DESC LIMIT 1",
        (signal_date,),
    ).fetchone()
    return int(row["id"]) if row else None


def _readiness_values(payload):
    return {
        "request_id": payload.request_id, "date": payload.date.isoformat(),
        **{field: getattr(payload, field) for field in readiness.SCALE_FIELDS},
        "pain_status": payload.pain_status, "pain_note": payload.pain_note,
        "available_time_minutes": payload.available_time_minutes, "intent": payload.intent,
        "source": "user_manual",
    }


def _readiness_fingerprint(value):
    return tuple(value.get(column) for column in (
        "date", *readiness.SCALE_FIELDS, "pain_status", "pain_note",
        "available_time_minutes", "intent", "source",
    ))


def save_readiness_revision(conn, payload: ReadinessRequest, *, assert_expected: bool):
    values = _readiness_values(payload)
    conn.execute("BEGIN IMMEDIATE")
    prior = conn.execute(
        f"SELECT {READINESS_COLUMNS} FROM readiness_checkin_revisions WHERE request_id=?",
        (payload.request_id,),
    ).fetchone()
    if prior is not None:
        if _readiness_fingerprint(dict(prior)) != _readiness_fingerprint(values):
            raise HTTPException(409, "This request key was already used with different readiness values")
        return {"row": prior, "duplicate": True}
    if assert_expected and payload.expected_revision_id != read_readiness_head_id(conn, values["date"]):
        raise HTTPException(409, "Readiness changed for this date; reload before saving")
    columns = list(values)
    cursor = conn.execute(
        f"INSERT INTO readiness_checkin_revisions({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
        tuple(values[column] for column in columns),
    )
    row = conn.execute(
        f"SELECT {READINESS_COLUMNS} FROM readiness_checkin_revisions WHERE id=?", (cursor.lastrowid,),
    ).fetchone()
    return {"row": row, "duplicate": False}


# Every column of one stored revision, in the order the read model expects.
COACHING_PROFILE_COLUMNS = (
    "id, request_id, effective_date, primary_goal, timeline_kind, target_date, "
    "training_age_months, available_days_per_week, session_duration_minutes, "
    "equipment_json, exercise_preferences_json, constraints_json, weight_direction, "
    "target_rate_kg_per_week, goal_weight_kg, "
    "pain_injury_status, pain_injury_note, nutrition_safety_status, nutrition_safety_note, "
    "source, created_at"
)

_PROFILE_KEY_CONFLICT = (
    "This request key was already used with different coaching profile values. "
    "Reload the coaching profile and save again."
)
_PROFILE_STALE_CONFLICT = (
    "The coaching profile changed since this form was loaded. "
    "Reload the coaching profile before saving so nothing is overwritten."
)


def read_coaching_profile_row(conn, as_of: str):
    """The revision in effect on ``as_of``: latest effective_date, then id.

    Returns ``None`` when the table does not exist yet, so a read on a database
    that predates this slice reports an explicit "no profile" instead of
    creating or migrating schema on a GET path. Only the missing-table case is
    absorbed — a locked or corrupt database still raises, so a real fault is
    never quietly reported as "the user has no coaching profile".
    """
    try:
        return conn.execute(
            f"SELECT {COACHING_PROFILE_COLUMNS} FROM coaching_profile_revisions "
            "WHERE effective_date <= ? ORDER BY effective_date DESC, id DESC LIMIT 1",
            (as_of,),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return None
        raise


def read_coaching_profile_snapshot(conn, as_of: str):
    """Return one coherent SQLite snapshot: as-of row plus global write head.

    A single SQL statement prevents a concurrent commit from pairing an older
    profile with a newer optimistic-concurrency token. The left join preserves
    a head token even when no profile is yet effective for ``as_of``.
    """
    try:
        snapshot = conn.execute(
            f"SELECT p.*, h.concurrency_head_revision_id "
            f"FROM (SELECT MAX(id) AS concurrency_head_revision_id "
            f"      FROM coaching_profile_revisions) AS h "
            f"LEFT JOIN (SELECT {COACHING_PROFILE_COLUMNS} "
            f"           FROM coaching_profile_revisions "
            f"           WHERE effective_date <= ? "
            f"           ORDER BY effective_date DESC, id DESC LIMIT 1) AS p "
            f"ON 1 = 1",
            (as_of,),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return None, None
        raise
    head = snapshot["concurrency_head_revision_id"] if snapshot is not None else None
    row = snapshot if snapshot is not None and snapshot["id"] is not None else None
    return row, int(head) if head is not None else None


def read_coaching_profile_head_id(conn):
    """Newest append-only revision id, independent of its effective date.

    This is the optimistic-concurrency token paired with an as-of profile. A
    future-effective revision must not appear in today's profile, but it still
    must be visible as the write head so reloading can recover from a 409.
    """
    try:
        row = conn.execute(
            "SELECT id FROM coaching_profile_revisions ORDER BY id DESC LIMIT 1"
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return None
        raise
    return int(row["id"]) if row is not None else None


def coaching_profile_as_of(conn, as_of: str):
    """The normalized profile in effect on ``as_of``, or ``None``."""
    row = read_coaching_profile_row(conn, as_of)
    return coaching_profile.row_to_profile(row) if row is not None else None


def _find_coaching_profile_revision(conn, request_id: str):
    return conn.execute(
        f"SELECT {COACHING_PROFILE_COLUMNS} FROM coaching_profile_revisions WHERE request_id = ?",
        (request_id,),
    ).fetchone()


def _coaching_profile_fingerprint(values: dict) -> tuple:
    """The saved values a replay must match exactly, in a stable order."""
    return tuple(
        values[column]
        for column in (
            "effective_date", "primary_goal", "timeline_kind", "target_date",
            "training_age_months", "available_days_per_week", "session_duration_minutes",
            "equipment_json", "exercise_preferences_json", "constraints_json",
            "weight_direction", "target_rate_kg_per_week", "goal_weight_kg",
            "pain_injury_status", "pain_injury_note",
            "nutrition_safety_status", "nutrition_safety_note", "source",
        )
    )


def coaching_profile_insert_values(payload: CoachingProfileRequest) -> dict:
    """Normalize a validated request into exactly what one revision row stores."""
    return {
        "request_id": payload.request_id,
        "effective_date": payload.effective_date.isoformat(),
        "primary_goal": payload.primary_goal,
        "timeline_kind": payload.timeline_kind,
        "target_date": payload.target_date.isoformat() if payload.target_date else None,
        "training_age_months": payload.training_age_months,
        "available_days_per_week": payload.available_days_per_week,
        "session_duration_minutes": payload.session_duration_minutes,
        "equipment_json": coaching_profile.serialize_list(payload.equipment),
        "exercise_preferences_json": coaching_profile.serialize_list(payload.exercise_preferences),
        "constraints_json": coaching_profile.serialize_list(payload.constraints),
        "weight_direction": payload.weight_direction,
        "target_rate_kg_per_week": payload.target_rate_kg_per_week,
        "goal_weight_kg": payload.goal_weight_kg,
        "pain_injury_status": payload.pain_injury_status,
        "pain_injury_note": payload.pain_injury_note,
        "nutrition_safety_status": payload.nutrition_safety_status,
        "nutrition_safety_note": payload.nutrition_safety_note,
        "source": "user",
    }


def _coaching_profile_replay_or_conflict(prior, values: dict) -> dict:
    """An exact replay returns the original revision; any drift is a 409."""
    if _coaching_profile_fingerprint(dict(prior)) != _coaching_profile_fingerprint(values):
        raise HTTPException(status_code=409, detail=_PROFILE_KEY_CONFLICT)
    return {"row": prior, "duplicate": True}


def save_coaching_profile_revision(conn, payload: CoachingProfileRequest, *, assert_expected: bool) -> dict:
    """Append one complete revision, idempotently and without overwriting.

    Nothing else is touched: this writes exactly one ``coaching_profile_revisions``
    row and never reads or updates goals, templates, diary entries, workouts,
    body metrics, or any other history.
    """
    values = coaching_profile_insert_values(payload)

    # Serialize compare-and-append before reading either the idempotency key or
    # revision head. A deferred transaction leaves a race where two distinct
    # request keys can both validate the same expected revision and then append;
    # BEGIN IMMEDIATE acquires SQLite's write reservation up front so the second
    # request observes the first request's committed head and receives 409.
    conn.execute("BEGIN IMMEDIATE")

    # 1) Fast path: this key already produced a revision — return it, write nothing.
    prior = _find_coaching_profile_revision(conn, payload.request_id)
    if prior is not None:
        return _coaching_profile_replay_or_conflict(prior, values)

    # 2) Optimistic concurrency: refuse to append on top of an unseen revision
    #    rather than silently burying the newer answer under this one.
    if assert_expected:
        latest_id = read_coaching_profile_head_id(conn)
        if payload.expected_revision_id != latest_id:
            raise HTTPException(status_code=409, detail=_PROFILE_STALE_CONFLICT)

    # 3) Append. A concurrent save that raced us to the same request key trips
    #    the UNIQUE constraint here: roll back and return the committed winner.
    columns = list(values)
    try:
        cursor = conn.execute(
            f"INSERT INTO coaching_profile_revisions({', '.join(columns)}) "
            f"VALUES ({', '.join('?' for _ in columns)})",
            tuple(values[column] for column in columns),
        )
    except sqlite3.IntegrityError:
        conn.rollback()
        winner = _find_coaching_profile_revision(conn, payload.request_id)
        if winner is None:
            raise
        return _coaching_profile_replay_or_conflict(winner, values)

    row = conn.execute(
        f"SELECT {COACHING_PROFILE_COLUMNS} FROM coaching_profile_revisions WHERE id = ?",
        (int(cursor.lastrowid),),
    ).fetchone()
    return {"row": row, "duplicate": False}


# --------------------------------------------------------------------------- #
# Weekly coaching suggestion decisions (issue #29, S13)
#
# One append-only audit row per reviewed week. This is the only path in Health
# OS where a review's suggestion reaches a saved goal, and only an explicit
# Approve on the one branch that changes calories does so.
# --------------------------------------------------------------------------- #

COACHING_SUGGESTION_DECISION_COLUMNS = (
    "id, request_id, week_start, week_end, suggestion_id, kind, decision, "
    "from_calorie_target, to_calorie_target, applied, policy_id, policy_version, "
    "evidence_json, source, content_schema_version, decided_at"
)

_SUGGESTION_KEY_CONFLICT = (
    "This request key was already used for a different weekly suggestion decision. "
    "Reload the Weekly Review and decide again."
)
_SUGGESTION_WEEK_DECIDED = (
    "This week's suggestion has already been decided. Reload the Weekly Review."
)
_SUGGESTION_STALE = (
    "The suggestion on screen is no longer the one this week produces. "
    "Reload the Weekly Review before deciding."
)
_SUGGESTION_NOT_OFFERED = (
    "No weekly suggestion is open for that week."
)


def _suggestion_decision_view(row) -> dict | None:
    """One stored decision as the review and the API publish it."""
    if row is None:
        return None
    data = dict(row)
    return {
        "week_start": data.get("week_start"),
        "week_end": data.get("week_end"),
        "suggestion_id": data.get("suggestion_id"),
        "kind": data.get("kind"),
        "decision": data.get("decision"),
        "from_calorie_target": data.get("from_calorie_target"),
        "to_calorie_target": data.get("to_calorie_target"),
        "applied": bool(data.get("applied")),
        "decided_at": data.get("decided_at"),
    }


def _coaching_note_config():
    """The weekly note's gate, resolved from process configuration only.

    Off unless the owner explicitly enabled it; see ``app/anthropic_note.py``
    for the four things that have to be true at once.
    """
    return anthropic_note.resolve_config(os.environ)


def _note_transport():
    return NOTE_TRANSPORT if NOTE_TRANSPORT is not None else anthropic_note.urllib_transport


def _coaching_note_view(conn, *, config, week_start, suggestion) -> dict:
    """Whether the note is on, what it has cost this month, and what is left.

    There is no AI area in Settings to put this in, so it rides the payload the
    feature already belongs to. Read-only: two indexed aggregates and one keyed
    lookup, and nothing here generates, reserves or transmits anything.
    """
    month = coaching_note_ledger.utc_month()
    usage = coaching_note_ledger.month_usage(conn, month)
    shared_spent = coaching_note_ledger.shared_month_usage(conn, month)
    reservation = anthropic_note.RESERVATION_CENTS
    cap = int(config.monthly_cap_cents or 0)
    week_generated = bool(week_start) and coaching_note_ledger.week_is_spent(conn, week_start)
    room = (config.enabled
            and usage["spent_cents"] + reservation <= cap
            and shared_spent + reservation <= coaching_note_ledger.SHARED_HARD_CAP_CENTS)
    view = anthropic_note.capabilities(config)
    view["spend"] = {
        "usage_month": month,
        "spent_cents": usage["spent_cents"],
        "notes": usage["notes"],
        "cap_cents": config.monthly_cap_cents,
        "shared_spent_cents": shared_spent,
        "shared_cap_cents": coaching_note_ledger.SHARED_HARD_CAP_CENTS,
    }
    view["week_generated"] = week_generated
    # The one thing the client acts on: ask for a note, or do not. A week with
    # no attempt left, a full month and a closed gate all read as False. A week
    # whose only refusal was length still has one, so it reads as True and the
    # owner gets the note the first answer was too wordy to deliver.
    view["can_generate"] = bool(
        room and not week_generated and suggestion is not None
        and not suggestion.get("note")
    )
    return view


def read_coaching_suggestion_decision(conn, week_start: str):
    """The decision recorded for one reviewed week, or ``None``.

    A database that predates this slice has no table, which reads as an explicit
    "nothing decided" rather than creating schema on a read path. Only the
    missing-table case is absorbed: a locked or corrupt database still raises.
    """
    try:
        return conn.execute(
            f"SELECT {COACHING_SUGGESTION_DECISION_COLUMNS} "
            "FROM coaching_suggestion_decisions WHERE week_start = ?",
            (week_start,),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return None
        raise


def _find_suggestion_decision_by_key(conn, request_id: str):
    return conn.execute(
        f"SELECT {COACHING_SUGGESTION_DECISION_COLUMNS} "
        "FROM coaching_suggestion_decisions WHERE request_id = ?",
        (request_id,),
    ).fetchone()


# --------------------------------------------------------------------------- #
# Recommendation snapshots and decisions (issue #29)
#
# Both tables are append-only and inert. Nothing below applies a proposal or
# touches goals, templates, workouts, nutrition, body data, the coaching
# profile, readiness, or any plan.
# --------------------------------------------------------------------------- #

RECOMMENDATION_COLUMNS = (
    "id, request_id, supersedes_recommendation_revision_id, as_of_date, domain, "
    "observation_json, recommendation_json, evidence_json, producer_type, "
    "policy_id, policy_version, content_schema_version, created_at"
)

RECOMMENDATION_DECISION_COLUMNS = (
    "id, request_id, recommendation_revision_id, supersedes_decision_revision_id, "
    "decision, modification_json, reason, source, created_at"
)

_UNKNOWN_RECOMMENDATION = "Unknown recommendation revision"
_RECOMMENDATION_KEY_CONFLICT = (
    "This request key was already used with a different recommendation snapshot. "
    "Use a new request id for a new recommendation."
)
_RECOMMENDATION_BRANCH_CONFLICT = (
    "That recommendation revision has already been superseded by a correction. "
    "Reload it before correcting again so the history cannot branch."
)
_SUPERSEDED_RECOMMENDATION_DECISION_CONFLICT = (
    "That recommendation revision has been superseded by a correction. "
    "Reload the current recommendation before recording a decision."
)
_UNREADABLE_WEEKLY_RECOMMENDATION_DECISION_CONFLICT = (
    "That weekly recommendation is unreadable. "
    "No decision was recorded."
)
_DECISION_KEY_CONFLICT = (
    "This request key was already used with a different decision. "
    "Use a new request id for a new decision."
)
_DECISION_STALE_CONFLICT = (
    "This recommendation's decision changed since it was loaded. "
    "Reload the recommendation before deciding so nothing is buried."
)


def _recommendation_parts(conn, revision_id: int):
    """Recommendation row, successor id, latest decision row, and decision head.

    The caller owns the transaction, so all four reads are consistent with each
    other — and, on a write path, with the append that just happened.
    """
    row = conn.execute(
        f"SELECT {RECOMMENDATION_COLUMNS} FROM recommendation_revisions WHERE id = ?",
        (revision_id,),
    ).fetchone()
    if row is None:
        return None, None, None, None
    successor = conn.execute(
        "SELECT MIN(id) AS id FROM recommendation_revisions "
        "WHERE supersedes_recommendation_revision_id = ?",
        (revision_id,),
    ).fetchone()
    superseded_by = successor["id"] if successor is not None else None
    decision = conn.execute(
        f"SELECT {RECOMMENDATION_DECISION_COLUMNS} FROM recommendation_decision_revisions "
        "WHERE recommendation_revision_id = ? ORDER BY id DESC LIMIT 1",
        (revision_id,),
    ).fetchone()
    return (
        row,
        int(superseded_by) if superseded_by is not None else None,
        decision,
        int(decision["id"]) if decision is not None else None,
    )


def read_recommendation_snapshot(conn, revision_id: int):
    """One coherent read-only snapshot for the detail endpoint.

    An explicit read transaction stops the recommendation, its successor, and
    the decision head from being assembled across concurrent commits, so a
    client can never receive an older decision paired with a newer concurrency
    token. Nothing here initializes schema or writes: a database that predates
    this slice reports "no recommendation" instead of gaining tables on a GET.
    """
    try:
        conn.execute("BEGIN")
        try:
            return _recommendation_parts(conn, revision_id)
        finally:
            # End the read transaction; there is nothing to commit.
            conn.rollback()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return None, None, None, None
        raise


def read_recommendation_decision_head_id(conn, revision_id: int):
    """The newest decision id for one recommendation — its concurrency token."""
    row = conn.execute(
        "SELECT id FROM recommendation_decision_revisions "
        "WHERE recommendation_revision_id = ? ORDER BY id DESC LIMIT 1",
        (revision_id,),
    ).fetchone()
    return int(row["id"]) if row is not None else None


def recommendation_insert_values(payload: RecommendationRequest) -> dict:
    """Exactly what one immutable revision row stores, canonically serialized."""
    return {
        "request_id": payload.request_id,
        "supersedes_recommendation_revision_id": payload.supersedes_recommendation_revision_id,
        "as_of_date": payload.as_of_date.isoformat(),
        "domain": payload.domain,
        "observation_json": recommendation_outcomes.canonical_json(payload.observation),
        "recommendation_json": recommendation_outcomes.canonical_json(payload.recommendation),
        "evidence_json": recommendation_outcomes.canonical_json(payload.evidence),
        "producer_type": recommendation_outcomes.PRODUCER_TYPE,
        "policy_id": payload.policy_id,
        "policy_version": payload.policy_version,
        "content_schema_version": recommendation_outcomes.CONTENT_SCHEMA_VERSION,
    }


# Everything a replay must match. Canonical JSON makes this a byte comparison,
# so any drift in the snapshot, its lineage, or its provenance is a conflict.
_RECOMMENDATION_FINGERPRINT_COLUMNS = (
    "supersedes_recommendation_revision_id", "as_of_date", "domain",
    "observation_json", "recommendation_json", "evidence_json",
    "producer_type", "policy_id", "policy_version", "content_schema_version",
)

# The path id is part of the decision fingerprint, so replaying a key against a
# different recommendation is a conflict rather than a second silent append.
# The observed head is deliberately excluded: it is history, not intent.
_DECISION_FINGERPRINT_COLUMNS = (
    "recommendation_revision_id", "decision", "modification_json", "reason", "source",
)


def _recommendation_fingerprint(values: dict) -> tuple:
    return tuple(values[column] for column in _RECOMMENDATION_FINGERPRINT_COLUMNS)


def _decision_fingerprint(values: dict) -> tuple:
    return tuple(values[column] for column in _DECISION_FINGERPRINT_COLUMNS)


def _find_recommendation_revision(conn, request_id: str):
    return conn.execute(
        f"SELECT {RECOMMENDATION_COLUMNS} FROM recommendation_revisions WHERE request_id = ?",
        (request_id,),
    ).fetchone()


def _find_recommendation_decision(conn, request_id: str):
    return conn.execute(
        f"SELECT {RECOMMENDATION_DECISION_COLUMNS} FROM recommendation_decision_revisions "
        "WHERE request_id = ?",
        (request_id,),
    ).fetchone()


def _replay_or_conflict(prior, values: dict, fingerprint, detail: str) -> dict:
    """An exact replay returns the original row; any drift is a 409."""
    if fingerprint(dict(prior)) != fingerprint(values):
        raise HTTPException(status_code=409, detail=detail)
    return {"row": prior, "duplicate": True}


def _append_revision(conn, table: str, columns_sql: str, values: dict, find_existing, replay):
    """Insert one row, resolving a UNIQUE race against the committed winner."""
    columns = list(values)
    try:
        cursor = conn.execute(
            f"INSERT INTO {table}({', '.join(columns)}) "
            f"VALUES ({', '.join('?' for _ in columns)})",
            tuple(values[column] for column in columns),
        )
    except sqlite3.IntegrityError:
        # A concurrent save raced us to the same request key: roll back and
        # return the committed winner, but only if it is the same write.
        conn.rollback()
        winner = find_existing(conn, values["request_id"])
        if winner is None:
            raise
        return replay(winner, values)
    row = conn.execute(
        f"SELECT {columns_sql} FROM {table} WHERE id = ?", (int(cursor.lastrowid),)
    ).fetchone()
    return {"row": row, "duplicate": False}


def save_recommendation_revision(conn, payload: RecommendationRequest) -> dict:
    """Append one immutable recommendation revision.

    Nothing else in the database is read or written: this is storage ingress
    only, and no route in this slice invokes a policy that generates one.
    """
    values = recommendation_insert_values(payload)

    # Serialize compare-and-append before reading the idempotency key or the
    # correction lineage, so two concurrent corrections of the same revision
    # cannot both observe "not yet superseded" and branch the history.
    conn.execute("BEGIN IMMEDIATE")

    prior = _find_recommendation_revision(conn, payload.request_id)
    if prior is not None:
        return _replay_or_conflict(
            prior, values, _recommendation_fingerprint, _RECOMMENDATION_KEY_CONFLICT
        )

    superseded = values["supersedes_recommendation_revision_id"]
    if superseded is not None:
        target = conn.execute(
            "SELECT id FROM recommendation_revisions WHERE id = ?", (superseded,)
        ).fetchone()
        if target is None:
            raise HTTPException(status_code=404, detail=_UNKNOWN_RECOMMENDATION)
        existing = conn.execute(
            "SELECT id FROM recommendation_revisions "
            "WHERE supersedes_recommendation_revision_id = ? LIMIT 1",
            (superseded,),
        ).fetchone()
        if existing is not None:
            raise HTTPException(status_code=409, detail=_RECOMMENDATION_BRANCH_CONFLICT)

    return _append_revision(
        conn, "recommendation_revisions", RECOMMENDATION_COLUMNS, values,
        _find_recommendation_revision,
        lambda winner, current: _replay_or_conflict(
            winner, current, _recommendation_fingerprint, _RECOMMENDATION_KEY_CONFLICT
        ),
    )


def save_recommendation_decision_revision(
    conn, revision_id: int, payload: RecommendationDecisionRequest
) -> dict:
    """Append one decision revision without overwriting the previous one.

    The decision is durable feedback, not authorization: this appends exactly one
    row and never applies, schedules, or evaluates anything.
    """
    values = {
        "request_id": payload.request_id,
        "recommendation_revision_id": revision_id,
        "decision": payload.decision,
        "modification_json": (
            None if payload.modification is None
            else recommendation_outcomes.canonical_json(payload.modification)
        ),
        "reason": payload.reason,
        "source": recommendation_outcomes.DECISION_SOURCE,
    }

    conn.execute("BEGIN IMMEDIATE")

    prior = _find_recommendation_decision(conn, payload.request_id)
    if prior is not None:
        return _replay_or_conflict(prior, values, _decision_fingerprint, _DECISION_KEY_CONFLICT)

    target = conn.execute(
        f"SELECT {RECOMMENDATION_COLUMNS} FROM recommendation_revisions WHERE id = ?",
        (revision_id,),
    ).fetchone()
    if target is None:
        raise HTTPException(status_code=404, detail=_UNKNOWN_RECOMMENDATION)

    # The content and stale-target checks share the same IMMEDIATE transaction
    # as the decision append. Generic recommendation histories retain their
    # older append-only decision behavior.
    if (
        target["policy_id"] == wtr.POLICY_ID
        and recommendation_outcomes.row_to_recommendation(target) is None
    ):
        raise HTTPException(
            status_code=409, detail=_UNREADABLE_WEEKLY_RECOMMENDATION_DECISION_CONFLICT
        )
    if target["policy_id"] == wtr.POLICY_ID and conn.execute(
        "SELECT 1 FROM recommendation_revisions "
        "WHERE supersedes_recommendation_revision_id = ? LIMIT 1",
        (revision_id,),
    ).fetchone() is not None:
        raise HTTPException(
            status_code=409, detail=_SUPERSEDED_RECOMMENDATION_DECISION_CONFLICT
        )

    # Optimistic concurrency: refuse to append on top of a decision this request
    # never saw, rather than burying the newer answer under an older intent.
    head_id = read_recommendation_decision_head_id(conn, revision_id)
    if payload.expected_decision_revision_id != head_id:
        raise HTTPException(status_code=409, detail=_DECISION_STALE_CONFLICT)
    values["supersedes_decision_revision_id"] = head_id

    return _append_revision(
        conn, "recommendation_decision_revisions", RECOMMENDATION_DECISION_COLUMNS, values,
        _find_recommendation_decision,
        lambda winner, current: _replay_or_conflict(
            winner, current, _decision_fingerprint, _DECISION_KEY_CONFLICT
        ),
    )


nutrition_entry_totals = nutrition_history.nutrition_entry_totals
nutrition_entry_knowledge = nutrition_history.nutrition_entry_knowledge
nutrition_entries_payload = nutrition_history.nutrition_entries_payload


# Guardrail against pathological copies (e.g. a corrupted source day). A single
# day of real logging is well under this; anything larger is rejected outright.
COPY_MAX_ENTRIES = 100

# Snapshot columns copied verbatim from a source entry onto its copy. Nutrient
# values, serving text, provenance (source/food_id) and the food name are
# preserved exactly so a copy is an independent historical snapshot.
_COPY_SNAPSHOT_COLUMNS = [
    "food_name", "serving", "calories", "protein_g", "carbs_g", "fat_g",
    "fiber_g", "sugar_g", "saturated_fat_g", "sodium_mg", "food_id", "source",
]


def copy_provenance_note(original_notes: str, source_date) -> str:
    """Annotate a copied entry so its origin is visible in the diary.

    The original note is preserved and a plain-text ``copied from <date>``
    marker is appended. The marker contains only an ISO date, so it can never
    introduce HTML. Existing notes are not truncated: they are a historical
    snapshot and may already be at the normal input limit.
    """
    marker = f"copied from {source_date}"
    base = (original_notes or "").strip()
    combined = f"{base} · {marker}" if base else marker
    return combined


def prepare_copied_entries(rows: list[dict], *, source_date, target_meal=None) -> list[dict]:
    """Build insert-ready copies of ``rows`` preserving each nutrient snapshot.

    ``target_meal`` retargets every copy (meal-mode); when ``None`` each copy
    keeps its original meal (whole-day mode). Provenance is added to notes.
    """
    prepared = []
    for row in rows:
        copy = {column: row[column] for column in _COPY_SNAPSHOT_COLUMNS}
        copy["source_entry_id"] = row["id"]
        copy["nutrient_knowledge"] = row.get("nutrient_knowledge")
        copy["meal"] = target_meal or row["meal"]
        copy["notes"] = copy_provenance_note(row.get("notes"), source_date)
        prepared.append(copy)
    return prepared


def plan_nutrition_copy(conn, payload: CopyNutritionRequest) -> dict:
    """Validate a copy request and return the prepared plan (no writes).

    Raises ``HTTPException`` for empty sources, invalid meal selection,
    same-day whole-day copies, and oversized batches. Source rows are read
    read-only, so the historical source day is never mutated.
    """
    if not conn.in_transaction:
        conn.execute('BEGIN')
    source_date = payload.source_date
    target_date = payload.target_date or server_today()

    if payload.mode == "meal":
        if payload.source_meal is None:
            raise HTTPException(status_code=400, detail="Select which meal to copy")
        target_meal = payload.target_meal or payload.source_meal
        rows = [dict(row) for row in conn.execute(
            "SELECT * FROM nutrition_entries WHERE date = ? AND meal = ? ORDER BY id",
            (str(source_date), payload.source_meal),
        ).fetchall()]
        if not rows:
            raise HTTPException(status_code=400, detail=f"No {payload.source_meal} entries on {source_date} to copy")
        prepared = prepare_copied_entries(rows, source_date=source_date, target_meal=target_meal)
        source = {"date": str(source_date), "meal": payload.source_meal}
        target = {"date": str(target_date), "meal": target_meal}
    else:
        if source_date == target_date:
            raise HTTPException(status_code=400, detail="Pick a different target date for a whole-day copy")
        rows = [dict(row) for row in conn.execute(
            "SELECT * FROM nutrition_entries WHERE date = ? ORDER BY id",
            (str(source_date),),
        ).fetchall()]
        if not rows:
            raise HTTPException(status_code=400, detail=f"No entries on {source_date} to copy")
        prepared = prepare_copied_entries(rows, source_date=source_date, target_meal=None)
        source = {"date": str(source_date), "meal": None}
        target = {"date": str(target_date), "meal": None}

    if len(prepared) > COPY_MAX_ENTRIES:
        raise HTTPException(status_code=400, detail=f"Too many entries to copy at once (max {COPY_MAX_ENTRIES})")

    from . import entry_corrections as corrections
    from . import nutrition_knowledge as nutrient_truth
    # Load proof only after selecting source rows; previews never create sidecars.
    for row in rows:
        row["nutrient_knowledge"] = nutrient_truth.load(
            conn, "entry", row["id"], recorded_values=row
        )
    prepared = prepare_copied_entries(
        rows,
        source_date=source_date,
        target_meal=target["meal"] if payload.mode == "meal" else None,
    )
    review_hash = corrections.fingerprint(dict(
        mode=payload.mode, source=source, target=target,
        rows=[dict(corrections.entry_view(corrections.load_state(conn, row['id'])),
                   nutrient_knowledge=row["nutrient_knowledge"]) for row in rows]))
    return {
        "review_fingerprint": review_hash,
        "mode": payload.mode,
        "source": source,
        "target": target,
        "target_date": target_date,
        "entry_count": len(prepared),
        "totals": nutrition_entry_totals(prepared),
        "nutrient_knowledge": nutrition_entry_knowledge(prepared),
        "entries": prepared,
    }


def insert_copied_entries(conn, target_date, prepared: list[dict]) -> int:
    """Append prepared copies to ``target_date``; returns rows inserted."""
    inserted = 0
    for copy in prepared:
        cur = conn.execute(
            """
            INSERT INTO nutrition_entries(
                date, meal, food_name, serving, calories, protein_g, carbs_g, fat_g,
                fiber_g, sugar_g, saturated_fat_g, sodium_mg, food_id, source, notes
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(target_date), copy["meal"], copy["food_name"], copy["serving"],
                copy["calories"], copy["protein_g"], copy["carbs_g"], copy["fat_g"],
                copy["fiber_g"], copy["sugar_g"], copy["saturated_fat_g"], copy["sodium_mg"],
                copy["food_id"], copy["source"], copy["notes"],
            ),
        )
        if copy.get('source_entry_id'):
            from .entry_corrections import clone_metadata
            clone_metadata(conn, copy['source_entry_id'], int(cur.lastrowid))
        elif copy.get("source_template_item_id"):
            from . import nutrition_knowledge as nutrient_truth
            nutrient_truth.clone(
                conn, "meal_template_item", copy["source_template_item_id"],
                "entry", int(cur.lastrowid), recorded_values=copy,
            )
        pantry.deduct_copied_entry(conn, int(cur.lastrowid))
        inserted += 1
    return inserted


def _load_repeat_source(conn, entry_id: int) -> dict:
    """Return the stored diary row for ``entry_id`` or 404 if it is gone.

    The source is always re-read from the database (never trusted from the
    client) so both the preview and the confirm reflect the exact immutable
    snapshot that was stored, and a source deleted between preview and confirm
    surfaces as a clear 404 instead of a silent duplicate.
    """
    row = conn.execute(
        "SELECT * FROM nutrition_entries WHERE id = ?", (entry_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="This food entry no longer exists")
    return dict(row)


def build_repeat_preview(conn, entry_id: int) -> dict:
    """Describe what a repeat of ``entry_id`` would append — writing nothing.

    Returns the exact stored snapshot (food name, the human-readable serving
    string, the per-entry nutrient totals, and the source/food_id provenance)
    plus the default target (the source entry's own date and meal). Nutrients
    come straight from the stored diary row, never from the current catalog, so
    a catalog edit made after the original log can never change the preview.
    """
    if not conn.in_transaction:
        conn.execute('BEGIN')
    row = _load_repeat_source(conn, entry_id)
    from .entry_corrections import load_state
    from . import nutrition_knowledge as nutrient_truth
    return {
        "revision": load_state(conn, entry_id)['revision'],
        "source_entry_id": int(row["id"]),
        "food_name": row["food_name"],
        "serving": row["serving"],
        "notes": row["notes"],
        "source": row["source"],
        "food_id": row["food_id"],
        "totals": nutrition_entry_totals([row]),
        "nutrient_knowledge": nutrient_truth.load(
            conn, "entry", entry_id, recorded_values=row
        ),
        "default_date": row["date"],
        "default_meal": row["meal"],
        "meals": ["Breakfast", "Lunch", "Dinner", "Snacks"],
    }


# Returned when an idempotency key is reused for a materially different write.
_REPEAT_KEY_CONFLICT = "This idempotency key was already used for a different repeat"


def _find_repeat_operation(conn, idempotency_key: str):
    """Look up a previously recorded repeat operation by its idempotency key.

    Returns the full stored fingerprint (operation, source, resolved target) plus
    the produced row, so the caller can distinguish an exact replay from a
    conflicting key reuse. Isolated so the concurrency/rollback branch of
    ``confirm_repeat_nutrition_entry`` is deterministically exercisable in tests
    (by simulating a lookup miss on a key that is already committed at INSERT
    time).
    """
    return conn.execute(
        "SELECT operation, source_entry_id, result_entry_id, target_date, target_meal "
        "FROM nutrition_entry_operations WHERE idempotency_key = ?",
        (idempotency_key,),
    ).fetchone()


def _repeat_operation_matches(
    prior,
    entry_id: int,
    target_date: str,
    target_meal: str,
) -> bool:
    """Return whether ``prior`` is the same resolved repeat operation."""
    return (
        prior["operation"] == "repeat"
        and prior["source_entry_id"] == entry_id
        and prior["target_date"] == target_date
        and prior["target_meal"] == target_meal
    )


def _repeat_result_or_conflict(
    prior,
    entry_id: int,
    target_date: str,
    target_meal: str,
) -> dict:
    if not _repeat_operation_matches(prior, entry_id, target_date, target_meal):
        raise HTTPException(status_code=409, detail=_REPEAT_KEY_CONFLICT)
    return {"id": int(prior["result_entry_id"]), "date": prior["target_date"], "duplicate": True}


def confirm_repeat_nutrition_entry(conn, entry_id: int, payload: "RepeatEntryRequest", owner=None) -> dict:
    """Append one immutable snapshot copy of a diary entry, idempotently.

    Copies the same columns the copy/template flows use (food name, serving
    text, every nutrient, and the food_id/source provenance) into a brand-new
    independent row, so the original entry is never mutated and a later catalog
    edit cannot change either copy. Notes are preserved verbatim — no "copied
    from" marker, because a repeat logs the food again rather than copying from
    another day. When the entry references a catalog food its usage counter and
    recency advance so recent-food ranking stays accurate.

    Idempotency: the client-supplied ``idempotency_key`` is recorded alongside
    the row it produced. Replaying the same key returns the original result and
    writes nothing (``duplicate=True``); the PRIMARY KEY closes the concurrent
    double-submit race by failing the second INSERT, which is then rolled back
    to the winner rather than duplicated.
    """
    from . import entry_corrections as corrections
    conn.execute('BEGIN IMMEDIATE')
    key = payload.idempotency_key
    request_hash = corrections.fingerprint(dict(operation='repeat', entry_id=entry_id, **payload.model_dump(mode='json')))
    personal = conn.execute('SELECT pv.owner FROM nutrition_entries ne JOIN personal_food_versions pv ON pv.food_id=ne.food_id WHERE ne.id=?', (entry_id,)).fetchone()
    if personal:
        if owner != personal['owner']:
            raise HTTPException(409, 'This personal repeat belongs to another owner.')
        request_hash = corrections.fingerprint(dict(owner=owner, request=request_hash))
    receipt = corrections.reuse_receipt(conn, key, request_hash)
    if receipt:
        return receipt
    # 1) Fast path: this key already produced a row — return it, write nothing.
    prior = _find_repeat_operation(conn, key)
    if prior is not None:
        # Bind replays to the fully resolved operation fingerprint. Optional API
        # targets resolve to the immutable source defaults; if the source was
        # later deleted, the committed operation preserves those resolved values.
        source_defaults = conn.execute(
            "SELECT date, meal FROM nutrition_entries WHERE id = ?", (entry_id,)
        ).fetchone()
        requested_date = (
            str(payload.target_date)
            if payload.target_date is not None
            else prior["target_date"]
        )
        requested_meal = (
            payload.target_meal
            if payload.target_meal is not None
            else prior["target_meal"]
        )
        return _repeat_result_or_conflict(prior, entry_id, requested_date, requested_meal)

    # 2) Re-read the source snapshot; 404 if it was deleted since preview.
    row = _load_repeat_source(conn, entry_id)
    if corrections.load_state(conn, entry_id)['revision'] != payload.expected_revision:
        raise HTTPException(409, 'This entry changed since review. Review Duplicate again.')
    target_date = str(payload.target_date) if payload.target_date is not None else row["date"]
    target_meal = payload.target_meal or row["meal"]
    snapshot = {column: row[column] for column in _COPY_SNAPSHOT_COLUMNS}

    # 3) Append the independent snapshot copy.
    cur = conn.execute(
        """
        INSERT INTO nutrition_entries(
            date, meal, food_name, serving, calories, protein_g, carbs_g, fat_g,
            fiber_g, sugar_g, saturated_fat_g, sodium_mg, food_id, source, notes
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            target_date, target_meal, snapshot["food_name"], snapshot["serving"],
            snapshot["calories"], snapshot["protein_g"], snapshot["carbs_g"], snapshot["fat_g"],
            snapshot["fiber_g"], snapshot["sugar_g"], snapshot["saturated_fat_g"], snapshot["sodium_mg"],
            snapshot["food_id"], snapshot["source"], row["notes"],
        ),
    )
    new_id = int(cur.lastrowid)

    # 4) Record the operation. A concurrent confirm that raced us to the same
    #    key trips the PRIMARY KEY here: undo our insert and return the winner.
    try:
        conn.execute(
            "INSERT INTO nutrition_entry_operations("
            "idempotency_key, operation, source_entry_id, result_entry_id, target_date, target_meal) "
            "VALUES (?, 'repeat', ?, ?, ?, ?)",
            (key, entry_id, new_id, target_date, target_meal),
        )
    except sqlite3.IntegrityError:
        conn.rollback()
        winner = _find_repeat_operation(conn, key)
        if winner is None:
            raise
        return _repeat_result_or_conflict(winner, entry_id, target_date, target_meal)

    # 5) Advance catalog usage/recency for accurate recents ranking.
    if snapshot["food_id"] is not None:
        food_catalog.bump_food_usage(conn, int(snapshot["food_id"]), owner=owner)
    corrections.clone_metadata(conn, entry_id, new_id)
    pantry.deduct_copied_entry(conn, new_id)
    result = {"id": new_id, "date": target_date, "duplicate": False}
    corrections.save_reuse_receipt(conn, key, request_hash, result)
    return result


# Saved meals / templates. A template snapshots one logged meal so it can be
# re-applied later. Limits guard against pathological data: a real meal is a
# handful of items, and the active-template list stays phone-scrollable.
MEAL_TEMPLATE_MAX_ITEMS = COPY_MAX_ENTRIES
MEAL_TEMPLATE_MAX_ACTIVE = 200

# Snapshot columns copied verbatim from a diary entry into a template item and
# back out again. Identical to the copy-flow snapshot so a re-applied template is
# an independent historical snapshot, never a live reference.
_TEMPLATE_SNAPSHOT_COLUMNS = [*_COPY_SNAPSHOT_COLUMNS, "notes"]


def template_provenance_note(original_notes: str, template_name: str) -> str:
    """Annotate an applied template item so its origin is visible in the diary.

    The original snapshot note is preserved and a plain-text ``from saved meal``
    marker is appended. The template name is not interpolated into the marker so
    the note can never carry HTML from a user-chosen name; escaping still happens
    at render time.
    """
    marker = "from saved meal"
    base = (original_notes or "").strip()
    return f"{base} · {marker}" if base else marker


def meal_template_summary(conn, row: dict) -> dict:
    """Serialize a template row plus its item count and snapshot totals."""
    items = load_template_items(conn, row["id"])
    return {
        "id": row["id"],
        "name": row["name"],
        "source_date": row["source_date"],
        "source_meal": row["source_meal"],
        "is_archived": bool(row["is_archived"]),
        "use_count": row["use_count"],
        "last_used_at": row["last_used_at"],
        "created_at": row["created_at"],
        "item_count": len(items),
        "totals": nutrition_entry_totals(items),
        "nutrient_knowledge": nutrition_entry_knowledge(items),
    }


def get_meal_template_or_404(conn, template_id: int) -> dict:
    row = conn.execute("SELECT * FROM meal_templates WHERE id = ?", (template_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Saved meal not found")
    return dict(row)


def load_template_items(conn, template_id: int) -> list[dict]:
    items = [dict(item) for item in conn.execute(
        "SELECT * FROM meal_template_items WHERE template_id = ? ORDER BY item_index, id",
        (template_id,),
    ).fetchall()]
    from . import nutrition_knowledge as nutrient_truth
    for item in items:
        item["nutrient_knowledge"] = nutrient_truth.load(
            conn, "meal_template_item", item["id"], recorded_values=item
        )
    return items


def prepare_template_entries(items: list[dict], *, target_meal: str, template_name: str) -> list[dict]:
    """Build insert-ready diary rows from template items for ``target_meal``."""
    prepared = []
    for item in items:
        entry = {column: item[column] for column in _TEMPLATE_SNAPSHOT_COLUMNS}
        entry["meal"] = target_meal
        entry["source_template_item_id"] = item["id"]
        entry["nutrient_knowledge"] = item.get("nutrient_knowledge")
        entry["notes"] = template_provenance_note(item.get("notes"), template_name)
        prepared.append(entry)
    return prepared


def plan_meal_template_apply(conn, template: dict, payload: ApplyMealTemplateRequest) -> dict:
    """Validate an apply request and return the prepared plan (no writes)."""
    target_date = payload.target_date or server_today()
    items = load_template_items(conn, template["id"])
    if not items:
        raise HTTPException(status_code=400, detail="This saved meal has no items to add")
    if len(items) > MEAL_TEMPLATE_MAX_ITEMS:
        raise HTTPException(status_code=400, detail=f"Too many items to add at once (max {MEAL_TEMPLATE_MAX_ITEMS})")
    prepared = prepare_template_entries(items, target_meal=payload.target_meal, template_name=template["name"])
    return {
        "template": {"id": template["id"], "name": template["name"]},
        "target": {"date": str(target_date), "meal": payload.target_meal},
        "target_date": target_date,
        "entry_count": len(prepared),
        "totals": nutrition_entry_totals(prepared),
        "nutrient_knowledge": nutrition_entry_knowledge(prepared),
        "entries": prepared,
    }


def format_amount(value) -> str:
    """Render a quantity without noisy trailing zeros (2.0 -> "2", 2.50 -> "2.5")."""
    number = float(value)
    if number == int(number):
        return str(int(number))
    return str(round(number, 2)).rstrip("0").rstrip(".")


def serving_description(quantity: float, unit: str, grams: float, food: dict) -> str:
    """Human-readable serving string stored on the diary entry."""
    normalized = (unit or "g").strip().lower()
    if normalized.startswith("serving") or normalized.startswith("portion"):
        label = food.get("serving_label") or ""
        if not label and food.get("serving_quantity_g"):
            label = f"{format_amount(food['serving_quantity_g'])} g"
        label = label or "serving"
        return f"{format_amount(quantity)} × {label} ({format_amount(grams)} g)"
    return f"{format_amount(grams)} g"


def _ingredient_snapshot(source: dict, *, quantity: float, unit: str, serving_g) -> dict:
    """Build a stored ingredient dict, re-resolving grams for the given amount/unit.

    ``source`` supplies the per-100 g nutrient snapshot, name, serving metadata,
    and provenance — either a catalog food row or a previously stored recipe
    ingredient row. The label used in error messages falls back across both
    shapes (``name`` for a food, ``food_name`` for a stored ingredient).
    """
    label = source.get("name") or source.get("food_name") or "Ingredient"
    try:
        grams = resolve_grams(quantity, unit, serving_g)
    except ServingError as exc:
        raise HTTPException(status_code=400, detail=f"{label}: {exc}")
    return {
        "food_name": source.get("name") or source.get("food_name") or "",
        "calories_kcal": source.get("calories_kcal"),
        "protein_g": source.get("protein_g"),
        "carbs_g": source.get("carbs_g"),
        "fat_g": source.get("fat_g"),
        "fiber_g": source.get("fiber_g"),
        "sugar_g": source.get("sugar_g"),
        "saturated_fat_g": source.get("saturated_fat_g"),
        "sodium_mg": source.get("sodium_mg"),
        "grams": grams,
        "quantity": quantity,
        "unit": food_catalog.canonical_unit(unit),
        "serving_quantity_g": serving_g,
        "serving_label": source.get("serving_label") or "",
        "food_id": source.get("food_id", source.get("id")),
        "source": source.get("source", "user"),
        **({"personal_version": dict(source["personal_version"])} if source.get("personal_version") else {}),
    }


def resolve_recipe_ingredients(
    conn,
    ingredients: list[RecipeIngredientInput],
    existing_by_id: dict[int, dict] | None = None,
    owner: str | None = None,
) -> list[dict]:
    """Turn ingredient inputs into stored ingredient dicts with per-100 g snapshots.

    Each input references exactly one of:

    - ``ingredient_id`` — an existing ingredient row of the recipe being edited
      (only valid keys from ``existing_by_id`` are honoured, so a client cannot
      smuggle another recipe's snapshot). Its stored per-100 g snapshot is
      **preserved verbatim**; only the amount/unit are re-resolved. This is what
      stops a no-op edit from silently re-reading changed catalog nutrients.
    - ``food_id`` — a catalog food, snapshotted from the catalog now.
    - ``food`` — an inline custom food inserted into the catalog (user-owned,
      verified) exactly like the single-food log flow.

    Capturing the per-100 g snapshot at add/replace time keeps a recipe's totals
    immutable even if the catalog food is later corrected. Client-provided
    nutrient values are only trusted for genuinely new (``food``) ingredients.
    Raises ``HTTPException`` for unknown foods/references or bad quantities.
    """
    existing_by_id = existing_by_id or {}
    resolved: list[dict] = []
    for ingredient in ingredients:
        if ingredient.ingredient_id is not None:
            stored = existing_by_id.get(ingredient.ingredient_id)
            if stored is None:
                raise HTTPException(status_code=400, detail="Unknown ingredient reference for this recipe")
            resolved.append(
                _ingredient_snapshot(
                    stored,
                    quantity=ingredient.quantity,
                    unit=ingredient.unit,
                    serving_g=stored.get("serving_quantity_g"),
                )
            )
            continue
        if ingredient.food_id is not None:
            food = food_catalog.get_food(conn, ingredient.food_id, owner=owner)
            if food is None:
                raise HTTPException(status_code=404, detail=f"Ingredient food {ingredient.food_id} not found in catalog")
            if food.get("personal_version") and ingredient.expected_personal_revision != food["personal_version"]["revision"]:
                raise HTTPException(409, "Review the current personal revision before capture.")
        else:
            data = ingredient.food.model_dump()
            data["source"] = "user"
            data["verified"] = True
            data["source_id"] = ""
            food = food_catalog.insert_food(conn, data)
        resolved.append(
            _ingredient_snapshot(
                food,
                quantity=ingredient.quantity,
                unit=ingredient.unit,
                serving_g=food.get("serving_quantity_g"),
            )
        )
    return resolved


def goals_in_effect(goals_row, day: str) -> dict | None:
    """The stored goal snapshot if it was in effect on ``day``, else ``None``.

    Settings holds one current row, not a goal history, so a backdated read must
    not cite a target that did not exist yet. The start date is the local day the
    goals were saved on, written by ``server_today()``. It is deliberately *not*
    ``updated_at``: that column is SQLite's ``CURRENT_TIMESTAMP``, which is UTC,
    so an evening save in Vancouver stamped tomorrow and hid the owner's own
    targets for the rest of their day.

    A row without ``effective_date`` predates this field. It is treated as always
    in effect rather than silently hidden, which is the backfill rule for the one
    row that already exists.
    """
    if not goals_row:
        return None
    try:
        stored = json.loads(goals_row["value"])
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(stored, dict):
        return None
    effective = stored.get("effective_date")
    if isinstance(effective, str) and effective and effective > day:
        return None
    try:
        return Goals(**stored).model_dump(mode="json")
    except (TypeError, ValueError):
        return None


def load_goals() -> dict:
    with closing(connect_read_only()) as conn, conn:
        row = conn.execute("SELECT value FROM app_settings WHERE key = 'goals'").fetchone()
    if not row:
        return Goals().model_dump(mode="json")
    try:
        return Goals(**json.loads(row["value"])).model_dump(mode="json")
    except (json.JSONDecodeError, TypeError, ValueError):
        return Goals().model_dump(mode="json")


def default_workout_templates() -> list[dict]:
    return [template.model_dump(mode="json") for template in DEFAULT_WORKOUT_TEMPLATES]


def load_workout_templates() -> list[dict]:
    with closing(connect_read_only()) as conn, conn:
        row = conn.execute("SELECT value FROM app_settings WHERE key = 'workout_templates'").fetchone()
    if not row:
        return default_workout_templates()
    try:
        payload = WorkoutTemplatesPayload(**json.loads(row["value"]))
        return payload.model_dump(mode="json")["templates"]
    except (json.JSONDecodeError, TypeError, ValueError):
        return default_workout_templates()


def get_workout_payload(conn, workout_id: int) -> dict:
    # Named columns, not ``*``: the replay key (S42) is the client's own label
    # for one save and is never part of what a workout reads back as.
    workout = conn.execute(
        "SELECT id, date, title, notes, created_at FROM workouts WHERE id = ?", (workout_id,)
    ).fetchone()
    if not workout:
        raise HTTPException(status_code=404, detail="Workout not found")
    sets = conn.execute(
        "SELECT exercise, set_index, reps, weight_kg, rpe, notes FROM workout_sets WHERE workout_id = ? ORDER BY set_index, id",
        (workout_id,),
    ).fetchall()
    data = dict(workout)
    data["sets"] = [dict(row) for row in sets]
    return data


def exercise_library() -> list[dict]:
    templates = load_workout_templates()
    exercises: dict[str, dict] = {}
    for template in templates:
        for item in template.get("exercises", []):
            name = str(item.get("name", "")).strip()
            if not name:
                continue
            record = exercises.setdefault(name.lower(), {"name": name, "default_sets": item.get("sets", 3) or 3})
            record["default_sets"] = max(record.get("default_sets", 3), item.get("sets", 3) or 3)

    with closing(connect_read_only()) as conn, conn:
        rows = conn.execute(
            """
            SELECT workout_sets.exercise, workout_sets.set_index, workout_sets.reps, workout_sets.weight_kg,
                   workouts.date, workouts.id AS workout_id, workout_sets.id AS set_id
            FROM workout_sets
            JOIN workouts ON workouts.id = workout_sets.workout_id
            ORDER BY workouts.date DESC, workouts.id DESC, workout_sets.exercise COLLATE NOCASE ASC, workout_sets.set_index ASC, workout_sets.id ASC
            """
        ).fetchall()

    seen_set_indexes_by_exercise: dict[str, set[int]] = {}
    history_through = server_today().isoformat()
    for row in rows:
        name = row["exercise"].strip()
        if not name:
            continue
        key = name.lower()
        record = exercises.setdefault(key, {"name": name, "default_sets": 3})
        if "latest_reps" not in record:
            record["latest_reps"] = row["reps"]
            record["latest_weight_kg"] = row["weight_kg"]
            record["latest_date"] = row["date"]
            record["latest_sets"] = []
        # Additive history facts: use one actual session, never older fallback
        # rows or future-dated performance. Preserve legacy latest_sets below.
        record.setdefault("last_session_sets", [])
        if row["date"] <= history_through:
            record.setdefault("last_workout_id", row["workout_id"])
            if row["workout_id"] == record["last_workout_id"]:
                record["last_session_sets"].append({
                    "set_index": row["set_index"], "reps": row["reps"], "weight_kg": row["weight_kg"],
                })
            if row["weight_kg"] is not None and row["weight_kg"] > 0 and row["reps"] > 0:
                record["best_weight_kg"] = max(record.get("best_weight_kg", 0), row["weight_kg"])
                record["best_e1rm_kg"] = max(
                    record.get("best_e1rm_kg", 0), estimated_one_rep_max(row["weight_kg"], row["reps"])
                )
                # Additive (S25 / backlog B8): the heaviest load ever carried for
                # each exact rep count. The all-time heaviest load and the
                # all-time best estimate alone never fire on a volume day — the
                # day the owner actually improved — so the session badge also
                # needs "most load you have done for this many reps".
                rep_bests = record.setdefault("rep_bests", {})
                reps_key = str(int(row["reps"]))
                rep_bests[reps_key] = max(rep_bests.get(reps_key, 0), row["weight_kg"])
        seen = seen_set_indexes_by_exercise.setdefault(key, set())
        set_index = int(row["set_index"] or 1)
        if set_index not in seen:
            seen.add(set_index)
            record.setdefault("latest_sets", []).append({
                "set_index": set_index,
                "reps": row["reps"],
                "weight_kg": row["weight_kg"],
            })
            record["latest_sets"].sort(key=lambda item: item["set_index"])
            record["default_sets"] = max(record.get("default_sets", 3), len(record["latest_sets"]))

    return sorted(exercises.values(), key=lambda item: item["name"].lower())


def insert_workout(conn, payload: Workout, idempotency_key: str | None = None) -> int:
    """Store one workout and its sets. ``idempotency_key`` is stored as given.

    Only the create route passes a key; the duplicate route and every caller
    that omits it store NULL, which the unique index ignores.
    """
    # Without a key the statement is the pre-S42 one, so it never names a
    # column a schema-only database (the CLI's, a test's) has not gained.
    if idempotency_key is None:
        cur = conn.execute(
            "INSERT INTO workouts(date, title, notes) VALUES (?, ?, ?)",
            (str(payload.date), payload.title, payload.notes),
        )
    else:
        cur = conn.execute(
            "INSERT INTO workouts(date, title, notes, idempotency_key) VALUES (?, ?, ?, ?)",
            (str(payload.date), payload.title, payload.notes, idempotency_key),
        )
    workout_id = cur.lastrowid
    workout_corrections.record_created(conn, workout_id)
    for item in payload.sets:
        conn.execute(
            """
            INSERT INTO workout_sets(workout_id, exercise, set_index, reps, weight_kg, rpe, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (workout_id, item.exercise, item.set_index, item.reps, item.weight_kg, item.rpe, item.notes),
        )
    return workout_id


def exercise_progression(limit: int = 5, lookback_days: int = 90, as_of: date | None = None) -> list[dict]:
    end_value = as_of or server_today()
    start_date = (end_value - timedelta(days=lookback_days - 1)).isoformat()
    with closing(connect_read_only()) as conn, conn:
        rows = conn.execute(
            """
            SELECT workout_sets.exercise, workout_sets.reps, workout_sets.weight_kg,
                   workouts.date, workouts.id AS workout_id, workout_sets.id AS set_id
            FROM workout_sets
            JOIN workouts ON workouts.id = workout_sets.workout_id
            WHERE workouts.date BETWEEN ? AND ?
            ORDER BY workouts.date DESC, workouts.id DESC, workout_sets.id DESC
            """,
            (start_date, end_value.isoformat()),
        ).fetchall()

    by_exercise: dict[str, dict] = {}
    for row in rows:
        name = row["exercise"].strip()
        if not name:
            continue
        key = name.lower()
        set_summary = {
            "date": row["date"],
            "reps": row["reps"],
            "weight_kg": row["weight_kg"],
            "estimated_1rm_kg": estimated_one_rep_max(row["weight_kg"], row["reps"]),
        }
        record = by_exercise.setdefault(
            key,
            {
                "exercise": name,
                "latest": set_summary,
                "best": set_summary,
            },
        )
        best = record["best"]
        current_score = set_summary["estimated_1rm_kg"] or 0
        best_score = best["estimated_1rm_kg"] or 0
        if (current_score, row["weight_kg"] or 0, row["reps"] or 0) > (best_score, best["weight_kg"] or 0, best["reps"] or 0):
            record["best"] = set_summary

    progression = sorted(
        by_exercise.values(),
        key=lambda item: (item["latest"]["date"], item["exercise"].lower()),
        reverse=True,
    )
    return progression[:limit]


# ---------------------------------------------------------------------------
# OpenAI vision analysis (issue #143)
# ---------------------------------------------------------------------------

VISION_TRANSPORT = None
"""Injection seam. ``None`` means the stdlib transport; tests substitute a fake."""

NOTE_TRANSPORT = None
"""The same seam for the optional weekly note (S13 step 2). ``None`` in tests."""

MAX_VISION_REQUEST_BODY_BYTES = 6 * 1024 * 1024
MAX_PANTRY_REQUEST_BODY_BYTES = 64 * 1024
MAX_API_REQUEST_BODY_BYTES = 1024 * 1024
"""Default ceiling for any ``/api/`` body without a larger purpose-built bound.

The biggest honest payload here is a long workout or a recipe, three orders of
magnitude below this. Photo uploads are the only legitimate exception and keep
their own six-megabyte ceiling.
"""
MAX_VISION_IMAGE_BASE64_CHARS = 4 * ((openai_vision.MAX_IMAGE_BYTES + 2) // 3)
_VISION_ANALYZE_PATHS = ("/api/nutrition-label/analyze", "/api/nutrition/meal-photo/analyze")
_VISION_REQUEST_KEY_RE = re.compile(r"vision-[A-Za-z0-9_-]{4,110}")

# Local, definitely-not-sent media rejections. Nothing left the process for any
# of these, so the spend reservation is released rather than consumed.
_MEDIA_REJECTION_STATUS = {
    "unsupported_media_type": 415,
    "image_too_large": 413,
    "image_too_small": 422,
    "image_dimensions_too_large": 422,
    "malformed_image": 422,
}

# Post-transmission outcomes. Every one of these keeps the reservation consumed:
# once bytes are handed to the transport, we cannot prove they were not billed.
_PROVIDER_FAILURE_STATUS = {
    "provider_timeout": 504,
    "provider_unreachable": 502,
    "provider_rate_limited": 429,
    "provider_unavailable": 503,
    "provider_rejected": 502,
    "provider_refused": 422,
    "provider_output_invalid": 502,
    "provider_output_incomplete": 502,
}


class VisionAnalysisRequest(BaseModel):
    """One confirmed photo. Only the plate subclass accepts an optional meal note.

    ``provider_confirmed`` must be literally ``true``: the client sets it only
    from a fresh per-photo confirmation that names OpenAI and says the image is
    transmitted for analysis. A default would let a stale or automatic caller
    transmit, so there is none.
    """

    model_config = ConfigDict(extra="forbid")

    request_key: str = Field(min_length=8, max_length=120)
    provider_confirmed: bool
    image_mime_type: str = Field(max_length=64)
    image_base64: str

    @field_validator("request_key")
    @classmethod
    def validate_request_key(cls, value: str) -> str:
        if not _VISION_REQUEST_KEY_RE.fullmatch(value):
            raise ValueError("request_key must be a URL-safe vision operation key")
        return value

    @field_validator("provider_confirmed")
    @classmethod
    def require_explicit_confirmation(cls, value: bool) -> bool:
        if value is not True:
            raise ValueError("this photo has not been confirmed for transmission to OpenAI")
        return value


class PlateVisionAnalysisRequest(VisionAnalysisRequest):
    """Ephemeral meal context; never stored in the spend ledger."""

    note: str | None = Field(default=None, max_length=200)

    @field_validator("note")
    @classmethod
    def normalize_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        # Collapse whitespace first so tabs/newlines retain word boundaries.
        value = " ".join(value.split())
        value = "".join(char for char in value if not unicodedata.category(char).startswith("C"))
        return " ".join(value.split()) or None


def _vision_refusal(code: str, status: int) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"detail": {"code": code, "retryable": False}},
        headers={"Cache-Control": "no-store, private"},
    )


def _vision_body_rejection(request: Request) -> JSONResponse | None:
    """Refuse a hostile envelope before the body is read or parsed.

    Everything checked here is a header, so none of it requires buffering the
    photo. A compressed body is refused outright rather than decompressed: the
    declared length of a compressed body says nothing about its decoded size,
    which would make every downstream byte bound meaningless.
    """
    if request.method != "POST" or request.url.path not in _VISION_ANALYZE_PATHS:
        return None

    declared = request.headers.get("content-length")
    if declared is not None:
        if not declared.isdigit():
            return _vision_refusal("malformed_content_length", 400)
        if int(declared) > MAX_VISION_REQUEST_BODY_BYTES:
            return _vision_refusal("request_too_large", 413)

    encoding = (request.headers.get("content-encoding") or "").strip().lower()
    if encoding and encoding != "identity":
        return _vision_refusal("unsupported_content_encoding", 415)

    media_type = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        return _vision_refusal("unsupported_content_type", 415)
    return None


async def _vision_stream_rejection(request: Request) -> JSONResponse | None:
    """Bound bytes actually received before FastAPI parses the request body.

    ``Content-Length`` remains an early refusal optimization, but it is not a
    trust boundary: chunked requests can omit it and hostile clients can lie.
    Accepted bytes are buffered only to the six-megabyte ceiling, then attached
    to Starlette's request cache so downstream parsing sees the same body.
    """
    if request.method != "POST" or request.url.path not in _VISION_ANALYZE_PATHS:
        return None
    buffered = bytearray()
    async for chunk in request.stream():
        if len(buffered) + len(chunk) > MAX_VISION_REQUEST_BODY_BYTES:
            return _vision_refusal("request_too_large", 413)
        buffered.extend(chunk)
    request._body = bytes(buffered)
    return None


def _is_pantry_mutation_path(request: Request) -> bool:
    path = request.url.path
    return request.method in {"POST", "PUT"} and (
        path.startswith("/api/pantry/") or path.startswith("/api/shopping/")
    )


def _pantry_body_rejection(request: Request) -> JSONResponse | None:
    """Reject declared oversized Pantry mutations before auth/body parsing."""
    if not _is_pantry_mutation_path(request):
        return None
    declared = request.headers.get("content-length")
    if declared is not None:
        if not declared.isdigit():
            return _vision_refusal("malformed_content_length", 400)
        if int(declared) > MAX_PANTRY_REQUEST_BODY_BYTES:
            return _vision_refusal("request_too_large", 413)
    return None


async def _pantry_stream_rejection(request: Request) -> JSONResponse | None:
    """Bound actual bytes so omitted or dishonest Content-Length cannot bypass."""
    if not _is_pantry_mutation_path(request):
        return None
    buffered = bytearray()
    async for chunk in request.stream():
        if len(buffered) + len(chunk) > MAX_PANTRY_REQUEST_BODY_BYTES:
            return _vision_refusal("request_too_large", 413)
        buffered.extend(chunk)
    request._body = bytes(buffered)
    return None


def _is_bounded_api_mutation(request: Request) -> bool:
    """True for the ``/api/`` bodies the default bound owns.

    Vision analysis and Pantry mutations declare their own ceilings, so they are
    excluded here rather than clamped twice by a smaller one.
    """
    if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
        return False
    path = request.url.path
    if not path.startswith("/api/"):
        return False
    return path not in _VISION_ANALYZE_PATHS and not _is_pantry_mutation_path(request)


def _api_body_rejection(request: Request) -> JSONResponse | None:
    """Refuse a declared oversized API body before anything buffers it."""
    if not _is_bounded_api_mutation(request):
        return None
    declared = request.headers.get("content-length")
    if declared is not None:
        if not declared.isdigit():
            return _vision_refusal("malformed_content_length", 400)
        if int(declared) > MAX_API_REQUEST_BODY_BYTES:
            return _vision_refusal("request_too_large", 413)
    return None


async def _api_stream_rejection(request: Request) -> JSONResponse | None:
    """Bound bytes actually accepted for API mutations.

    Starlette buffers the whole body before any dependency — including auth —
    runs, so without this an anonymous client could spend this host's memory by
    streaming a chunked body at a route it has no right to call.
    """
    if not _is_bounded_api_mutation(request):
        return None
    buffered = bytearray()
    async for chunk in request.stream():
        if len(buffered) + len(chunk) > MAX_API_REQUEST_BODY_BYTES:
            return _vision_refusal("request_too_large", 413)
        buffered.extend(chunk)
    request._body = bytes(buffered)
    return None


def _vision_provider_config():
    """Select once per operation; unknown provider names never fall back."""
    name = os.environ.get("HEALTH_OS_VISION_PROVIDER", "openai")
    provider = {"openai": openai_vision, "anthropic": anthropic_vision}.get(name)
    if provider is None:
        return openai_vision, openai_vision.VisionConfig(reason="provider_not_allowlisted")
    return provider, provider.resolve_config(os.environ)


def _vision_transport():
    return VISION_TRANSPORT if VISION_TRANSPORT is not None else openai_vision.urllib_transport


def _vision_error(status: int, code: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "retryable": False, **extra})


def _decode_vision_image(payload: VisionAnalysisRequest) -> bytes:
    """Decode and bound the candidate media. Every failure here is pre-transport."""
    if payload.image_mime_type.strip().lower() != "image/jpeg":
        raise openai_vision.MediaRejected("unsupported_media_type")
    if len(payload.image_base64) > MAX_VISION_IMAGE_BASE64_CHARS:
        raise openai_vision.MediaRejected("image_too_large")
    try:
        image_bytes = base64.b64decode(payload.image_base64, validate=True)
    except (binascii.Error, ValueError):
        raise openai_vision.MediaRejected("malformed_image") from None
    openai_vision.inspect_jpeg(image_bytes)
    return image_bytes


def _run_vision_analysis(purpose: str, payload: VisionAnalysisRequest, response: Response) -> dict:
    """Reserve, validate, transmit exactly once, and settle the reservation.

    Ordering is the whole point of this function:

    1. Configuration and confirmation are checked *before* any reservation, so a
       disabled or unconfirmed request costs nothing and books nothing.
    2. The reservation is committed *before* transmission, so concurrent
       requests serialise against the monthly cap.
    3. Media validation happens after the reservation and releases it on
       failure, because those failures definitely did not send anything.
    4. Anything from ``analyze`` onwards consumes the reservation, including
       timeouts and network errors, and is never retried.
    """
    response.headers["Cache-Control"] = "no-store, private"
    provider, config = _vision_provider_config()
    if not config.enabled:
        raise HTTPException(
            status_code=503,
            detail={"code": "vision_disabled", "reason": config.reason, "retryable": False},
        )
    try:
        with closing(connect()) as conn, conn:
            reservation = vision_ledger.reserve(
                conn,
                request_key=payload.request_key,
                purpose=purpose,
                usage_month=vision_ledger.utc_month(),
                reserved_cents=int(config.reservation_cents or 0),
                cap_cents=int(config.monthly_cap_cents or 0),
            )
    except vision_ledger.LedgerError as error:
        status = {
            "monthly_cap_reached": 429,
            "duplicate_request_key": 409,
        }.get(error.code, 422)
        raise _vision_error(status, error.code, **error.detail) from None
    except sqlite3.Error:
        # Never expose database paths/messages, and never dispatch without a
        # durable reservation whose commit succeeded.
        raise _vision_error(503, "storage_unavailable") from None

    def settle_released(code: str) -> None:
        with closing(connect()) as conn, conn:
            vision_ledger.release(conn, request_key=payload.request_key, outcome=code)

    def settle_consumed(code: str, result=None) -> None:
        with closing(connect()) as conn, conn:
            vision_ledger.consume(
                conn,
                request_key=payload.request_key,
                outcome=code,
                provider_model=getattr(result, "model", "") or "",
                input_tokens=getattr(result, "input_tokens", None),
                output_tokens=getattr(result, "output_tokens", None),
            )

    try:
        image_bytes = _decode_vision_image(payload)
    except openai_vision.MediaRejected as rejected:
        settle_released(rejected.code)
        raise _vision_error(_MEDIA_REJECTION_STATUS.get(rejected.code, 422), rejected.code) from None

    try:
        result = provider.analyze(
            purpose=purpose,
            image_bytes=image_bytes,
            config=config,
            credential=os.environ.get(provider.ENV_API_KEY, ""),
            transport=_vision_transport(),
            **({"note": payload.note} if isinstance(payload, PlateVisionAnalysisRequest) else {}),
        )
    except openai_vision.VisionDisabled as disabled:
        # Re-checked at the transport boundary; still definitely not sent.
        settle_released(disabled.reason)
        raise HTTPException(
            status_code=503,
            detail={"code": "vision_disabled", "reason": disabled.reason, "retryable": False},
        ) from None
    except openai_vision.MediaRejected as rejected:
        # The outbound builder performs the full sanitizer at the only place
        # capable of constructing provider bytes. A failure here is still
        # definitely pre-transport and must give the reservation back.
        settle_released(rejected.code)
        raise _vision_error(_MEDIA_REJECTION_STATUS.get(rejected.code, 422), rejected.code) from None
    except openai_vision.ProviderFailure as failure:
        settle_consumed(failure.outcome)
        raise _vision_error(
            _PROVIDER_FAILURE_STATUS.get(failure.outcome, 502), failure.outcome
        ) from None
    finally:
        # The decoded bytes and the data URL built from them live only for the
        # duration of the call above.
        image_bytes = b""

    settle_consumed("ok", result)
    return {
        "ok": True,
        "purpose": purpose,
        "provider": provider.capabilities(config)["provider"],
        "model": result.model,
        "requires_review": True,
        "auto_add": False,
        "spend": {
            "usage_month": reservation["usage_month"],
            "reserved_cents": reservation["reserved_cents"],
            "remaining_cents": reservation["remaining_cents"],
            "cap_cents": reservation["cap_cents"],
        },
        **result.payload,
    }


@app.post("/api/nutrition-label/analyze")
def analyze_nutrition_label_photo(
    payload: VisionAnalysisRequest,
    response: Response,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    """Turn one confirmed label photo into an editable review draft. Never Adds."""
    return _run_vision_analysis("label", payload, response)


@app.post("/api/nutrition/meal-photo/analyze")
def analyze_meal_photo(
    payload: PlateVisionAnalysisRequest,
    response: Response,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    """Turn one confirmed plate photo into an editable estimate. Never saves."""
    return _run_vision_analysis("plate", payload, response)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    # Bound the vision request body *before* it is parsed. A 6 MB JSON body is
    # already far more than a sanitized 2048px JPEG derivative needs, and
    # refusing it here means an oversize upload never reaches route handling.
    oversize = _pantry_body_rejection(request)
    if oversize is None:
        oversize = await _pantry_stream_rejection(request)
    if oversize is None:
        oversize = _vision_body_rejection(request)
    if oversize is None:
        oversize = await _vision_stream_rejection(request)
    if oversize is None:
        oversize = _api_body_rejection(request)
    if oversize is None:
        oversize = await _api_stream_rejection(request)
    try:
        response = oversize if oversize is not None else await call_next(request)
    except Exception as exc:
        if not request.url.path.startswith("/api/"):
            raise
        # uvicorn logs non-API failures itself; this branch swallows the
        # exception, so it writes the one private-safe journal line instead.
        log_unhandled_api_exception(request, exc)
        # Starlette's default 500 response bypasses normal response middleware.
        # API failures must remain private and must never echo an exception,
        # credential, prompt, image bytes, or health-record detail.
        response = (
            _vision_refusal("internal_error", 500)
            if _is_vision_path(request.url.path)
            else JSONResponse(status_code=500, content={"detail": "Internal server error"})
        )
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "base-uri 'self'; frame-ancestors 'none'; object-src 'none'; form-action 'self'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    if request.url.path.startswith("/api/") and request.url.path != "/api/health":
        # Private endpoint data must never become cacheable even when auth
        # (401), CSRF (403), validation, or concurrency returns an error before
        # the endpoint body can set its own success header.
        response.headers["Cache-Control"] = "no-store, private"
    return response


@app.get("/")
def index(request: Request) -> Response:
    # This static shell contains no health data. Retain cached bodies/validators,
    # but require revalidation of future responses. Existing heuristic-fresh
    # bare-root entries cannot be invalidated by a new server response; initial
    # release entry uses an external /?release=<index HTML SHA256> link instead.
    from starlette.staticfiles import StaticFiles

    path = STATIC_DIR / "index.html"
    response = FileResponse(
        path, stat_result=path.stat(), headers={"Cache-Control": "no-cache"}
    )
    # Root rollback must not validate a different body by its older mtime.
    del response.headers["last-modified"]
    # The static matcher compares tags literally; '*' instead tests existence.
    if request.headers.get("if-none-match", "").strip(" \t") == "*" or StaticFiles().is_not_modified(
        response.headers, request.headers
    ):
        return Response(
            status_code=304,
            headers={
                name: response.headers[name]
                for name in ("cache-control", "etag")
            },
        )
    return response


# An uptime monitor that probes the root with HEAD used to read 405 instead of
# the shell's real status (code review #10 residue): FastAPI, unlike plain
# Starlette, does not add HEAD to a GET route. HEAD is therefore declared as its
# own route that delegates to the one handler above, so there is still exactly
# one root policy to maintain, and it is kept out of the schema so the served
# API contract is byte-for-byte the one GET already published. Starlette's
# FileResponse suppresses the body for a HEAD request on its own, and the 304
# branch has no body to suppress.
@app.head("/", include_in_schema=False)
def index_head(request: Request) -> Response:
    return index(request)


@app.get("/service-worker.js", include_in_schema=False)
def service_worker() -> FileResponse:
    return FileResponse(
        STATIC_DIR / "service-worker.js",
        media_type="text/javascript",
        headers={
            "Service-Worker-Allowed": "/",
            "Cache-Control": "no-cache",
        },
    )


# FastAPI's include_router() adds a lazy _IncludedRouter marker in this
# runtime. This compatibility seam must retain the existing concrete APIRoute
# list and its exact indices, so splice the already-built routes here.
app.routes.extend(system_auth_router.routes)
health = system_auth.health
auth_status = system_auth.auth_status
auth_login = system_auth.auth_login
auth_logout = system_auth.auth_logout
auth_change_password = system_auth.auth_change_password


def read_goals_row(conn) -> dict:
    """The saved goals as the GET payload sees them, read on one connection."""
    row = conn.execute("SELECT value FROM app_settings WHERE key = 'goals'").fetchone()
    if not row:
        return Goals().model_dump(mode="json")
    try:
        return Goals(**json.loads(row["value"])).model_dump(mode="json")
    except (json.JSONDecodeError, TypeError, ValueError):
        return Goals().model_dump(mode="json")


def store_goals_row(conn, goals: dict) -> None:
    """Write the saved goals row for an approved weekly suggestion.

    Byte-for-byte the same row ``PUT /api/goals`` writes — the full Goals dict
    plus the ``effective_date`` the stored row carries and the model does not —
    so an approved suggestion leaves goals in exactly the shape the Settings
    editor would, and the owner can revert it there like any other edit.
    """
    stored = {**goals, "effective_date": server_today().isoformat()}
    conn.execute(
        """
        INSERT INTO app_settings(key, value, updated_at)
        VALUES ('goals', ?, CURRENT_TIMESTAMP)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP
        """,
        (json.dumps(stored),),
    )


@app.get("/api/goals")
def get_goals(user: Annotated[dict, Depends(require_user_read_only)]) -> dict:
    return {"goals": load_goals()}


@app.put("/api/goals")
def update_goals(payload: Goals, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    goals = payload.model_dump(mode="json")
    with closing(connect()) as conn, conn:
        # Older goal editors do not send fat_g. Keep the optional target unless
        # the caller explicitly supplies it (including null to clear it).
        if "fat_g" not in payload.model_fields_set:
            row = conn.execute("SELECT value FROM app_settings WHERE key = 'goals'").fetchone()
            if row:
                try:
                    goals["fat_g"] = Goals(**json.loads(row["value"])).fat_g
                except (json.JSONDecodeError, TypeError, ValueError):
                    pass
        # The day these goals start applying, in the owner's timezone. The
        # stored row keeps it; the Goals model does not, so the GET payload and
        # its schema are unchanged. `store_goals_row` writes the identical row
        # for an approved weekly suggestion; the statement stays here because
        # the tenancy inventory pins this editor's own conflict clause.
        stored = {**goals, "effective_date": server_today().isoformat()}
        conn.execute(
            """
            INSERT INTO app_settings(key, value, updated_at)
            VALUES ('goals', ?, CURRENT_TIMESTAMP)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP
            """,
            (json.dumps(stored),),
        )
    return {"ok": True, "goals": goals}


@app.get("/api/workout-templates")
def get_workout_templates(user: Annotated[dict, Depends(require_user_read_only)]) -> dict:
    return {"templates": load_workout_templates()}


@app.get("/api/exercises")
def get_exercises(user: Annotated[dict, Depends(require_user_read_only)]) -> dict:
    return {"exercises": exercise_library()}




@app.put("/api/exercises/rename")
def rename_exercise(payload: ExerciseRenameRequest, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    old_name = payload.old_name.strip()
    new_name = payload.new_name.strip()
    if old_name.casefold() == new_name.casefold():
        return {"ok": True, "old_name": old_name, "new_name": new_name, "updated_sets": 0, "templates": load_workout_templates()}

    templates = load_workout_templates()
    template_changed = False
    for template in templates:
        for exercise in template.get("exercises", []):
            if str(exercise.get("name", "")).strip().casefold() == old_name.casefold():
                exercise["name"] = new_name
                template_changed = True

    with closing(connect()) as conn, conn:
        workout_corrections.advance_exercise_revisions(conn, old_name)
        cur = conn.execute("UPDATE workout_sets SET exercise = ? WHERE lower(exercise) = lower(?)", (new_name, old_name))
        updated_sets = cur.rowcount
        if template_changed:
            conn.execute(
                """
                INSERT INTO app_settings(key, value, updated_at)
                VALUES ('workout_templates', ?, CURRENT_TIMESTAMP)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP
                """,
                (json.dumps({"templates": templates}),),
            )

    if updated_sets == 0 and not template_changed:
        raise HTTPException(status_code=404, detail="Exercise not found")
    return {"ok": True, "old_name": old_name, "new_name": new_name, "updated_sets": updated_sets, "templates": templates}

@app.put("/api/workout-templates")
def update_workout_templates(payload: WorkoutTemplatesPayload, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    templates = payload.model_dump(mode="json")["templates"]
    with closing(connect()) as conn, conn:
        conn.execute(
            """
            INSERT INTO app_settings(key, value, updated_at)
            VALUES ('workout_templates', ?, CURRENT_TIMESTAMP)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP
            """,
            (json.dumps({"templates": templates}),),
        )
    return {"ok": True, "templates": templates}


# Preserve the exact concrete APIRoute index under FastAPI's lazy router
# inclusion runtime; see the adjacent system/auth seam for the same contract.
app.routes.extend(nutrition_diary_router.routes)
get_nutrition_entries = nutrition_history.get_nutrition_entries


@app.post("/api/nutrition/{entry_date}/entries")
def create_nutrition_entry(entry_date: date, payload: NutritionEntry, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    if payload.date != entry_date:
        raise HTTPException(status_code=400, detail="Path date and payload date must match")
    with closing(connect()) as conn, conn:
        cur = conn.execute(
            """
            INSERT INTO nutrition_entries(date, meal, food_name, serving, calories, protein_g, carbs_g, fat_g, fiber_g, sugar_g, saturated_fat_g, sodium_mg, source, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (str(payload.date), payload.meal, payload.food_name, payload.serving, payload.calories, payload.protein_g, payload.carbs_g, payload.fat_g, payload.fiber_g, payload.sugar_g, payload.saturated_fat_g, payload.sodium_mg, payload.source, payload.notes),
        )
        entry_id = cur.lastrowid
        from . import nutrition_knowledge as nutrient_truth
        explicit = {
            key: getattr(payload, key)
            for key in nutrient_truth.NUTRIENT_KEYS
            if key in payload.model_fields_set
        }
        nutrient_truth.store(
            conn, "entry", entry_id,
            nutrient_truth.from_explicit_values(explicit),
        )
        diary = nutrition_entries_payload(conn, entry_date)
    return {"ok": True, "id": entry_id, "diary": diary}


@app.delete("/api/nutrition/entries/{entry_id}")
def delete_nutrition_entry(entry_id: int, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    raise HTTPException(428, 'Review Delete in the updated diary before confirming. Undo is available for 10 minutes.')


@app.get("/api/nutrition/entries/{entry_id}/repeat/preview")
def preview_repeat_nutrition_entry(entry_id: int, user: Annotated[dict, Depends(require_user_read_only)]) -> dict:
    """Preview repeating one diary entry. Reads the stored snapshot; writes nothing.

    Used to populate the review sheet with the exact stored food name, serving,
    nutrient totals, provenance, and default target date/meal before the user
    confirms. This is a read-only endpoint (no CSRF, no mutation) — the diary is
    only ever changed by the explicit confirm below.
    """
    with closing(connect_read_only()) as conn, conn:
        preview = build_repeat_preview(conn, entry_id)
    return {"ok": True, "preview": preview}


@app.post("/api/nutrition/entries/{entry_id}/repeat")
def repeat_nutrition_entry(
    entry_id: int,
    payload: RepeatEntryRequest,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    """Confirm a reviewed repeat: append one immutable snapshot copy of the entry.

    Authenticated + CSRF-protected. Appends an independent snapshot copy (never
    overwrites or mutates the original) to the reviewed target date + meal and
    returns the refreshed diary for that day. Idempotent on ``idempotency_key``:
    an ambiguous retry or double-submit returns the original row rather than
    appending again (``duplicate=True``).
    """
    with closing(connect()) as conn, conn:
        result = confirm_repeat_nutrition_entry(conn, entry_id, payload, owner=user['username'])
        context = entry_corrections.date_context(conn, result["date"])
        diary = context["diary"]
    return {
        "contexts": {result["date"]: context},
        "ok": True,
        "id": result["id"],
        "duplicate": result["duplicate"],
        "date": result["date"],
        "diary": diary,
    }


@app.post("/api/nutrition/copy/preview")
def preview_copy_nutrition(payload: CopyNutritionRequest, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    """Validate a copy request and show what would be appended, writing nothing."""
    with closing(connect_read_only()) as conn, conn:
        plan = plan_nutrition_copy(conn, payload)
    return {
        "ok": True,
        "preview": True,
        "review_fingerprint": plan["review_fingerprint"],
        "mode": plan["mode"],
        "source": plan["source"],
        "target": plan["target"],
        "entry_count": plan["entry_count"],
        "totals": plan["totals"],
        "nutrient_knowledge": plan["nutrient_knowledge"],
        "entries": plan["entries"],
    }


@app.post("/api/nutrition/copy")
def copy_nutrition(payload: CopyNutritionRequest, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    """Append copies of historical entries into the target day/meal.

    Existing target entries are never read for deletion or overwrite; copies are
    only ever appended. The source day is read-only and stays immutable.
    """
    with closing(connect()) as conn, conn:
        result = entry_corrections.commit_copy(conn, payload)
        result['diary'] = result['contexts'][result['target']['date']]['diary']
    return result


@app.post("/api/meal-templates")
def save_meal_template(payload: SaveMealTemplateRequest, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    """Snapshot one logged meal into a new named, reusable template."""
    with closing(connect()) as conn, conn:
        rows = [dict(row) for row in conn.execute(
            "SELECT * FROM nutrition_entries WHERE date = ? AND meal = ? ORDER BY id",
            (str(payload.source_date), payload.source_meal),
        ).fetchall()]
        if not rows:
            raise HTTPException(status_code=400, detail=f"No {payload.source_meal} entries on {payload.source_date} to save")
        if len(rows) > MEAL_TEMPLATE_MAX_ITEMS:
            raise HTTPException(status_code=400, detail=f"Too many items to save at once (max {MEAL_TEMPLATE_MAX_ITEMS})")
        active = conn.execute("SELECT count(*) FROM meal_templates WHERE is_archived = 0").fetchone()[0]
        if active >= MEAL_TEMPLATE_MAX_ACTIVE:
            raise HTTPException(status_code=400, detail=f"Too many saved meals (max {MEAL_TEMPLATE_MAX_ACTIVE}); archive some first")
        cur = conn.execute(
            "INSERT INTO meal_templates(name, source_date, source_meal) VALUES (?, ?, ?)",
            (payload.name, str(payload.source_date), payload.source_meal),
        )
        template_id = cur.lastrowid
        for index, row in enumerate(rows):
            values = [row[column] for column in _TEMPLATE_SNAPSHOT_COLUMNS]
            item_cur = conn.execute(
                """
                INSERT INTO meal_template_items(
                    template_id, item_index, food_name, serving, calories, protein_g, carbs_g,
                    fat_g, fiber_g, sugar_g, saturated_fat_g, sodium_mg, food_id, source, notes
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (template_id, index, *values),
            )
            from . import nutrition_knowledge as nutrient_truth
            nutrient_truth.clone(
                conn, "entry", row["id"], "meal_template_item", item_cur.lastrowid,
                recorded_values=row,
            )
        summary = meal_template_summary(conn, get_meal_template_or_404(conn, template_id))
    return {"ok": True, "id": template_id, "template": summary}


@app.get("/api/meal-templates")
def list_meal_templates(
    user: Annotated[dict, Depends(require_user_read_only)],
    include_archived: Annotated[bool, Query()] = False,
) -> dict:
    with closing(connect_read_only()) as conn, conn:
        query = "SELECT * FROM meal_templates"
        if not include_archived:
            query += " WHERE is_archived = 0"
        query += " ORDER BY (last_used_at IS NULL), last_used_at DESC, id DESC"
        rows = [dict(row) for row in conn.execute(query).fetchall()]
        templates = [meal_template_summary(conn, row) for row in rows]
    return {"templates": templates, "include_archived": include_archived}


@app.get("/api/meal-templates/{template_id}/preview")
def preview_meal_template(
    template_id: int,
    user: Annotated[dict, Depends(require_user_read_only)],
    target_meal: Annotated[str, Query(max_length=24)],
    target_date: Annotated[Optional[date], Query()] = None,
) -> dict:
    """Show which snapshot entries a template would append, writing nothing."""
    try:
        normalized_meal = normalize_meal(target_meal)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    with closing(connect_read_only()) as conn, conn:
        conn.execute("BEGIN")
        template = get_meal_template_or_404(conn, template_id)
        reviewed_payload = ApplyMealTemplateRequest(
            target_meal=normalized_meal, target_date=target_date
        )
        plan = reuse_operations.template_review(
            conn, template, reviewed_payload, plan_meal_template_apply
        )
    return {
        "ok": True,
        "preview": True,
        "template": plan["template"],
        "target": plan["target"],
        "entry_count": plan["entry_count"],
        "totals": plan["totals"],
        "nutrient_knowledge": plan["nutrient_knowledge"],
        "entries": plan["entries"],
        "review_fingerprint": plan["review_fingerprint"],
    }


@app.post("/api/meal-templates/{template_id}/apply")
def apply_meal_template(
    template_id: int,
    payload: ApplyMealTemplateRequest,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    """Append a reviewed template snapshot, exactly once per request key."""
    with closing(connect()) as conn, conn:
        result = reuse_operations.apply_template(
            conn, template_id, payload,
            get_template=get_meal_template_or_404,
            plan_builder=plan_meal_template_apply,
            insert_entries=insert_copied_entries,
        )
        result["diary"] = result["contexts"][result["target"]["date"]]["diary"]
    return result


@app.patch("/api/meal-templates/{template_id}")
def update_meal_template(
    template_id: int,
    payload: UpdateMealTemplateRequest,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    """Rename and/or archive a template; snapshot items and past uses are untouched."""
    with closing(connect()) as conn, conn:
        template = get_meal_template_or_404(conn, template_id)
        updates = []
        params: list = []
        if payload.name is not None:
            updates.append("name = ?")
            params.append(payload.name)
        if payload.is_archived is not None:
            updates.append("is_archived = ?")
            params.append(1 if payload.is_archived else 0)
        updates.append("updated_at = CURRENT_TIMESTAMP")
        params.append(template_id)
        conn.execute(f"UPDATE meal_templates SET {', '.join(updates)} WHERE id = ?", params)
        summary = meal_template_summary(conn, get_meal_template_or_404(conn, template_id))
    return {"ok": True, "template": summary}


def get_recipe_or_404(conn, recipe_id: int) -> dict:
    recipe = recipe_store.get_recipe(conn, recipe_id)
    if recipe is None:
        raise HTTPException(status_code=404, detail="Recipe not found")
    return recipe


@app.post("/api/recipes")
def create_recipe_endpoint(payload: RecipeInput, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    """Build a reusable recipe from catalog foods and explicit ingredient amounts."""
    with closing(connect()) as conn, conn:
        active = conn.execute("SELECT count(*) FROM recipes WHERE is_archived = 0").fetchone()[0]
        if active >= recipe_store.MAX_ACTIVE_RECIPES:
            raise HTTPException(status_code=400, detail=f"Too many recipes (max {recipe_store.MAX_ACTIVE_RECIPES}); archive some first")
        resolved = resolve_recipe_ingredients(conn, payload.ingredients, owner=user["username"])
        recipe_id = recipe_store.create_recipe(
            conn,
            name=payload.name,
            yield_quantity=payload.yield_quantity,
            yield_unit=payload.yield_unit,
            notes=payload.notes,
            ingredients=resolved,
        )
        detail = recipe_store.recipe_detail(conn, get_recipe_or_404(conn, recipe_id))
    return {"ok": True, "id": recipe_id, "recipe": detail}


@app.get("/api/recipes")
def list_recipes_endpoint(
    user: Annotated[dict, Depends(require_user_read_only)],
    include_archived: Annotated[bool, Query()] = False,
) -> dict:
    with closing(connect_read_only()) as conn, conn:
        recipes = recipe_store.list_recipes(conn, include_archived)
    return {"recipes": recipes, "include_archived": include_archived}


@app.get("/api/recipes/{recipe_id}")
def get_recipe_endpoint(recipe_id: int, user: Annotated[dict, Depends(require_user_read_only)]) -> dict:
    """Full recipe payload (with ingredients) used to pre-fill the editor."""
    with closing(connect_read_only()) as conn, conn:
        detail = recipe_store.recipe_detail(conn, get_recipe_or_404(conn, recipe_id))
    return {"ok": True, "recipe": detail}


@app.put("/api/recipes/{recipe_id}")
def replace_recipe_endpoint(recipe_id: int, payload: RecipeInput, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    """Edit a recipe's name, yield, notes, and ingredients.

    The edit only affects the recipe going forward: previously logged diary
    entries are independent snapshots and are never rewritten.
    """
    with closing(connect()) as conn, conn:
        get_recipe_or_404(conn, recipe_id)
        # Existing ingredients can be referenced by id so their stored per-100 g
        # snapshot is preserved across the edit instead of being re-read from
        # (possibly changed) catalog data.
        existing_by_id = {row["id"]: row for row in recipe_store.load_ingredients(conn, recipe_id)}
        resolved = resolve_recipe_ingredients(conn, payload.ingredients, existing_by_id=existing_by_id, owner=user["username"])
        recipe_store.replace_recipe(
            conn,
            recipe_id,
            name=payload.name,
            yield_quantity=payload.yield_quantity,
            yield_unit=payload.yield_unit,
            notes=payload.notes,
            ingredients=resolved,
        )
        detail = recipe_store.recipe_detail(conn, get_recipe_or_404(conn, recipe_id))
    return {"ok": True, "recipe": detail}


@app.patch("/api/recipes/{recipe_id}")
def update_recipe_endpoint(recipe_id: int, payload: UpdateRecipeRequest, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    """Rename and/or archive a recipe; ingredients and past logs are untouched."""
    with closing(connect()) as conn, conn:
        get_recipe_or_404(conn, recipe_id)
        recipe_store.set_recipe_fields(conn, recipe_id, name=payload.name, is_archived=payload.is_archived)
        summary = recipe_store.recipe_summary(conn, get_recipe_or_404(conn, recipe_id))
    return {"ok": True, "recipe": summary}


def build_recipe_log_plan(conn, recipe: dict, portions: float) -> dict:
    """Validate + scale a recipe log request into a plan (no writes)."""
    ingredients = recipe_store.load_ingredients(conn, recipe["id"])
    try:
        plan = recipe_store.plan_recipe_log(recipe, ingredients, portions)
    except ServingError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return plan


@app.get("/api/recipes/{recipe_id}/preview")
def preview_recipe_endpoint(
    recipe_id: int,
    user: Annotated[dict, Depends(require_user_read_only)],
    portions: Annotated[float, Query(gt=0)] = 1,
    target_meal: Annotated[str, Query(max_length=24)] = "Dinner",
    target_date: Annotated[Optional[date], Query()] = None,
    notes: Annotated[str, Query(max_length=500)] = "",
) -> dict:
    """Preview one exact recipe snapshot and return its review fingerprint."""
    try:
        normalized_meal = normalize_meal(target_meal)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    with closing(connect_read_only()) as conn, conn:
        conn.execute("BEGIN")
        recipe = get_recipe_or_404(conn, recipe_id)
        payload = LogRecipeRequest(
            meal=normalized_meal, portions=portions,
            target_date=target_date or server_today(), notes=notes,
        )
        reviewed = reuse_operations.recipe_review(
            conn, recipe, payload, recipe_store.load_ingredients(conn, recipe_id),
            build_recipe_log_plan,
        )
    return {
        "ok": True,
        "preview": True,
        "recipe": {"id": recipe["id"], "name": recipe["name"]},
        "target": reviewed["target"],
        "plan": reviewed["plan"],
        "notes": reviewed["notes"],
        "review_fingerprint": reviewed["review_fingerprint"],
    }


@app.post("/api/recipes/{recipe_id}/log")
def log_recipe_endpoint(recipe_id: int, payload: LogRecipeRequest, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    """Append a reviewed recipe snapshot, exactly once per request key."""
    with closing(connect()) as conn, conn:
        result = reuse_operations.log_recipe(
            conn, recipe_id, payload,
            get_recipe=get_recipe_or_404,
            load_ingredients=recipe_store.load_ingredients,
            plan_builder=build_recipe_log_plan,
            insert_entry=recipe_store.log_recipe_portion,
        )
        result["diary"] = result["contexts"][result["target"]["date"]]["diary"]
    return result


def get_pantry_item_or_404(conn, item_id: int) -> dict:
    item = pantry.get_item(conn, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Pantry item not found")
    return item


def get_shopping_item_or_404(conn, item_id: int) -> dict:
    item = pantry.get_shopping_item(conn, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Shopping list item not found")
    return item


@app.get("/api/pantry")
def get_pantry(response: Response, user: Annotated[dict, Depends(require_user_read_only)]) -> dict:
    """Strictly read-only: preferences + active pantry + derived low-stock +
    open manual shopping list + counts. Never writes or initializes schema —
    a database that predates this slice reports empty pantry state."""
    with closing(connect_read_only()) as conn, conn:
        view = pantry.build_pantry_view(conn)
    response.headers["Cache-Control"] = "no-store, private"
    return view


@app.post("/api/pantry/items")
def create_pantry_item(
    payload: PantryItemCreateRequest,
    response: Response,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    response.headers["Cache-Control"] = "no-store, private"
    with closing(connect()) as conn, conn:
        try:
            item = pantry.create_item(
                conn,
                food_id=payload.food_id,
                name=payload.name,
                category=payload.category,
                unit=payload.unit,
                current_quantity=payload.current_quantity,
                reorder_threshold=payload.reorder_threshold,
                target_quantity=payload.target_quantity,
                quality_notes=payload.quality_notes,
            )
        except pantry.PantryValidation as exc:
            raise HTTPException(status_code=422, detail=str(exc))
    return {"ok": True, "item": item}


@app.put("/api/pantry/items/{item_id}")
def update_pantry_item(
    item_id: int,
    payload: PantryItemUpdateRequest,
    response: Response,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    response.headers["Cache-Control"] = "no-store, private"
    with closing(connect()) as conn, conn:
        get_pantry_item_or_404(conn, item_id)
        try:
            item = pantry.update_item(
                conn,
                item_id,
                food_id=payload.food_id,
                name=payload.name,
                category=payload.category,
                unit=payload.unit,
                reorder_threshold=payload.reorder_threshold,
                target_quantity=payload.target_quantity,
                quality_notes=payload.quality_notes,
            )
        except pantry.PantryConflict as exc:
            # A frozen unit: nothing was written, so the item, its adjustment
            # ledger, and every receipt quoting it are untouched.
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except pantry.PantryValidation as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True, "item": item}


@app.post("/api/pantry/items/{item_id}/archive")
def archive_pantry_item(
    item_id: int,
    response: Response,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    response.headers["Cache-Control"] = "no-store, private"
    with closing(connect()) as conn, conn:
        get_pantry_item_or_404(conn, item_id)
        item = pantry.archive_item(conn, item_id)
    return {"ok": True, "item": item}


@app.post("/api/pantry/items/{item_id}/adjust")
def adjust_pantry_item(
    item_id: int,
    payload: PantryAdjustRequest,
    response: Response,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    """Explicit, idempotent restock/use/set correction to on-hand stock.

    Runs inside one ``BEGIN IMMEDIATE`` transaction so a concurrent adjustment
    on the same item is serialized rather than lost, and a replayed
    ``request_id`` can never double-apply.
    """
    response.headers["Cache-Control"] = "no-store, private"
    with closing(connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            result = pantry.apply_adjustment(
                conn,
                item_id,
                request_id=payload.request_id,
                operation=payload.operation,
                amount=payload.amount,
                notes=payload.notes,
            )
        except pantry.PantryNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except pantry.PantryConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        except pantry.PantryValidation as exc:
            raise HTTPException(status_code=422, detail=str(exc))
    return {
        "ok": True,
        "duplicate": result["duplicate"],
        "item": result["item"],
        "adjustment": result["adjustment"],
    }


@app.post("/api/shopping/items")
def create_shopping_item(
    payload: ShoppingItemRequest,
    response: Response,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    response.headers["Cache-Control"] = "no-store, private"
    with closing(connect()) as conn, conn:
        try:
            item = pantry.create_shopping_item(
                conn,
                name=payload.name,
                quantity=payload.quantity,
                unit=payload.unit,
                quality_notes=payload.quality_notes,
            )
        except pantry.PantryValidation as exc:
            raise HTTPException(status_code=422, detail=str(exc))
    return {"ok": True, "item": item}


@app.put("/api/shopping/items/{item_id}")
def update_shopping_item_endpoint(
    item_id: int,
    payload: ShoppingItemRequest,
    response: Response,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    response.headers["Cache-Control"] = "no-store, private"
    with closing(connect()) as conn, conn:
        get_shopping_item_or_404(conn, item_id)
        try:
            item = pantry.update_shopping_item(
                conn,
                item_id,
                name=payload.name,
                quantity=payload.quantity,
                unit=payload.unit,
                quality_notes=payload.quality_notes,
            )
        except pantry.PantryValidation as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True, "item": item}


@app.get("/api/shopping/items/{item_id}/purchase-review")
def review_shopping_purchase(
    item_id: int,
    response: Response,
    user: Annotated[dict, Depends(require_user_read_only)],
) -> dict:
    """Read-only immutable-source preview; safe on a pre-v75 database."""
    with closing(connect_read_only()) as conn, conn:
        try:
            return pantry.purchase_review(conn, item_id)
        except pantry.PantryNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except pantry.PantryConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/shopping/items/{item_id}/purchase")
def purchase_shopping_item(
    item_id: int,
    payload: ShoppingPurchaseRequest,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    """Atomically apply one explicitly reviewed purchase decision."""
    with closing(connect()) as conn, conn:
        try:
            return pantry.confirm_purchase(conn, item_id, **payload.model_dump(mode="json"))
        except pantry.PantryNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except pantry.PantryConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except pantry.PantryValidation as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/shopping/items/{item_id}/complete")
def complete_shopping_item(
    item_id: int,
    response: Response,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    response.headers["Cache-Control"] = "no-store, private"
    with closing(connect()) as conn, conn:
        get_shopping_item_or_404(conn, item_id)
        item = pantry.set_shopping_item_checked(conn, item_id, True)
    return {"ok": True, "item": item}


@app.post("/api/shopping/items/{item_id}/remove")
def remove_shopping_item_endpoint(
    item_id: int,
    response: Response,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    response.headers["Cache-Control"] = "no-store, private"
    with closing(connect()) as conn, conn:
        get_shopping_item_or_404(conn, item_id)
        pantry.remove_shopping_item(conn, item_id)
    return {"ok": True}


@app.put("/api/pantry/shopping-preferences")
def update_pantry_shopping_preferences(
    payload: PantryShoppingPreferencesRequest,
    response: Response,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    response.headers["Cache-Control"] = "no-store, private"
    with closing(connect()) as conn, conn:
        preferences = pantry.save_preferences(conn, payload.model_dump(mode="json"))
    return {"ok": True, "preferences": preferences}


@app.get("/api/nutrition-label/capabilities")
def nutrition_label_capabilities(
    response: Response,
    user: Annotated[dict, Depends(require_user_read_only)],
) -> dict:
    """Genuinely read-only declaration of the extractor boundary.

    Reads process configuration only — no database, no schema, no secret.
    """
    response.headers["Cache-Control"] = "no-store, private"
    provider, config = _vision_provider_config()
    vision = provider.capabilities(config)
    return label_capture.extraction_capabilities(vision).as_dict()


@app.get("/api/nutrition/meal-photo-capability")
def meal_photo_capability(
    response: Response,
    user: Annotated[dict, Depends(require_user_read_only)],
) -> dict:
    """Genuinely read-only declaration of the plate-analysis boundary.

    The client renders this verdict rather than asserting its own, so the UI
    cannot claim analysis is available when the server gate is closed.
    """
    response.headers["Cache-Control"] = "no-store, private"
    provider, config = _vision_provider_config()
    vision = provider.capabilities(config)
    return meal_photo.analysis_capabilities(vision).as_dict()


@app.get("/api/foods/search")
def search_foods(
    user: Annotated[dict, Depends(require_user_read_only)],
    q: Annotated[str, Query(max_length=80)] = "",
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    meal: Annotated[Optional[str], Query(max_length=24)] = None,
) -> dict:
    try:
        normalized_meal = normalize_meal(meal) if meal else None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    with closing(connect_read_only()) as conn, conn:
        results = food_catalog.search_foods(conn, q, limit, normalized_meal, owner=user['username'])
    return {"query": q.strip(), "meal": normalized_meal, "foods": results}


@app.get("/api/foods/personal")
def read_personal_food_library(
    user: Annotated[dict, Depends(require_user_read_only)],
    q: Annotated[str, Query(max_length=80)] = "",
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    cursor: Annotated[Optional[str], Query(max_length=8192)] = None,
) -> dict:
    with closing(connect_read_only()) as conn, conn:
        conn.execute('BEGIN')
        try:
            return food_catalog.personal_food_library(conn, q, limit, cursor, owner=user['username'])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None


@app.get("/api/foods/{food_id:int}")
def read_catalog_food(food_id: int, user: Annotated[dict, Depends(require_user_read_only)]) -> dict:
    with closing(connect_read_only()) as conn, conn:
        food = food_catalog.get_food(conn, food_id, owner=user['username'])
    if food is None:
        raise HTTPException(status_code=404, detail="Food not found in catalog")
    return {"food": food}


@app.post("/api/foods")
def create_food(payload: FoodPayload, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    data = payload.model_dump()
    # User-created foods are always user-sourced and user-trusted, regardless of
    # any provenance the client sends, so remote provenance cannot be spoofed.
    data["source"] = "user"
    data["verified"] = True
    data["source_id"] = ""
    with closing(connect()) as conn, conn:
        stored = food_catalog.insert_food(conn, data)
    return {"ok": True, "food": stored}


@app.put("/api/foods/{food_id}")
def update_food(food_id: int, payload: FoodPayload, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    """Save a user correction to a catalog food (e.g. wrong calories after a scan).

    The correction is stored locally as user-verified data, which both preserves
    the barcode for future scans and stops a later Open Food Facts refresh from
    overwriting it. Existing diary entries are historical snapshots and are left
    unchanged. Client-supplied ``source``/``verified`` are ignored so remote
    provenance cannot be spoofed onto a corrected food.
    """
    data = payload.model_dump()
    with closing(connect()) as conn, conn:
        stored = food_catalog.update_food(conn, food_id, data, owner=user['username'])
        if stored is None:
            raise HTTPException(status_code=404, detail="Food not found in catalog")
    return {"ok": True, "food": stored}


@app.put("/api/foods/{food_id}/favorite")
def favorite_food(
    food_id: int,
    payload: FavoriteFoodRequest,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    with closing(connect()) as conn, conn:
        stored = food_catalog.set_favorite(conn, food_id, payload.is_favorite, owner=user['username'])
    if stored is None:
        raise HTTPException(status_code=404, detail="Food not found in catalog")
    return {"ok": True, "food": stored}


@app.get("/api/foods/barcode/{barcode}")
def lookup_food_barcode(barcode: str, user: Annotated[dict, Depends(require_user_read_only)]) -> dict:
    barcode = barcode.strip()
    if not off.is_valid_barcode(barcode):
        raise HTTPException(status_code=400, detail="Enter a valid 8–14 digit barcode")
    try:
        with closing(connect_read_only()) as conn, conn:
            food, cache_hit = food_catalog.lookup_barcode_read_only(conn, barcode, owner=user['username'])
    except off.OffNotFound:
        raise HTTPException(
            status_code=404,
            detail=f"Barcode {barcode} isn’t in Open Food Facts yet. Add it as a custom food.",
        )
    except off.OffUnavailable:
        raise HTTPException(
            status_code=502,
            detail="Open Food Facts is unavailable right now. Add the food manually or try again.",
        )
    return {"ok": True, "food": food, "cached": cache_hit}


@app.get("/api/foods/usda/search")
def search_usda(
    user: Annotated[dict, Depends(require_user_read_only)],
    q: Annotated[str, Query(max_length=80)] = "",
    limit: Annotated[int, Query(ge=1, le=usda.MAX_PAGE_SIZE)] = usda.DEFAULT_PAGE_SIZE,
) -> dict:
    """Optional generic-food fallback search against USDA FoodData Central.

    Always degrades gracefully to local-only behaviour: an absent API key, an
    offline/failed request, or a rate limit returns ``available: false`` with a
    reason rather than an error, so the client can keep showing local results.
    Candidates are surfaced for review only and are never cached here. The API
    key is never returned or logged.
    """
    query = (q or "").strip()
    if not usda.is_substantive_query(query):
        return {"available": False, "reason": "query_too_short", "query": query, "foods": []}
    if not usda.is_configured():
        return {"available": False, "reason": "not_configured", "query": query, "foods": []}
    try:
        results = usda.search_usda_foods(query, limit=limit)
        with closing(connect_read_only()) as conn, conn:
            conn.execute('BEGIN')
            results = food_catalog.decorate_usda_results(conn, results, user['username'])
    except usda.UsdaRateLimited:
        return {"available": False, "reason": "rate_limited", "query": query, "foods": []}
    except usda.UsdaNotConfigured:
        return {"available": False, "reason": "not_configured", "query": query, "foods": []}
    except usda.UsdaError:
        return {"available": False, "reason": "unavailable", "query": query, "foods": []}
    return {
        "available": True,
        "query": query,
        "source": "usda",
        "attribution": usda.ATTRIBUTION,
        "foods": results,
    }


@app.post("/api/foods/usda/cache")
def cache_usda_food(payload: UsdaCacheRequest, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    """Cache a single selected USDA generic food locally, for review before logging.

    The food is re-fetched by FDC id server-side and normalized into the canonical
    per-100 g shape with provenance (``source='usda'``, ``source_id``, ``fetched_at``)
    and left unverified until the user confirms it. Nothing is logged to the diary
    here; the returned catalog food is reviewed and logged via the normal flow.
    """
    with closing(connect_read_only()) as conn, conn:
        conn.execute('BEGIN')
        version = conn.execute('SELECT food_id FROM personal_food_versions WHERE owner=? AND fdc_id=?',
                               (user['username'], payload.fdc_id)).fetchone()
        if version:
            current = personal_foods.state(conn, user['username'], payload.fdc_id)
            return {'ok': True, 'food': current['food'], 'personal_version': current,
                    'attribution': usda.ATTRIBUTION}
        cached = food_catalog.preferred_usda_food(conn, payload.fdc_id, user['username'])
        if cached:
            return {'ok': True, 'food': cached, 'attribution': usda.ATTRIBUTION}
    if not usda.is_configured():
        raise HTTPException(status_code=503, detail="USDA search is not configured on this server.")
    try:
        try:
            normalized = usda.lookup_usda_food(payload.fdc_id)
        except usda.UsdaNotFound:
            query = payload.query.strip()
            if not usda.is_substantive_query(query):
                raise
            normalized = usda.lookup_usda_search_candidate(payload.fdc_id, query)
    except usda.UsdaNotFound:
        raise HTTPException(status_code=404, detail="That USDA food is no longer available.")
    except usda.UsdaRateLimited:
        raise HTTPException(status_code=429, detail="USDA is rate-limited right now. Try again shortly.")
    except usda.UsdaError:
        raise HTTPException(status_code=502, detail="USDA is unavailable right now. Try again or add the food manually.")
    with closing(connect()) as conn, conn:
        stored = food_catalog.upsert_usda_food(conn, normalized)
    return {"ok": True, "food": stored, "attribution": usda.ATTRIBUTION}



# USDA personal corrections: backend foundation, no client editor yet.


@app.post("/api/foods/usda/prepare")
def prepare_personal_usda(payload: dict, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    if set(payload) - {'fdc_id', 'query'} or 'fdc_id' not in payload:
        raise HTTPException(422, 'Invalid preparation request')
    fdc_id = personal_foods.identity(payload['fdc_id'])
    query = payload.get('query', '')
    if not isinstance(query, str) or len(query) > 80:
        raise HTTPException(422, 'Invalid query')
    owner = user['username']
    with closing(connect_read_only()) as conn, conn:
        conn.execute('BEGIN')
        try:
            return personal_foods.state(conn, owner, fdc_id)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
    try:
        original = personal_foods.acquire(fdc_id, query)
    except usda.UsdaNotFound:
        raise HTTPException(404, 'USDA original unavailable') from None
    except usda.UsdaError:
        raise HTTPException(502, 'USDA preparation unavailable') from None
    with closing(connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        # Network completed before the lock; concurrent preparation is rechecked.
        existing = conn.execute('SELECT id FROM usda_source_snapshots WHERE owner=? AND fdc_id=? ORDER BY id LIMIT 1', (owner, fdc_id)).fetchone()
        if existing is None:
            snapshot_id = conn.execute('INSERT INTO usda_source_snapshots(owner,fdc_id,envelope_json,fingerprint) VALUES (?,?,?,?)',
                (owner, fdc_id, personal_foods.canonical(original), personal_foods.fingerprint(original))).lastrowid
        else:
            snapshot_id = existing['id']
        return personal_foods.state(conn, owner, fdc_id, snapshot_id)


@app.get("/api/foods/usda/{fdc_id}/personal-version")
def read_personal_usda(fdc_id: int, user: Annotated[dict, Depends(require_user_read_only)]) -> dict:
    personal_foods.identity(fdc_id)
    with closing(connect_read_only()) as conn, conn:
        conn.execute('BEGIN')
        return personal_foods.state(conn, user['username'], fdc_id)


@app.post("/api/foods/usda/{fdc_id}/personal-version/review")
def review_personal_usda(fdc_id: int, payload: dict, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    personal_foods.identity(fdc_id)
    with closing(connect_read_only()) as conn, conn:
        conn.execute('BEGIN')
        result = personal_foods.review(conn, user['username'], fdc_id, payload)
        semantic = payload | {'review_fingerprint': result['review_fingerprint']}
        return result | {'food_fingerprint': personal_foods.fingerprint(payload['food']),
                         'save_request_fingerprint': personal_foods.fingerprint({'protocol': 'personal-usda-v1', 'owner': user['username'], 'fdc_id': fdc_id, 'request': semantic})}


@app.post("/api/foods/usda/{fdc_id}/personal-version")
def save_personal_usda(fdc_id: int, payload: dict, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    personal_foods.identity(fdc_id)
    with closing(connect()) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        return personal_foods.save(conn, user['username'], fdc_id, payload)


@app.post("/api/nutrition/{entry_date}/label-add")
def add_reviewed_nutrition_label(
    entry_date: date,
    payload: LabelAddRequest,
    response: Response,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    """Atomically create one reviewed food, diary snapshot, and receipt."""
    canonical_request = {
        "schema_version": payload.schema_version,
        "target_date": str(entry_date),
        "meal": payload.meal,
        "quantity": payload.quantity,
        "unit": payload.unit,
        "notes": payload.notes,
        "label": payload.label,
    }
    fingerprint = label_capture.operation_fingerprint(canonical_request)
    response.headers["Cache-Control"] = "no-store, private"
    with closing(connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        prior = conn.execute(
            "SELECT * FROM nutrition_label_operations WHERE idempotency_key = ?",
            (payload.idempotency_key,),
        ).fetchone()
        if prior is not None:
            if prior["fingerprint"] != fingerprint:
                raise HTTPException(status_code=409, detail="This operation key was already used for a different reviewed label Add")
            stored_food = food_catalog.get_food(conn, int(prior["result_food_id"]))
            diary = nutrition_entries_payload(conn, entry_date)
            return {
                "ok": True,
                "id": int(prior["result_entry_id"]),
                "entry_id": int(prior["result_entry_id"]),
                "food_id": int(prior["result_food_id"]),
                "food": stored_food,
                "diary": diary,
                "duplicate": True,
            }

        nutrient_values = payload.label["per_100g"]
        food_data = {
            "source": "user",
            "source_id": "",
            "verified": True,
            "name": payload.label["name"],
            "brand": payload.label["brand"],
            "barcode": payload.label["barcode"],
            "serving_quantity_g": payload.label["serving_quantity_g"],
            "serving_label": payload.label["serving_label"],
            **nutrient_values,
        }
        food = food_catalog.insert_food(conn, food_data)
        try:
            grams = resolve_grams(payload.quantity, payload.unit, food.get("serving_quantity_g"))
        except ServingError as exc:
            raise HTTPException(status_code=422, detail="Reviewed amount cannot be resolved from the serving information") from exc
        serving = serving_description(payload.quantity, payload.unit, grams, food)
        entry_id = food_catalog.log_food_entry(
            conn,
            entry_date=str(entry_date),
            meal=payload.meal,
            food=food,
            grams=grams,
            serving_desc=serving,
            notes=payload.notes,
            quantity=payload.quantity,
            unit=payload.unit,
        )
        conn.execute(
            "INSERT INTO nutrition_label_operations("
            "idempotency_key, fingerprint, result_food_id, result_entry_id, target_date, target_meal"
            ") VALUES (?, ?, ?, ?, ?, ?)",
            (payload.idempotency_key, fingerprint, food["id"], entry_id, str(entry_date), payload.meal),
        )
        diary = nutrition_entries_payload(conn, entry_date)
        stored_food = food_catalog.get_food(conn, int(food["id"]))
    return {
        "ok": True,
        "id": entry_id,
        "entry_id": entry_id,
        "food_id": int(food["id"]),
        "food": stored_food,
        "diary": diary,
        "duplicate": False,
    }


@app.post("/api/nutrition/{entry_date}/log-food")
def log_food(entry_date: date, payload: LogFoodRequest, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    with closing(connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if payload.food_id is not None:
            food = food_catalog.get_food(conn, payload.food_id, owner=user['username'])
            if food is None:
                raise HTTPException(status_code=404, detail="Food not found in catalog")
            if food.get("personal_version"):
                if payload.expected_personal_revision is None:
                    raise HTTPException(428, "Review a personal revision before Add.")
                if payload.expected_personal_revision != food["personal_version"]["revision"]:
                    raise HTTPException(409, "The personal revision changed. Review again.")
        else:
            data = payload.food.model_dump()
            data["source"] = "user"
            data["verified"] = True
            data["source_id"] = ""
            food = food_catalog.insert_food(conn, data)
        try:
            grams = resolve_grams(payload.quantity, payload.unit, food.get("serving_quantity_g"))
        except ServingError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        serving = serving_description(payload.quantity, payload.unit, grams, food)
        entry_id = food_catalog.log_food_entry(
            conn,
            entry_date=str(entry_date),
            meal=payload.meal,
            food=food,
            grams=grams,
            serving_desc=serving,
            notes=payload.notes,
            quantity=payload.quantity,
            unit=payload.unit,
            owner=user["username"],
        )
        diary = nutrition_entries_payload(conn, entry_date)
        stored_food = food_catalog.get_food(conn, int(food["id"]), owner=user['username']) if food.get("id") else food
    return {"ok": True, "id": entry_id, "diary": diary, "food": stored_food}


@app.post("/api/nutrition/{entry_date}/log-off-food")
def log_off_food(
    entry_date: date,
    payload: OffLogFoodRequest,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    """Atomically persist and log the exact OFF candidate accepted in review."""
    with closing(connect()) as conn, conn:
        food = food_catalog.upsert_off_food(conn, payload.food.model_dump())
        try:
            grams = resolve_grams(payload.quantity, payload.unit, food.get("serving_quantity_g"))
        except ServingError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        serving = serving_description(payload.quantity, payload.unit, grams, food)
        entry_id = food_catalog.log_food_entry(
            conn,
            entry_date=str(entry_date),
            meal=payload.meal,
            food=food,
            grams=grams,
            serving_desc=serving,
            notes=payload.notes,
            quantity=payload.quantity,
            unit=payload.unit,
        )
        diary = nutrition_entries_payload(conn, entry_date)
        stored_food = food_catalog.get_food(conn, int(food["id"]))
    return {"ok": True, "id": entry_id, "diary": diary, "food": stored_food}


@app.put("/api/nutrition/{entry_date}")
def upsert_nutrition(entry_date: date, payload: NutritionDay, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    if payload.date != entry_date:
        return {"ok": False, "error": "Path date and payload date must match."}
    with closing(connect()) as conn, conn:
        conn.execute(
            """
            INSERT INTO nutrition_days(date, calories, protein_g, carbs_g, fat_g, fiber_g, notes, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(date) DO UPDATE SET
              calories=excluded.calories,
              protein_g=excluded.protein_g,
              carbs_g=excluded.carbs_g,
              fat_g=excluded.fat_g,
              fiber_g=excluded.fiber_g,
              notes=excluded.notes,
              updated_at=CURRENT_TIMESTAMP
            """,
            (str(payload.date), payload.calories, payload.protein_g, payload.carbs_g, payload.fat_g, payload.fiber_g, payload.notes),
        )
        from . import nutrition_knowledge as nutrient_truth
        explicit = {
            key: getattr(payload, key)
            for key in nutrient_truth.NUTRIENT_KEYS
            if key in payload.model_fields_set
        }
        nutrient_truth.store(
            conn, "day_summary", str(entry_date),
            nutrient_truth.from_explicit_values(explicit),
        )
    return {"ok": True, "nutrition": payload.model_dump(mode="json")}


@app.delete("/api/nutrition/{entry_date}")
def delete_nutrition(entry_date: date, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    raise HTTPException(428, "Review this manually entered summary before deleting it. Update the app and try again.")


@app.post("/api/body-metrics")
def create_body_metric(payload: BodyMetric, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    if payload.idempotency_key is None:
        raise HTTPException(
            status_code=428,
            detail="idempotency_key is required. Update the app, review the body measurement, and save again.",
        )
    with closing(connect()) as conn, conn:
        try:
            return execute_body_operation(
                conn,
                action="create",
                metric_id=None,
                payload=payload.model_dump(mode="json"),
                idempotency_key=payload.idempotency_key,
                expected_revision=None,
            )
        except BodyOperationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.put("/api/body-metrics/{metric_id}")
def update_body_metric(metric_id: int, payload: BodyMetric, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    if payload.idempotency_key is None:
        raise HTTPException(
            status_code=428,
            detail="idempotency_key is required. Update the app, review the body measurement, and save again.",
        )
    if payload.expected_revision is None:
        raise HTTPException(
            status_code=428,
            detail="expected_revision is required. Update the app, review the body measurement, and save again.",
        )
    with closing(connect()) as conn, conn:
        try:
            return execute_body_operation(
                conn,
                action="update",
                metric_id=metric_id,
                payload=payload.model_dump(mode="json"),
                idempotency_key=payload.idempotency_key,
                expected_revision=payload.expected_revision,
            )
        except BodyOperationError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@app.delete("/api/body-metrics/{metric_id}")
def delete_body_metric(metric_id: int, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    del metric_id, user
    raise HTTPException(
        status_code=428,
        detail="Immediate deletion is disabled. Update the app and review this body metric before deleting.",
    )


def _workout_matches_request(stored: dict, payload: Workout) -> bool:
    """Is ``stored`` exactly the workout ``payload`` asks to create?

    Sets are compared in the order the read returns them (set_index, then
    insertion), which a stable sort of the request by set_index reproduces.
    """
    if (stored["date"], stored["title"], stored["notes"]) != (str(payload.date), payload.title, payload.notes):
        return False
    requested = [
        {"exercise": item.exercise, "set_index": item.set_index, "reps": item.reps,
         "weight_kg": item.weight_kg, "rpe": item.rpe, "notes": item.notes}
        for item in sorted(payload.sets, key=lambda item: item.set_index)
    ]
    return requested == stored["sets"]


@app.post("/api/workouts")
def create_workout(payload: Workout, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    # Save one workout, or hand back the one this key already saved (S42).
    # A comment, not a docstring, so the pinned OpenAPI contract is unchanged.
    #
    # Without a key this is the old append-only create, so a shell too old to
    # send one keeps working. With one, the lookup and the insert share a single
    # ``BEGIN IMMEDIATE``, so a retry racing its own lost first attempt cannot
    # both read "not saved yet". A replay answers in the create's own shape with
    # the stored workout; the same key with a different body is a 409, because
    # the key then names a save the request does not describe.
    key = payload.idempotency_key
    with closing(connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if key is not None:
            row = conn.execute("SELECT id FROM workouts WHERE idempotency_key = ?", (key,)).fetchone()
            if row is not None:
                workout = get_workout_payload(conn, row["id"])
                if not _workout_matches_request(workout, payload):
                    raise HTTPException(
                        status_code=409,
                        detail="This save key was already used for a different workout.",
                    )
                return {"ok": True, "id": workout["id"], "workout": workout}
        workout_id = insert_workout(conn, payload, key)
        workout = get_workout_payload(conn, workout_id)
    return {"ok": True, "id": workout_id, "workout": workout}


@app.get("/api/workouts/targets")
def get_workout_targets(
    response: Response,
    user: Annotated[dict, Depends(require_user_read_only)],
    as_of_date: Annotated[date, Query(alias="date")],
    exercise: Annotated[
        list[Annotated[str, StringConstraints(max_length=80)]],
        Query(default_factory=list),
    ],
) -> dict:
    """Read-only pre-workout "Suggested next" top-set targets (issue #50 Release 1
    follow-up). For each requested exercise it computes a conservative target from
    that exercise's top sets strictly before the active workout's local date, so
    same-day and future entries never leak into a backdated/resumed session. Never writes, mutates templates, or
    invents data — an exercise with no comparable history is returned unavailable.

    Declared before ``/api/workouts/{workout_id}`` so this literal path is matched
    ahead of the integer path parameter.
    """
    as_of_iso = as_of_date.isoformat()
    # Preserve first-seen order, de-duplicate case-insensitively, and cap the
    # request so a crafted URL cannot fan out into unbounded history queries.
    ordered: list[str] = []
    seen: set[str] = set()
    for raw in exercise:
        clean = (raw or "").strip()
        key = clean.lower()
        if not key or key in seen:
            continue
        seen.add(key)
        ordered.append(clean)
        if len(ordered) >= 30:
            break

    prior_rows_by_exercise: dict[str, list[dict]] = {}
    with closing(connect_read_only()) as conn, conn:
        for name in ordered:
            key = name.lower()
            rows = conn.execute(
                """
                SELECT workouts.id AS workout_id, workouts.date AS date,
                       workout_sets.reps AS reps, workout_sets.weight_kg AS weight_kg
                FROM workout_sets
                JOIN workouts ON workouts.id = workout_sets.workout_id
                WHERE LOWER(TRIM(workout_sets.exercise)) = ?
                  AND workouts.date < ?
                ORDER BY workouts.date DESC, workouts.id DESC,
                         workout_sets.set_index ASC, workout_sets.id ASC
                """,
                (key, as_of_iso),
            ).fetchall()
            prior_rows_by_exercise[key] = [dict(row) for row in rows]
    response.headers["Cache-Control"] = "no-store, private"
    return build_targets(ordered, prior_rows_by_exercise)


def prior_exercise_bests(conn, keys, *, before_date, before_workout_id=None) -> dict:
    """Every exercise's strictly-earlier logged bests, over all of history.

    One grouped read per (exercise, rep count), folded into the same four facts
    the live session badge compares a set against:

    * ``weight_kg`` — the heaviest load ever carried.
    * ``e1rm_kg``   — the best estimated 1RM, rounded by
      :func:`estimated_one_rep_max`'s own rule so the number compared is the
      number that set would have reported for itself.
    * ``rep_bests`` — the heaviest load carried for each exact rep count, which
      is what makes a volume day's improvement visible at all.
    * ``reps``      — the most reps in a single *bodyweight* set.

    "Earlier" is the review's date-then-id ordering, so a second session logged
    on the same day still compares against the first.
    """
    keys = [key for key in dict.fromkeys(keys) if key]
    if not keys:
        return {}
    placeholders = ",".join("?" for _ in keys)
    earlier = "workouts.date < ?" if before_workout_id is None else (
        "(workouts.date < ? OR (workouts.date = ? AND workouts.id < ?))"
    )
    bounds = [before_date] if before_workout_id is None else [before_date, before_date, before_workout_id]
    try:
        rows = conn.execute(
            f"""
            SELECT LOWER(TRIM(workout_sets.exercise)) AS exercise_key, workout_sets.reps AS reps,
                   MAX(CASE WHEN workout_sets.weight_kg > 0 THEN workout_sets.weight_kg END) AS best_load,
                   SUM(CASE WHEN COALESCE(workout_sets.weight_kg, 0) = 0 THEN 1 ELSE 0 END) AS bodyweight_sets
            FROM workout_sets
            JOIN workouts ON workouts.id = workout_sets.workout_id
            WHERE LOWER(TRIM(workout_sets.exercise)) IN ({placeholders})
              AND workout_sets.reps > 0
              AND {earlier}
            GROUP BY exercise_key, reps
            """,
            (*keys, *bounds),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        # A database that predates workout storage observes no records, the
        # same way the review's own canonical read does.
        if "no such table" in str(exc).lower():
            return {}
        raise
    bests: dict[str, dict] = {}
    for row in rows:
        record = bests.setdefault(
            row["exercise_key"],
            {"weight_kg": None, "e1rm_kg": None, "reps": None, "rep_bests": {}},
        )
        reps = int(row["reps"])
        if row["best_load"] is not None:
            load = float(row["best_load"])
            record["rep_bests"][str(reps)] = max(record["rep_bests"].get(str(reps), 0), load)
            record["weight_kg"] = load if record["weight_kg"] is None else max(record["weight_kg"], load)
            estimate = estimated_one_rep_max(load, reps)
            record["e1rm_kg"] = estimate if record["e1rm_kg"] is None else max(record["e1rm_kg"], estimate)
        if row["bodyweight_sets"]:
            record["reps"] = reps if record["reps"] is None else max(record["reps"], reps)
    return bests


@app.get("/api/workouts/{workout_id}")
def get_workout(workout_id: int, user: Annotated[dict, Depends(require_user_read_only)]) -> dict:
    with closing(connect_read_only()) as conn, conn:
        workout = get_workout_payload(conn, workout_id)
        revision = workout_corrections._revision(conn, workout_id)
        workout["revision"] = 0 if revision is None else revision
        # Additive, read-only (S25 / backlog B8): which exercises in this stored
        # session beat the owner's whole logged history up to it, so a history
        # row can carry the PR it earned instead of only a set count. Computed,
        # never stored: re-reading an edited session re-derives it.
        workout["records"] = session_records(
            workout["sets"],
            prior_exercise_bests(
                conn,
                [(item.get("exercise") or "").strip().lower() for item in workout["sets"]],
                before_date=workout["date"],
                before_workout_id=workout_id,
            ),
        )
    return {"workout": workout}


@app.get("/api/workouts/{workout_id}/review")
def get_workout_review(workout_id: int, user: Annotated[dict, Depends(require_user_read_only)]) -> dict:
    """Deterministic post-workout review (issue #27 v0). Read-only: it compares
    each exercise in the saved workout with its strictly-earlier logged exposures
    and never writes, mutates templates, or invents data."""
    with closing(connect_read_only()) as conn, conn:
        workout = get_workout_payload(conn, workout_id)
        exercise_keys: list[str] = []
        seen: set[str] = set()
        for item in workout["sets"]:
            key = (item.get("exercise") or "").strip().lower()
            if key and key not in seen:
                seen.add(key)
                exercise_keys.append(key)
        prior_rows_by_exercise: dict[str, list[dict]] = {}
        for key in exercise_keys:
            rows = conn.execute(
                """
                SELECT workouts.id AS workout_id, workouts.date AS date,
                       workout_sets.reps AS reps, workout_sets.weight_kg AS weight_kg
                FROM workout_sets
                JOIN workouts ON workouts.id = workout_sets.workout_id
                WHERE LOWER(TRIM(workout_sets.exercise)) = ?
                  AND (workouts.date < ? OR (workouts.date = ? AND workouts.id < ?))
                ORDER BY workouts.date DESC, workouts.id DESC,
                         workout_sets.set_index ASC, workout_sets.id ASC
                """,
                (key, workout["date"], workout["date"], workout_id),
            ).fetchall()
            prior_rows_by_exercise[key] = [dict(row) for row in rows]
    return {"review": build_review(workout, prior_rows_by_exercise)}


@app.put("/api/workouts/{workout_id}")
def update_workout(
    workout_id: int,
    payload: Workout,
    user: Annotated[dict, Depends(require_csrf)],
    expected_revision: Optional[int] = Query(default=None, ge=0),
    idempotency_key: Optional[str] = Query(
        default=None, min_length=8, max_length=200, pattern=r"^[A-Za-z0-9._~-]+$"
    ),
) -> dict:
    # Keep direct Python callers used by correction transactions compatible;
    # FastAPI replaces these parameter descriptors only for HTTP requests.
    if not isinstance(expected_revision, (int, type(None))):
        expected_revision = None
    if not isinstance(idempotency_key, (str, type(None))):
        idempotency_key = None
    if (
        expected_revision is not None
        and payload.expected_revision is not None
        and expected_revision != payload.expected_revision
    ) or (
        idempotency_key is not None
        and payload.idempotency_key is not None
        and idempotency_key != payload.idempotency_key
    ):
        raise HTTPException(status_code=409, detail="Workout update controls disagree")
    effective_revision = expected_revision if expected_revision is not None else payload.expected_revision
    effective_key = idempotency_key if idempotency_key is not None else payload.idempotency_key
    if (effective_key is None) != (effective_revision is None):
        raise HTTPException(
            status_code=428,
            detail="expected_revision and idempotency_key must be provided together",
        )
    if effective_key is not None:
        assert effective_revision is not None
        update_payload = payload.model_dump(
            mode="json", exclude={"idempotency_key", "expected_revision"}
        )
        with closing(connect()) as conn, conn:
            return workout_corrections.update_workout(
                conn,
                workout_id,
                update_payload,
                expected_revision=effective_revision,
                idempotency_key=effective_key,
            )

    # Rollout compatibility for pre-v104 clients. Once both v104 fields are
    # present, the optimistic/idempotent path above is mandatory and fail-closed.
    with closing(connect()) as conn, conn:
        cur = conn.execute("UPDATE workouts SET date = ?, title = ?, notes = ? WHERE id = ?", (str(payload.date), payload.title, payload.notes, workout_id))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Workout not found")
        workout_corrections.advance_revision(conn, workout_id)
        conn.execute("DELETE FROM workout_sets WHERE workout_id = ?", (workout_id,))
        for item in payload.sets:
            conn.execute(
                """
                INSERT INTO workout_sets(workout_id, exercise, set_index, reps, weight_kg, rpe, notes)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (workout_id, item.exercise, item.set_index, item.reps, item.weight_kg, item.rpe, item.notes),
            )
        workout = get_workout_payload(conn, workout_id)
        revision = workout_corrections._revision(conn, workout_id)
        workout["revision"] = revision
    return {"ok": True, "id": workout_id, "revision": revision, "workout": workout}


@app.delete("/api/workouts/{workout_id}")
def delete_workout(workout_id: int, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    del workout_id, user
    raise HTTPException(
        status_code=428,
        detail="Immediate deletion is disabled. Update the app and review this workout before deleting.",
    )


@app.post("/api/workouts/duplicate-latest")
def duplicate_latest_workout(payload: DuplicateWorkoutRequest, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    with closing(connect()) as conn, conn:
        latest = conn.execute("SELECT id FROM workouts ORDER BY date DESC, id DESC LIMIT 1").fetchone()
        if not latest:
            raise HTTPException(status_code=404, detail="No workout to duplicate")
        source = get_workout_payload(conn, latest["id"])
        duplicate_payload = Workout(
            date=payload.date,
            title=source["title"],
            notes=source.get("notes", ""),
            sets=[WorkoutSet(**item) for item in source["sets"]],
        )
        workout_id = insert_workout(conn, duplicate_payload)
        workout = get_workout_payload(conn, workout_id)
    return {"ok": True, "id": workout_id, "workout": workout}


# This second router is inserted independently so the non-contiguous history
# route keeps its exact original index.
app.routes.extend(nutrition_history_router.routes)
history = nutrition_history.history


def weight_measurements(
    response: Response,
    user: Annotated[dict, Depends(require_user_read_only)],
    start: str,
    end: str,
) -> dict:
    """Measured weights only; inclusive owner-calendar window, no partial success."""
    try:
        if not all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) for value in (start, end)):
            raise ValueError
        span = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
        if not 1 <= span <= 365:
            raise ValueError
    except ValueError:
        raise HTTPException(422, "Use real ISO dates and an inclusive window of 1–365 days.")
    with closing(connect_read_only()) as conn, conn:
        rows = conn.execute(
            """SELECT b.id, b.date, b.weight_kg, COALESCE(r.revision, 0) AS revision
               FROM body_metrics b LEFT JOIN body_metric_revisions r ON r.metric_id=b.id
               WHERE b.date >= ? AND b.date <= ? AND b.weight_kg IS NOT NULL
               ORDER BY b.date, b.id LIMIT 2001""", (start, end),
        ).fetchall()
    if len(rows) > 2000:
        raise HTTPException(409, "More than 2000 measurements; choose a narrower window. No partial chart returned.")
    response.headers["Cache-Control"] = "no-store, private"
    return {"start": start, "end": end, "complete": True,
            "measurements": [dict(row) for row in rows]}


@app.get("/api/activity-calendar")
def activity_calendar_endpoint(
    response: Response,
    user: Annotated[dict, Depends(require_user_read_only)],
    calendar_date: date | None = Query(default=None, alias="date"),
) -> dict:
    """Authenticated, strictly read-only 12-week training-activity calendar.

    Deliberately independent of GET /api/history's limit=8 Recent-logs
    display cap (see app.activity_calendar's module docstring for why): the
    Trends training visualization needs every day in a fixed 12-week window
    truthfully represented, including days with zero sessions, which a
    bounded recent-record fetch cannot provide once training history is
    sparse. Mirrors /api/coaching/weekly-eligibility: one connection, no
    init_db(), no schema change, private/no-store.
    """
    as_of = calendar_date or server_today()
    try:
        start_date, end_date = activity_calendar.calendar_window(as_of)
    except OverflowError:
        raise HTTPException(status_code=422, detail="Date must support a 12-week calendar window.")
    with closing(connect_read_only()) as conn, conn:
        rows = conn.execute(
            "SELECT date FROM workouts WHERE date >= ? AND date <= ? ORDER BY date",
            (start_date.isoformat(), end_date.isoformat()),
        ).fetchall()
    calendar = activity_calendar.build_activity_calendar([row["date"] for row in rows], as_of)
    response.headers["Cache-Control"] = "no-store, private"
    return calendar


@app.get("/api/status")
def status(
    user: Annotated[dict, Depends(require_user_read_only)],
    status_date: date | None = Query(default=None, alias="date"),
) -> dict:
    # The browser supplies its local calendar date so the Today command center,
    # quick-log target, and status snapshot describe the same day even when the
    # server and phone are in different time zones. Existing API callers may
    # omit it and retain the server-local default.
    today_value = status_date or server_today()
    today = today_value.isoformat()
    seven_day_start = (today_value - timedelta(days=6)).isoformat()
    with closing(connect_read_only()) as conn, conn:
        nutrition = conn.execute("SELECT * FROM nutrition_days WHERE date = ?", (today,)).fetchone()
        nutrition_entries_today = [dict(row) for row in conn.execute(
            "SELECT id, calories, protein_g, carbs_g, fat_g, fiber_g, sugar_g, saturated_fat_g, sodium_mg FROM nutrition_entries WHERE date = ?",
            (today,),
        ).fetchall()]
        from . import nutrition_knowledge as nutrient_truth
        if nutrition_entries_today:
            today_knowledge = nutrient_truth.round_like_diary(nutrient_truth.aggregate(
                nutrient_truth.load(conn, "entry", row["id"], recorded_values=row)
                for row in nutrition_entries_today
            ))
            status_nutrition = {
                "date": today, **nutrition_entry_totals(nutrition_entries_today),
                "source": "entries", "nutrient_knowledge": today_knowledge,
            }
        elif nutrition:
            status_nutrition = dict(nutrition)
            status_nutrition["nutrient_knowledge"] = nutrient_truth.load(
                conn, "day_summary", today, recorded_values=status_nutrition
            )
        else:
            status_nutrition = None
        latest_weight = conn.execute("SELECT * FROM body_metrics WHERE weight_kg IS NOT NULL ORDER BY date DESC, id DESC LIMIT 1").fetchone()
        latest_workout = conn.execute(
            "SELECT id, date, title, notes, created_at FROM workouts ORDER BY date DESC, id DESC LIMIT 1"
        ).fetchone()
        nutrition_7d = conn.execute(
            """
            WITH entry_days AS (
                SELECT date,
                       SUM(calories) AS calories,
                       SUM(protein_g) AS protein_g,
                       SUM(carbs_g) AS carbs_g,
                       SUM(fat_g) AS fat_g,
                       SUM(fiber_g) AS fiber_g
                FROM nutrition_entries
                WHERE date BETWEEN ? AND ?
                GROUP BY date
            ),
            canonical_days AS (
                SELECT date, calories, protein_g, carbs_g, fat_g, fiber_g
                FROM entry_days
                UNION ALL
                SELECT nd.date, nd.calories, nd.protein_g, nd.carbs_g, nd.fat_g, nd.fiber_g
                FROM nutrition_days AS nd
                WHERE nd.date BETWEEN ? AND ?
                  AND NOT EXISTS (
                      SELECT 1 FROM entry_days AS entries WHERE entries.date = nd.date
                  )
            )
            SELECT COUNT(*) AS days_logged,
                   AVG(calories) AS avg_calories,
                   AVG(protein_g) AS avg_protein_g,
                   AVG(carbs_g) AS avg_carbs_g,
                   AVG(fat_g) AS avg_fat_g,
                   AVG(fiber_g) AS avg_fiber_g
            FROM canonical_days
            """,
            (seven_day_start, today, seven_day_start, today),
        ).fetchone()
        trend_entries = [dict(row) for row in conn.execute(
            "SELECT id, date, calories, protein_g, carbs_g, fat_g, fiber_g, sugar_g, saturated_fat_g, sodium_mg "
            "FROM nutrition_entries WHERE date BETWEEN ? AND ? ORDER BY date, id",
            (seven_day_start, today),
        ).fetchall()]
        entry_dates = {row["date"] for row in trend_entries}
        trend_summaries = [dict(row) for row in conn.execute(
            "SELECT * FROM nutrition_days WHERE date BETWEEN ? AND ? ORDER BY date",
            (seven_day_start, today),
        ).fetchall() if row["date"] not in entry_dates]
        daily_knowledge = []
        for day_value in sorted(entry_dates):
            day_rows = [row for row in trend_entries if row["date"] == day_value]
            daily_knowledge.append(nutrient_truth.round_like_diary(nutrient_truth.aggregate(
                nutrient_truth.load(conn, "entry", row["id"], recorded_values=row)
                for row in day_rows
            )))
        daily_knowledge.extend(
            nutrient_truth.load(conn, "day_summary", row["date"], recorded_values=row)
            for row in trend_summaries
        )
        trend_coverage = {}
        for key in nutrient_truth.NUTRIENT_KEYS:
            complete_values = [day[key]["value"] for day in daily_knowledge if day[key]["value"] is not None]
            incomplete_days = len(daily_knowledge) - len(complete_values)
            trend_coverage[key] = {
                "verified_days": len(complete_values),
                "incomplete_days": incomplete_days,
                "verified_average": (
                    round(sum(complete_values) / len(complete_values), 0 if key == "calories" else 1)
                    if complete_values and incomplete_days == 0 else None
                ),
            }
        recent_weights = conn.execute(
            """
            SELECT date, weight_kg
            FROM body_metrics
            WHERE weight_kg IS NOT NULL
            ORDER BY date DESC, id DESC
            LIMIT 2
            """
        ).fetchall()
        workouts_7d = conn.execute(
            "SELECT COUNT(*) AS count FROM workouts WHERE date BETWEEN ? AND ?",
            (seven_day_start, today),
        ).fetchone()

    latest_weight_value = recent_weights[0]["weight_kg"] if recent_weights else None
    previous_weight_value = recent_weights[1]["weight_kg"] if len(recent_weights) > 1 else None
    weight_delta = None
    if latest_weight_value is not None and previous_weight_value is not None:
        weight_delta = round(latest_weight_value - previous_weight_value, 1)

    goals = load_goals()
    avg_calories = round(nutrition_7d["avg_calories"]) if nutrition_7d["avg_calories"] is not None else None
    avg_protein_g = round(nutrition_7d["avg_protein_g"], 1) if nutrition_7d["avg_protein_g"] is not None else None
    workouts_count = workouts_7d["count"] or 0

    verified_avg_calories = trend_coverage["calories"]["verified_average"]
    verified_avg_protein_g = trend_coverage["protein_g"]["verified_average"]
    calorie_adherence_pct = None
    if verified_avg_calories is not None and goals.get("calorie_target"):
        calorie_adherence_pct = round((verified_avg_calories / goals["calorie_target"]) * 100)

    protein_adherence_pct = None
    if verified_avg_protein_g is not None and goals.get("protein_target_g"):
        protein_adherence_pct = round((verified_avg_protein_g / goals["protein_target_g"]) * 100)

    workouts_adherence_pct = None
    if goals.get("workouts_per_week"):
        workouts_adherence_pct = round((workouts_count / goals["workouts_per_week"]) * 100)

    weight_to_goal_kg = None
    if latest_weight_value is not None and goals.get("body_weight_target_kg"):
        weight_to_goal_kg = round(latest_weight_value - goals["body_weight_target_kg"], 1)

    # The write credential rides the snapshot the client is already waiting for,
    # so Today's status read no longer has to queue behind the auth probe. It is
    # the same per-session token /api/auth/status returns, and like that route it
    # inherits `Cache-Control: no-store, private` from add_security_headers, so
    # this response is never stored by any cache.
    return {
        "today": today,
        "csrf_token": user["csrf_token"],
        "nutrition": status_nutrition,
        "latest_weight": dict(latest_weight) if latest_weight else None,
        "latest_workout": dict(latest_workout) if latest_workout else None,
        "goals": goals,
        "trends": {
            "nutrition_7d": {
                "days_logged": nutrition_7d["days_logged"] or 0,
                "avg_calories": avg_calories,
                "avg_protein_g": avg_protein_g,
                "avg_carbs_g": round(nutrition_7d["avg_carbs_g"], 1) if nutrition_7d["avg_carbs_g"] is not None else None,
                "avg_fat_g": round(nutrition_7d["avg_fat_g"], 1) if nutrition_7d["avg_fat_g"] is not None else None,
                "avg_fiber_g": round(nutrition_7d["avg_fiber_g"], 1) if nutrition_7d["avg_fiber_g"] is not None else None,
                "verified_avg_calories": verified_avg_calories,
                "verified_avg_protein_g": verified_avg_protein_g,
                "verified_calorie_days": trend_coverage["calories"]["verified_days"],
                "verified_protein_days": trend_coverage["protein_g"]["verified_days"],
                "incomplete_calorie_days": trend_coverage["calories"]["incomplete_days"],
                "incomplete_protein_days": trend_coverage["protein_g"]["incomplete_days"],
            },
            "body_weight": {
                "latest_kg": latest_weight_value,
                "previous_kg": previous_weight_value,
                "delta_kg": weight_delta,
            },
            "workouts_7d": {"count": workouts_count},
            "goal_adherence_7d": {
                "calorie_pct": calorie_adherence_pct,
                "protein_pct": protein_adherence_pct,
                "workouts_pct": workouts_adherence_pct,
                "weight_to_goal_kg": weight_to_goal_kg,
            },
            "exercise_progression": exercise_progression(),
        },
    }


@app.get("/api/coaching/profile")
def get_coaching_profile(
    response: Response,
    user: Annotated[dict, Depends(require_user_read_only)],
    profile_date: date | None = Query(default=None, alias="date"),
) -> dict:
    """Return the authenticated, strictly read-only coaching profile as of one date.

    Nothing on this path initializes, migrates, or mutates schema: a database
    without the revisions table simply reports no profile, and every unanswered
    or malformed field is reported as an explicit unknown rather than assumed.
    """
    as_of_value = profile_date or server_today()
    as_of = as_of_value.isoformat()
    with closing(connect_read_only()) as conn, conn:
        profile_row, concurrency_head_revision_id = read_coaching_profile_snapshot(conn, as_of)
        profile = coaching_profile.row_to_profile(profile_row) if profile_row is not None else None
    view = coaching_profile.build_profile_view(profile, as_of=as_of)
    response.headers["Cache-Control"] = "no-store, private"
    return {
        "date": as_of,
        "concurrency_head_revision_id": concurrency_head_revision_id,
        **view,
    }


@app.put("/api/coaching/profile")
def put_coaching_profile(
    payload: CoachingProfileRequest,
    response: Response,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    """Append one complete coaching-profile revision. History is never rewritten.

    Saving a profile changes nothing else — no goal, workout template, diary
    entry, workout, or body record is read or written by this path.
    """
    assert_expected = "expected_revision_id" in payload.model_fields_set
    with closing(connect()) as conn, conn:
        result = save_coaching_profile_revision(conn, payload, assert_expected=assert_expected)
        row = result["row"]
        as_of = str(row["effective_date"])
        # Report the profile in effect on the saved revision's own date, so the
        # client immediately sees what a backdated save actually put in effect.
        in_effect = coaching_profile_as_of(conn, as_of)
        concurrency_head_revision_id = read_coaching_profile_head_id(conn)
    view = coaching_profile.build_profile_view(in_effect, as_of=as_of)
    response.headers["Cache-Control"] = "no-store, private"
    return {
        "ok": True,
        "duplicate": result["duplicate"],
        "revision_id": int(row["id"]),
        "concurrency_head_revision_id": concurrency_head_revision_id,
        "date": as_of,
        **view,
    }


@app.get("/api/readiness")
def get_readiness(
    response: Response,
    user: Annotated[dict, Depends(require_user_read_only)],
    readiness_date: date | None = Query(default=None, alias="date"),
) -> dict:
    as_of = (readiness_date or server_today()).isoformat()
    with closing(connect_read_only()) as conn, conn:
        row = read_readiness_row(conn, as_of, exact=True)
    value = readiness.row_to_readiness(row)
    response.headers["Cache-Control"] = "no-store, private"
    return {"date": as_of, "concurrency_head_revision_id": value["revision_id"] if value else None,
            **readiness.build_readiness_view(value, as_of=as_of)}


@app.put("/api/readiness")
def put_readiness(
    payload: ReadinessRequest,
    response: Response,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    with closing(connect()) as conn, conn:
        result = save_readiness_revision(
            conn, payload, assert_expected="expected_revision_id" in payload.model_fields_set
        )
        saved_value = readiness.row_to_readiness(result["row"])
        # A replay identifies the revision created by the original request, but
        # the client-facing view and optimistic-concurrency anchor must reflect
        # the current exact-date head. Otherwise replaying an old request key
        # after a later save replaces fresh readiness with stale values.
        current_row = read_readiness_row(conn, saved_value["date"], exact=True)
        current_value = readiness.row_to_readiness(current_row)
        if current_value is None:  # Defensive: the saved date must have a head.
            raise RuntimeError("Saved readiness revision has no exact-date head")
    view = readiness.build_readiness_view(current_value, as_of=saved_value["date"])
    response.headers["Cache-Control"] = "no-store, private"
    return {
        "ok": True,
        "duplicate": result["duplicate"],
        "revision_id": saved_value["revision_id"],
        "concurrency_head_revision_id": current_value["revision_id"],
        "date": saved_value["date"],
        **view,
    }


@app.post("/api/coaching/recommendations")
def create_recommendation(
    payload: RecommendationRequest,
    response: Response,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    """Store one inert recommendation snapshot.

    This is storage ingress only. It records what was observed and proposed so
    the user can review it later; it does not generate a recommendation, apply
    one, or change any goal, template, workout, nutrition, body, profile, or
    readiness record.
    """
    with closing(connect()) as conn, conn:
        result = save_recommendation_revision(conn, payload)
        revision_id = int(result["row"]["id"])
        # Re-read inside the same transaction so a replay reports the current
        # decision/head rather than the state at the original write.
        row, superseded_by, decision_row, head_id = _recommendation_parts(conn, revision_id)
    response.headers["Cache-Control"] = "no-store, private"
    return {
        "ok": True,
        "duplicate": result["duplicate"],
        "recommendation_revision_id": revision_id,
        **recommendation_outcomes.build_recommendation_view(
            row,
            superseded_by_recommendation_revision_id=superseded_by,
            decision_row=decision_row,
            concurrency_head_decision_revision_id=head_id,
        ),
    }


@app.get("/api/coaching/recommendations/{recommendation_revision_id}")
def get_recommendation(
    recommendation_revision_id: int,
    response: Response,
    user: Annotated[dict, Depends(require_user_read_only)],
) -> dict:
    """Return one immutable recommendation with its current decision.

    Strictly read-only: nothing on this path initializes, migrates, or mutates
    schema, and a revision that cannot be re-validated reports an explicit
    ``null`` rather than partially trusted health advice.
    """
    with closing(connect_read_only()) as conn, conn:
        row, superseded_by, decision_row, head_id = read_recommendation_snapshot(
            conn, recommendation_revision_id
        )
    if row is None:
        raise HTTPException(status_code=404, detail=_UNKNOWN_RECOMMENDATION)
    response.headers["Cache-Control"] = "no-store, private"
    return {
        "recommendation_revision_id": recommendation_revision_id,
        **recommendation_outcomes.build_recommendation_view(
            row,
            superseded_by_recommendation_revision_id=superseded_by,
            decision_row=decision_row,
            concurrency_head_decision_revision_id=head_id,
        ),
    }


@app.put("/api/coaching/recommendations/{recommendation_revision_id}/decision")
def put_recommendation_decision(
    recommendation_revision_id: int,
    payload: RecommendationDecisionRequest,
    response: Response,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    """Append one decision on a stored recommendation.

    A decision is recorded feedback, never authorization: ``accept`` and
    ``modify`` apply nothing, ``reject`` is never evaluated as followed, and
    ``discuss`` stays explicitly undecided. Nothing outside the decision table
    changes.
    """
    with closing(connect()) as conn, conn:
        result = save_recommendation_decision_revision(
            conn, recommendation_revision_id, payload
        )
        # A replay identifies the revision its original request created, while
        # the view and concurrency anchor must reflect the current head —
        # otherwise replaying an old key would present a stale decision as
        # current (the repaired ``put_readiness`` pattern).
        row, superseded_by, decision_row, head_id = _recommendation_parts(
            conn, recommendation_revision_id
        )
    response.headers["Cache-Control"] = "no-store, private"
    return {
        "ok": True,
        "duplicate": result["duplicate"],
        "decision_revision_id": int(result["row"]["id"]),
        "recommendation_revision_id": recommendation_revision_id,
        **recommendation_outcomes.build_recommendation_view(
            row,
            superseded_by_recommendation_revision_id=superseded_by,
            decision_row=decision_row,
            concurrency_head_decision_revision_id=head_id,
        ),
    }


# --------------------------------------------------------------------------- #
# Observed follow-through on a stored recommendation (issue #29)
#
# Appending here records what the user says they did inside the recommendation's
# own fixed seven-day window, next to what the workout logs show. It is
# observation, never authorization: no route below applies a recommendation,
# and nothing outside this one append-only table is written.
# --------------------------------------------------------------------------- #

FOLLOWTHROUGH_COLUMNS = (
    "id, request_id, recommendation_revision_id, decision_revision_id, "
    "supersedes_followthrough_revision_id, outcome_window_start, outcome_window_end, "
    "reported_status, note, observed_json, source, content_schema_version, created_at"
)

_FOLLOWTHROUGH_KEY_CONFLICT = (
    "This request key was already used with a different follow-through confirmation. "
    "Use a new request id for a new confirmation."
)
_FOLLOWTHROUGH_STALE_CONFLICT = (
    "This recommendation's follow-through changed since it was loaded. "
    "Reload it before confirming so nothing is buried."
)
_FOLLOWTHROUGH_WINDOW_OPEN = (
    "This recommendation's seven-day observation window is not complete yet. "
    "It can be confirmed once the window has closed."
)
_FOLLOWTHROUGH_DECISION_INAPPLICABLE = (
    "Follow-through applies only to a recommendation you accepted, modified, or kept. "
    "An undecided, discussed, or rejected proposal has nothing to follow through on."
)
_FOLLOWTHROUGH_DECISION_MOVED = (
    "This recommendation's decision changed since it was loaded. "
    "Reload it so your answer is recorded against the decision you are looking at."
)
_FOLLOWTHROUGH_WINDOW_UNREPRESENTABLE = (
    "This recommendation's observation window cannot be represented safely. "
    "No follow-through can be recorded for it."
)


def _read_completed_workout_sessions(conn, start: str, end: str) -> list[dict]:
    """Canonical *completed* workout sessions in [start, end], one row per workout.

    The weekly target is expressed in sessions per week, so the unit here is the
    workout row, not the calendar day: two workouts logged on one date are two
    sessions. A workout with no performed set is a started/abandoned session,
    not a completed one, and is deliberately excluded — the same definition the
    eligibility baseline already uses, so "did I train" means one thing
    everywhere. Missing-table-safe: a pre-slice database observes nothing.
    """
    try:
        rows = conn.execute(
            """
            SELECT w.id, w.date
            FROM workouts w
            WHERE w.date BETWEEN ? AND ?
              AND EXISTS (
                  SELECT 1 FROM workout_sets ws WHERE ws.workout_id = w.id LIMIT 1
              )
            ORDER BY w.id
            """,
            (start, end),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        raise
    return [{"id": row["id"], "date": row["date"]} for row in rows]


def _read_review_workout_sets(conn, start: str, end: str) -> list[dict]:
    """Canonical workout/set join; absent pre-slice storage observes no sets."""
    try:
        rows = conn.execute(
            "SELECT s.exercise, s.reps, s.weight_kg, w.id AS workout_id, w.date "
            "FROM workouts w JOIN workout_sets s ON s.workout_id = w.id "
            "WHERE w.date BETWEEN ? AND ? ORDER BY w.date, w.id, s.id",
            (start, end),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        raise
    return [dict(row) for row in rows]


def _read_followthrough_head(conn, revision_id: int):
    """The newest follow-through row for one recommendation — its concurrency token.

    Missing-table-safe so a database that predates this slice reports "nothing
    confirmed" instead of raising.
    """
    try:
        return conn.execute(
            f"SELECT {FOLLOWTHROUGH_COLUMNS} FROM recommendation_followthrough_revisions "
            "WHERE recommendation_revision_id = ? ORDER BY id DESC LIMIT 1",
            (revision_id,),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return None
        raise


def _find_followthrough_revision(conn, request_id: str):
    return conn.execute(
        f"SELECT {FOLLOWTHROUGH_COLUMNS} FROM recommendation_followthrough_revisions "
        "WHERE request_id = ?",
        (request_id,),
    ).fetchone()


# The path id and the decision head are part of the fingerprint, so replaying a
# key against a different recommendation — or against a different decision than
# the one the user was answering about — is a conflict rather than a second
# silent append. The frozen observed evidence and the observed follow-through
# head are deliberately excluded: they are what the server saw, not what the
# user asked for, and a late-backfilled workout log must not turn an honest
# network retry into a 409.
_FOLLOWTHROUGH_FINGERPRINT_COLUMNS = (
    "recommendation_revision_id", "decision_revision_id", "reported_status", "note", "source",
)


def _followthrough_fingerprint(values: dict) -> tuple:
    return tuple(values[column] for column in _FOLLOWTHROUGH_FINGERPRINT_COLUMNS)


def _followthrough_observation(conn, recommendation_view: dict, *, today: date) -> dict:
    """What the logs show inside this recommendation's own fixed window."""
    try:
        window = recommendation_followthrough.outcome_window(recommendation_view["as_of_date"])
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(
            status_code=409, detail=_FOLLOWTHROUGH_WINDOW_UNREPRESENTABLE
        ) from None
    sessions = _read_completed_workout_sessions(conn, window["start"], window["end"])
    return recommendation_followthrough.build_observed_followthrough(
        as_of=recommendation_view["as_of_date"],
        today=today,
        sessions=sessions,
        target_sessions_per_week=recommendation_followthrough.target_from_evidence(
            recommendation_view.get("evidence")
        ),
    )


def _read_decision_applicability(conn, revision_id: int) -> dict:
    """Whether this recommendation's *current* decision can be followed through on."""
    try:
        decision_row = conn.execute(
            f"SELECT {RECOMMENDATION_DECISION_COLUMNS} FROM recommendation_decision_revisions "
            "WHERE recommendation_revision_id = ? ORDER BY id DESC LIMIT 1",
            (revision_id,),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            decision_row = None
        else:
            raise
    return recommendation_followthrough.decision_applicability(
        recommendation_outcomes.row_to_decision(decision_row),
        has_decision_row=decision_row is not None,
    )


def _followthrough_payload(conn, revision_id: int, *, today: date):
    """The read model shared by the follow-through GET and POST responses.

    Returns ``None`` when the recommendation is unknown or cannot be
    re-validated, so a corrupt row can never produce a plausible window to
    confirm against.
    """
    try:
        row = conn.execute(
            f"SELECT {RECOMMENDATION_COLUMNS} FROM recommendation_revisions WHERE id = ?",
            (revision_id,),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return None
        raise
    view = recommendation_outcomes.row_to_recommendation(row)
    if view is None:
        return None

    observed = _followthrough_observation(conn, view, today=today)
    head_row = _read_followthrough_head(conn, revision_id)
    head_view = recommendation_followthrough.row_to_followthrough(head_row)
    if head_view is not None and head_view["outcome_window"] != {
        "start": observed["window"]["start"],
        "end": observed["window"]["end"],
    }:
        # A legacy/direct-written row that does not describe this immutable
        # recommendation window is not plausible history and fails closed.
        head_view = None
    return {
        "recommendation_revision_id": revision_id,
        "as_of_date": view["as_of_date"],
        "outcome_window": observed["window"],
        "observed": observed,
        "decision_applicability": _read_decision_applicability(conn, revision_id),
        "followthrough": head_view,
        # Reported from the stored row id even when the row itself fails closed,
        # so optimistic concurrency keeps working on an unreadable head.
        "concurrency_head_followthrough_revision_id": (
            int(head_row["id"]) if head_row is not None else None
        ),
        "provenance": {"summary": recommendation_followthrough.PROVENANCE},
    }


def _resolve_followthrough_today(claimed) -> date:
    """Browser-local 'today', clamped so a false claim cannot open a window."""
    try:
        return recommendation_followthrough.resolve_local_today(
            claimed, server_today=server_today()
        )
    except (ValueError, TypeError, OverflowError):
        raise HTTPException(
            status_code=422,
            detail="date must be an ISO date (YYYY-MM-DD).",
            headers={"Cache-Control": "no-store, private"},
        ) from None


@app.get("/api/coaching/recommendations/{recommendation_revision_id}/followthrough")
def get_recommendation_followthrough(
    recommendation_revision_id: int,
    response: Response,
    user: Annotated[dict, Depends(require_user_read_only)],
    local_date: str | None = Query(default=None, alias="date"),
) -> dict:
    """Return one recommendation's exact outcome window and observed follow-through.

    Strictly read-only: no ``init_db()``, no writes, missing-table-safe. The
    window is derived from the recommendation's own immutable ``as_of_date``,
    and the observed count comes only from canonical completed workout logs —
    never from decisions, intentions, or the proposal itself.
    """
    today = _resolve_followthrough_today(local_date)
    with closing(connect_read_only()) as conn, conn:
        try:
            conn.execute("BEGIN")
            try:
                payload = _followthrough_payload(
                    conn, recommendation_revision_id, today=today
                )
            finally:
                # End the read transaction; there is nothing to commit.
                conn.rollback()
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower():
                raise
            payload = None
    if payload is None:
        raise HTTPException(status_code=404, detail=_UNKNOWN_RECOMMENDATION)
    response.headers["Cache-Control"] = "no-store, private"
    return payload


@app.post("/api/coaching/recommendations/{recommendation_revision_id}/followthrough")
def post_recommendation_followthrough(
    recommendation_revision_id: int,
    payload: RecommendationFollowthroughRequest,
    response: Response,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    """Append one follow-through confirmation or correction.

    This records what the user says they did inside the recommendation's own
    fixed seven-day window, frozen next to what the workout logs showed at that
    moment. It is not an evaluation of whether the recommendation worked, and it
    authorizes nothing: no goal, template, plan, workout, nutrition, body,
    readiness, prior recommendation, or prior decision row is read for writing
    or changed by this route.

    A window that has not closed cannot be confirmed, so a confirmation always
    describes a complete, elapsed set of days.
    """
    today_on_server = server_today()
    with closing(connect()) as conn, conn:
        result = save_recommendation_followthrough_revision(
            conn, recommendation_revision_id, payload, server_today=today_on_server
        )
        # Re-read inside the same transaction so a replay reports the *current*
        # head and observation rather than the state at the original write.
        current = _followthrough_payload(
            conn, recommendation_revision_id,
            today=recommendation_followthrough.resolve_local_today(
                payload.date, server_today=today_on_server
            ),
        )
    response.headers["Cache-Control"] = "no-store, private"
    return {
        "ok": True,
        "duplicate": result["duplicate"],
        # The receipt identifies the revision *this request* created, while the
        # view below reports the current head — replaying an old key must never
        # present a superseded answer as the current one.
        "followthrough_revision_id": int(result["row"]["id"]),
        **current,
    }


def save_recommendation_followthrough_revision(
    conn,
    revision_id: int,
    payload: RecommendationFollowthroughRequest,
    *,
    server_today: date,
) -> dict:
    """Append exactly one follow-through revision without overwriting the prior one.

    Everything that decides whether this append is legal — the idempotency key,
    the recommendation snapshot, the current decision head, the workout read,
    the frozen evidence, and the follow-through head — happens inside one
    ``BEGIN IMMEDIATE`` transaction, so a concurrent decision, workout, or
    confirmation cannot land between the checks and the insert.
    """
    values = {
        "request_id": payload.request_id,
        "recommendation_revision_id": revision_id,
        "decision_revision_id": payload.expected_decision_revision_id,
        "reported_status": payload.reported_status,
        "note": payload.note,
        "source": recommendation_followthrough.FOLLOWTHROUGH_SOURCE,
    }

    conn.execute("BEGIN IMMEDIATE")

    prior = _find_followthrough_revision(conn, payload.request_id)
    if prior is not None:
        return _replay_or_conflict(
            prior, values, _followthrough_fingerprint, _FOLLOWTHROUGH_KEY_CONFLICT
        )

    recommendation_row = conn.execute(
        f"SELECT {RECOMMENDATION_COLUMNS} FROM recommendation_revisions WHERE id = ?",
        (revision_id,),
    ).fetchone()
    view = recommendation_outcomes.row_to_recommendation(recommendation_row)
    if view is None:
        raise HTTPException(status_code=404, detail=_UNKNOWN_RECOMMENDATION)

    # A confirmation only means something against a resolved, actionable
    # decision. No decision, `discuss`, and `reject` are inapplicable — they are
    # never recorded as "not followed".
    applicability = _read_decision_applicability(conn, revision_id)
    if applicability["state"] != "actionable":
        raise HTTPException(
            status_code=409,
            detail={
                "message": _FOLLOWTHROUGH_DECISION_INAPPLICABLE,
                "reason_code": applicability["reason_code"],
                "decision": applicability["decision"],
                "decision_revision_id": applicability["decision_revision_id"],
            },
        )
    # Bind to the exact current decision. If the head moved since the client
    # loaded it, the answer is about a proposal state the user has since
    # changed, so it must be re-made against the new head rather than silently
    # attached to the old one.
    if payload.expected_decision_revision_id != applicability["decision_revision_id"]:
        raise HTTPException(status_code=409, detail=_FOLLOWTHROUGH_DECISION_MOVED)

    # The window is derived from the recommendation's own immutable as-of date,
    # inside the transaction, so the stored row always names the exact dates the
    # user was answering about. The local date is clamped, so a forged future
    # "today" cannot open a window that has not elapsed.
    today = recommendation_followthrough.resolve_local_today(
        payload.date, server_today=server_today
    )
    observed = _followthrough_observation(conn, view, today=today)
    if observed["completeness"] != "complete":
        raise HTTPException(
            status_code=409,
            detail={
                "message": _FOLLOWTHROUGH_WINDOW_OPEN,
                "outcome_window": observed["window"],
                "completeness": observed["completeness"],
            },
        )

    # Optimistic concurrency: refuse to append on top of a confirmation this
    # request never saw, rather than burying the newer answer under an older one.
    head_row = _read_followthrough_head(conn, revision_id)
    head_id = int(head_row["id"]) if head_row is not None else None
    if payload.expected_followthrough_revision_id != head_id:
        raise HTTPException(status_code=409, detail=_FOLLOWTHROUGH_STALE_CONFLICT)

    values["supersedes_followthrough_revision_id"] = head_id
    values["outcome_window_start"] = observed["window"]["start"]
    values["outcome_window_end"] = observed["window"]["end"]
    values["observed_json"] = recommendation_followthrough.canonical_json(observed)
    values["content_schema_version"] = recommendation_followthrough.CONTENT_SCHEMA_VERSION

    return _append_revision(
        conn, "recommendation_followthrough_revisions", FOLLOWTHROUGH_COLUMNS, values,
        _find_followthrough_revision,
        lambda winner, current: _replay_or_conflict(
            winner, current, _followthrough_fingerprint, _FOLLOWTHROUGH_KEY_CONFLICT
        ),
    )


def read_weekly_eligibility_inputs(
    conn,
    *,
    baseline_start: str,
    baseline_end: str,
    as_of: str,
) -> dict:
    """Read all eligibility inputs through one connection without init_db().

    Returns already-normalized values so the pure builder stays side-effect-free.
    Handles missing tables gracefully (returns empty lists/None) so a pre-slice
    database reports explicit insufficiency rather than raising.
    """
    import math as _math

    # Profile in effect as of as_of date
    profile_row = read_coaching_profile_row(conn, as_of)
    profile = coaching_profile.row_to_profile(profile_row) if profile_row is not None else None

    # Exact-date readiness (safety only; not a history count)
    readiness_row = read_readiness_row(conn, as_of, exact=True)
    exact_readiness = readiness.row_to_readiness(readiness_row)

    # Training: workouts with at least one performed set in baseline window
    try:
        training_rows = conn.execute(
            """
            SELECT DISTINCT w.date
            FROM workouts w
            WHERE w.date BETWEEN ? AND ?
              AND EXISTS (
                  SELECT 1 FROM workout_sets ws WHERE ws.workout_id = w.id LIMIT 1
              )
            """,
            (baseline_start, baseline_end),
        ).fetchall()
        training_dates = [row["date"] for row in training_rows]
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            training_dates = []
        else:
            raise

    # Readiness: highest-revision-id per baseline date, normalized
    try:
        readiness_max_rows = conn.execute(
            """
            SELECT date, MAX(id) AS max_id
            FROM readiness_checkin_revisions
            WHERE date BETWEEN ? AND ?
            GROUP BY date
            """,
            (baseline_start, baseline_end),
        ).fetchall()
        readiness_values: list[dict] = []
        for agg in readiness_max_rows:
            detail = conn.execute(
                f"SELECT {READINESS_COLUMNS} FROM readiness_checkin_revisions WHERE id = ?",
                (agg["max_id"],),
            ).fetchone()
            rv = readiness.row_to_readiness(detail) if detail is not None else None
            if rv is not None:
                readiness_values.append(rv)
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            readiness_values = []
        else:
            raise

    # Nutrition: canonical distinct dates (entries take precedence over manual)
    try:
        nutrition_rows = conn.execute(
            """
            SELECT DISTINCT date FROM (
                SELECT date FROM nutrition_entries WHERE date BETWEEN ? AND ?
                UNION
                SELECT date FROM nutrition_days WHERE date BETWEEN ? AND ?
            )
            """,
            (baseline_start, baseline_end, baseline_start, baseline_end),
        ).fetchall()
        nutrition_dates = [row["date"] for row in nutrition_rows]
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            nutrition_dates = []
        else:
            raise

    # Weight: highest-id per date; only finite, positive values count
    try:
        weight_agg_rows = conn.execute(
            """
            SELECT b.date, b.weight_kg
            FROM body_metrics b
            JOIN (
                SELECT date, MAX(id) AS max_id
                FROM body_metrics
                WHERE date BETWEEN ? AND ?
                GROUP BY date
            ) latest ON b.id = latest.max_id
            """,
            (baseline_start, baseline_end),
        ).fetchall()
        weight_dates: list[str] = []
        for row in weight_agg_rows:
            w = row["weight_kg"]
            if w is None:
                continue
            try:
                wf = float(w)
            except (TypeError, ValueError):
                continue
            if not _math.isfinite(wf) or wf <= 0:
                continue
            weight_dates.append(row["date"])
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            weight_dates = []
        else:
            raise

    return {
        "profile": profile,
        "exact_readiness": exact_readiness,
        "training_dates": training_dates,
        "readiness_values": readiness_values,
        "nutrition_dates": nutrition_dates,
        "weight_dates": weight_dates,
    }


@app.get("/api/coaching/weekly-eligibility")
def weekly_coaching_eligibility(
    response: Response,
    user: Annotated[dict, Depends(require_user_read_only)],
    eligibility_date: date | None = Query(default=None, alias="date"),
) -> dict:
    """Return an authenticated, strictly read-only weekly eligibility verdict.

    Mirrors /api/coaching/context and /api/today/plan: one connection, no
    init_db(), no schema change, private/no-store. The pure builder in
    app.coaching_eligibility is side-effect-free and never writes anything.
    """
    as_of = eligibility_date or server_today()
    try:
        windows = coaching_eligibility.build_windows(as_of)
    except OverflowError:
        raise HTTPException(status_code=422, detail="Date must support a 21-day baseline and 7-day outcome window.")

    baseline_start = windows["baseline"]["start"]
    baseline_end = windows["baseline"]["end"]

    with closing(connect_read_only()) as conn, conn:
        inputs = read_weekly_eligibility_inputs(
            conn,
            baseline_start=baseline_start,
            baseline_end=baseline_end,
            as_of=as_of.isoformat(),
        )

    result = coaching_eligibility.build_weekly_eligibility(
        as_of=as_of,
        profile=inputs["profile"],
        exact_readiness=inputs["exact_readiness"],
        training_dates=inputs["training_dates"],
        nutrition_dates=inputs["nutrition_dates"],
        readiness_values=inputs["readiness_values"],
        weight_dates=inputs["weight_dates"],
    )
    response.headers["Cache-Control"] = "no-store, private"
    return result


def _complete_nutrition_values(conn, day, entry_rows, summary_row):
    """Return only complete calorie/protein evidence, preserving logged presence."""
    if entry_rows:
        knowledge = nutrient_truth.aggregate(
            nutrient_truth.load(conn, "entry", row["id"], recorded_values=row)
            for row in entry_rows
        )
    elif summary_row:
        knowledge = nutrient_truth.load(
            conn, "day_summary", day, recorded_values=dict(summary_row)
        )
    else:
        return None
    return {
        "calories": knowledge["calories"]["value"],
        "protein_g": knowledge["protein_g"]["value"],
    }


@app.get("/api/coaching/context")
def coaching_context(
    response: Response,
    user: Annotated[dict, Depends(require_user_read_only)],
    context_date: date | None = Query(default=None, alias="date"),
    phase: Literal["morning", "midday", "evening"] = Query(default="midday"),
) -> dict:
    """Return an authenticated, strictly read-only coaching view as of one date."""
    today_value = context_date or server_today()
    today = today_value.isoformat()
    try:
        seven_day_start = (today_value - timedelta(days=6)).isoformat()
        progression_start = (today_value - timedelta(days=89)).isoformat()
    except OverflowError:
        raise HTTPException(status_code=422, detail="Date must support a 7-day coaching window.")

    # Deliberately query through one connection without init_db(), load_goals(),
    # or exercise_progression(): GET must not initialize or migrate a schema.
    with closing(connect_read_only()) as conn, conn:
        nutrition_summary = conn.execute(
            "SELECT calories, protein_g FROM nutrition_days WHERE date = ?", (today,)
        ).fetchone()
        nutrition_rows = [dict(row) for row in conn.execute(
            "SELECT id, calories, protein_g, carbs_g, fat_g, fiber_g, sugar_g, saturated_fat_g, sodium_mg FROM nutrition_entries WHERE date = ?",
            (today,),
        ).fetchall()]
        last_workout_row = conn.execute(
            "SELECT date, title FROM workouts WHERE date <= ? ORDER BY date DESC, id DESC LIMIT 1",
            (today,),
        ).fetchone()
        workouts_7d_row = conn.execute(
            "SELECT COUNT(*) AS count FROM workouts WHERE date BETWEEN ? AND ?",
            (seven_day_start, today),
        ).fetchone()
        recent_weights = conn.execute(
            "SELECT weight_kg FROM body_metrics WHERE weight_kg IS NOT NULL AND date <= ? ORDER BY date DESC, id DESC LIMIT 2",
            (today,),
        ).fetchall()
        progression_rows = conn.execute(
            """
            SELECT workout_sets.exercise, workout_sets.reps, workout_sets.weight_kg,
                   workouts.date, workouts.id AS workout_id, workout_sets.id AS set_id
            FROM workout_sets JOIN workouts ON workouts.id = workout_sets.workout_id
            WHERE workouts.date BETWEEN ? AND ?
            ORDER BY workouts.date DESC, workouts.id DESC, workout_sets.id DESC
            """,
            (progression_start, today),
        ).fetchall()
        goals_row = conn.execute(
            "SELECT value, updated_at FROM app_settings WHERE key = 'goals'"
        ).fetchone()
        profile = coaching_profile_as_of(conn, today)
        readiness_row = read_readiness_row(conn, today)
        nutrition_today = _complete_nutrition_values(
            conn, today, nutrition_rows, nutrition_summary
        )

    # Match /api/status precedence: entry totals override the manual summary.
    last_workout = dict(last_workout_row) if last_workout_row else None
    days_since_workout = (today_value - date.fromisoformat(last_workout["date"])).days if last_workout else None
    weight_latest = recent_weights[0]["weight_kg"] if recent_weights else None
    weight_previous = recent_weights[1]["weight_kg"] if len(recent_weights) > 1 else None

    by_exercise: dict[str, dict] = {}
    for row in progression_rows:
        name = row["exercise"].strip()
        if not name:
            continue
        summary = {
            "date": row["date"], "reps": row["reps"], "weight_kg": row["weight_kg"],
            "estimated_1rm_kg": estimated_one_rep_max(row["weight_kg"], row["reps"]),
        }
        record = by_exercise.setdefault(name.lower(), {"exercise": name, "latest": summary, "best": summary})
        best = record["best"]
        if ((summary["estimated_1rm_kg"] or 0), (row["weight_kg"] or 0), (row["reps"] or 0)) > ((best["estimated_1rm_kg"] or 0), (best["weight_kg"] or 0), (best["reps"] or 0)):
            record["best"] = summary
    progression = sorted(by_exercise.values(), key=lambda item: (item["latest"]["date"], item["exercise"].lower()), reverse=True)

    goals = goals_in_effect(goals_row, today) or Goals().model_dump(mode="json")

    profile_view = coaching_profile.build_profile_view(profile, as_of=today)
    readiness_view = readiness.build_readiness_view(
        readiness.row_to_readiness(readiness_row), as_of=today
    )
    context = build_context(
        date=today,
        phase=phase,
        goals=goals,
        nutrition_today=nutrition_today,
        workouts_7d=workouts_7d_row["count"] or 0,
        last_workout=last_workout,
        days_since_workout=days_since_workout,
        weight_latest=weight_latest,
        weight_previous=weight_previous,
        top_exercise=progression[0] if progression else None,
        profile=coaching_profile.context_profile_summary(profile_view),
        profile_safety=profile_view["safety"],
    )
    context["readiness"] = readiness.context_readiness_summary(readiness_view)
    response.headers["Cache-Control"] = "no-store, private"
    return {"context": context}


def load_daily_guidance(conn, day: str, phase: str) -> dict:
    """Read daily nutrition guidance using a caller-owned connection; never writes."""
    summary = conn.execute(
        "SELECT calories, protein_g, carbs_g, fat_g, fiber_g FROM nutrition_days WHERE date = ?", (day,)
    ).fetchone()
    entries = [dict(row) for row in conn.execute(
        "SELECT id, calories, protein_g, carbs_g, fat_g, fiber_g, sugar_g, saturated_fat_g, sodium_mg "
        "FROM nutrition_entries WHERE date = ? ORDER BY id", (day,)
    ).fetchall()]
    if entries:
        source = "entries"
        knowledge = nutrient_truth.aggregate(
            nutrient_truth.load(conn, "entry", row["id"], recorded_values=row) for row in entries
        )
    elif summary:
        source = "manual_summary"
        knowledge = nutrient_truth.load(conn, "day_summary", day, recorded_values=dict(summary))
    else:
        source = None
        knowledge = nutrient_truth.empty()
    goals_row = conn.execute("SELECT value, updated_at FROM app_settings WHERE key = 'goals'").fetchone()
    profile = coaching_profile_as_of(conn, day)

    goals = goals_in_effect(goals_row, day) or {}
    return daily_nutrition_guidance.build_guidance(
        day=day, phase=phase, source=source, knowledge=knowledge, goals=goals,
        nutrition_concern=coaching_profile.safety_flags(profile)["suppress_nutrition_targets"],
    )


def daily_nutrition(
    response: Response,
    user: Annotated[dict, Depends(require_user_read_only)],
    guidance_date: date = Query(alias="date"),
    phase: Literal["morning", "midday", "evening"] = Query(default="midday"),
) -> dict:
    """One private, read-only nutrition message and explicit coverage evidence."""
    day = guidance_date.isoformat()
    with closing(connect_read_only()) as conn, conn:
        guidance = load_daily_guidance(conn, day, phase)
    response.headers["Cache-Control"] = "no-store, private"
    return {"guidance": guidance}

@app.get("/api/today/plan")
def today_plan(
    response: Response,
    user: Annotated[dict, Depends(require_user_read_only)],
    plan_date: date | None = Query(default=None, alias="date"),
) -> dict:
    """Return 0-4 deterministic, strictly read-only bounded actions for one date.

    Mirrors ``/api/coaching/context``'s read-only contract: everything is
    bounded to records at or before ``date`` in one connection, and the
    endpoint never calls a schema-initializing or mutating helper.
    """
    today_value = plan_date or server_today()
    today = today_value.isoformat()
    try:
        seven_day_start = (today_value - timedelta(days=6)).isoformat()
    except OverflowError:
        raise HTTPException(status_code=422, detail="Date must support a 7-day plan window.")

    # Deliberately query through one connection without init_db(), load_goals(),
    # or exercise_progression(): GET must never initialize or migrate a schema.
    with closing(connect_read_only()) as conn, conn:
        nutrition_summary = conn.execute(
            "SELECT calories, protein_g FROM nutrition_days WHERE date = ?", (today,)
        ).fetchone()
        nutrition_rows = [dict(row) for row in conn.execute(
            "SELECT id, calories, protein_g, carbs_g, fat_g, fiber_g, sugar_g, saturated_fat_g, sodium_mg FROM nutrition_entries WHERE date = ?",
            (today,),
        ).fetchall()]
        last_workout_row = conn.execute(
            "SELECT date, title FROM workouts WHERE date <= ? ORDER BY date DESC, id DESC LIMIT 1",
            (today,),
        ).fetchone()
        workouts_7d_row = conn.execute(
            "SELECT COUNT(*) AS count FROM workouts WHERE date BETWEEN ? AND ?",
            (seven_day_start, today),
        ).fetchone()
        recent_weight_rows = conn.execute(
            "SELECT date, weight_kg FROM body_metrics WHERE weight_kg IS NOT NULL AND date <= ? ORDER BY date DESC, id DESC LIMIT 2",
            (today,),
        ).fetchall()
        goals_row = conn.execute(
            "SELECT value, updated_at FROM app_settings WHERE key = 'goals'"
        ).fetchone()
        profile = coaching_profile_as_of(conn, today)
        readiness_row = read_readiness_row(conn, today, exact=True)
        nutrition_today = _complete_nutrition_values(
            conn, today, nutrition_rows, nutrition_summary
        )
        # S41: the hero names the next saved session. Only templates the owner
        # saved count (no row means none); the newest date per title is enough
        # for "last done" and for "already trained today".
        templates_row = conn.execute(
            "SELECT value FROM app_settings WHERE key = 'workout_templates'"
        ).fetchone()
        workout_title_rows = conn.execute(
            "SELECT title, MAX(date) AS date FROM workouts WHERE date <= ? GROUP BY title",
            (today,),
        ).fetchall()

    # Match /api/status and /api/coaching/context precedence: entry totals
    # override the manual daily summary, while preserving explicit provenance.
    nutrition_source = "entries" if nutrition_rows else ("manual_summary" if nutrition_summary else None)
    last_workout = dict(last_workout_row) if last_workout_row else None
    days_since_workout = (today_value - date.fromisoformat(last_workout["date"])).days if last_workout else None
    recent_weights = [dict(row) for row in recent_weight_rows]

    goals = goals_in_effect(goals_row, today) or Goals().model_dump(mode="json")

    actions = build_plan(
        date=today,
        goals=goals,
        nutrition_today=nutrition_today,
        workouts_7d=workouts_7d_row["count"] or 0,
        last_workout=last_workout,
        days_since_workout=days_since_workout,
        recent_weights=recent_weights,
        nutrition_source=nutrition_source,
        readiness=readiness.row_to_readiness(readiness_row),
        # An affirmative same-day check-in pain answer also pauses training
        # guidance; build_plan applies that (and names the right source)
        # rather than folding it into the profile flag here.
        profile_safety=coaching_profile.safety_flags(profile),
    )
    saved_templates = []
    if templates_row:
        try:
            saved_templates = WorkoutTemplatesPayload(**json.loads(templates_row["value"])).model_dump(mode="json")["templates"]
        except (json.JSONDecodeError, TypeError, ValueError):
            saved_templates = []
    session = next_session(
        date=today,
        templates=saved_templates,
        workouts=[dict(row) for row in workout_title_rows],
    )
    response.headers["Cache-Control"] = "no-store, private"
    return {"date": today, "actions": actions, "session": session}


# --------------------------------------------------------------------------- #
# Weekly training recommendation (issue #29, #50 Release 1)
# --------------------------------------------------------------------------- #

class WeeklyTrainingRecommendationRequest(BaseModel):
    """Client supplies only the date and expected policy version; never content."""
    date: date
    expected_policy_version: str = Field(max_length=50)


def _read_weekly_recommendation_inputs(
    conn,
    *,
    baseline_start: str,
    baseline_end: str,
    as_of: str,
    recent_start: str,
    recent_end: str,
    prior_start: str,
    prior_end: str,
) -> dict:
    """Read all inputs for the weekly recommendation in one connection.

    Extends read_weekly_eligibility_inputs with readiness data for the
    recent and prior week windows (soreness, energy, intent, pain).
    Missing tables are handled gracefully (returns empty lists/None).
    """
    eligibility_inputs = read_weekly_eligibility_inputs(
        conn, baseline_start=baseline_start, baseline_end=baseline_end, as_of=as_of
    )

    baseline_readiness = eligibility_inputs.get("readiness_values", [])

    # Filter baseline readiness into recent and prior week windows
    recent_readiness = [
        rv for rv in baseline_readiness
        if recent_start <= rv.get("date", "") <= recent_end
    ]
    prior_readiness = [
        rv for rv in baseline_readiness
        if prior_start <= rv.get("date", "") <= prior_end
    ]

    readiness_pain_in_recent_week = any(
        rv.get("pain_status") == "present" for rv in recent_readiness
    )
    soreness_recent_vals = [rv.get("soreness") for rv in recent_readiness if rv.get("soreness") is not None]
    soreness_prior_vals = [rv.get("soreness") for rv in prior_readiness if rv.get("soreness") is not None]
    energy_recent_vals = [rv.get("energy") for rv in recent_readiness if rv.get("energy") is not None]
    energy_prior_vals = [rv.get("energy") for rv in prior_readiness if rv.get("energy") is not None]
    soreness_recent = wtr._mean_or_none(soreness_recent_vals)
    soreness_prior = wtr._mean_or_none(soreness_prior_vals)
    energy_recent = wtr._mean_or_none(energy_recent_vals)
    energy_prior = wtr._mean_or_none(energy_prior_vals)
    recent_intents = [rv.get("intent") for rv in recent_readiness]

    return {
        **eligibility_inputs,
        "readiness_pain_in_recent_week": readiness_pain_in_recent_week,
        "soreness_recent": soreness_recent,
        "soreness_prior": soreness_prior,
        "soreness_recent_n": len(soreness_recent_vals),
        "soreness_prior_n": len(soreness_prior_vals),
        "energy_recent": energy_recent,
        "energy_prior": energy_prior,
        "energy_recent_n": len(energy_recent_vals),
        "energy_prior_n": len(energy_prior_vals),
        "recent_intents": recent_intents,
        "training_dates_baseline": eligibility_inputs["training_dates"],
    }


def _find_stored_weekly_recommendation(conn, request_id: str):
    """Return the stored recommendation_revision row for this request_id, or None."""
    try:
        row = conn.execute(
            f"SELECT {RECOMMENDATION_COLUMNS} FROM recommendation_revisions "
            "WHERE request_id = ?",
            (request_id,),
        ).fetchone()
        return row
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return None
        raise


def _find_latest_prior_training_recommendation(conn, anchor: date):
    """Most recent current training recommendation strictly before this anchor.

    Returns ``{"as_of_date": str, "decision": str | None, "decided": bool}``
    or ``None``.
    Strictly prior so same-anchor idempotency remains independent of this gate.
    Missing-table-safe: a pre-slice database reports ``None`` (gate passes).
    """
    try:
        row = conn.execute(
            "SELECT r.as_of_date, "
            "       (SELECT d.decision FROM recommendation_decision_revisions d "
            "        WHERE d.recommendation_revision_id = r.id "
            "        ORDER BY d.id DESC LIMIT 1) AS decision "
            "FROM recommendation_revisions r "
            "WHERE r.as_of_date < ? AND r.domain IN ('training', 'general') "
            "  AND NOT EXISTS (SELECT 1 FROM recommendation_revisions child "
            "                  WHERE child.supersedes_recommendation_revision_id = r.id) "
            "ORDER BY r.as_of_date DESC, r.id DESC LIMIT 1",
            (anchor.isoformat(),),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return None
        raise
    if row is None:
        return None
    decision = row["decision"]
    return {
        "as_of_date": str(row["as_of_date"]),
        "decision": str(decision) if decision is not None else None,
        "decided": decision in {"accept", "modify", "reject", "keep"},
    }


def _find_any_undecided_training_recommendation(conn) -> bool:
    """True if any current training-lane recommendation is still unresolved.

    The latest-strictly-prior lookup alone can be bypassed by requesting an
    older anchor, which would allow a second outstanding proposal. The gate's
    invariant is "at most one unresolved training proposal", so this check is
    date-independent. Discuss remains unresolved. Missing-table-safe: a
    pre-slice database reports False.
    """
    try:
        row = conn.execute(
            "SELECT 1 FROM recommendation_revisions r "
            "WHERE r.domain IN ('training', 'general') "
            "  AND NOT EXISTS (SELECT 1 FROM recommendation_revisions child "
            "                  WHERE child.supersedes_recommendation_revision_id = r.id) "
            "  AND COALESCE((SELECT d.decision FROM recommendation_decision_revisions d "
            "                WHERE d.recommendation_revision_id = r.id "
            "                ORDER BY d.id DESC LIMIT 1), '') "
            "      NOT IN ('accept', 'modify', 'reject', 'keep') "
            "LIMIT 1"
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return False
        raise
    return row is not None


def _execution_evaluation_for_head(conn, revision_id: int, *, as_of: date) -> dict | None:
    """Reproduce one new-policy evaluation from immutable rows and current logs."""
    try:
        row = conn.execute(
            f"SELECT {RECOMMENDATION_COLUMNS} FROM recommendation_revisions WHERE id = ?",
            (revision_id,),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return None
        raise
    view = recommendation_outcomes.row_to_recommendation(row)
    if (
        view is None
        or view.get("policy_id") != wtr.POLICY_ID
        or view.get("policy_version") != wtr.POLICY_VERSION
    ):
        return None
    decision_row = conn.execute(
        f"SELECT {RECOMMENDATION_DECISION_COLUMNS} "
        "FROM recommendation_decision_revisions WHERE recommendation_revision_id = ? "
        "ORDER BY id DESC LIMIT 1",
        (revision_id,),
    ).fetchone()
    decision = recommendation_outcomes.row_to_decision(decision_row)
    followthrough_row = _read_followthrough_head(conn, revision_id)
    followthrough = recommendation_followthrough.row_to_followthrough(followthrough_row)
    current_observed = None
    try:
        window = recommendation_followthrough.outcome_window(view["as_of_date"])
        current_observed = recommendation_followthrough.build_observed_followthrough(
            as_of=view["as_of_date"],
            today=as_of,
            sessions=_read_completed_workout_sessions(conn, window["start"], window["end"]),
            target_sessions_per_week=(
                recommendation_followthrough.target_from_evidence(view.get("evidence"))
            ),
        )
    except (TypeError, ValueError, OverflowError):
        current_observed = None
    return recommendation_evaluation.evaluate_training_execution(
        recommendation=view,
        decision=decision,
        followthrough=followthrough,
        current_observed=current_observed,
        as_of=as_of,
    )


def _find_current_training_lane_heads(conn, *, as_of: date) -> list[dict]:
    """All live training-lane heads, with one exact refinement predecessor.

    Every live training/general head still participates in the conservative
    unresolved/open-window safety gate. Only the latest strictly-prior head of
    this exact weekly policy may contribute execution evaluation/refinement;
    foreign or older cycles cannot poison future refinement.
    """
    try:
        rows = conn.execute(
            "SELECT r.id, r.as_of_date, r.domain, r.policy_id, r.policy_version, "
            "       (SELECT d.decision FROM recommendation_decision_revisions d "
            "        WHERE d.recommendation_revision_id = r.id "
            "        ORDER BY d.id DESC LIMIT 1) AS decision "
            "FROM recommendation_revisions r "
            "WHERE r.domain IN ('training', 'general') "
            "  AND NOT EXISTS (SELECT 1 FROM recommendation_revisions child "
            "                  WHERE child.supersedes_recommendation_revision_id = r.id) "
            "ORDER BY r.as_of_date DESC, r.id DESC",
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        raise
    heads = []
    refinement_selected = False
    for row in rows:
        decision = str(row["decision"]) if row["decision"] is not None else None
        exact_weekly_head = False
        if (
            not refinement_selected
            and str(row["domain"]) == "training"
            and str(row["policy_id"]) == wtr.POLICY_ID
            and str(row["policy_version"]) == wtr.POLICY_VERSION
            and str(row["as_of_date"]) < as_of.isoformat()
        ):
            try:
                row_anchor = wtr.monday_anchor(date.fromisoformat(str(row["as_of_date"])))
                _, topology_head = _read_weekly_review_correction_head(
                    conn, wtr.request_key(row_anchor)
                )
                exact_weekly_head = (
                    topology_head is not None and int(topology_head["id"]) == int(row["id"])
                )
            except (TypeError, ValueError, OverflowError):
                exact_weekly_head = False
        is_refinement_cycle = (
            not refinement_selected
            and exact_weekly_head
        )
        if is_refinement_cycle:
            refinement_selected = True
        heads.append({
            "revision_id": int(row["id"]),
            "as_of_date": str(row["as_of_date"]),
            "policy_version": str(row["policy_version"]),
            "policy_id": str(row["policy_id"]),
            "decision": decision,
            "decided": decision in {"accept", "modify", "reject", "keep"},
            "is_refinement_cycle": is_refinement_cycle,
            "evaluation": (
                _execution_evaluation_for_head(conn, int(row["id"]), as_of=as_of)
                if is_refinement_cycle else None
            ),
        })
    return heads


def _find_current_training_recommendation_heads(conn, *, as_of: date) -> list[dict]:
    """Return only the exact latest weekly-policy predecessor for refinement."""
    return [
        head for head in _find_current_training_lane_heads(conn, as_of=as_of)
        if head.get("is_refinement_cycle") is True
    ]


def _build_weekly_rec_compute_result(conn, anchor: date) -> dict:
    """Compute the recommendation result from current DB state (no writes)."""
    windows = coaching_eligibility.build_windows(anchor)
    baseline_start = windows["baseline"]["start"]
    baseline_end = windows["baseline"]["end"]
    recent_start, recent_end = wtr.recent_week_window(anchor)
    prior_start, prior_end = wtr.prior_week_window(anchor)

    inputs = _read_weekly_recommendation_inputs(
        conn,
        baseline_start=baseline_start,
        baseline_end=baseline_end,
        as_of=anchor.isoformat(),
        recent_start=recent_start.isoformat(),
        recent_end=recent_end.isoformat(),
        prior_start=prior_start.isoformat(),
        prior_end=prior_end.isoformat(),
    )

    eligibility = coaching_eligibility.build_weekly_eligibility(
        as_of=anchor,
        profile=inputs["profile"],
        exact_readiness=inputs["exact_readiness"],
        training_dates=inputs["training_dates"],
        nutrition_dates=inputs["nutrition_dates"],
        readiness_values=inputs["readiness_values"],
        weight_dates=inputs["weight_dates"],
    )

    latest_prior = _find_latest_prior_training_recommendation(conn, anchor)
    any_undecided = _find_any_undecided_training_recommendation(conn)
    active_heads = _find_current_training_lane_heads(conn, as_of=anchor)
    refinement_heads = [
        head for head in active_heads if head.get("is_refinement_cycle") is True
    ]
    prior_evaluation = next(
        (
            head.get("evaluation") for head in refinement_heads
            if head.get("is_refinement_cycle") is True
            and head.get("policy_version") == wtr.POLICY_VERSION
            and head.get("decision") != "reject"
            and isinstance(head.get("evaluation"), dict)
        ),
        None,
    )

    return wtr.build_training_recommendation(
        anchor=anchor,
        eligibility=eligibility,
        profile=inputs["profile"],
        readiness_pain_in_recent_week=inputs["readiness_pain_in_recent_week"],
        training_dates_baseline=inputs["training_dates_baseline"],
        soreness_recent=inputs["soreness_recent"],
        soreness_prior=inputs["soreness_prior"],
        soreness_recent_n=inputs["soreness_recent_n"],
        soreness_prior_n=inputs["soreness_prior_n"],
        energy_recent=inputs["energy_recent"],
        energy_prior=inputs["energy_prior"],
        energy_recent_n=inputs["energy_recent_n"],
        energy_prior_n=inputs["energy_prior_n"],
        recent_intents=inputs["recent_intents"],
        latest_training_recommendation=latest_prior,
        has_undecided_training_recommendation=any_undecided,
        active_training_recommendations=active_heads,
        prior_evaluation=prior_evaluation,
    )


def _stored_recommendation_response(conn, row, anchor: date) -> dict:
    """Build the 'stored' state response from a recommendation_revisions row."""
    revision_id = int(row["id"])
    rec_row, superseded_by, decision_row, head_id = _recommendation_parts(conn, revision_id)
    view = recommendation_outcomes.build_recommendation_view(
        rec_row,
        superseded_by_recommendation_revision_id=superseded_by,
        decision_row=decision_row,
        concurrency_head_decision_revision_id=head_id,
    )
    prior_evaluation = next(
        (
            head.get("evaluation")
            for head in _find_current_training_recommendation_heads(conn, as_of=anchor)
            if head.get("is_refinement_cycle") is True
            and head.get("policy_version") == wtr.POLICY_VERSION
            and head.get("decision") != "reject"
            and isinstance(head.get("evaluation"), dict)
        ),
        None,
    )
    stored_view = view.get("recommendation") or {}
    code = ((stored_view.get("recommendation") or {}).get("code"))
    if code == "training_hold_evaluated_threshold":
        action, reason = "hold", "prior_action_met"
    elif code == "training_hold_review_feasibility":
        action, reason = "review_feasibility", "prior_action_not_met_or_not_tested"
    else:
        action, reason = "none", "no_prior_evaluation"
    return {
        "state": "stored",
        "anchor": anchor.isoformat(),
        "request_key": row["request_id"],
        "policy_id": str(row["policy_id"]),
        "policy_version": str(row["policy_version"]),
        "prior_evaluation": prior_evaluation,
        "refinement_policy": {
            "id": wtr.REFINEMENT_POLICY_ID,
            "version": wtr.REFINEMENT_POLICY_VERSION,
            "action": action,
            "reason_code": reason,
        },
        "abstention_reasons": None,
        "recommendation_revision_id": revision_id,
        **view,
    }


def _weekly_recommendation_abstention_error(computed: dict, anchor: date, rkey: str) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={
            "state": "abstained",
            "anchor": anchor.isoformat(),
            "request_key": rkey,
            "policy_id": wtr.POLICY_ID,
            "policy_version": wtr.POLICY_VERSION,
            "generation_gate_policy": computed["generation_gate_policy"],
            "abstention_reasons": computed["abstention_reasons"],
        },
        headers={"Cache-Control": "no-store, private"},
    )


@app.get("/api/coaching/weekly-recommendation")
def get_weekly_training_recommendation(
    response: Response,
    user: Annotated[dict, Depends(require_user_read_only)],
    rec_date: date | None = Query(default=None, alias="date"),
) -> dict:
    """Return the weekly training recommendation state for one date.

    Strictly read-only: no init_db(), no writes, missing-table-safe.
    States: stored (a frozen row exists), available (eligible, no row yet),
    or abstained (safety/eligibility gates prevent a recommendation).
    """
    as_of = rec_date or server_today()
    if as_of > server_today():
        raise HTTPException(
            status_code=400,
            detail="Date cannot be in the future.",
            headers={"Cache-Control": "no-store, private"},
        )
    anchor = wtr.monday_anchor(as_of)

    with closing(connect_read_only()) as conn, conn:
        conn.execute("BEGIN")
        try:
            result = _weekly_recommendation_read_model(conn, anchor)
        finally:
            conn.rollback()

    response.headers["Cache-Control"] = "no-store, private"
    return result


def _weekly_recommendation_read_model(conn, anchor: date) -> dict:
    """The current weekly-recommendation state for one anchor week, read-only.

    Shared verbatim by the weekly-recommendation GET and the weekly review, so
    the review can never show a second, differently-derived proposal. Nothing
    here generates or stores a recommendation: an eligible-but-unsaved week
    reports ``available`` and stays unsaved until an explicit POST.
    """
    rkey = wtr.request_key(anchor)
    stored_row = _find_stored_weekly_recommendation(conn, rkey)
    if stored_row is not None:
        _, head = _read_weekly_review_correction_head(conn, rkey)
        if (
            head is not None
            and recommendation_outcomes.row_to_recommendation(head) is not None
        ):
            return _stored_recommendation_response(conn, head, anchor)
        return {
            "state": "abstained",
            "anchor": anchor.isoformat(),
            "request_key": rkey,
            "policy_id": wtr.POLICY_ID,
            "policy_version": wtr.POLICY_VERSION,
            "abstention_reasons": ["stored_recommendation_chain_unreadable"],
            "recommendation_revision_id": None,
            "recommendation": None,
            "decision": None,
            "concurrency_head_decision_revision_id": None,
            "superseded_by_recommendation_revision_id": None,
            "provenance": {"summary": recommendation_outcomes.PROVENANCE},
        }
    computed = _build_weekly_rec_compute_result(conn, anchor)
    return {
        "anchor": anchor.isoformat(),
        "request_key": rkey,
        "policy_id": wtr.POLICY_ID,
        "policy_version": wtr.POLICY_VERSION,
        "recommendation_revision_id": None,
        "recommendation": None,
        "decision": None,
        "concurrency_head_decision_revision_id": None,
        "superseded_by_recommendation_revision_id": None,
        "provenance": {"summary": recommendation_outcomes.PROVENANCE},
        **computed,
    }


def _read_canonical_nutrition_days(conn, start: str, end: str) -> list[dict]:
    """Canonical per-day nutrition inside one window, diary entries first.

    Numeric columns remain compatibility subtotals. The sidecar travels with each
    candidate day so evidence readers can decline arithmetic for incomplete or
    legacy-unverified nutrients while preserving the existing source precedence.
    Missing-table-safe in each branch: a pre-slice database observes nothing.
    """
    from . import nutrition_knowledge as nutrient_truth

    rows: list[dict] = []
    try:
        entry_rows = [dict(row) for row in conn.execute(
            "SELECT id,date,calories,protein_g,carbs_g,fat_g,fiber_g,sugar_g,"
            "saturated_fat_g,sodium_mg FROM nutrition_entries "
            "WHERE date BETWEEN ? AND ? ORDER BY date,id",
            (start, end),
        ).fetchall()]
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc).lower():
            raise
        entry_rows = []
    by_date: dict[str, list[dict]] = {}
    for row in entry_rows:
        by_date.setdefault(row["date"], []).append(row)
    for day, entries in by_date.items():
        knowledge = nutrient_truth.round_like_diary(nutrient_truth.aggregate(
            nutrient_truth.load(conn, "entry", item["id"], recorded_values=item)
            for item in entries
        ))
        rows.append({
            "date": day, "source": "entries",
            **nutrition_entry_totals(entries), "nutrient_knowledge": knowledge,
        })

    try:
        summaries = [dict(row) for row in conn.execute(
            "SELECT * FROM nutrition_days WHERE date BETWEEN ? AND ?",
            (start, end),
        ).fetchall()]
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc).lower():
            raise
        summaries = []
    for item in summaries:
        item["source"] = "summary"
        item["nutrient_knowledge"] = nutrient_truth.load(
            conn, "day_summary", item["date"], recorded_values=item
        )
        rows.append(item)
    return rows


def _read_body_weight_observations(conn, start: str, end: str) -> list[dict]:
    """Every stored weigh-in inside one window; the summarizer picks per date."""
    try:
        rows = conn.execute(
            "SELECT id, date, weight_kg FROM body_metrics WHERE date BETWEEN ? AND ? "
            "ORDER BY date, id",
            (start, end),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        raise
    return [
        {"id": row["id"], "date": row["date"], "weight_kg": row["weight_kg"]}
        for row in rows
    ]


def _read_readiness_checkins(conn, start: str, end: str) -> list[dict]:
    """The current revision of each readiness check-in inside one window."""
    try:
        heads = conn.execute(
            "SELECT date, MAX(id) AS max_id FROM readiness_checkin_revisions "
            "WHERE date BETWEEN ? AND ? GROUP BY date",
            (start, end),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        raise
    checkins: list[dict] = []
    for head in heads:
        detail = conn.execute(
            f"SELECT {READINESS_COLUMNS} FROM readiness_checkin_revisions WHERE id = ?",
            (head["max_id"],),
        ).fetchone()
        view = readiness.row_to_readiness(detail) if detail is not None else None
        if view is not None:
            # The ordinary read model normalizes malformed fields to unknown;
            # disclosure must not pretend that raw malformed evidence was absent.
            raw = dict(detail)
            view["source_conflict"] = view["source"] is None or any(
                raw[field] is not None and view[field] is None
                for field in (*readiness.SCALE_FIELDS, "pain_status", "available_time_minutes", "intent")
            )
            checkins.append(view)
    return checkins


def _summarize_review_week(conn, window: dict) -> dict:
    """One reviewed week of canonical facts, each metric summarized on its own."""
    start, end = window["start"], window["end"]
    nutrition_days = _read_canonical_nutrition_days(conn, start, end)
    readiness_days = _read_readiness_checkins(conn, start, end)
    goals_row = conn.execute("SELECT value FROM app_settings WHERE key = 'goals'").fetchone()
    try:
        saved_goals = json.loads(goals_row["value"]) if goals_row else {}
    except (ValueError, TypeError):
        saved_goals = {}
    return {
        "workouts": weekly_review.summarize_workouts(
            _read_completed_workout_sessions(conn, start, end), window=window
        ),
        # Additive (S17): a week reviewed before cardio existed simply has no
        # sessions here, and every client that predates this key ignores it.
        "cardio": weekly_review.summarize_cardio(
            cardio.sessions_between(conn, start, end), window=window
        ),
        # Additive (S19): the owner's own daily checklist. A week reviewed
        # before the checklist existed has no items and no ticks, which reads
        # as "no items on the list", never as a week of missed habits.
        "checklist": weekly_review.summarize_checklist(
            checklist.all_items(conn), checklist.completions_between(conn, start, end),
            window=window,
        ),
        # Additive (S18): a week reviewed before sleep existed simply has no
        # nights here, and every client that predates this key ignores it.
        "sleep": weekly_review.summarize_sleep(
            sleep_log.nights_between(conn, start, end), window=window
        ),
        "nutrition": weekly_review.summarize_nutrition(
            nutrition_days, window=window
        ) | {"sources": weekly_review.nutrition_source_rows(nutrition_days, window=window),
             "cut_goals": weekly_review.summarize_cut_goals(
                 nutrition_days, window=window, goals=saved_goals)},
        "body_weight": weekly_review.summarize_body_weight(
            _read_body_weight_observations(conn, start, end), window=window
        ),
        "readiness": weekly_review.summarize_readiness(
            readiness_days, window=window
        ) | {
            "sources": weekly_review.readiness_source_rows(readiness_days, window=window),
            "recovery_signals": weekly_review.observe_recovery_week(readiness_days, window=window),
        },
    }


def _read_weekly_review_correction_head(conn, request_key: str):
    """The current correction head of one week's weekly-policy proposal.

    The root row is addressed by the policy's own deterministic request key, so
    a generic proposal, another week's proposal, or an unrelated history row can
    never be presented as this week's loop. From that root the append-only
    correction chain is walked to its current head, because a superseded
    revision is immutable history rather than the live proposal.
    """
    try:
        root = conn.execute(
            f"SELECT {RECOMMENDATION_COLUMNS} FROM recommendation_revisions "
            "WHERE request_id = ? AND policy_id = ? "
            "AND domain = 'training' "
            "AND supersedes_recommendation_revision_id IS NULL",
            (request_key, wtr.POLICY_ID),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return None, None
        raise
    if root is None:
        return None, None
    head = root
    seen = {int(root["id"])}
    # Bounded, fail-closed walk: malformed legacy data must not produce an
    # arbitrary branch member or a truncated non-head.
    for _ in range(recommendation_outcomes.MAX_CODE_LIST_ITEMS):
        successors = conn.execute(
            f"SELECT {RECOMMENDATION_COLUMNS} FROM recommendation_revisions "
            "WHERE supersedes_recommendation_revision_id = ? ORDER BY id LIMIT 2",
            (head["id"],),
        ).fetchall()
        if not successors:
            return root, head
        if len(successors) != 1:
            return root, None
        successor = successors[0]
        successor_id = int(successor["id"])
        if (
            successor_id in seen
            or successor["policy_id"] != root["policy_id"]
            or successor["as_of_date"] != root["as_of_date"]
            or successor["domain"] != root["domain"]
        ):
            return root, None
        seen.add(successor_id)
        head = successor
    return root, None


def _read_review_prior_cycle(conn, window: dict, *, as_of: date) -> dict:
    """Reconnect the one recommendation → decision → answer loop for this week."""
    root, head = _read_weekly_review_correction_head(
        conn, weekly_review.review_request_key(window)
    )
    view = recommendation_outcomes.row_to_recommendation(head)

    decision_row = None
    followthrough_row = None
    current_observed = None
    if view is not None:
        revision_id = view["revision_id"]
        try:
            decision_row = conn.execute(
                f"SELECT {RECOMMENDATION_DECISION_COLUMNS} "
                "FROM recommendation_decision_revisions "
                "WHERE recommendation_revision_id = ? ORDER BY id DESC LIMIT 1",
                (revision_id,),
            ).fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower():
                raise
        followthrough_row = _read_followthrough_head(conn, revision_id)
        try:
            current_observed = recommendation_followthrough.build_observed_followthrough(
                as_of=view["as_of_date"],
                today=as_of,
                sessions=_read_completed_workout_sessions(
                    conn, window["start"], window["end"]
                ),
                target_sessions_per_week=(
                    recommendation_followthrough.target_from_evidence(view.get("evidence"))
                ),
            )
        except (TypeError, ValueError, OverflowError):
            current_observed = None

    cycle = weekly_review.build_prior_cycle(
        review_window=window,
        recommendation=view,
        found_recommendation_row=head is not None,
        decision=recommendation_outcomes.row_to_decision(decision_row),
        has_decision_row=decision_row is not None,
        followthrough=recommendation_followthrough.row_to_followthrough(followthrough_row),
        has_followthrough_row=followthrough_row is not None,
        current_observed=current_observed,
    )
    cycle["root_revision_id"] = int(root["id"]) if root is not None else None
    return cycle


def _read_review_current_proposal(
    conn, *, as_of: date, prior_cycle: dict, current_profile: dict | None,
    current_readiness: dict | None,
) -> dict:
    """The current stored proposal, read through the existing weekly read model."""
    state = _weekly_recommendation_read_model(conn, wtr.monday_anchor(as_of))
    stored = state.get("state") == "stored"
    head = None
    if stored:
        _, head = _read_weekly_review_correction_head(
            conn, wtr.request_key(wtr.monday_anchor(as_of))
        )
    view = recommendation_outcomes.row_to_recommendation(head) if head is not None else None
    content = (view or {}).get("recommendation") or {}
    # Only a target the *prior* loop actually bound to an actionable decision can
    # anchor a comparison; an unresolved proposal's number is not a prior target.
    prior_target = (
        prior_cycle.get("target_sessions_per_week")
        if prior_cycle.get("decision") else None
    )
    return weekly_review.build_current_proposal(
        proposal_state=state.get("state"),
        anchor=state.get("anchor"),
        recommendation_revision_id=(
            int(head["id"]) if head is not None
            else state.get("recommendation_revision_id")
        ),
        recommendation_code=content.get("code"),
        target_sessions_per_week=(
            recommendation_followthrough.target_from_evidence((view or {}).get("evidence"))
            if stored else None
        ),
        abstention_reasons=state.get("abstention_reasons"),
        prior_target_sessions_per_week=prior_target,
        proposal_readable=(
            isinstance(view, dict) and isinstance(view.get("recommendation"), dict)
        ),
        current_nutrition_safety_status=(
            current_profile.get("nutrition_safety_status") if current_profile else None
        ),
        current_profile_pain_status=(
            current_profile.get("pain_injury_status") if current_profile else None
        ),
        current_readiness_pain_status=(
            current_readiness.get("pain_status") if current_readiness else None
        ),
    )


def _historical_review_nutrition_safety_status(conn, windows: dict) -> str:
    """Concern if it was in effect at any point in either reviewed week."""
    saw_no_concern = False
    try:
        for name in ("comparison_week", "current_week"):
            window = windows[name]
            candidates = []
            start_row = read_coaching_profile_row(conn, window["start"])
            if start_row is not None:
                candidates.append(start_row)
            candidates.extend(
                conn.execute(
                    f"SELECT {COACHING_PROFILE_COLUMNS} FROM coaching_profile_revisions "
                    "WHERE effective_date > ? AND effective_date <= ? "
                    "ORDER BY effective_date, id",
                    (window["start"], window["end"]),
                ).fetchall()
            )
            for row in candidates:
                profile = coaching_profile.row_to_profile(row)
                status = profile.get("nutrition_safety_status") if profile else None
                if status == "concern":
                    return "concern"
                if status == "no_concern":
                    saw_no_concern = True
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc).lower():
            raise
    return "no_concern" if saw_no_concern else "unknown"


def _weekly_review_payload(conn, *, windows: dict, as_of: date) -> dict:
    """Assemble the whole review from one coherent read of one connection."""
    weeks = {
        name: _summarize_review_week(conn, windows[name])
        for name in ("current_week", "comparison_week")
    }
    prior_cycle = _read_review_prior_cycle(conn, windows["current_week"], as_of=as_of)
    profile = coaching_profile_as_of(conn, as_of.isoformat())
    current_readiness_row = read_readiness_row(conn, as_of.isoformat(), exact=True)
    current_readiness = (
        readiness.row_to_readiness(current_readiness_row)
        if current_readiness_row is not None else None
    )
    safety = weekly_review.build_safety(
        [weeks[name]["readiness"] for name in ("current_week", "comparison_week")],
        nutrition_safety_status=_historical_review_nutrition_safety_status(conn, windows),
    )
    review_set_rows = _read_review_workout_sets(
        conn,
        (date.fromisoformat(windows["current_week"]["start"]) - timedelta(days=14)).isoformat(),
        windows["current_week"]["end"],
    )
    # Chart context only: the same body_metrics rows the week already reads,
    # over a longer window, so the reviewed week can be seen against what
    # came before it. Still one read-only statement on an existing table.
    # S53: the same rows give each reviewed week's weigh-in days for the
    # week-average weight change (the eight weeks cover both reviewed weeks).
    weight_rows = _read_body_weight_observations(
        conn,
        (date.fromisoformat(windows["current_week"]["end"])
         - timedelta(days=weekly_review.WEIGHT_CHART_WEEKS * 7 - 1)).isoformat(),
        windows["current_week"]["end"],
    )
    review = weekly_review.build_weekly_review(
        as_of=as_of,
        windows=windows,
        weeks=weeks,
        safety=safety,
        prior_cycle=prior_cycle,
        # The goal in effect on the reviewed date, not today's edit of it, and
        # never a default: no saved profile stays an unanswered goal.
        weight_direction=(profile or {}).get("weight_direction") or "unknown",
        key_lifts=weekly_review.summarize_key_lifts(
            review_set_rows, window=windows["current_week"],
            # Additive (S25 / backlog B8): the same exercises' whole logged
            # history *before* this week, so "new best" can only be printed
            # when the week actually beat all of it.
            prior_bests=prior_exercise_bests(
                conn,
                [(row.get("exercise") or "").strip().lower() for row in review_set_rows],
                before_date=windows["current_week"]["start"],
            ),
        ),
        weight_series=weekly_review.summarize_weight_series(
            weight_rows, end=windows["current_week"]["end"],
        ),
        week_weigh_ins={
            name: weekly_review.weigh_in_days(weight_rows, window=windows[name])
            for name in ("current_week", "comparison_week")
        },
        # The owner's own weekly target and destination, from the same profile
        # revision in effect on the reviewed date. Unset stays unset.
        target_rate_kg_per_week=(profile or {}).get("target_rate_kg_per_week"),
        goal_weight_kg=(profile or {}).get("goal_weight_kg"),
        current_proposal=_read_review_current_proposal(
            conn, as_of=as_of, prior_cycle=prior_cycle, current_profile=profile,
            current_readiness=current_readiness,
        ),
    )
    # The one weekly suggestion, decided deterministically from the card's own
    # published numbers, plus whatever the owner already decided — about this
    # week (which closes it) and about the week before (which is restated, with
    # this week's observed pace beside it and no causal claim either way).
    cut = review["cut_review"]
    week_start = windows["current_week"]["start"]
    decided = read_coaching_suggestion_decision(conn, week_start)
    previous = read_coaching_suggestion_decision(conn, windows["comparison_week"]["start"])
    last_decision = coaching_suggestion.describe_last_decision(
        _suggestion_decision_view(previous),
        pace_kg_per_week=cut.get("change_kg_per_week"),
    )
    # The optional note (S13 step 2) is never generated here: this is a
    # read-only GET, and a provider call on it would make the card wait for the
    # network. All this path does is attach a note the server already generated,
    # validated and stored, and only while it still matches the week's numbers.
    note_config = _coaching_note_config()
    note_provider = ("anthropic" if note_config.enabled
                     else coaching_suggestion.DEFAULT_NOTE_PROVIDER)

    def build(cached_note=None):
        return coaching_suggestion.build_suggestion(
            week=review["weeks"]["current_week"], cut_review=cut, safety=review["safety"],
            decision=_suggestion_decision_view(decided),
            note_provider=note_provider, cached_note=cached_note,
        )

    suggestion = build()
    if suggestion is not None and note_config.enabled:
        cached = coaching_note_ledger.cached_note(
            conn, week_start,
            input_fingerprint=coaching_note.input_fingerprint(
                coaching_note.note_input(suggestion=suggestion,
                                         last_decision=last_decision)),
        )
        if cached:
            suggestion = build(cached)
    review["cut_review"] = cut | {
        "suggestion": suggestion,
        "last_decision": last_decision,
    }
    review["coaching_note"] = _coaching_note_view(
        conn, config=note_config, week_start=week_start, suggestion=suggestion,
    )
    # Additive (S47): estimated maintenance calories, context only. It is built
    # after the suggestion on purpose and never passed to it, so it cannot move
    # a target or the weekly step. Same two read-only statements the weeks use,
    # over the 28 days ending on the reviewed Sunday.
    estimate_end = windows["current_week"]["end"]
    estimate_start = maintenance_estimate.days_before(
        date.fromisoformat(estimate_end), maintenance_estimate.LOOKBACK_DAYS - 1).isoformat()
    review["maintenance_estimate"] = maintenance_estimate.estimate_maintenance(
        _read_canonical_nutrition_days(conn, estimate_start, estimate_end),
        _read_body_weight_observations(conn, estimate_start, estimate_end),
        end=estimate_end,
    )
    return review


def _read_current_split_sessions(conn, window: dict) -> list[dict]:
    rows = conn.execute(
        "SELECT w.id AS workout_id, w.date, s.exercise, s.set_index, s.reps, s.weight_kg "
        "FROM workouts w JOIN workout_sets s ON s.workout_id = w.id "
        "ORDER BY w.date, w.id, s.id"
    ).fetchall()
    sessions: dict[int, dict] = {}
    for row in rows:
        raw_date = row["date"]
        try:
            parsed_date = date.fromisoformat(raw_date)
        except (TypeError, ValueError):
            raise ValueError("malformed canonical workout date") from None
        if parsed_date.isoformat() != raw_date:
            raise ValueError("malformed canonical workout date")
        if not window["start"] <= raw_date <= window["end"]:
            continue
        if (
            not isinstance(row["exercise"], str)
            or not 1 <= len(row["exercise"]) <= 80
        ):
            raise ValueError("malformed canonical exercise")
        set_index = row["set_index"]
        if isinstance(set_index, bool) or not isinstance(set_index, int) or set_index < 1:
            raise ValueError("malformed canonical set index")
        reps = row["reps"]
        if isinstance(reps, bool) or not isinstance(reps, int) or reps < 0:
            raise ValueError("malformed canonical repetitions")
        weight_kg = row["weight_kg"]
        if weight_kg is not None and (
            isinstance(weight_kg, bool)
            or not isinstance(weight_kg, (int, float))
            or not math.isfinite(float(weight_kg))
            or weight_kg < 0
        ):
            raise ValueError("malformed canonical load")
        session = sessions.setdefault(
            int(row["workout_id"]),
            {"id": int(row["workout_id"]), "date": raw_date, "sets": []},
        )
        session["sets"].append({
            "exercise": row["exercise"], "reps": row["reps"],
            "weight_kg": row["weight_kg"],
        })
    return list(sessions.values())


def _read_current_split_safety(conn, as_of: date) -> dict:
    reason_codes = []
    try:
        profile = coaching_profile_as_of(conn, as_of.isoformat())
    except sqlite3.OperationalError as exc:
        if not _is_missing_current_split_storage(exc):
            raise
        profile = None
        reason_codes.append("safety_storage_unavailable")
    if not profile or profile.get("pain_injury_status") not in {"none", "present"}:
        if "safety_storage_unavailable" not in reason_codes:
            reason_codes.append("current_profile_safety_unknown")
    elif profile.get("pain_injury_status") == "present":
        reason_codes.append("current_profile_pain_reported")
    try:
        readiness_row = conn.execute(
            f"SELECT {READINESS_COLUMNS} FROM readiness_checkin_revisions "
            "WHERE date = ? ORDER BY date DESC, id DESC LIMIT 1",
            (as_of.isoformat(),),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if not _is_missing_current_split_storage(exc):
            raise
        readiness_row = None
        if "safety_storage_unavailable" not in reason_codes:
            reason_codes.append("safety_storage_unavailable")
    raw_readiness_pain = readiness_row["pain_status"] if readiness_row else None
    if raw_readiness_pain is not None and raw_readiness_pain not in {"none", "present"}:
        current_readiness = None
        if "safety_storage_malformed" not in reason_codes:
            reason_codes.append("safety_storage_malformed")
    else:
        current_readiness = readiness.row_to_readiness(readiness_row) if readiness_row else None
    if current_readiness and current_readiness.get("pain_status") == "present":
        reason_codes.append("exact_date_readiness_pain_reported")
    pain_reported = any(code.endswith("pain_reported") for code in reason_codes)
    safety_unknown = any(
        code in {
            "current_profile_safety_unknown",
            "safety_storage_unavailable",
            "safety_storage_malformed",
        }
        for code in reason_codes
    )
    return {
        "state": "paused" if pain_reported else ("unknown" if safety_unknown else "clear"),
        "reason_codes": reason_codes,
    }


def _is_missing_current_split_storage(exc: sqlite3.OperationalError) -> bool:
    message = str(exc).lower()
    return "no such table" in message or "no such column" in message


@app.get("/api/coaching/current-split-audit")
def get_current_split_audit(
    request: Request,
    response: Response,
    user: Annotated[dict, Depends(require_user_read_only)],
    local_date: str | None = Query(default=None, alias="date"),
) -> dict:
    """Describe current saved templates against three complete weeks; never write."""
    query_items = request.query_params.multi_items()
    if len(query_items) != 1 or query_items[0][0] != "date":
        raise HTTPException(
            status_code=422,
            detail="exactly one date query is required",
            headers={"Cache-Control": "no-store, private"},
        )
    try:
        as_of = current_split_audit.resolve_date(
            local_date, server_today=current_split_audit.server_utc_today()
        )
        window = current_split_audit.evidence_window(as_of)
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(
            status_code=422,
            detail="date must be the current browser-local ISO date",
            headers={"Cache-Control": "no-store, private"},
        ) from None
    response.headers["Cache-Control"] = "no-store, private"
    with closing(connect_read_only()) as conn, conn:
        conn.execute("PRAGMA query_only = ON")
        conn.execute("BEGIN")
        try:
            try:
                setting = conn.execute(
                    "SELECT value FROM app_settings WHERE key = 'workout_templates'"
                ).fetchone()
                snapshot = current_split_audit.parse_template_snapshot(setting)
            except sqlite3.OperationalError as exc:
                if not _is_missing_current_split_storage(exc):
                    raise
                snapshot = current_split_audit.unavailable_template_snapshot()
            storage_unavailable = False
            try:
                sessions = _read_current_split_sessions(conn, window)
            except (sqlite3.OperationalError, TypeError, ValueError) as exc:
                if isinstance(exc, sqlite3.OperationalError) and not _is_missing_current_split_storage(exc):
                    raise
                sessions, storage_unavailable = [], True
            try:
                safety = _read_current_split_safety(conn, as_of)
            except sqlite3.OperationalError as exc:
                if not _is_missing_current_split_storage(exc):
                    raise
                safety = {"state": "unknown", "reason_codes": ["safety_storage_unavailable"]}
            result = current_split_audit.build_audit(
                as_of=as_of, template_snapshot=snapshot, sessions=sessions, safety=safety,
            )
            if storage_unavailable:
                result["state"] = "unavailable"
                result["unknowns"].append("observed_training_storage_unavailable")
            return result
        finally:
            conn.rollback()


def _strict_proposal_profile(row) -> dict | None:
    if row is None:
        return None
    raw = dict(row)
    if isinstance(raw.get("id"), bool) or not isinstance(raw.get("id"), int) or raw["id"] < 1:
        raise ValueError("malformed profile revision id")
    request_id = raw.get("request_id")
    if not isinstance(request_id, str) or re.fullmatch(coaching_profile.REQUEST_ID_PATTERN, request_id) is None:
        raise ValueError("malformed profile request id")
    raw_effective_date = raw.get("effective_date")
    if not isinstance(raw_effective_date, str):
        raise ValueError("malformed profile effective date")
    try:
        effective_date = date.fromisoformat(raw_effective_date)
    except ValueError:
        raise ValueError("malformed profile effective date") from None
    if effective_date.isoformat() != raw_effective_date:
        raise ValueError("malformed profile effective date")
    if raw.get("primary_goal") is not None and raw["primary_goal"] not in coaching_profile.PRIMARY_GOALS:
        raise ValueError("malformed profile primary goal")
    if raw.get("timeline_kind") not in coaching_profile.TIMELINE_KINDS:
        raise ValueError("malformed profile timeline")
    target_date = raw.get("target_date")
    if target_date is not None:
        try:
            parsed_target = date.fromisoformat(target_date)
        except (TypeError, ValueError):
            raise ValueError("malformed profile target date") from None
        if parsed_target.isoformat() != target_date:
            raise ValueError("malformed profile target date")
    if raw.get("timeline_kind") == "target_date":
        if target_date is None:
            raise ValueError("malformed profile target date")
    elif target_date is not None:
        raise ValueError("malformed profile dangling target date")
    for column, allowed in (
        ("weight_direction", coaching_profile.WEIGHT_DIRECTIONS),
        ("pain_injury_status", coaching_profile.PAIN_INJURY_STATUSES),
        ("nutrition_safety_status", coaching_profile.NUTRITION_SAFETY_STATUSES),
        ("source", coaching_profile.PROFILE_SOURCES),
    ):
        if raw.get(column) not in allowed:
            raise ValueError(f"malformed profile {column}")
    profile = coaching_profile.row_to_profile(row)
    if profile is None:
        raise ValueError("malformed profile revision")
    for column, minimum, maximum in (
        ("training_age_months", 0, 1200),
        ("available_days_per_week", 0, 7),
        ("session_duration_minutes", 5, 600),
    ):
        value = raw.get(column)
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum
        ):
            raise ValueError(f"malformed profile {column}")
    for column in ("equipment_json", "exercise_preferences_json", "constraints_json"):
        value = raw.get(column)
        if value is None:
            continue
        if not isinstance(value, str):
            raise ValueError(f"malformed profile {column}")
        try:
            decoded = json.loads(value)
        except (TypeError, ValueError):
            raise ValueError(f"malformed profile {column}") from None
        if (
            not isinstance(decoded, list)
            or len(decoded) > coaching_profile.MAX_LIST_ITEMS
            or any(
                not isinstance(item, str)
                or not 1 <= len(item) <= coaching_profile.MAX_LIST_ITEM_LENGTH
                or not item.strip()
                for item in decoded
            )
        ):
            raise ValueError(f"malformed profile {column}")
    if raw.get("source") != "user":
        raise ValueError("malformed profile source")
    return profile


def _strict_proposal_template_snapshot(setting) -> dict:
    if setting is None:
        return current_split_audit.parse_template_snapshot(None)
    raw_value = setting["value"]
    if not isinstance(raw_value, str):
        raise ValueError("malformed current template JSON")
    try:
        raw = json.loads(raw_value)
    except (TypeError, ValueError):
        raise ValueError("malformed current template JSON") from None
    if not isinstance(raw, dict) or not isinstance(raw.get("templates"), list):
        raise ValueError("malformed current template JSON")
    for template in raw["templates"]:
        if not isinstance(template, dict) or not isinstance(template.get("exercises"), list):
            raise ValueError("malformed current template JSON")
        for exercise in template["exercises"]:
            if not isinstance(exercise, dict):
                raise ValueError("malformed current template JSON")
            sets = exercise.get("sets")
            if isinstance(sets, bool) or not isinstance(sets, int) or not 1 <= sets <= 12:
                raise ValueError("malformed current template set count")
    snapshot = current_split_audit.parse_template_snapshot(setting)
    if snapshot.get("status") == "invalid":
        raise ValueError("malformed current template JSON")
    return snapshot


def _read_proposal_sessions(conn, *, start: str, end: str) -> list[dict]:
    rows = conn.execute(
        "SELECT w.id AS workout_id, w.date, s.id AS set_id, s.exercise, s.set_index, "
        "s.reps, s.weight_kg FROM workouts w "
        "LEFT JOIN workout_sets s ON s.workout_id = w.id "
        "WHERE w.date >= ? AND w.date <= ? ORDER BY w.date, w.id, s.id",
        (start, end),
    ).fetchall()
    sessions: dict[int, dict] = {}
    for row in rows:
        raw_date = row["date"]
        try:
            parsed_date = date.fromisoformat(raw_date)
        except (TypeError, ValueError):
            raise ValueError("malformed canonical workout date") from None
        if parsed_date.isoformat() != raw_date:
            raise ValueError("malformed canonical workout date")
        workout_id = row["workout_id"]
        if isinstance(workout_id, bool) or not isinstance(workout_id, int) or workout_id < 1:
            raise ValueError("malformed canonical workout id")
        if row["set_id"] is None:
            continue
        if (
            not isinstance(row["exercise"], str)
            or not 1 <= len(row["exercise"]) <= 80
            or not row["exercise"].strip()
        ):
            raise ValueError("malformed canonical exercise")
        set_index = row["set_index"]
        if isinstance(set_index, bool) or not isinstance(set_index, int) or set_index < 1:
            raise ValueError("malformed canonical set index")
        reps = row["reps"]
        if isinstance(reps, bool) or not isinstance(reps, int) or reps < 0:
            raise ValueError("malformed canonical repetitions")
        weight_kg = row["weight_kg"]
        if weight_kg is not None and (
            isinstance(weight_kg, bool)
            or not isinstance(weight_kg, (int, float))
            or not math.isfinite(float(weight_kg))
            or weight_kg < 0
        ):
            raise ValueError("malformed canonical load")
        if weight_kg is not None and weight_kg > 0 and reps > 0:
            derived_e1rm = float(weight_kg) * (1 + reps / 30)
            if not math.isfinite(derived_e1rm):
                raise ValueError("overflowing derived workout evidence")
        session = sessions.setdefault(
            workout_id, {"id": workout_id, "date": raw_date, "sets": []}
        )
        session["sets"].append({
            "exercise": row["exercise"], "reps": reps, "weight_kg": weight_kg,
        })
    return list(sessions.values())


def _read_proposal_readiness(conn, *, start: str, end: str) -> list[dict]:
    rows = conn.execute(
        f"SELECT {READINESS_COLUMNS} FROM readiness_checkin_revisions "
        "WHERE date >= ? AND date <= ? ORDER BY date, id",
        (start, end),
    ).fetchall()
    latest: dict[str, dict] = {}
    for row in rows:
        raw = dict(row)
        revision_id = raw.get("id")
        if isinstance(revision_id, bool) or not isinstance(revision_id, int) or revision_id < 1:
            raise ValueError("malformed readiness revision id")
        raw_date = raw.get("date")
        try:
            parsed = date.fromisoformat(raw_date)
        except (TypeError, ValueError):
            raise ValueError("malformed readiness date") from None
        if parsed.isoformat() != raw_date:
            raise ValueError("malformed readiness date")
        for field in readiness.SCALE_FIELDS:
            value = raw.get(field)
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 5
            ):
                raise ValueError("malformed readiness scale")
        available_time = raw.get("available_time_minutes")
        if available_time is not None and (
            isinstance(available_time, bool)
            or not isinstance(available_time, int)
            or not 0 <= available_time <= 600
        ):
            raise ValueError("malformed readiness available time")
        if raw.get("pain_status") is not None and raw["pain_status"] not in readiness.PAIN_STATUSES:
            raise ValueError("malformed readiness pain status")
        if raw.get("intent") is not None and raw["intent"] not in readiness.INTENTS:
            raise ValueError("malformed readiness intent")
        if raw.get("source") not in readiness.SOURCES:
            raise ValueError("malformed readiness source")
        normalized = readiness.row_to_readiness(row)
        if normalized is None:
            raise ValueError("malformed readiness revision")
        latest[raw_date] = normalized
    return [latest[key] for key in sorted(latest)]


@app.get("/api/coaching/four-week-training-proposal")
def get_four_week_training_proposal(
    request: Request,
    response: Response,
    user: Annotated[dict, Depends(require_user_read_only)],
    local_date: str | None = Query(default=None, alias="date"),
) -> dict:
    """Return one bounded stabilization proposal from one write-protected snapshot."""
    query_items = request.query_params.multi_items()
    if len(query_items) != 1 or query_items[0][0] != "date":
        raise HTTPException(
            status_code=422, detail="exactly one date query is required",
            headers={"Cache-Control": "no-store, private"},
        )
    try:
        as_of = four_week_training_proposal.resolve_date(
            local_date, server_today=four_week_training_proposal.server_utc_today()
        )
        audit_window = current_split_audit.evidence_window(as_of)
        baseline = four_week_training_proposal.baseline_window(as_of)
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(
            status_code=422, detail="date must be the current browser-local ISO date",
            headers={"Cache-Control": "no-store, private"},
        ) from None
    response.headers["Cache-Control"] = "no-store, private"
    try:
        conn = connect_read_only()
    except sqlite3.DatabaseError:
        return four_week_training_proposal.unavailable_proposal(
            as_of=as_of, reason_codes=["storage_unavailable"]
        )
    try:
        conn.execute("BEGIN")
        try:
            try:
                profile_row = conn.execute(
                    f"SELECT {COACHING_PROFILE_COLUMNS} FROM coaching_profile_revisions "
                    "WHERE effective_date <= ? ORDER BY effective_date DESC, id DESC LIMIT 1",
                    (as_of.isoformat(),),
                ).fetchone()
                profile = _strict_proposal_profile(profile_row)
                setting = conn.execute(
                    "SELECT value FROM app_settings WHERE key='workout_templates'"
                ).fetchone()
                snapshot = _strict_proposal_template_snapshot(setting)
                evidence_start = min(audit_window["start"], baseline["start"])
                sessions = _read_proposal_sessions(
                    conn, start=evidence_start, end=baseline["end"]
                )
                readiness_values = _read_proposal_readiness(
                    conn, start=baseline["start"], end=as_of.isoformat()
                )
            except sqlite3.DatabaseError:
                return four_week_training_proposal.unavailable_proposal(
                    as_of=as_of, reason_codes=["storage_unavailable"]
                )
            except (TypeError, ValueError):
                return four_week_training_proposal.unavailable_proposal(
                    as_of=as_of, reason_codes=["storage_malformed"]
                )

            audit_sessions = [
                item for item in sessions
                if audit_window["start"] <= item["date"] <= audit_window["end"]
            ]
            exact = next(
                (item for item in readiness_values if item["date"] == as_of.isoformat()), None
            )
            recent_start = (as_of - timedelta(days=7)).isoformat()
            recent_end = (as_of - timedelta(days=1)).isoformat()
            recent = [
                item for item in readiness_values
                if recent_start <= item["date"] <= recent_end
            ]
            safety_reasons = []
            if profile and profile.get("pain_injury_status") == "present":
                safety_reasons.append("current_profile_pain_reported")
            if exact and exact.get("pain_status") == "present":
                safety_reasons.append("exact_date_readiness_pain_reported")
            safety = {
                "state": "paused" if safety_reasons else (
                    "unknown" if not profile or profile.get("pain_injury_status") != "none" else "clear"
                ),
                "reason_codes": safety_reasons or (
                    ["current_profile_safety_unknown"]
                    if not profile or profile.get("pain_injury_status") != "none" else []
                ),
            }
            split_audit = current_split_audit.build_audit(
                as_of=as_of, template_snapshot=snapshot,
                sessions=audit_sessions, safety=safety,
            )
            baseline_sessions = [
                item for item in sessions
                if baseline["start"] <= item["date"] <= baseline["end"]
            ]
            baseline_readiness = [
                item for item in readiness_values
                if baseline["start"] <= item["date"] <= baseline["end"]
                and any(item.get(field) is not None for field in readiness.READINESS_FIELDS)
            ]
            return four_week_training_proposal.build_proposal(
                as_of=as_of,
                profile=profile,
                training_dates=[item["date"] for item in baseline_sessions],
                readiness_dates=[item["date"] for item in baseline_readiness],
                exact_readiness_pain=bool(exact and exact.get("pain_status") == "present"),
                recent_readiness_pain=any(item.get("pain_status") == "present" for item in recent),
                split_audit=split_audit,
            )
        finally:
            conn.rollback()
    except sqlite3.DatabaseError:
        return four_week_training_proposal.unavailable_proposal(
            as_of=as_of, reason_codes=["storage_unavailable"]
        )
    finally:
        conn.close()


@app.get("/api/coaching/weekly-review")
def get_weekly_review(
    response: Response,
    user: Annotated[dict, Depends(require_user_read_only)],
    local_date: str | None = Query(default=None, alias="date"),
) -> dict:
    """Return the read-only weekly review for one browser-local date.

    Strictly read-only: no ``init_db()``, no schema creation, no recommendation
    generation, no evidence freezing, no row insertion — including on a database
    that predates this slice, where missing optional tables read as explicit
    gaps. Every read happens inside one transaction so the summaries, the prior
    loop and the current proposal describe the same moment.
    """
    try:
        as_of = weekly_review.resolve_review_date(local_date, server_today=server_today())
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(
            status_code=422,
            detail="date must be an ISO date (YYYY-MM-DD).",
            headers={"Cache-Control": "no-store, private"},
        ) from None

    response.headers["Cache-Control"] = "no-store, private"
    try:
        windows = weekly_review.week_windows(as_of)
    except (TypeError, ValueError, OverflowError):
        return weekly_review.unavailable_review(
            as_of=as_of.isoformat(), reason_code="window_unrepresentable"
        )

    with closing(connect_read_only()) as conn, conn:
        try:
            conn.execute("BEGIN")
            try:
                return _weekly_review_payload(conn, windows=windows, as_of=as_of)
            finally:
                # End the read transaction; there is nothing to commit.
                conn.rollback()
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower():
                raise
            # Fail closed rather than 500: an older database is a gap, not data.
            return weekly_review.unavailable_review(
                as_of=as_of.isoformat(), reason_code="storage_unavailable"
            )


# Registered at the tail with app.add_api_route, after the pinned route prefix:
# historical route order is an API contract, so a new endpoint is append-only.
def post_weekly_suggestion_decision(
    payload: WeeklySuggestionDecisionRequest,
    response: Response,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    """Record the owner's Approve / Not now on one week's coaching suggestion.

    The server recomputes the suggestion for the reviewed week from the same
    read the card was rendered from and refuses anything that does not match, so
    the client cannot choose a number or decide on a suggestion that no longer
    exists. Exactly one decision is stored per reviewed week.

    Approve on the one calorie branch writes the new target through the single
    goals path, in the same transaction as the audit row, so the change and the
    record of it cannot come apart. Every other decision writes the audit row
    alone and changes nothing.
    """
    response.headers["Cache-Control"] = "no-store, private"
    try:
        as_of = weekly_review.resolve_review_date(
            payload.date.isoformat(), server_today=server_today()
        )
        windows = weekly_review.windows_for_week(payload.week_start)
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(
            status_code=422,
            detail="week_start must be the Monday of a complete reviewed week.",
            headers={"Cache-Control": "no-store, private"},
        ) from None
    # The week the browser's own date resolves to must be the week being decided.
    # Deciding across a midnight, or about any other week, is refused rather
    # than silently recomputed against a different seven days.
    try:
        resolved = weekly_review.week_windows(as_of)
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(
            status_code=422, detail="date must be an ISO date (YYYY-MM-DD).",
            headers={"Cache-Control": "no-store, private"},
        ) from None
    if resolved["current_week"]["start"] != windows["current_week"]["start"]:
        raise HTTPException(
            status_code=409, detail=_SUGGESTION_STALE,
            headers={"Cache-Control": "no-store, private"},
        )

    week = windows["current_week"]
    with closing(connect()) as conn, conn:
        # Serialize compare-and-append: BEGIN IMMEDIATE takes the write
        # reservation before the idempotency key or the week is read, so two
        # requests cannot both see an undecided week and both append.
        conn.execute("BEGIN IMMEDIATE")

        prior = _find_suggestion_decision_by_key(conn, payload.request_id)
        if prior is not None:
            # An exact replay returns the stored decision and writes nothing;
            # any drift on the same key is a conflict, never a second write.
            if (prior["week_start"], prior["suggestion_id"], prior["decision"]) != (
                    week["start"], payload.suggestion_id, payload.decision):
                raise HTTPException(
                    status_code=409, detail=_SUGGESTION_KEY_CONFLICT,
                    headers={"Cache-Control": "no-store, private"},
                )
            return {"ok": True, "duplicate": True,
                    "decision": _suggestion_decision_view(prior),
                    "goals": read_goals_row(conn)}

        if read_coaching_suggestion_decision(conn, week["start"]) is not None:
            raise HTTPException(
                status_code=409, detail=_SUGGESTION_WEEK_DECIDED,
                headers={"Cache-Control": "no-store, private"},
            )

        review = _weekly_review_payload(conn, windows=windows, as_of=as_of)
        suggestion = (review.get("cut_review") or {}).get("suggestion")
        if not suggestion or not suggestion.get("open"):
            raise HTTPException(
                status_code=409, detail=_SUGGESTION_NOT_OFFERED,
                headers={"Cache-Control": "no-store, private"},
            )
        if suggestion["suggestion_id"] != payload.suggestion_id:
            raise HTTPException(
                status_code=409, detail=_SUGGESTION_STALE,
                headers={"Cache-Control": "no-store, private"},
            )

        # Only an approved calorie change writes a goal, and it writes exactly
        # the server's own bounded number.
        applies = (payload.decision == "approved"
                   and suggestion["kind"] == "calorie_change"
                   and isinstance(suggestion.get("to_calorie_target"), int))
        goals = read_goals_row(conn)
        values = {
            "request_id": payload.request_id,
            "week_start": week["start"],
            "week_end": week["end"],
            "suggestion_id": suggestion["suggestion_id"],
            "kind": suggestion["kind"],
            "decision": payload.decision,
            "from_calorie_target": suggestion["from_calorie_target"] if applies else None,
            "to_calorie_target": suggestion["to_calorie_target"] if applies else None,
            "applied": 1 if applies else 0,
            "policy_id": suggestion["policy_id"],
            "policy_version": suggestion["policy_version"],
            "evidence_json": json.dumps(
                suggestion["evidence"], sort_keys=True, separators=(",", ":")
            ),
            "source": "user",
            "content_schema_version": coaching_suggestion.CONTENT_SCHEMA_VERSION,
        }
        columns = list(values)
        try:
            cursor = conn.execute(
                f"INSERT INTO coaching_suggestion_decisions({', '.join(columns)}) "
                f"VALUES ({', '.join('?' for _ in columns)})",
                tuple(values[column] for column in columns),
            )
        except sqlite3.IntegrityError:
            # UNIQUE(week_start) or UNIQUE(request_id): a concurrent request
            # committed first. Roll back and report the committed winner rather
            # than writing a second decision for the same week.
            conn.rollback()
            raise HTTPException(
                status_code=409, detail=_SUGGESTION_WEEK_DECIDED,
                headers={"Cache-Control": "no-store, private"},
            ) from None

        if applies:
            # The audit row names from -> to, so this stays an ordinary,
            # revertible goal edit the owner can undo in Settings.
            goals = {**goals, "calorie_target": int(suggestion["to_calorie_target"])}
            store_goals_row(conn, goals)

        row = conn.execute(
            f"SELECT {COACHING_SUGGESTION_DECISION_COLUMNS} "
            "FROM coaching_suggestion_decisions WHERE id = ?",
            (int(cursor.lastrowid),),
        ).fetchone()
    return {"ok": True, "duplicate": False,
            "decision": _suggestion_decision_view(row), "goals": goals}


# Registered at the tail with app.add_api_route, after the pinned route prefix.
def post_weekly_note(
    payload: WeeklyNoteRequest,
    response: Response,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    """Generate at most one short note for one reviewed week, or return none.

    This endpoint exists so the review GET never waits for a provider. The card
    is already on screen when it is called, so a slow, failed or refused answer
    costs the owner nothing but the absence of one quiet line.

    Order is the whole contract:

    1. The gate is checked first, so a disabled note costs nothing and books
       nothing — not even a database read.
    2. The suggestion is recomputed from the same read the card was rendered
       from, and a mismatched week or id is refused. The numbers a provider sees
       are therefore always numbers this server just computed, never numbers a
       client sent.
    3. The reservation is committed *before* the request is dispatched, so the
       month's caps are enforced against money that might be spent.
    4. Everything from the dispatch onwards settles that one reservation and is
       never retried: a timeout, a refusal and an invented number all leave the
       week spent and noteless rather than asking again. The single exception is
       an answer refused for nothing but length, which earns the week one more
       reservation — bounded, counted against the same caps, and never a third.

    It returns 200 with ``note: null`` for every ordinary "no note today"
    outcome. A closed gate, a full month and a provider timeout are not client
    errors, and the card has nothing to show for any of them.
    """
    response.headers["Cache-Control"] = "no-store, private"
    config = _coaching_note_config()
    if not config.enabled:
        return {"ok": True, "note": None, "reason": config.reason}
    try:
        as_of = weekly_review.resolve_review_date(
            payload.date.isoformat(), server_today=server_today()
        )
        windows = weekly_review.week_windows(as_of)
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(
            status_code=422, detail="date must be an ISO date (YYYY-MM-DD).",
            headers={"Cache-Control": "no-store, private"},
        ) from None
    week = windows["current_week"]
    if week["start"] != payload.week_start.isoformat():
        raise HTTPException(
            status_code=409, detail=_SUGGESTION_STALE,
            headers={"Cache-Control": "no-store, private"},
        )

    with closing(connect()) as conn, conn:
        review = _weekly_review_payload(conn, windows=windows, as_of=as_of)
        cut = review.get("cut_review") or {}
        suggestion = cut.get("suggestion")
        if not suggestion:
            raise HTTPException(
                status_code=409, detail=_SUGGESTION_NOT_OFFERED,
                headers={"Cache-Control": "no-store, private"},
            )
        if suggestion["suggestion_id"] != payload.suggestion_id:
            raise HTTPException(
                status_code=409, detail=_SUGGESTION_STALE,
                headers={"Cache-Control": "no-store, private"},
            )
        block = coaching_note.note_input(
            suggestion=suggestion, last_decision=cut.get("last_decision")
        )
        fingerprint = coaching_note.input_fingerprint(block)
        if coaching_note_ledger.week_is_spent(conn, week["start"]):
            # This week has no attempt left. Hand back the stored note if it
            # still describes these numbers, and otherwise nothing at all. A
            # week refused only for length is not spent yet and falls through to
            # one more reservation below (app/coaching_note_ledger.py).
            stored = coaching_note_ledger.cached_note(
                conn, week["start"], input_fingerprint=fingerprint
            )
            return {"ok": True, "note": stored,
                    "reason": "cached" if stored else "already_generated"}
        try:
            coaching_note_ledger.reserve(
                conn, week_start=week["start"], week_end=week["end"],
                suggestion_id=suggestion["suggestion_id"], input_fingerprint=fingerprint,
                usage_month=coaching_note_ledger.utc_month(),
                cap_cents=int(config.monthly_cap_cents or 0), model=config.model,
            )
        except coaching_note_ledger.LedgerError as error:
            return {"ok": True, "note": None, "reason": error.code}
        except sqlite3.Error:
            # Never dispatch without a reservation whose commit succeeded.
            raise HTTPException(
                status_code=503, detail="Note storage is unavailable.",
                headers={"Cache-Control": "no-store, private"},
            ) from None

    def settle(status: str, outcome: str, note: str = "", result=None) -> None:
        with closing(connect()) as conn, conn:
            coaching_note_ledger.settle(
                conn, week_start=week["start"], status=status, outcome=outcome,
                note=note,
                input_tokens=getattr(result, "input_tokens", None),
                output_tokens=getattr(result, "output_tokens", None),
            )

    try:
        result = anthropic_note.generate(
            config=config, credential=os.environ.get(anthropic_note.ENV_API_KEY, ""),
            payload=block, transport=_note_transport(),
        )
    except openai_vision.VisionDisabled as disabled:
        # Re-checked at the transport boundary. The reservation still stands:
        # the week keeps its budget spent rather than being asked again.
        settle("failed", disabled.reason)
        return {"ok": True, "note": None, "reason": disabled.reason}
    except openai_vision.ProviderFailure as failure:
        settle("failed", failure.outcome)
        return {"ok": True, "note": None, "reason": failure.outcome}

    accepted, reason = coaching_note.validate_note(result.text, payload=block)
    if accepted is None:
        # The answer is dropped here and never stored: the only text this
        # feature keeps is a note that passed the guard.
        settle("rejected", reason, result=result)
        return {"ok": True, "note": None, "reason": reason}
    settle("ok", "ok", note=accepted, result=result)
    return {"ok": True, "note": accepted, "reason": "ok"}


@app.post("/api/coaching/weekly-recommendation")
def post_weekly_training_recommendation(
    payload: WeeklyTrainingRecommendationRequest,
    response: Response,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    """Compute and freeze the weekly training recommendation for one week.

    The server derives all content; the client supplies only the date and
    expected policy version. Abstention creates zero recommendation rows.
    Same week returns the frozen stored row unchanged (idempotent).
    """
    if payload.date > server_today():
        raise HTTPException(
            status_code=400,
            detail="Date cannot be in the future.",
            headers={"Cache-Control": "no-store, private"},
        )
    if payload.expected_policy_version != wtr.POLICY_VERSION:
        raise HTTPException(
            status_code=409,
            detail=f"Expected policy version {wtr.POLICY_VERSION!r}; "
                   f"client sent {payload.expected_policy_version!r}.",
            headers={"Cache-Control": "no-store, private"},
        )

    anchor = wtr.monday_anchor(payload.date)
    rkey = wtr.request_key(anchor)

    with closing(connect()) as conn, conn:
        # Idempotency: same week returns the frozen stored row without recomputing.
        stored_row = _find_stored_weekly_recommendation(conn, rkey)
        if stored_row is not None:
            _, head = _read_weekly_review_correction_head(conn, rkey)
            if head is None:
                raise _weekly_recommendation_abstention_error(
                    {"generation_gate_policy": {
                         "id": wtr.GENERATION_GATE_POLICY_ID,
                         "version": wtr.GENERATION_GATE_POLICY_VERSION,
                     },
                     "abstention_reasons": ["stored_recommendation_chain_unreadable"]},
                    anchor, rkey,
                )
            result = _stored_recommendation_response(conn, head, anchor)
            response.headers["Cache-Control"] = "no-store, private"
            return {"ok": True, **result}

        # Compute from current DB state.
        computed = _build_weekly_rec_compute_result(conn, anchor)

    if computed["state"] == "abstained":
        raise _weekly_recommendation_abstention_error(computed, anchor, rkey)

    with closing(connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        # Same-anchor replay remains idempotent, even if another request stored
        # while this request was computing outside the transaction.
        stored_row = _find_stored_weekly_recommendation(conn, rkey)
        if stored_row is not None:
            _, head = _read_weekly_review_correction_head(conn, rkey)
            if head is None:
                raise _weekly_recommendation_abstention_error(
                    {"generation_gate_policy": {
                         "id": wtr.GENERATION_GATE_POLICY_ID,
                         "version": wtr.GENERATION_GATE_POLICY_VERSION,
                     }, "abstention_reasons": ["stored_recommendation_chain_unreadable"]},
                    anchor, rkey,
                )
            conn.rollback()
            with closing(connect()) as conn2, conn2:
                result = _stored_recommendation_response(conn2, head, anchor)
            response.headers["Cache-Control"] = "no-store, private"
            return {"ok": True, **result}

        # Re-evaluate the full generation gate under the write transaction that
        # will insert the row. Different-anchor requests can otherwise both
        # observe "available" and append two unresolved current heads.
        computed = _build_weekly_rec_compute_result(conn, anchor)
        if computed["state"] == "abstained":
            raise _weekly_recommendation_abstention_error(computed, anchor, rkey)

        # Store the recommendation using the existing append-only contract.
        # Guard: a bug in the pure policy module that produces a malformed
        # candidate must not leak a 500 traceback; return a deliberate safe error
        # instead and store nothing.
        try:
            obs = recommendation_outcomes.normalize_observation(
                computed["observation"], as_of=anchor
            )
            rec = recommendation_outcomes.normalize_recommendation(computed["recommendation"])
            evi = recommendation_outcomes.normalize_evidence(computed["evidence"], as_of=anchor)
        except ValueError:
            raise HTTPException(
                status_code=500,
                detail="Internal: recommendation candidate failed validation; nothing was stored.",
                headers={"Cache-Control": "no-store, private"},
            )

        columns = [
            "request_id", "supersedes_recommendation_revision_id", "as_of_date",
            "domain", "observation_json", "recommendation_json", "evidence_json",
            "producer_type", "policy_id", "policy_version", "content_schema_version",
        ]
        values = [
            rkey, None, anchor.isoformat(),
            "training",
            recommendation_outcomes.canonical_json(obs),
            recommendation_outcomes.canonical_json(rec),
            recommendation_outcomes.canonical_json(evi),
            recommendation_outcomes.PRODUCER_TYPE,
            wtr.POLICY_ID,
            wtr.POLICY_VERSION,
            recommendation_outcomes.CONTENT_SCHEMA_VERSION,
        ]
        cursor = conn.execute(
            f"INSERT INTO recommendation_revisions({', '.join(columns)}) "
            f"VALUES ({', '.join('?' for _ in columns)})",
            values,
        )
        revision_id = int(cursor.lastrowid)
        row = conn.execute(
            f"SELECT {RECOMMENDATION_COLUMNS} FROM recommendation_revisions WHERE id = ?",
            (revision_id,),
        ).fetchone()
        result = _stored_recommendation_response(conn, row, anchor)

    response.headers["Cache-Control"] = "no-store, private"
    return {"ok": True, **result}


# --------------------------------------------------------------------------- #
# CNF 2026 additive reference-food search + Add (issue #22 phase 2). Appended
# last, after every pre-existing route, so the frozen 90-route prefix and its
# OpenAPI projection stay byte-identical; see tests/test_task8_api_contract_
# manifest.py. Both routes are additive only: neither reads nor rewrites the
# existing foods/nutrition_entries contracts beyond the new 'cnf' source that
# an explicit confirmed Add promotes, exactly like the existing OFF/USDA/label
# flows already do for their own sources.
# --------------------------------------------------------------------------- #


@app.get("/api/foods/cnf/search")
def search_cnf_reference_foods(
    response: Response,
    user: Annotated[dict, Depends(require_user_read_only)],
    q: Annotated[str, Query(max_length=80)] = "",
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> dict:
    """Authenticated, strictly read-only search over the imported CNF reference.

    Uses only the read-only connection path, in one coherent transaction, so a
    concurrent transactional re-import can never produce a mixed old/new
    result. Never calls init_db/import and never bumps any recency/use-count.
    """
    response.headers["Cache-Control"] = "no-store, private"
    query = q.strip()
    with closing(connect_read_only()) as conn, conn:
        conn.execute("PRAGMA query_only = ON")
        conn.execute("BEGIN")
        try:
            return cnf.search_reference_foods(conn, query, limit)
        finally:
            conn.rollback()


@app.post("/api/nutrition/{entry_date}/log-cnf-food")
def log_cnf_food(
    entry_date: date,
    payload: cnf.CnfAddRequest,
    response: Response,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    """Atomically promote/reuse one CNF reference food and log one diary snapshot.

    Mirrors the existing label-add/coaching-profile idempotency pattern: one
    BEGIN IMMEDIATE transaction, an exact-key replay returns the original ids
    with no recency bump, a conflicting key reuse is a 409, and a concurrent
    same-key race loses to the committed winner rather than double-writing.
    """
    response.headers["Cache-Control"] = "no-store, private"
    canonical_request = {
        "schema_version": payload.schema_version,
        "target_date": str(entry_date),
        "meal": payload.meal,
        "quantity": payload.quantity,
        "unit": payload.unit,
        "notes": payload.notes,
        "reference_food_id": payload.reference_food_id,
        "review_fingerprint": payload.review_fingerprint,
        "portion_id": payload.portion_id,
    }
    fingerprint = cnf.operation_fingerprint(canonical_request)

    with closing(connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")

        prior = conn.execute(
            "SELECT * FROM cnf_add_operations WHERE idempotency_key = ?",
            (payload.idempotency_key,),
        ).fetchone()
        if prior is not None:
            return _cnf_add_replay_or_conflict(conn, prior, fingerprint, entry_date)

        snapshot = cnf.build_reference_snapshot(conn, payload.reference_food_id)
        if snapshot is None:
            raise HTTPException(status_code=404, detail="Reference food not found")
        if cnf.compute_review_fingerprint(snapshot) != payload.review_fingerprint:
            raise HTTPException(
                status_code=409,
                detail="This reference food has changed since it was reviewed. Search again.",
            )
        portion = snapshot["portions_by_id"].get(payload.portion_id)
        if portion is None:
            raise HTTPException(status_code=404, detail="Portion not found for this reference food")
        if not cnf.is_addable(snapshot):
            raise HTTPException(status_code=409, detail="This reference food is missing data required to log it")

        food = cnf.promote_or_reuse_catalog_row(conn, snapshot)
        try:
            grams = resolve_grams(payload.quantity, "serving", portion["gram_weight"])
        except ServingError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        serving = f"{payload.quantity:g} × {portion['label_en']}"
        entry_id = food_catalog.log_food_entry(
            conn,
            entry_date=str(entry_date),
            meal=payload.meal,
            food=food,
            grams=grams,
            serving_desc=serving,
            notes=payload.notes,
            quantity=payload.quantity,
            unit="serving",
        )
        try:
            conn.execute(
                "INSERT INTO cnf_add_operations"
                "(idempotency_key, fingerprint, result_food_id, result_entry_id, target_date, target_meal) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (payload.idempotency_key, fingerprint, food["id"], entry_id, str(entry_date), payload.meal),
            )
        except sqlite3.IntegrityError:
            conn.rollback()
            winner = conn.execute(
                "SELECT * FROM cnf_add_operations WHERE idempotency_key = ?",
                (payload.idempotency_key,),
            ).fetchone()
            if winner is None:
                raise
            return _cnf_add_replay_or_conflict(conn, winner, fingerprint, entry_date)

        diary = nutrition_entries_payload(conn, entry_date)
        stored_food = food_catalog.get_food(conn, int(food["id"]))
        result = {
            "ok": True,
            "id": entry_id,
            "entry_id": entry_id,
            "food_id": int(food["id"]),
            "food": stored_food,
            "diary": diary,
            "duplicate": False,
        }
    return result


def _cnf_add_replay_or_conflict(conn, row, fingerprint: str, entry_date: date) -> dict:
    """Shared exact-replay / conflicting-key-reuse resolution for the CNF Add
    idempotency ledger, used both for the fast-path key hit and for the loser
    of a concurrent same-key race after it rereads the committed winner."""
    if row["fingerprint"] != fingerprint:
        raise HTTPException(status_code=409, detail="This operation key was already used for a different CNF Add")
    stored_food = food_catalog.get_food(conn, int(row["result_food_id"]))
    diary = nutrition_entries_payload(conn, entry_date)
    return {
        "ok": True,
        "id": int(row["result_entry_id"]),
        "entry_id": int(row["result_entry_id"]),
        "food_id": int(row["result_food_id"]),
        "food": stored_food,
        "diary": diary,
        "duplicate": True,
    }


# Reliable meal logging: new routes appended so legacy route order is preserved.
@app.post("/api/nutrition/{entry_date}/batch-review")
def review_catalog_meal(
    entry_date: date,
    payload: meal_batch.BatchReview,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    with closing(connect_read_only()) as conn, conn:
        conn.execute('BEGIN')
        return meal_batch.review_batch(conn, str(entry_date), payload, owner=user['username'])


@app.post("/api/nutrition/{entry_date}/batch")
def log_catalog_meal(
    entry_date: date,
    payload: meal_batch.BatchCommit,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    with closing(connect()) as conn, conn:
        return meal_batch.commit_batch(conn, str(entry_date), payload, owner=user['username'])


# Post-log correction contracts: original catalog edits remain separate.
from . import entry_corrections


@app.get("/api/nutrition/entries/{entry_id}/edit")
def read_logged_entry(entry_id: int, user: Annotated[dict, Depends(require_user_read_only)]) -> dict:
    with closing(connect_read_only()) as conn, conn:
        conn.execute('BEGIN')
        return entry_corrections.entry_view(entry_corrections.load_state(conn, entry_id))


@app.post("/api/nutrition/entries/{entry_id}/correction-review")
def review_logged_entry(entry_id: int, payload: entry_corrections.ChangeRequest, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    with closing(connect_read_only()) as conn, conn:
        conn.execute('BEGIN')
        return entry_corrections.preview_change(conn, entry_id, payload)


@app.post("/api/nutrition/entries/{entry_id}/correction")
def correct_logged_entry(entry_id: int, payload: entry_corrections.CommitChange, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    with closing(connect()) as conn, conn:
        return entry_corrections.commit_change(conn, entry_id, payload)


# Reviewed body-metric corrections append to preserve every accepted route index.
@app.get("/api/body-metrics/{metric_id}/delete-review")
def review_body_metric_delete(
    metric_id: int, user: Annotated[dict, Depends(require_user_read_only)]
) -> dict:
    with closing(connect_read_only()) as conn, conn:
        conn.execute("BEGIN")
        return body_metric_corrections.preview_correction(conn, metric_id, "delete")


@app.get("/api/body-metrics/{metric_id}/restore-review")
def review_body_metric_restore(
    metric_id: int, user: Annotated[dict, Depends(require_user_read_only)]
) -> dict:
    with closing(connect_read_only()) as conn, conn:
        conn.execute("BEGIN")
        return body_metric_corrections.preview_correction(conn, metric_id, "restore")


@app.post("/api/body-metrics/{metric_id}/correction")
def correct_body_metric(
    metric_id: int,
    payload: body_metric_corrections.CommitCorrection,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    with closing(connect()) as conn, conn:
        return body_metric_corrections.commit_correction(conn, metric_id, payload)


# Reviewed workout-session corrections append to preserve every accepted route index.
@app.get("/api/workouts/{workout_id}/delete-review")
def review_workout_delete(
    workout_id: int, user: Annotated[dict, Depends(require_user_read_only)]
) -> dict:
    with closing(connect_read_only()) as conn, conn:
        conn.execute("BEGIN")
        return workout_corrections.preview_correction(conn, workout_id, "delete")


@app.get("/api/workouts/{workout_id}/restore-review")
def review_workout_restore(
    workout_id: int, user: Annotated[dict, Depends(require_user_read_only)]
) -> dict:
    with closing(connect_read_only()) as conn, conn:
        conn.execute("BEGIN")
        return workout_corrections.preview_correction(conn, workout_id, "restore")


@app.post("/api/workouts/{workout_id}/correction")
def correct_workout(
    workout_id: int,
    payload: workout_corrections.CommitWorkoutCorrection,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    with closing(connect()) as conn, conn:
        return workout_corrections.commit_correction(conn, workout_id, payload)


# Appended to preserve the existing route order.
@app.get("/api/nutrition/{entry_date}/delete-review")
def review_nutrition_summary_delete(
    entry_date: date, user: Annotated[dict, Depends(require_user_read_only)]
) -> dict:
    with closing(connect_read_only()) as conn, conn:
        conn.execute("BEGIN")
        return nutrition_day_corrections.preview_correction(conn, str(entry_date), "delete")


# Appended to preserve the existing route order.
@app.get("/api/nutrition/{entry_date}/restore-review")
def review_nutrition_summary_restore(
    entry_date: date, user: Annotated[dict, Depends(require_user_read_only)]
) -> dict:
    with closing(connect_read_only()) as conn, conn:
        conn.execute("BEGIN")
        return nutrition_day_corrections.preview_correction(conn, str(entry_date), "restore")


@app.post("/api/nutrition/{entry_date}/correction")
def correct_nutrition_summary(
    entry_date: date,
    payload: nutrition_day_corrections.CommitNutritionDayCorrection,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    with closing(connect()) as conn, conn:
        return nutrition_day_corrections.commit_correction(conn, str(entry_date), payload)

# Append only: historical route order is a pinned API contract.
app.add_api_route("/api/coaching/daily-nutrition", daily_nutrition, methods=["GET"])
# Append only: keep every established route index and neighbor unchanged.
app.add_api_route("/api/weights", weight_measurements, methods=["GET"])
# Append only: the one weekly-suggestion decision write (S13).
app.add_api_route(
    "/api/coaching/weekly-suggestion/decision",
    post_weekly_suggestion_decision,
    methods=["POST"],
)
# Append only: the optional weekly note (S13 step 2). Off unless configured.
app.add_api_route("/api/coaching/weekly-note", post_weekly_note, methods=["POST"])

# Append only: Trends must not shift pinned incumbent history route positions.
from .routers.trends import router as trends_router
app.routes.extend(trends_router.routes)


class OffCorrectionSnapshot(FoodPayload):
    fetched_at: Optional[str] = Field(default=None, max_length=80)


class BarcodeCorrectionRequest(BaseModel):
    food: FoodPayload
    original: OffCorrectionSnapshot


@app.post("/api/foods/barcode/{barcode}/correction")
def correct_barcode_candidate(
    barcode: str,
    payload: BarcodeCorrectionRequest,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    """Save a reviewed first-scan correction without logging or losing its source."""
    if not off.is_valid_barcode(barcode):
        raise HTTPException(400, "Enter a valid 8–14 digit barcode")
    original = payload.original
    if payload.food.barcode != barcode or original.barcode != barcode:
        raise HTTPException(400, "Correction and original barcode must match the scanned barcode")
    if original.source != 'off' or original.verified or original.source_id != barcode:
        raise HTTPException(422, "An unverified Open Food Facts original is required")
    with closing(connect()) as conn, conn:
        # Serialize the duplicate check and both writes, including competing scans.
        conn.execute('BEGIN IMMEDIATE')
        existing = food_catalog.find_food_by_barcode(conn, barcode, owner=user['username'])
        if existing and existing['source'] == 'user' and existing['verified']:
            raise HTTPException(409, "A saved correction already exists. Scan again to edit the saved food.")
        source = food_catalog.upsert_off_food(conn, original.model_dump())
        corrected = payload.food.model_dump() | {
            'source': 'user', 'verified': True, 'source_id': f"off:{source['id']}",
            'fetched_at': source['fetched_at'],
        }
        stored = food_catalog.insert_food(conn, corrected)
    return {'ok': True, 'food': stored}


# Append only: one read-only full-data export (S14). Last route on purpose —
# historical route order is a pinned API contract.
@app.get("/api/export")
def export_owner_data(user: Annotated[dict, Depends(require_user_read_only)]) -> Response:
    """Download everything Health OS holds about its owner as one JSON file.

    Read-only and self-describing: the table list is derived from the live
    schema (so a new table is never silently missed) and the envelope names
    every table it leaves out, with the reason. Credentials, sessions and the
    provider spend ledgers are not in it — see ``app/export.py``.
    """
    with closing(connect_read_only()) as conn, conn:
        # One snapshot, so a workout saved mid-export cannot land in one table
        # and be missing from another.
        conn.execute("BEGIN")
        payload = data_export.build_export(conn)
    return Response(
        content=json.dumps(payload, ensure_ascii=False, indent=1),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="{data_export.export_filename()}"'
        },
    )


# Append only: the four cardio-session routes (S17). Last on purpose, after the
# S14 export — historical route order is a pinned API contract, so a new slice
# adds to the tail and never inserts into the middle.
@app.get("/api/cardio-sessions")
def list_cardio_sessions(user: Annotated[dict, Depends(require_user_read_only)]) -> dict:
    """The owner's most recently dated cardio sessions, newest first."""
    with closing(connect_read_only()) as conn, conn:
        return {"sessions": cardio.recent_sessions(conn)}


@app.post("/api/cardio-sessions")
def create_cardio_session(payload: CardioSession, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    """Log one cardio session, or hand back the one this key already logged.

    Without a key this stays append-only: nothing already logged is read. With
    one, the lookup and the insert share a single ``BEGIN IMMEDIATE``, like
    every other compare-and-write path here, so the second of two taps on a
    slow connection cannot read "not logged yet" and then race its own twin
    into a second row (code review N7). A replay answers with the session the
    key names, so the client sees the save it already made rather than a
    duplicate or an error about one.
    """
    values = payload.model_dump(mode="json")
    key = values.get("idempotency_key")
    with closing(connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        replayed = None if key is None else cardio.session_for_key(conn, key)
        if replayed is not None:
            return {"ok": True, "id": replayed["id"], "session": replayed}
        session_id = cardio.insert_session(conn, values)
        session = cardio.read_session(conn, session_id)
    return {"ok": True, "id": session_id, "session": session}


@app.put("/api/cardio-sessions/{session_id}")
def update_cardio_session(
    session_id: int,
    payload: CardioSession,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    """Replace one cardio session's own fields. 404 when it does not exist.

    An edit is its own intention, so it carries no replay key: the key the
    create was given stays attached to the row and is not read, rewritten or
    re-used here.
    """
    values = payload.model_dump(mode="json")
    with closing(connect()) as conn, conn:
        if not cardio.update_session(conn, session_id, values):
            raise HTTPException(status_code=404, detail="Cardio session not found")
        session = cardio.read_session(conn, session_id)
    return {"ok": True, "id": session_id, "session": session}


@app.delete("/api/cardio-sessions/{session_id}")
def delete_cardio_session(session_id: int, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    """Delete one cardio session. 404 when it does not exist.

    Nothing references a cardio session and nothing is derived from one but the
    week's own minutes, so this is a plain delete with no tombstone: the row is
    the entire record of the session, and the owner asked for it to be gone.
    """
    with closing(connect()) as conn, conn:
        if not cardio.delete_session(conn, session_id):
            raise HTTPException(status_code=404, detail="Cardio session not found")
    return {"ok": True, "id": session_id}


# Append only: the five daily-checklist routes (S19). Last on purpose, after
# the S17 cardio sessions — historical route order is a pinned API contract, so
# a new slice adds to the tail and never inserts into the middle.
@app.get("/api/checklist")
def read_checklist(
    response: Response,
    user: Annotated[dict, Depends(require_user_read_only)],
    checklist_date: date | None = Query(default=None, alias="date"),
) -> dict:
    """The owner's checklist for one day, plus the editor's own item list.

    The day defaults to the owner's current local day, which is the day the
    Today card shows. Counts come from here, so the card quotes a server
    number rather than recounting ticks in the browser.
    """
    as_of = (checklist_date or server_today()).isoformat()
    with closing(connect_read_only()) as conn, conn:
        view = checklist.day_view(conn, as_of)
    response.headers["Cache-Control"] = "no-store, private"
    return view


@app.post("/api/checklist/items")
def create_checklist_item(payload: ChecklistItemRequest, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    """Add one item to the end of the list, counting from today."""
    today = server_today().isoformat()
    with closing(connect()) as conn, conn:
        item_id = checklist.insert_item(conn, payload.name, today)
        view = checklist.day_view(conn, today)
    return {"ok": True, "id": item_id, "checklist": view}


@app.put("/api/checklist/items/{item_id}")
def update_checklist_item(
    item_id: int,
    payload: ChecklistItemRequest,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    """Rename one item, archive it, or put it back. 404 when it is not there.

    Archiving is not deleting: every tick the item recorded stays in the record
    and in the owner's export, and the weeks it counted for still count it.

    Putting an archived item back is therefore *not* the archive undone. It
    adds a new item with the same name, starting today, and leaves the archived
    one exactly as it is (code review N12). Clearing ``archived_on`` instead
    would have made every day between the archive and the restore a day the
    item was on the list and not ticked, which would quietly lower weekly
    percentages the owner had already read — the opposite of the promise the
    archive copy makes. ``id`` in the reply is therefore the item that is on
    the list now, which for a restore is the new one.
    """
    today = server_today().isoformat()
    with closing(connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = checklist.read_item(conn, item_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Checklist item not found")
        answered_id = item_id
        checklist.rename_item(conn, item_id, payload.name)
        if payload.archived and not existing["archived"]:
            # An item archived today stops counting from today, so the day the
            # owner archived it is still a day it was on the list.
            checklist.set_archived(conn, item_id, max(today, existing["start_date"]))
        elif existing["archived"] and not payload.archived:
            answered_id = checklist.insert_item(conn, payload.name, today)
        view = checklist.day_view(conn, today)
    return {"ok": True, "id": answered_id, "checklist": view}


@app.post("/api/checklist/items/{item_id}/position")
def move_checklist_item(
    item_id: int,
    payload: ChecklistMoveRequest,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    """Move one item one step up or down. 404 when it is not there."""
    with closing(connect()) as conn, conn:
        if not checklist.move_item(conn, item_id, payload.direction):
            raise HTTPException(status_code=404, detail="Checklist item not found")
        view = checklist.day_view(conn, server_today().isoformat())
    return {"ok": True, "id": item_id, "checklist": view}


# A tick is a statement about a day that has happened. There is no lookahead
# here, unlike a night of sleep: an item ticked for tomorrow is a day nobody
# has lived through, and it would count towards a week the owner has not
# finished. The detail is a plain string rather than a pydantic error list
# because the card prints it as-is.
_CHECKLIST_FUTURE_DATE = (
    "That day has not happened yet. Tick the item on the day you did it."
)


def _refuse_a_day_the_owner_has_not_lived_through(day: date) -> None:
    """422 for a tick dated after the server's own day (code review N13)."""
    if day > server_today():
        raise HTTPException(
            status_code=422,
            detail=_CHECKLIST_FUTURE_DATE,
            headers={"Cache-Control": "no-store, private"},
        )


@app.put("/api/checklist/items/{item_id}/check")
def check_checklist_item(
    item_id: int,
    payload: ChecklistCheckRequest,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    """Tick or untick one item for one day. 404 when it is not there.

    An item the day did not have cannot be ticked for it: an item archived last
    week is not retrospectively missed, and one added today was not available
    yesterday. A day that has not happened yet is refused outright with a 422.
    Ticking twice is the same as ticking once.
    """
    _refuse_a_day_the_owner_has_not_lived_through(payload.date)
    as_of = payload.date.isoformat()
    with closing(connect()) as conn, conn:
        if not any(item["id"] == item_id for item in checklist.items_active_on(conn, as_of)):
            raise HTTPException(status_code=404, detail="Checklist item not found")
        checklist.set_done(conn, item_id, as_of, payload.done)
        view = checklist.day_view(conn, as_of)
    return {"ok": True, "id": item_id, "checklist": view}


# Append only: the four sleep-night routes (S18). Last on purpose, after the
# S19 checklist routes — historical route order is a pinned API contract, so a
# new slice adds to the tail and never inserts into the middle.
@app.get("/api/sleep-nights")
def list_sleep_nights(user: Annotated[dict, Depends(require_user_read_only)]) -> dict:
    """The owner's most recent nights, newest morning first."""
    with closing(connect_read_only()) as conn, conn:
        return {"nights": sleep_log.recent_nights(conn)}


# A night is logged on the morning it ended, so "tomorrow" is reachable by one
# legitimate tap: an owner in a timezone ahead of the server, or logging at
# 23:55 for the night about to start. Anything past that is a mis-tapped picker,
# and a night nothing on Today can ever show is worse than a refusal.
SLEEP_WAKE_DATE_LOOKAHEAD_DAYS = 1
_SLEEP_FUTURE_WAKE_DATE = (
    "That morning has not happened yet. Pick the morning you woke up on."
)


def _refuse_a_wake_date_the_owner_cannot_have_woken_on(wake_date: date) -> None:
    """422 for a morning beyond tomorrow, with text the sheet can print as-is.

    The detail is a plain string rather than a pydantic error list because the
    sleep sheet shows ``detail`` verbatim in ``#sleep-message``; a list renders
    as ``[object Object]`` on the phone.
    """
    if wake_date > server_today() + timedelta(days=SLEEP_WAKE_DATE_LOOKAHEAD_DAYS):
        raise HTTPException(
            status_code=422,
            detail=_SLEEP_FUTURE_WAKE_DATE,
            headers={"Cache-Control": "no-store, private"},
        )


@app.post("/api/sleep-nights")
def save_sleep_night(payload: SleepNight, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    """Log one night, editing the night already logged for that morning.

    One night per wake date is the table's own rule, so this is deliberately an
    edit and not a conflict: the owner who logs this morning twice is correcting
    their entry, and ``created`` says which of the two happened.

    The decision and the write share one ``BEGIN IMMEDIATE`` transaction, like
    every other compare-and-write path here: the reservation is taken before the
    morning is looked up, so a retried save whose first response was lost cannot
    read "no night yet" and then lose the INSERT race to its own twin — which
    the UNIQUE index would turn into a 500 rather than the documented edit.
    """
    _refuse_a_wake_date_the_owner_cannot_have_woken_on(payload.wake_date)
    values = payload.model_dump(mode="json")
    with closing(connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        night_id, created = sleep_log.save_night(conn, values)
        night = sleep_log.read_night(conn, night_id)
    return {"ok": True, "id": night_id, "created": created, "night": night}


@app.put("/api/sleep-nights/{night_id}")
def update_sleep_night(
    night_id: int,
    payload: SleepNight,
    user: Annotated[dict, Depends(require_csrf)],
) -> dict:
    """Replace one night's own fields. 404 when it does not exist.

    Moving a night onto a morning another night already owns is refused with a
    409 rather than silently merging the two: only the owner can say which of
    the two nights is the real record of that morning.
    """
    _refuse_a_wake_date_the_owner_cannot_have_woken_on(payload.wake_date)
    values = payload.model_dump(mode="json")
    with closing(connect()) as conn, conn:
        # Same reservation as the save above, for the same reason: the 409 below
        # is a decision taken on a read, so it has to be taken under the write
        # lock or two moves onto one morning can both pass it.
        conn.execute("BEGIN IMMEDIATE")
        existing = sleep_log.read_night_for_wake_date(conn, values["wake_date"])
        if existing is not None and existing["id"] != night_id:
            raise HTTPException(
                status_code=409, detail="Another night is already logged for that date"
            )
        if not sleep_log.update_night(conn, night_id, values):
            raise HTTPException(status_code=404, detail="Sleep night not found")
        night = sleep_log.read_night(conn, night_id)
    return {"ok": True, "id": night_id, "night": night}


@app.delete("/api/sleep-nights/{night_id}")
def delete_sleep_night(night_id: int, user: Annotated[dict, Depends(require_csrf)]) -> dict:
    """Delete one night. 404 when it does not exist.

    Nothing references a night and nothing is derived from one but the week's
    own average, so this is a plain delete with no tombstone: the row is the
    entire record of the night, and the owner asked for it to be gone.
    """
    with closing(connect()) as conn, conn:
        if not sleep_log.delete_night(conn, night_id):
            raise HTTPException(status_code=404, detail="Sleep night not found")
    return {"ok": True, "id": night_id}


@app.get("/api/exercises/history")
def read_exercise_history(
    response: Response,
    user: Annotated[dict, Depends(require_user_read_only)],
    exercise: Annotated[str, Query(min_length=1, max_length=80)],
    limit: Annotated[int, Query(ge=1, le=EXERCISE_HISTORY_MAX_LIMIT)] = 5,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict:
    """One lift's logged sessions, newest first, with its best set (S52).

    Read-only. The exercise is matched trimmed and case-folded, as the session
    matches it. Each session lists its performed sets with its best set and that
    set's estimated 1RM (the shared Epley helper); ``best_set`` is the best over
    the whole history, not the page. ``limit`` and ``offset`` page by session and
    ``has_more`` says whether another page exists. A lift never logged is an
    empty history, not a 404.
    """
    key = exercise.strip().lower()
    if not key:
        raise HTTPException(status_code=422, detail="Name the exercise to read its history.")
    with closing(connect_read_only()) as conn, conn:
        rows = conn.execute(
            """
            SELECT workouts.id AS workout_id, workouts.date AS date, workouts.title AS title,
                   workout_sets.exercise AS exercise, workout_sets.set_index AS set_index,
                   workout_sets.reps AS reps, workout_sets.weight_kg AS weight_kg,
                   workout_sets.rpe AS rpe
            FROM workout_sets
            JOIN workouts ON workouts.id = workout_sets.workout_id
            WHERE LOWER(TRIM(workout_sets.exercise)) = ?
            ORDER BY workouts.date DESC, workouts.id DESC,
                     workout_sets.set_index ASC, workout_sets.id ASC
            """,
            (key,),
        ).fetchall()
    response.headers["Cache-Control"] = "no-store, private"
    return build_exercise_history(exercise, rows, limit=limit, offset=offset)
