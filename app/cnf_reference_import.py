"""Deterministic, offline importer for the CNF 2026 additive reference dataset
(issue #22 phase 1).

This module never touches the network, never reads or rewrites the existing
``foods``/``nutrition_entries`` tables, and never applies a partial import: it
validates an entire archive in memory and in an owner-only staging SQLite
file, then replaces the four ``cnf_reference_*`` tables under one
``BEGIN IMMEDIATE`` transaction, appending exactly one manifest row last. Any
validation failure, or any failure injected after validation, leaves the
previous complete generation untouched.

The public entry point is :func:`import_archive`. The module-level constants
below (expected members, headers, row counts, nutrient mapping, and the known
portion orphan) are an intentional internal test seam: focused tests may
monkeypatch them to describe a small synthetic archive. The public CLI
(``scripts/import_cnf_2026.py``) exposes no way to override them.
"""
from __future__ import annotations

import csv
import hashlib
import io
import math
import os
import re
import sqlite3
import stat
import tempfile
import unicodedata
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from types import MappingProxyType
from typing import NamedTuple

from app.db import _schema_table_sql
from app.db_schema import SCHEMA

SOURCE_VERSION = "2026"
EXPECTED_ARCHIVE_SHA256: str | None = "f5faad8977ee6bbdd9d69c8649077cacd87d8658ad200509a4047db1e29edcdd"
EXPECTED_ARCHIVE_SIZE_BYTES: int | None = 26_656_195

# --- Exact source contract (test-spec seam; production CLI has no override) -

FOOD_NAME = "Food_Name.csv"
FOOD_SOURCE = "Food_Source.csv"
MEASURE_NAME = "Measure_Name.csv"
MEASURE_TYPE = "Measure_Type.csv"
MEASURE_WEIGHT_CONVERSION = "Measure_Weight_Conversion.csv"
NUTRIENT_AMOUNT = "Nutrient_Amount.csv"
NUTRIENT_NAME = "Nutrient_Name.csv"
NUTRIENT_SOURCE = "Nutrient_Source.csv"
CNF_FOOD_GROUP = "CNF_Food_Group.csv"

_DOC_MEMBERS = frozenset({
    "Canadian nutrient file_database structure and file content description 2026.pdf",
    "Canadian nutrient file_users guide 2026.pdf",
    "Fichier canadien sur les éléments nutritifs_guide de l'utilisateur 2026.pdf",
    "Fichier canadien sur les éléments nutritifs_structure de la base de données et description du contenu des fichiers2026.pdf",
})

EXPECTED_HEADERS: dict[str, tuple[str, ...]] = {
    FOOD_NAME: (
        "Food_Code", "Food_Description_EN", "Food_Description_FR",
        "Alternate_Description_EN", "Alternate_Description_FR",
        "Food_Source_Code", "USDA_NDB_Code", "CNF_Food_Group_Code",
        "Comment_EN", "Comment_FR", "ScientificName", "Food_Last_Updated_Date",
    ),
    FOOD_SOURCE: (
        "Food_Source_Code", "Food_Source_Description_EN", "Food_Source_Description_FR",
    ),
    MEASURE_NAME: (
        "Measure_Code", "Measure_Description_and_Unit_EN", "Measure_Description_and_Unit_FR",
    ),
    MEASURE_TYPE: (
        "Measure_Type_Code", "Measure_Type_Description_EN", "Measure_Type_Description_FR",
    ),
    MEASURE_WEIGHT_CONVERSION: (
        "Food_Code", "Measure_Type_Code", "Measure_Code",
        "Measure_Weight_Conversion", "Measure_Weight_Conversion_Last_Updated_Date",
    ),
    NUTRIENT_AMOUNT: (
        "Food_Code", "Nutrient_Code", "Nutrient_Amount", "STD_Error",
        "Observations", "Nutrient_Source_Code", "Nutrient_Last_Updated_Date",
    ),
    NUTRIENT_NAME: (
        "Nutrient_Code", "Nutrient_Symbol", "Nutrient_Unit", "Nutrient_Name_EN",
        "Nutrient_Name_FR", "Tagname", "Nutrient_Decimals",
    ),
    NUTRIENT_SOURCE: (
        "Nutrient_Source_Code", "Nutrient_Source_Description_EN", "Nutrient_Source_Description_FR",
    ),
    CNF_FOOD_GROUP: (
        "CNF_Food_Group_Code", "CNF_Food_Group_Description_EN", "CNF_Food_Group_Description_FR",
    ),
}

# Exact official 2026 archive row counts (logical CSV rows, excluding header).
EXPECTED_SOURCE_ROW_COUNTS: dict[str, int] = {
    FOOD_NAME: 5993,
    FOOD_SOURCE: 16,
    MEASURE_NAME: 1494,
    MEASURE_TYPE: 3,
    MEASURE_WEIGHT_CONVERSION: 29868,
    NUTRIENT_AMOUNT: 565409,
    NUTRIENT_NAME: 173,
    NUTRIENT_SOURCE: 21,
    CNF_FOOD_GROUP: 23,
}

# The exact member set the official archive ships: the nine CSVs required for
# import plus four bundled documentation PDFs that are recognized but never
# parsed. Anything outside this exact set is rejected as unexpected.
EXPECTED_MEMBERS: frozenset[str] = frozenset(EXPECTED_HEADERS) | _DOC_MEMBERS

# Measure_Type.csv is small and load-bearing (it decides refuse/yield/user-
# defined classification), so its exact content is pinned rather than merely
# counted.
EXPECTED_MEASURE_TYPE_ROWS: frozenset[tuple[str, str, str]] = frozenset({
    ("3", "Refuse", "Portion non comestible"),
    ("6", "User-defined", "Défini par l'utilisateur"),
    ("9", "Yield", "Rendement"),
})

MEASURE_TYPE_USER_DEFINED = "6"

# (food_code, measure_code) pairs that are exact known Measure_Type=6 rows
# with no matching Measure_Name.csv definition. Any other missing measure
# definition is rejected rather than silently skipped.
EXCLUDED_KNOWN_ORPHAN_PORTIONS: frozenset[tuple[int, int]] = frozenset({(1728, 1116)})


class NutrientSpec(NamedTuple):
    symbol: str
    unit: str
    name_en: str
    tagname: str
    column: str


# Verified against the pinned 2026 archive: code, symbol, unit, English name,
# and tagname are all checked before a nutrient code is trusted to map to a
# diary column. kcal is never derived from kJ.
NUTRIENT_FIELD_MAP: dict[str, NutrientSpec] = {
    "208": NutrientSpec("KCAL", "kilocalorie", "Energy (kilocalories)", "ENERC_KCAL", "calories_kcal"),
    "203": NutrientSpec("PROT", "Gram", "Protein", "PROCNT", "protein_g"),
    "205": NutrientSpec("CARB", "Gram", "Carbohydrate, total (by difference)", "CHOCDF", "carbs_g"),
    "204": NutrientSpec("FAT", "Gram", "Fat (total lipids)", "FAT", "fat_g"),
    "291": NutrientSpec("TDF", "Gram", "Fibre, total dietary", "FIBTG", "fiber_g"),
    "269": NutrientSpec("TSUG", "Gram", "Sugars, total", "SUGAR", "sugar_g"),
    "606": NutrientSpec("TSAT", "Gram", "Fatty acids, saturated, total", "FASAT", "saturated_fat_g"),
    "307": NutrientSpec("NA", "Milligram", "Sodium", "NA", "sodium_mg"),
}

_MAX_MEMBER_UNCOMPRESSED_BYTES = 64_000_000
_MAX_TOTAL_UNCOMPRESSED_BYTES = 256_000_000
_MAX_COMPRESSION_RATIO = 100

_CANONICAL_DECIMAL_RE = re.compile(r"^\d+(\.\d+)?$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

OWNER_FILE_MODE = 0o600


class CnfImportError(RuntimeError):
    """The archive or its content failed a validation rule; nothing was written."""


@dataclass(frozen=True)
class ImportReport:
    source_version: str
    archive_sha256: str
    changed: bool
    food_count: int
    alias_count: int
    portion_count: int
    excluded_orphan_portion_count: int
    source_row_counts: Mapping[str, int]


@dataclass(frozen=True)
class _ParsedFood:
    id: int
    food_code: int
    name_en: str
    name_fr: str
    alternate_name_en: str
    alternate_name_fr: str
    food_source_code: int
    food_group_code: int
    usda_ndb_code: str | None
    source_updated_date: str
    nutrients: dict[str, float | None]


@dataclass(frozen=True)
class _ParsedPortion:
    food_id: int
    measure_code: int
    label_en: str
    label_fr: str
    gram_weight: float
    source_updated_date: str


# --- Archive-level safety validation -----------------------------------------

def _read_archive_bytes(archive_path: Path) -> bytes:
    """Open and hash the exact stable bytes once; never reopen the path."""
    if archive_path.is_symlink():
        raise CnfImportError(f"Archive path must not be a symlink: {archive_path}")
    with open(archive_path, "rb") as handle:
        return handle.read()


def _open_zip(archive_bytes: bytes) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(io.BytesIO(archive_bytes))
    except zipfile.BadZipFile as exc:
        raise CnfImportError(f"Archive is not a valid ZIP file: {exc}") from exc


def _validate_zip_safety(zf: zipfile.ZipFile) -> None:
    infos = zf.infolist()
    names = [info.filename for info in infos]

    if len(names) != len(set(names)):
        raise CnfImportError("Archive contains duplicate ZIP member names")

    if set(names) != set(EXPECTED_MEMBERS):
        missing = set(EXPECTED_MEMBERS) - set(names)
        extra = set(names) - set(EXPECTED_MEMBERS)
        raise CnfImportError(
            f"Archive member set does not match the expected CNF archive "
            f"(missing={sorted(missing)}, unexpected={sorted(extra)})"
        )

    total_uncompressed = 0
    for info in infos:
        name = info.filename
        if name.startswith("/") or "\\" in name or ".." in Path(name).parts:
            raise CnfImportError(f"Archive member has an unsafe path: {name!r}")

        mode = info.external_attr >> 16
        if stat.S_ISLNK(mode):
            raise CnfImportError(f"Archive member is a symlink: {name!r}")

        if info.flag_bits & 0x1:
            raise CnfImportError(f"Archive member is encrypted: {name!r}")

        if info.file_size > _MAX_MEMBER_UNCOMPRESSED_BYTES:
            raise CnfImportError(f"Archive member exceeds the size cap: {name!r}")

        if info.compress_size > 0:
            ratio = info.file_size / info.compress_size
            if ratio > _MAX_COMPRESSION_RATIO and info.file_size > 10_000_000:
                raise CnfImportError(f"Archive member has a suspicious compression ratio: {name!r}")

        total_uncompressed += info.file_size

    if total_uncompressed > _MAX_TOTAL_UNCOMPRESSED_BYTES:
        raise CnfImportError("Archive total uncompressed size exceeds the safety cap")


def _read_csv_rows(zf: zipfile.ZipFile, name: str) -> tuple[tuple[str, ...], list[list[str]]]:
    try:
        raw = zf.read(name)
    except (zipfile.BadZipFile, RuntimeError, KeyError) as exc:
        raise CnfImportError(f"Could not read archive member {name!r}: {exc}") from exc

    try:
        text = raw.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError as exc:
        raise CnfImportError(f"Archive member {name!r} has a malformed encoding: {exc}") from exc

    try:
        reader = csv.reader(io.StringIO(text, newline=""))
        rows = list(reader)
    except csv.Error as exc:
        raise CnfImportError(f"Archive member {name!r} is malformed CSV: {exc}") from exc

    if not rows:
        raise CnfImportError(f"Archive member {name!r} has no header row")

    header = tuple(rows[0])
    expected_header = EXPECTED_HEADERS[name]
    if header != expected_header:
        raise CnfImportError(
            f"Archive member {name!r} has the wrong header (expected {expected_header!r}, got {header!r})"
        )

    body = rows[1:]
    expected_count = EXPECTED_SOURCE_ROW_COUNTS[name]
    if len(body) != expected_count:
        raise CnfImportError(
            f"Archive member {name!r} has {len(body)} row(s), expected exactly {expected_count}"
        )

    width = len(expected_header)
    for index, row in enumerate(body):
        if len(row) != width:
            raise CnfImportError(
                f"Archive member {name!r} row {index + 1} has {len(row)} field(s), expected {width}"
            )

    return header, body


# --- Field-level canonical validation ----------------------------------------

def _require_canonical_decimal(raw: str, *, context: str) -> float:
    text = raw.strip()
    negative = text.startswith("-")
    unsigned = text[1:] if negative else text
    if not _CANONICAL_DECIMAL_RE.match(unsigned):
        raise CnfImportError(f"{context}: {raw!r} is not a canonical decimal")
    value = float(text)
    if not math.isfinite(value):
        raise CnfImportError(f"{context}: {raw!r} is not finite")
    if value < 0:
        raise CnfImportError(f"{context}: {raw!r} is negative")
    return value


def _require_iso_date(raw: str, *, context: str) -> str:
    text = raw.strip()
    if not _ISO_DATE_RE.match(text):
        raise CnfImportError(f"{context}: {raw!r} is not an ISO YYYY-MM-DD date")
    try:
        date.fromisoformat(text)
    except ValueError as exc:
        raise CnfImportError(f"{context}: {raw!r} is not a real calendar date") from exc
    return text


def _require_nonempty(raw: str, *, context: str) -> str:
    if not raw.strip():
        raise CnfImportError(f"{context}: value must not be blank")
    return raw


# --- Full-archive parsing/validation ------------------------------------------

def _validate_support_tables(
    zf: zipfile.ZipFile,
) -> tuple[set[str], set[str], set[str], dict[str, NutrientSpec], dict[str, tuple[str, str]]]:
    """Parse and cross-validate the small lookup tables. Returns the sets/maps
    later stages need for foreign-key and mapping validation."""
    _, source_rows = _read_csv_rows(zf, FOOD_SOURCE)
    food_source_codes = {row[0] for row in source_rows}

    _, group_rows = _read_csv_rows(zf, CNF_FOOD_GROUP)
    food_group_codes = {row[0] for row in group_rows}

    _, nutrient_source_rows = _read_csv_rows(zf, NUTRIENT_SOURCE)
    nutrient_source_codes = {row[0] for row in nutrient_source_rows}

    _, measure_type_rows = _read_csv_rows(zf, MEASURE_TYPE)
    actual_measure_types = frozenset(tuple(row) for row in measure_type_rows)
    if actual_measure_types != EXPECTED_MEASURE_TYPE_ROWS:
        raise CnfImportError("Measure_Type.csv content does not match the expected exact support table")

    _, nutrient_name_rows = _read_csv_rows(zf, NUTRIENT_NAME)
    nutrient_definitions: dict[str, tuple[str, str, str, str]] = {}
    seen_nutrient_codes: set[str] = set()
    for row in nutrient_name_rows:
        code, symbol, unit, name_en, _name_fr, tagname, _decimals = row
        if code in seen_nutrient_codes:
            raise CnfImportError(f"Nutrient_Name.csv has a duplicate Nutrient_Code: {code!r}")
        seen_nutrient_codes.add(code)
        nutrient_definitions[code] = (symbol, unit, name_en, tagname)

    for code, spec in NUTRIENT_FIELD_MAP.items():
        actual = nutrient_definitions.get(code)
        if actual != (spec.symbol, spec.unit, spec.name_en, spec.tagname):
            raise CnfImportError(
                f"Nutrient_Name.csv code {code!r} does not match the expected "
                f"symbol/unit/name/tagname mapping (got {actual!r})"
            )

    _, measure_name_rows = _read_csv_rows(zf, MEASURE_NAME)
    measure_names: dict[str, tuple[str, str]] = {}
    seen_measure_codes: set[str] = set()
    for code, label_en, label_fr in measure_name_rows:
        if code in seen_measure_codes:
            raise CnfImportError(f"Measure_Name.csv has a duplicate Measure_Code: {code!r}")
        seen_measure_codes.add(code)
        measure_names[code] = (label_en, label_fr)

    return food_source_codes, food_group_codes, nutrient_source_codes, nutrient_definitions, measure_names  # type: ignore[return-value]


def _parse_foods(
    zf: zipfile.ZipFile, food_source_codes: set[str], food_group_codes: set[str]
) -> tuple[dict[int, dict], list[int]]:
    _, rows = _read_csv_rows(zf, FOOD_NAME)
    foods: dict[int, dict] = {}
    order: list[int] = []
    for row in rows:
        (
            food_code_raw, name_en, name_fr, alt_en, alt_fr,
            source_code, usda_code, group_code, _comment_en, _comment_fr,
            _scientific_name, updated_date_raw,
        ) = row

        if not food_code_raw.strip().isdigit():
            raise CnfImportError(f"Food_Name.csv has a non-canonical Food_Code: {food_code_raw!r}")
        food_code = int(food_code_raw)
        if food_code <= 0:
            raise CnfImportError(f"Food_Name.csv Food_Code must be positive: {food_code_raw!r}")
        if food_code in foods:
            raise CnfImportError(f"Food_Name.csv has a duplicate Food_Code: {food_code}")

        name_en = _require_nonempty(name_en, context=f"Food_Name.csv food {food_code} EN name")
        name_fr = _require_nonempty(name_fr, context=f"Food_Name.csv food {food_code} FR name")

        if source_code not in food_source_codes:
            raise CnfImportError(f"Food_Name.csv food {food_code} has an unknown Food_Source_Code: {source_code!r}")
        if group_code not in food_group_codes:
            raise CnfImportError(f"Food_Name.csv food {food_code} has an unknown CNF_Food_Group_Code: {group_code!r}")

        updated_date = _require_iso_date(
            updated_date_raw, context=f"Food_Name.csv food {food_code} Food_Last_Updated_Date"
        )

        foods[food_code] = {
            "food_code": food_code,
            "name_en": name_en,
            "name_fr": name_fr,
            "alternate_name_en": alt_en,
            "alternate_name_fr": alt_fr,
            "food_source_code": int(source_code),
            "food_group_code": int(group_code),
            "usda_ndb_code": usda_code.strip() or None,
            "source_updated_date": updated_date,
            "nutrients": {spec.column: None for spec in NUTRIENT_FIELD_MAP.values()},
        }
        order.append(food_code)
    return foods, order


def _apply_nutrient_amounts(
    zf: zipfile.ZipFile,
    foods: dict[int, dict],
    nutrient_definitions: dict[str, tuple[str, str, str, str]],
    nutrient_source_codes: set[str],
) -> None:
    _, rows = _read_csv_rows(zf, NUTRIENT_AMOUNT)
    seen_keys: set[tuple[str, str]] = set()
    for row in rows:
        food_code_raw, nutrient_code, amount_raw, _std_error, _observations, nutrient_source_code, _updated = row

        key = (food_code_raw, nutrient_code)
        if key in seen_keys:
            raise CnfImportError(f"Nutrient_Amount.csv has a duplicate (Food_Code, Nutrient_Code): {key!r}")
        seen_keys.add(key)

        if not food_code_raw.strip().isdigit() or int(food_code_raw) not in foods:
            raise CnfImportError(f"Nutrient_Amount.csv references an unknown Food_Code: {food_code_raw!r}")
        if nutrient_code not in nutrient_definitions:
            raise CnfImportError(f"Nutrient_Amount.csv references an unknown Nutrient_Code: {nutrient_code!r}")
        if nutrient_source_code not in nutrient_source_codes:
            raise CnfImportError(
                f"Nutrient_Amount.csv references an unknown Nutrient_Source_Code: {nutrient_source_code!r}"
            )

        value = _require_canonical_decimal(
            amount_raw, context=f"Nutrient_Amount.csv food {food_code_raw} nutrient {nutrient_code}"
        )

        spec = NUTRIENT_FIELD_MAP.get(nutrient_code)
        if spec is not None:
            foods[int(food_code_raw)]["nutrients"][spec.column] = value


def _parse_portions(
    zf: zipfile.ZipFile,
    foods: dict[int, dict],
    measure_names: dict[str, tuple[str, str]],
) -> tuple[list[dict], int]:
    _, rows = _read_csv_rows(zf, MEASURE_WEIGHT_CONVERSION)
    portions: list[dict] = []
    excluded_orphans = 0
    seen_keys: set[tuple[str, str, str]] = set()

    for row in rows:
        food_code_raw, measure_type_code, measure_code, weight_raw, updated_date_raw = row

        key = (food_code_raw, measure_type_code, measure_code)
        if key in seen_keys:
            raise CnfImportError(f"Measure_Weight_Conversion.csv has a duplicate key: {key!r}")
        seen_keys.add(key)

        if not food_code_raw.strip().isdigit() or int(food_code_raw) not in foods:
            raise CnfImportError(
                f"Measure_Weight_Conversion.csv references an unknown Food_Code: {food_code_raw!r}"
            )
        if measure_type_code not in {"3", "6", "9"}:
            raise CnfImportError(
                f"Measure_Weight_Conversion.csv references an unknown Measure_Type_Code: {measure_type_code!r}"
            )

        if measure_type_code != MEASURE_TYPE_USER_DEFINED:
            continue  # refuse (3) and yield (9) measures are never imported

        food_code = int(food_code_raw)
        if not measure_code.strip().isdigit():
            raise CnfImportError(f"Measure_Weight_Conversion.csv has a non-canonical Measure_Code: {measure_code!r}")
        measure_code_int = int(measure_code)

        label = measure_names.get(measure_code)
        if label is None:
            if (food_code, measure_code_int) in EXCLUDED_KNOWN_ORPHAN_PORTIONS:
                excluded_orphans += 1
                continue
            raise CnfImportError(
                f"Measure_Weight_Conversion.csv references a Measure_Code with no "
                f"Measure_Name.csv definition: food {food_code} measure {measure_code_int}"
            )

        gram_weight = _require_canonical_decimal(
            weight_raw, context=f"Measure_Weight_Conversion.csv food {food_code} measure {measure_code_int}"
        )
        if gram_weight <= 0:
            raise CnfImportError(
                f"Measure_Weight_Conversion.csv food {food_code} measure {measure_code_int} "
                f"has a non-positive gram weight: {weight_raw!r}"
            )

        updated_date = _require_iso_date(
            updated_date_raw,
            context=f"Measure_Weight_Conversion.csv food {food_code} measure {measure_code_int}",
        )

        label_en, label_fr = label
        portions.append({
            "food_code": food_code,
            "measure_code": measure_code_int,
            "label_en": label_en,
            "label_fr": label_fr,
            "gram_weight": gram_weight,
            "source_updated_date": updated_date,
        })

    return portions, excluded_orphans


def _search_text(display_text: str) -> str:
    return unicodedata.normalize("NFKC", display_text).casefold()


def _build_aliases(food_id: int, food: dict) -> list[dict]:
    aliases = [
        {"food_id": food_id, "language": "en", "alias_kind": "primary", "display_text": food["name_en"]},
        {"food_id": food_id, "language": "fr", "alias_kind": "primary", "display_text": food["name_fr"]},
    ]
    if food["alternate_name_en"].strip():
        aliases.append({
            "food_id": food_id, "language": "en", "alias_kind": "alternate",
            "display_text": food["alternate_name_en"],
        })
    if food["alternate_name_fr"].strip():
        aliases.append({
            "food_id": food_id, "language": "fr", "alias_kind": "alternate",
            "display_text": food["alternate_name_fr"],
        })
    for alias in aliases:
        alias["search_text"] = _search_text(alias["display_text"])
    return aliases


def _parse_and_validate_archive(archive_bytes: bytes) -> tuple[list[_ParsedFood], list[dict], list[_ParsedPortion], dict[str, int]]:
    with _open_zip(archive_bytes) as zf:
        _validate_zip_safety(zf)

        (
            food_source_codes, food_group_codes, nutrient_source_codes,
            nutrient_definitions, measure_names,
        ) = _validate_support_tables(zf)

        foods_by_code, order = _parse_foods(zf, food_source_codes, food_group_codes)
        _apply_nutrient_amounts(zf, foods_by_code, nutrient_definitions, nutrient_source_codes)
        raw_portions, excluded_orphans = _parse_portions(zf, foods_by_code, measure_names)

        source_row_counts = {name: EXPECTED_SOURCE_ROW_COUNTS[name] for name in EXPECTED_HEADERS}

    parsed_foods: list[_ParsedFood] = []
    food_id_by_code: dict[int, int] = {}
    for index, food_code in enumerate(sorted(order)):
        food = foods_by_code[food_code]
        food_id = index + 1
        food_id_by_code[food_code] = food_id
        parsed_foods.append(_ParsedFood(
            id=food_id,
            food_code=food_code,
            name_en=food["name_en"],
            name_fr=food["name_fr"],
            alternate_name_en=food["alternate_name_en"],
            alternate_name_fr=food["alternate_name_fr"],
            food_source_code=food["food_source_code"],
            food_group_code=food["food_group_code"],
            usda_ndb_code=food["usda_ndb_code"],
            source_updated_date=food["source_updated_date"],
            nutrients=food["nutrients"],
        ))

    aliases: list[dict] = []
    for food_code in sorted(order):
        food_id = food_id_by_code[food_code]
        aliases.extend(_build_aliases(food_id, foods_by_code[food_code]))

    portions = [
        _ParsedPortion(
            food_id=food_id_by_code[portion["food_code"]],
            measure_code=portion["measure_code"],
            label_en=portion["label_en"],
            label_fr=portion["label_fr"],
            gram_weight=portion["gram_weight"],
            source_updated_date=portion["source_updated_date"],
        )
        for portion in raw_portions
    ]

    return parsed_foods, aliases, portions, {**source_row_counts, "_excluded_orphans": excluded_orphans}


# --- Owner-only staging validation -------------------------------------------

def _create_staging_database(database_path: Path) -> Path:
    fd, staging_name = tempfile.mkstemp(
        prefix="cnf-import-stage-", suffix=".db", dir=str(database_path.parent)
    )
    os.close(fd)
    staging_path = Path(staging_name)
    staging_path.chmod(OWNER_FILE_MODE)
    return staging_path


def _stage_and_validate(
    staging_path: Path,
    foods: list[_ParsedFood],
    aliases: list[dict],
    portions: list[_ParsedPortion],
) -> None:
    """Insert every parsed row into a throwaway database that enforces the
    exact same CHECK/foreign-key constraints as production, proving the
    archive is fully importable before the target database is ever opened."""
    conn = sqlite3.connect(staging_path)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(_schema_table_sql("cnf_reference_foods", "cnf_reference_foods"))
        conn.execute(_schema_table_sql("cnf_reference_aliases", "cnf_reference_aliases"))
        conn.execute(_schema_table_sql("cnf_reference_portions", "cnf_reference_portions"))

        conn.executemany(
            "INSERT INTO cnf_reference_foods "
            "(id, food_code, name_en, name_fr, alternate_name_en, alternate_name_fr, "
            " food_source_code, food_group_code, usda_ndb_code, source_updated_date, "
            " calories_kcal, protein_g, carbs_g, fat_g, fiber_g, sugar_g, saturated_fat_g, sodium_mg) "
            "VALUES (:id, :food_code, :name_en, :name_fr, :alternate_name_en, :alternate_name_fr, "
            " :food_source_code, :food_group_code, :usda_ndb_code, :source_updated_date, "
            " :calories_kcal, :protein_g, :carbs_g, :fat_g, :fiber_g, :sugar_g, :saturated_fat_g, :sodium_mg)",
            [_food_params(food) for food in foods],
        )
        conn.executemany(
            "INSERT INTO cnf_reference_aliases (food_id, language, alias_kind, display_text, search_text) "
            "VALUES (:food_id, :language, :alias_kind, :display_text, :search_text)",
            aliases,
        )
        conn.executemany(
            "INSERT INTO cnf_reference_portions "
            "(food_id, measure_code, label_en, label_fr, gram_weight, source_updated_date) "
            "VALUES (:food_id, :measure_code, :label_en, :label_fr, :gram_weight, :source_updated_date)",
            [
                {
                    "food_id": portion.food_id,
                    "measure_code": portion.measure_code,
                    "label_en": portion.label_en,
                    "label_fr": portion.label_fr,
                    "gram_weight": portion.gram_weight,
                    "source_updated_date": portion.source_updated_date,
                }
                for portion in portions
            ],
        )

        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise CnfImportError(f"Staged import would violate {len(violations)} foreign key(s)")
    finally:
        conn.close()


def _food_params(food: _ParsedFood) -> dict:
    return {
        "id": food.id,
        "food_code": food.food_code,
        "name_en": food.name_en,
        "name_fr": food.name_fr,
        "alternate_name_en": food.alternate_name_en,
        "alternate_name_fr": food.alternate_name_fr,
        "food_source_code": food.food_source_code,
        "food_group_code": food.food_group_code,
        "usda_ndb_code": food.usda_ndb_code,
        "source_updated_date": food.source_updated_date,
        **food.nutrients,
    }


# --- Target-database transactional replace -----------------------------------

def _secure_file(path: Path) -> None:
    for candidate in (path, Path(f"{path}-wal"), Path(f"{path}-shm"), Path(f"{path}-journal")):
        try:
            candidate.chmod(OWNER_FILE_MODE)
        except FileNotFoundError:
            continue


def _latest_manifest(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM cnf_reference_imports ORDER BY id DESC LIMIT 1"
    ).fetchone()


def _delete_previous_generation(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM cnf_reference_foods")


def _insert_foods(conn: sqlite3.Connection, foods: list[_ParsedFood]) -> None:
    conn.executemany(
        "INSERT INTO cnf_reference_foods "
        "(id, food_code, name_en, name_fr, alternate_name_en, alternate_name_fr, "
        " food_source_code, food_group_code, usda_ndb_code, source_updated_date, "
        " calories_kcal, protein_g, carbs_g, fat_g, fiber_g, sugar_g, saturated_fat_g, sodium_mg) "
        "VALUES (:id, :food_code, :name_en, :name_fr, :alternate_name_en, :alternate_name_fr, "
        " :food_source_code, :food_group_code, :usda_ndb_code, :source_updated_date, "
        " :calories_kcal, :protein_g, :carbs_g, :fat_g, :fiber_g, :sugar_g, :saturated_fat_g, :sodium_mg)",
        [_food_params(food) for food in foods],
    )


def _insert_aliases(conn: sqlite3.Connection, aliases: list[dict]) -> None:
    conn.executemany(
        "INSERT INTO cnf_reference_aliases (food_id, language, alias_kind, display_text, search_text) "
        "VALUES (:food_id, :language, :alias_kind, :display_text, :search_text)",
        aliases,
    )


def _insert_portions(conn: sqlite3.Connection, portions: list[_ParsedPortion]) -> None:
    conn.executemany(
        "INSERT INTO cnf_reference_portions "
        "(food_id, measure_code, label_en, label_fr, gram_weight, source_updated_date) "
        "VALUES (:food_id, :measure_code, :label_en, :label_fr, :gram_weight, :source_updated_date)",
        [
            {
                "food_id": portion.food_id,
                "measure_code": portion.measure_code,
                "label_en": portion.label_en,
                "label_fr": portion.label_fr,
                "gram_weight": portion.gram_weight,
                "source_updated_date": portion.source_updated_date,
            }
            for portion in portions
        ],
    )


def _insert_manifest(conn: sqlite3.Connection, manifest: dict) -> None:
    conn.execute(
        "INSERT INTO cnf_reference_imports "
        "(source_version, archive_sha256, archive_size_bytes, food_count, alias_count, "
        " portion_count, excluded_orphan_portion_count, source_food_name_rows, "
        " source_food_source_rows, source_measure_name_rows, source_measure_type_rows, "
        " source_measure_weight_conversion_rows, source_nutrient_amount_rows, "
        " source_nutrient_name_rows, source_nutrient_source_rows, source_cnf_food_group_rows) "
        "VALUES (:source_version, :archive_sha256, :archive_size_bytes, :food_count, :alias_count, "
        " :portion_count, :excluded_orphan_portion_count, :source_food_name_rows, "
        " :source_food_source_rows, :source_measure_name_rows, :source_measure_type_rows, "
        " :source_measure_weight_conversion_rows, :source_nutrient_amount_rows, "
        " :source_nutrient_name_rows, :source_nutrient_source_rows, :source_cnf_food_group_rows)",
        manifest,
    )


def _report_from_manifest_row(row: sqlite3.Row, *, changed: bool) -> ImportReport:
    return ImportReport(
        source_version=row["source_version"],
        archive_sha256=row["archive_sha256"],
        changed=changed,
        food_count=row["food_count"],
        alias_count=row["alias_count"],
        portion_count=row["portion_count"],
        excluded_orphan_portion_count=row["excluded_orphan_portion_count"],
        source_row_counts=MappingProxyType({
            FOOD_NAME: row["source_food_name_rows"],
            FOOD_SOURCE: row["source_food_source_rows"],
            MEASURE_NAME: row["source_measure_name_rows"],
            MEASURE_TYPE: row["source_measure_type_rows"],
            MEASURE_WEIGHT_CONVERSION: row["source_measure_weight_conversion_rows"],
            NUTRIENT_AMOUNT: row["source_nutrient_amount_rows"],
            NUTRIENT_NAME: row["source_nutrient_name_rows"],
            NUTRIENT_SOURCE: row["source_nutrient_source_rows"],
            CNF_FOOD_GROUP: row["source_cnf_food_group_rows"],
        }),
    )


def import_archive(archive_path: Path, database_path: Path) -> ImportReport:
    """Validate and import a CNF 2026 archive into ``database_path``.

    Fully deterministic and offline. Raises :class:`CnfImportError` (or lets a
    lower-level exception propagate) without writing anything if any
    validation fails; a database write only ever happens inside the single
    replace transaction described in the module docstring.
    """
    archive_path = Path(archive_path)
    database_path = Path(database_path)
    database_path.parent.mkdir(parents=True, exist_ok=True)

    archive_bytes = _read_archive_bytes(archive_path)
    archive_sha256 = hashlib.sha256(archive_bytes).hexdigest()
    if EXPECTED_ARCHIVE_SHA256 is not None and archive_sha256 != EXPECTED_ARCHIVE_SHA256:
        raise CnfImportError(
            "Archive checksum does not match the pinned official CNF 2026 release"
        )
    if EXPECTED_ARCHIVE_SIZE_BYTES is not None and len(archive_bytes) != EXPECTED_ARCHIVE_SIZE_BYTES:
        raise CnfImportError(
            "Archive size does not match the pinned official CNF 2026 release"
        )

    foods, aliases, portions, counts = _parse_and_validate_archive(archive_bytes)
    excluded_orphans = counts.pop("_excluded_orphans")

    staging_path = _create_staging_database(database_path)
    try:
        _stage_and_validate(staging_path, foods, aliases, portions)
    finally:
        staging_path.unlink(missing_ok=True)

    manifest = {
        "source_version": SOURCE_VERSION,
        "archive_sha256": archive_sha256,
        "archive_size_bytes": len(archive_bytes),
        "food_count": len(foods),
        "alias_count": len(aliases),
        "portion_count": len(portions),
        "excluded_orphan_portion_count": excluded_orphans,
        "source_food_name_rows": counts[FOOD_NAME],
        "source_food_source_rows": counts[FOOD_SOURCE],
        "source_measure_name_rows": counts[MEASURE_NAME],
        "source_measure_type_rows": counts[MEASURE_TYPE],
        "source_measure_weight_conversion_rows": counts[MEASURE_WEIGHT_CONVERSION],
        "source_nutrient_amount_rows": counts[NUTRIENT_AMOUNT],
        "source_nutrient_name_rows": counts[NUTRIENT_NAME],
        "source_nutrient_source_rows": counts[NUTRIENT_SOURCE],
        "source_cnf_food_group_rows": counts[CNF_FOOD_GROUP],
    }

    conn = sqlite3.connect(database_path, timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.executescript(SCHEMA)

        conn.execute("BEGIN IMMEDIATE")
        try:
            latest = _latest_manifest(conn)
            if (
                latest is not None
                and latest["archive_sha256"] == archive_sha256
                and latest["source_version"] == SOURCE_VERSION
            ):
                conn.execute("ROLLBACK")
                return _report_from_manifest_row(latest, changed=False)

            _delete_previous_generation(conn)
            _insert_foods(conn, foods)
            _insert_aliases(conn, aliases)
            _insert_portions(conn, portions)

            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise CnfImportError(f"Import would violate {len(violations)} foreign key(s)")

            _insert_manifest(conn, manifest)
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()
        _secure_file(database_path)

    inserted = _report_from_manifest_row_dict(manifest)
    return inserted


def _report_from_manifest_row_dict(manifest: dict) -> ImportReport:
    return ImportReport(
        source_version=manifest["source_version"],
        archive_sha256=manifest["archive_sha256"],
        changed=True,
        food_count=manifest["food_count"],
        alias_count=manifest["alias_count"],
        portion_count=manifest["portion_count"],
        excluded_orphan_portion_count=manifest["excluded_orphan_portion_count"],
        source_row_counts=MappingProxyType({
            FOOD_NAME: manifest["source_food_name_rows"],
            FOOD_SOURCE: manifest["source_food_source_rows"],
            MEASURE_NAME: manifest["source_measure_name_rows"],
            MEASURE_TYPE: manifest["source_measure_type_rows"],
            MEASURE_WEIGHT_CONVERSION: manifest["source_measure_weight_conversion_rows"],
            NUTRIENT_AMOUNT: manifest["source_nutrient_amount_rows"],
            NUTRIENT_NAME: manifest["source_nutrient_name_rows"],
            NUTRIENT_SOURCE: manifest["source_nutrient_source_rows"],
            CNF_FOOD_GROUP: manifest["source_cnf_food_group_rows"],
        }),
    )
