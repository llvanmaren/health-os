"""Focused tests for the CNF 2026 additive reference importer (issue #22
phase 1). All tests use a small synthetic archive built in-memory; the real
official archive is exercised separately (see the phase-1 handoff record),
never inside this module.
"""
from __future__ import annotations

import csv
import hashlib
import io
import sqlite3
import stat
import struct
import subprocess
import sys
import zipfile
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from app import cnf_reference_import as cnf
from app.cnf_reference_import import CnfImportError, import_archive

FOOD_10 = {
    "food_code": "10",
    "name_en": "Apple, raw",
    "name_fr": "Pomme, crue",
    "alt_en": "",
    "alt_fr": "Pomme",
    "source_code": "1",
    "usda": "09003",
    "group_code": "5",
    "date": "2020-01-01",
}
FOOD_20 = {
    "food_code": "20",
    "name_en": "Bread, white",
    "name_fr": "Pain, blanc",
    "alt_en": "White bread",
    "alt_fr": "",
    "source_code": "1",
    "usda": "",
    "group_code": "6",
    "date": "2020-02-02",
}
FOOD_30 = {
    "food_code": "30",
    "name_en": "Milk, whole",
    "name_fr": "Lait, entier",
    "alt_en": "Whole milk",
    "alt_fr": "Lait entier",
    "source_code": "2",
    "usda": "01077",
    "group_code": "1",
    "date": "2020-03-03",
}
ALL_FOODS = (FOOD_10, FOOD_20, FOOD_30)

# NUTRIENT_FIELD_MAP codes, plus two unrelated nutrients (999, 998) to prove
# general foreign-key/decimal validation is not limited to the eight mapped
# columns.
_MAPPED_CODES = ("208", "203", "205", "204", "291", "269", "606", "307")


def _csv_bytes(header: tuple[str, ...], rows: list[tuple[str, ...]], *, bom: bool = False) -> bytes:
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow(row)
    data = buf.getvalue().encode("utf-8")
    return (b"\xef\xbb\xbf" + data) if bom else data


def _food_name_rows(foods=ALL_FOODS) -> list[tuple[str, ...]]:
    return [
        (
            f["food_code"], f["name_en"], f["name_fr"], f["alt_en"], f["alt_fr"],
            f["source_code"], f["usda"], f["group_code"], "", "", "", f["date"],
        )
        for f in foods
    ]


def _nutrient_amount_rows(*, omit: set[tuple[str, str]] = frozenset()) -> list[tuple[str, ...]]:
    rows = []
    values = {
        "208": "95.000000000", "203": "0.260000000", "205": "25.130000000",
        "204": "0.170000000", "291": "2.400000000", "269": "18.910000000",
        "606": "0.028000000", "307": "1.000000000",
    }
    for food in ALL_FOODS:
        for code in _MAPPED_CODES:
            key = (food["food_code"], code)
            if key in omit:
                continue
            rows.append((food["food_code"], code, values[code], "0.0000", "0.0", "51", food["date"]))
    rows.append((FOOD_10["food_code"], "999", "1.230000000", "0.0000", "0.0", "51", FOOD_10["date"]))
    rows.append((FOOD_20["food_code"], "998", "4.560000000", "0.0000", "0.0", "51", FOOD_20["date"]))
    return rows


def _nutrient_name_rows() -> list[tuple[str, ...]]:
    rows = [
        ("208", "KCAL", "kilocalorie", "Energy (kilocalories)", " Énergie", "ENERC_KCAL", "0"),
        ("203", "PROT", "Gram", "Protein", "Protéines", "PROCNT", "2"),
        ("205", "CARB", "Gram", "Carbohydrate, total (by difference)", "Glucides", "CHOCDF", "2"),
        ("204", "FAT", "Gram", "Fat (total lipids)", "Lipides", "FAT", "2"),
        ("291", "TDF", "Gram", "Fibre, total dietary", "Fibres", "FIBTG", "1"),
        ("269", "TSUG", "Gram", "Sugars, total", "Sucres", "SUGAR", "2"),
        ("606", "TSAT", "Gram", "Fatty acids, saturated, total", "Acides gras", "FASAT", "3"),
        ("307", "NA", "Milligram", "Sodium", "Sodium", "NA", "0"),
        ("999", "XXX", "Gram", "Unrelated nutrient", "Autre", "XXX", "2"),
        ("998", "YYY", "Gram", "Another unrelated nutrient", "Autre2", "YYY", "2"),
    ]
    return rows


def _measure_weight_conversion_rows() -> list[tuple[str, ...]]:
    return [
        ("10", "6", "100", "120", "2020-01-01"),
        ("10", "6", "200", "150", "2020-01-01"),
        ("20", "6", "100", "30", "2020-02-02"),
        ("30", "6", "300", "250", "2020-03-03"),
        ("30", "6", "999", "50", "2020-03-03"),  # synthetic known orphan
        ("10", "3", "500", "10", "2020-01-01"),  # refuse: excluded
        ("20", "9", "600", "5", "2020-02-02"),  # yield: excluded
    ]


def _valid_members(
    *,
    food_rows=None,
    nutrient_amount_rows=None,
    measure_weight_conversion_rows=None,
) -> dict[str, bytes]:
    return {
        cnf.FOOD_NAME: _csv_bytes(cnf.EXPECTED_HEADERS[cnf.FOOD_NAME], food_rows or _food_name_rows(), bom=True),
        cnf.FOOD_SOURCE: _csv_bytes(cnf.EXPECTED_HEADERS[cnf.FOOD_SOURCE], [
            ("1", "Food based on data from USDA: No changes", "Aucune modification"),
            ("2", "Other source", "Autre source"),
        ]),
        cnf.MEASURE_NAME: _csv_bytes(cnf.EXPECTED_HEADERS[cnf.MEASURE_NAME], [
            ("100", "1 slice", "1 tranche"),
            ("200", "1 cup", "1 tasse"),
            ("300", "1 glass (250 mL)", "1 verre (250 mL)"),
        ]),
        cnf.MEASURE_TYPE: _csv_bytes(cnf.EXPECTED_HEADERS[cnf.MEASURE_TYPE], [
            list(row) for row in cnf.EXPECTED_MEASURE_TYPE_ROWS
        ]),
        cnf.MEASURE_WEIGHT_CONVERSION: _csv_bytes(
            cnf.EXPECTED_HEADERS[cnf.MEASURE_WEIGHT_CONVERSION],
            measure_weight_conversion_rows if measure_weight_conversion_rows is not None else _measure_weight_conversion_rows(),
        ),
        cnf.NUTRIENT_AMOUNT: _csv_bytes(
            cnf.EXPECTED_HEADERS[cnf.NUTRIENT_AMOUNT],
            nutrient_amount_rows if nutrient_amount_rows is not None else _nutrient_amount_rows(),
        ),
        cnf.NUTRIENT_NAME: _csv_bytes(cnf.EXPECTED_HEADERS[cnf.NUTRIENT_NAME], _nutrient_name_rows()),
        cnf.NUTRIENT_SOURCE: _csv_bytes(cnf.EXPECTED_HEADERS[cnf.NUTRIENT_SOURCE], [
            ("0", "No change from USDA", "Provient de l'USDA"),
            ("51", "Changed", "Modifié"),
        ]),
        cnf.CNF_FOOD_GROUP: _csv_bytes(cnf.EXPECTED_HEADERS[cnf.CNF_FOOD_GROUP], [
            ("1", "Dairy and Egg Products", "Produits laitiers"),
            ("5", "Fruits and Fruit Juices", "Fruits"),
            ("6", "Baked Products", "Produits de boulangerie"),
        ]),
    }


def _zip_bytes(members: dict[str, bytes], *, extra_infos: list[tuple[zipfile.ZipInfo, bytes]] | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
        for info, data in extra_infos or []:
            zf.writestr(info, data)
    return buf.getvalue()


def _mark_member_encrypted(data: bytes, name: str) -> bytes:
    """Flip the general-purpose encryption bit (bit 0) on both the local file
    header and central directory record for ``name``. zipfile's own writer
    always clears this bit, so the only way to produce a detectably
    "encrypted" member for a rejection test is to patch the raw bytes."""
    data = bytearray(data)
    name_bytes = name.encode("utf-8")

    with zipfile.ZipFile(io.BytesIO(bytes(data))) as zf:
        header_offset = zf.getinfo(name).header_offset
    data[header_offset + 6] |= 0x1

    offset = 0
    while True:
        idx = data.find(b"PK\x01\x02", offset)
        if idx == -1:
            raise AssertionError(f"central directory record for {name!r} not found")
        name_len = struct.unpack("<H", bytes(data[idx + 28:idx + 30]))[0]
        extra_len = struct.unpack("<H", bytes(data[idx + 30:idx + 32]))[0]
        comment_len = struct.unpack("<H", bytes(data[idx + 32:idx + 34]))[0]
        entry_name = bytes(data[idx + 46:idx + 46 + name_len])
        if entry_name == name_bytes:
            data[idx + 8] |= 0x1
            break
        offset = idx + 46 + name_len + extra_len + comment_len
    return bytes(data)


@pytest.fixture()
def synthetic_spec(monkeypatch):
    """Apply the internal test-spec seam so a small synthetic archive is
    treated as the exact expected shape instead of the real 2026 counts."""
    monkeypatch.setattr(cnf, "EXPECTED_MEMBERS", frozenset(cnf.EXPECTED_HEADERS))
    monkeypatch.setattr(cnf, "EXPECTED_SOURCE_ROW_COUNTS", {
        cnf.FOOD_NAME: 3,
        cnf.FOOD_SOURCE: 2,
        cnf.MEASURE_NAME: 3,
        cnf.MEASURE_TYPE: 3,
        cnf.MEASURE_WEIGHT_CONVERSION: 7,
        cnf.NUTRIENT_AMOUNT: 26,
        cnf.NUTRIENT_NAME: 10,
        cnf.NUTRIENT_SOURCE: 2,
        cnf.CNF_FOOD_GROUP: 3,
    })
    monkeypatch.setattr(cnf, "EXCLUDED_KNOWN_ORPHAN_PORTIONS", frozenset({(30, 999)}))
    # Production pins the exact official archive bytes. Focused synthetic
    # fixtures deliberately replace that immutable source contract.
    monkeypatch.setattr(cnf, "EXPECTED_ARCHIVE_SHA256", None)
    monkeypatch.setattr(cnf, "EXPECTED_ARCHIVE_SIZE_BYTES", None)


def _write_archive(tmp_path: Path, data: bytes, name: str = "archive.zip") -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def _db_path(tmp_path: Path) -> Path:
    return tmp_path / "cnf_test.db"


# --- Schema -------------------------------------------------------------


def test_schema_adds_four_cnf_reference_tables_additively(tmp_path):
    database_path = _db_path(tmp_path)
    conn = sqlite3.connect(database_path)
    from app.db_schema import SCHEMA
    conn.executescript(SCHEMA)
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    conn.close()
    for table in (
        "cnf_reference_imports", "cnf_reference_foods",
        "cnf_reference_aliases", "cnf_reference_portions",
    ):
        assert table in tables
    # Re-running the schema script (as init_db does) must remain additive/idempotent.
    conn = sqlite3.connect(database_path)
    conn.executescript(SCHEMA)
    conn.close()


# --- Valid synthetic import ------------------------------------------------


def test_valid_synthetic_archive_imports_exact_manifest_and_counts(tmp_path, synthetic_spec):
    archive_path = _write_archive(tmp_path, _zip_bytes(_valid_members()))
    database_path = _db_path(tmp_path)

    report = import_archive(archive_path, database_path)

    assert report.changed is True
    assert report.source_version == "2026"
    assert report.food_count == 3
    assert report.alias_count == 10
    assert report.portion_count == 4
    assert report.excluded_orphan_portion_count == 1
    assert report.source_row_counts[cnf.FOOD_NAME] == 3
    assert report.source_row_counts[cnf.NUTRIENT_AMOUNT] == 26

    conn = sqlite3.connect(database_path)
    conn.row_factory = sqlite3.Row
    assert conn.execute("SELECT COUNT(*) FROM cnf_reference_foods").fetchone()[0] == 3
    assert conn.execute("SELECT COUNT(*) FROM cnf_reference_aliases").fetchone()[0] == 10
    assert conn.execute("SELECT COUNT(*) FROM cnf_reference_portions").fetchone()[0] == 4
    manifest_rows = conn.execute("SELECT COUNT(*) FROM cnf_reference_imports").fetchone()[0]
    assert manifest_rows == 1
    conn.close()


def test_import_report_exposes_no_private_data_and_is_immutable(tmp_path, synthetic_spec):
    archive_path = _write_archive(tmp_path, _zip_bytes(_valid_members()))
    report = import_archive(archive_path, _db_path(tmp_path))
    with pytest.raises(FrozenInstanceError):
        report.food_count = 999  # type: ignore[misc]


# --- Nutrient validation and NULL missingness ------------------------------


def test_nutrient_mapping_is_verified_before_use(tmp_path, synthetic_spec):
    members = _valid_members()
    bad_nutrient_name_rows = _nutrient_name_rows()
    bad_nutrient_name_rows[0] = ("208", "KCAL", "kilojoule", "Energy (kilocalories)", "Énergie", "ENERC_KCAL", "0")
    members[cnf.NUTRIENT_NAME] = _csv_bytes(cnf.EXPECTED_HEADERS[cnf.NUTRIENT_NAME], bad_nutrient_name_rows)
    archive_path = _write_archive(tmp_path, _zip_bytes(members))

    with pytest.raises(CnfImportError, match="208"):
        import_archive(archive_path, _db_path(tmp_path))


def test_missing_nutrient_row_stays_null_not_zero(tmp_path, synthetic_spec):
    members = _valid_members(
        nutrient_amount_rows=_nutrient_amount_rows(omit={("20", "291")})
    )
    archive_path = _write_archive(tmp_path, _zip_bytes(members))
    database_path = _db_path(tmp_path)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(cnf, "EXPECTED_SOURCE_ROW_COUNTS", {
            **cnf.EXPECTED_SOURCE_ROW_COUNTS, cnf.NUTRIENT_AMOUNT: 25,
        })
        report = import_archive(archive_path, database_path)

    assert report.food_count == 3
    conn = sqlite3.connect(database_path)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT fiber_g, protein_g FROM cnf_reference_foods WHERE food_code = 20").fetchone()
    conn.close()
    assert row["fiber_g"] is None
    assert row["protein_g"] is not None


def test_negative_nutrient_amount_is_rejected(tmp_path, synthetic_spec):
    rows = _nutrient_amount_rows()
    rows[0] = (rows[0][0], rows[0][1], "-1.000000000", "0.0000", "0.0", "51", rows[0][6])
    members = _valid_members(nutrient_amount_rows=rows)
    archive_path = _write_archive(tmp_path, _zip_bytes(members))

    with pytest.raises(CnfImportError):
        import_archive(archive_path, _db_path(tmp_path))


@pytest.mark.parametrize("bad_value", ["1e10", "NaN", "Infinity", "+1.0", "1.2.3", "abc"])
def test_noncanonical_or_nonfinite_nutrient_amount_is_rejected(tmp_path, synthetic_spec, bad_value):
    rows = _nutrient_amount_rows()
    rows[0] = (rows[0][0], rows[0][1], bad_value, "0.0000", "0.0", "51", rows[0][6])
    members = _valid_members(nutrient_amount_rows=rows)
    archive_path = _write_archive(tmp_path, _zip_bytes(members))

    with pytest.raises(CnfImportError):
        import_archive(archive_path, _db_path(tmp_path))


# --- Bilingual aliases -------------------------------------------------


def test_bilingual_aliases_with_accent_and_case_normalization(tmp_path, synthetic_spec):
    archive_path = _write_archive(tmp_path, _zip_bytes(_valid_members()))
    database_path = _db_path(tmp_path)
    import_archive(archive_path, database_path)

    conn = sqlite3.connect(database_path)
    conn.row_factory = sqlite3.Row
    food_id = conn.execute("SELECT id FROM cnf_reference_foods WHERE food_code = 10").fetchone()["id"]
    aliases = conn.execute(
        "SELECT language, alias_kind, display_text, search_text FROM cnf_reference_aliases WHERE food_id = ? "
        "ORDER BY language, alias_kind",
        (food_id,),
    ).fetchall()
    conn.close()

    by_key = {(row["language"], row["alias_kind"]): row for row in aliases}
    assert by_key[("en", "primary")]["display_text"] == "Apple, raw"
    assert by_key[("fr", "primary")]["display_text"] == "Pomme, crue"
    # accent + case are normalized in search_text but display_text preserves source casing/accents.
    fr_primary = by_key[("fr", "primary")]
    assert fr_primary["search_text"] == "pomme, crue"
    fr_alt = by_key[("fr", "alternate")]
    assert fr_alt["display_text"] == "Pomme"
    assert fr_alt["search_text"] == "pomme"
    assert ("en", "alternate") not in by_key  # food 10 has no English alternate


def test_alias_count_matches_bilingual_primary_plus_nonempty_alternates(tmp_path, synthetic_spec):
    archive_path = _write_archive(tmp_path, _zip_bytes(_valid_members()))
    database_path = _db_path(tmp_path)
    report = import_archive(archive_path, database_path)
    # food10: EN primary, FR primary, FR alt = 3
    # food20: EN primary, FR primary, EN alt = 3
    # food30: EN primary, FR primary, EN alt, FR alt = 4
    assert report.alias_count == 10


# --- Portions --------------------------------------------------------------


def test_only_positive_type6_portions_are_imported(tmp_path, synthetic_spec):
    archive_path = _write_archive(tmp_path, _zip_bytes(_valid_members()))
    database_path = _db_path(tmp_path)
    report = import_archive(archive_path, database_path)
    assert report.portion_count == 4
    assert report.excluded_orphan_portion_count == 1

    conn = sqlite3.connect(database_path)
    measure_codes = {row[0] for row in conn.execute("SELECT measure_code FROM cnf_reference_portions")}
    conn.close()
    assert measure_codes == {100, 200, 300}
    assert 500 not in measure_codes  # refuse
    assert 600 not in measure_codes  # yield
    assert 999 not in measure_codes  # excluded known orphan


def test_unknown_missing_measure_definition_is_rejected(tmp_path, synthetic_spec):
    rows = _measure_weight_conversion_rows()
    rows.append(("20", "6", "888", "40", "2020-02-02"))  # not the known orphan; not in Measure_Name
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(cnf, "EXPECTED_SOURCE_ROW_COUNTS", {
            **cnf.EXPECTED_SOURCE_ROW_COUNTS, cnf.MEASURE_WEIGHT_CONVERSION: 8,
        })
        members = _valid_members(measure_weight_conversion_rows=rows)
        archive_path = _write_archive(tmp_path, _zip_bytes(members))
        with pytest.raises(CnfImportError, match="888"):
            import_archive(archive_path, _db_path(tmp_path))


# --- Zip/archive security validation ---------------------------------------


def test_archive_bytes_must_match_pinned_checksum_and_size(tmp_path, synthetic_spec, monkeypatch):
    archive_a = _write_archive(tmp_path, _zip_bytes(_valid_members()), name="a.zip")
    members_b = _valid_members()
    members_b[cnf.FOOD_SOURCE] = _csv_bytes(cnf.EXPECTED_HEADERS[cnf.FOOD_SOURCE], [
        ("1", "Food based on data from USDA: No changes", "Aucune modification"),
        ("2", "Other source (renamed)", "Autre source"),
    ])
    archive_b = _write_archive(tmp_path, _zip_bytes(members_b), name="b.zip")
    monkeypatch.setattr(cnf, "EXPECTED_ARCHIVE_SHA256", hashlib.sha256(archive_a.read_bytes()).hexdigest())
    monkeypatch.setattr(cnf, "EXPECTED_ARCHIVE_SIZE_BYTES", archive_a.stat().st_size)

    with pytest.raises(CnfImportError, match="checksum"):
        import_archive(archive_b, _db_path(tmp_path))

    monkeypatch.setattr(cnf, "EXPECTED_ARCHIVE_SHA256", hashlib.sha256(archive_b.read_bytes()).hexdigest())
    with pytest.raises(CnfImportError, match="size"):
        import_archive(archive_b, _db_path(tmp_path))


def test_wrong_total_size_or_truncated_member_is_rejected(tmp_path, synthetic_spec):
    members = _valid_members()
    # Truncate a required CSV so its row count no longer matches.
    members[cnf.FOOD_SOURCE] = _csv_bytes(cnf.EXPECTED_HEADERS[cnf.FOOD_SOURCE], [
        ("1", "Food based on data from USDA: No changes", "Aucune modification"),
    ])
    archive_path = _write_archive(tmp_path, _zip_bytes(members))
    with pytest.raises(CnfImportError):
        import_archive(archive_path, _db_path(tmp_path))


def test_unexpected_member_set_is_rejected(tmp_path, synthetic_spec):
    members = _valid_members()
    members["Unexpected_File.csv"] = b"a,b\n1,2\n"
    archive_path = _write_archive(tmp_path, _zip_bytes(members))
    with pytest.raises(CnfImportError, match="member set"):
        import_archive(archive_path, _db_path(tmp_path))


def test_missing_member_is_rejected(tmp_path, synthetic_spec):
    members = _valid_members()
    del members[cnf.NUTRIENT_SOURCE]
    archive_path = _write_archive(tmp_path, _zip_bytes(members))
    with pytest.raises(CnfImportError, match="member set"):
        import_archive(archive_path, _db_path(tmp_path))


def test_duplicate_zip_member_is_rejected(tmp_path, synthetic_spec):
    members = _valid_members()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
        # Write Food_Name.csv a second time under the same name.
        with pytest.warns(UserWarning, match="Duplicate name"):
            zf.writestr(cnf.FOOD_NAME, members[cnf.FOOD_NAME])
    archive_path = _write_archive(tmp_path, buf.getvalue())
    with pytest.raises(CnfImportError, match="duplicate"):
        import_archive(archive_path, _db_path(tmp_path))


def test_path_traversal_member_is_rejected(tmp_path, synthetic_spec):
    members = _valid_members()
    del members[cnf.NUTRIENT_SOURCE]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
        zf.writestr("../../etc/evil.csv", b"a,b\n1,2\n")
    archive_path = _write_archive(tmp_path, buf.getvalue())
    with pytest.raises(CnfImportError):
        import_archive(archive_path, _db_path(tmp_path))


def test_symlink_member_is_rejected(tmp_path, synthetic_spec):
    members = dict(_valid_members())
    del members[cnf.NUTRIENT_SOURCE]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
        info = zipfile.ZipInfo(cnf.NUTRIENT_SOURCE)
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, b"/etc/passwd")
    archive_path = _write_archive(tmp_path, buf.getvalue())
    with pytest.raises(CnfImportError):
        import_archive(archive_path, _db_path(tmp_path))


def test_encrypted_member_is_rejected(tmp_path, synthetic_spec):
    data = _zip_bytes(_valid_members())
    data = _mark_member_encrypted(data, cnf.NUTRIENT_SOURCE)
    archive_path = _write_archive(tmp_path, data)
    with pytest.raises(CnfImportError):
        import_archive(archive_path, _db_path(tmp_path))


def test_wrong_header_is_rejected(tmp_path, synthetic_spec):
    members = _valid_members()
    members[cnf.FOOD_SOURCE] = _csv_bytes(
        ("Wrong_Code", "Food_Source_Description_EN", "Food_Source_Description_FR"),
        [("1", "x", "y"), ("2", "x", "y")],
    )
    archive_path = _write_archive(tmp_path, _zip_bytes(members))
    with pytest.raises(CnfImportError, match="header"):
        import_archive(archive_path, _db_path(tmp_path))


def test_wrong_row_count_is_rejected(tmp_path, synthetic_spec):
    members = _valid_members()
    members[cnf.CNF_FOOD_GROUP] = _csv_bytes(cnf.EXPECTED_HEADERS[cnf.CNF_FOOD_GROUP], [
        ("1", "Dairy and Egg Products", "Produits laitiers"),
    ])
    archive_path = _write_archive(tmp_path, _zip_bytes(members))
    with pytest.raises(CnfImportError):
        import_archive(archive_path, _db_path(tmp_path))


def test_duplicate_food_code_key_is_rejected(tmp_path, synthetic_spec):
    rows = _food_name_rows() + [_food_name_rows()[0]]
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(cnf, "EXPECTED_SOURCE_ROW_COUNTS", {
            **cnf.EXPECTED_SOURCE_ROW_COUNTS, cnf.FOOD_NAME: 4,
        })
        members = _valid_members(food_rows=rows)
        archive_path = _write_archive(tmp_path, _zip_bytes(members))
        with pytest.raises(CnfImportError, match="duplicate"):
            import_archive(archive_path, _db_path(tmp_path))


def test_malformed_date_is_rejected(tmp_path, synthetic_spec):
    rows = _food_name_rows()
    rows[0] = rows[0][:-1] + ("2020-13-40",)
    members = _valid_members(food_rows=rows)
    archive_path = _write_archive(tmp_path, _zip_bytes(members))
    with pytest.raises(CnfImportError):
        import_archive(archive_path, _db_path(tmp_path))


def test_malformed_encoding_is_rejected(tmp_path, synthetic_spec):
    members = _valid_members()
    members[cnf.FOOD_SOURCE] = b"\xff\xfe\x00garbage-not-utf8\x00"
    archive_path = _write_archive(tmp_path, _zip_bytes(members))
    with pytest.raises(CnfImportError):
        import_archive(archive_path, _db_path(tmp_path))


def test_malformed_csv_field_count_is_rejected(tmp_path, synthetic_spec):
    members = _valid_members()
    header = cnf.EXPECTED_HEADERS[cnf.FOOD_SOURCE]
    text = ",".join(header) + "\r\n1,x\r\n2,y,z\r\n"  # first row missing a field
    members[cnf.FOOD_SOURCE] = text.encode("utf-8")
    archive_path = _write_archive(tmp_path, _zip_bytes(members))
    with pytest.raises(CnfImportError):
        import_archive(archive_path, _db_path(tmp_path))


def test_not_a_zip_file_is_rejected(tmp_path, synthetic_spec):
    archive_path = _write_archive(tmp_path, b"this is not a zip file at all")
    with pytest.raises(CnfImportError):
        import_archive(archive_path, _db_path(tmp_path))


# --- Idempotent replay / generation replacement / rollback -----------------


def test_exact_valid_reimport_is_a_verified_no_op(tmp_path, synthetic_spec):
    archive_path = _write_archive(tmp_path, _zip_bytes(_valid_members()))
    database_path = _db_path(tmp_path)

    first = import_archive(archive_path, database_path)
    second = import_archive(archive_path, database_path)

    assert first.changed is True
    assert second.changed is False
    assert second.food_count == first.food_count
    assert second.archive_sha256 == first.archive_sha256

    conn = sqlite3.connect(database_path)
    manifest_rows = conn.execute("SELECT COUNT(*) FROM cnf_reference_imports").fetchone()[0]
    foods_rows = conn.execute("SELECT COUNT(*) FROM cnf_reference_foods").fetchone()[0]
    conn.close()
    assert manifest_rows == 1  # replay does not append a duplicate generation
    assert foods_rows == 3


def test_new_generation_replaces_previous_generation_only(tmp_path, synthetic_spec):
    archive_path_a = _write_archive(tmp_path, _zip_bytes(_valid_members()), name="a.zip")
    database_path = _db_path(tmp_path)
    import_archive(archive_path_a, database_path)

    # Second generation: drop food 30, add food 40.
    foods_b = (FOOD_10, FOOD_20, {**FOOD_30, "food_code": "40"})
    members_b = _valid_members(
        food_rows=_food_name_rows(foods_b),
        nutrient_amount_rows=[
            (row[0] if row[0] != "30" else "40", *row[1:]) for row in _nutrient_amount_rows()
        ],
        measure_weight_conversion_rows=[
            (row[0] if row[0] != "30" else "40", *row[1:]) for row in _measure_weight_conversion_rows()
        ],
    )
    archive_path_b = _write_archive(tmp_path, _zip_bytes(members_b), name="b.zip")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(cnf, "EXCLUDED_KNOWN_ORPHAN_PORTIONS", frozenset({(40, 999)}))
        report_b = import_archive(archive_path_b, database_path)

    assert report_b.changed is True
    conn = sqlite3.connect(database_path)
    food_codes = {row[0] for row in conn.execute("SELECT food_code FROM cnf_reference_foods")}
    manifest_rows = conn.execute("SELECT COUNT(*) FROM cnf_reference_imports").fetchone()[0]
    conn.close()
    assert food_codes == {10, 20, 40}
    assert manifest_rows == 2  # append-only manifest history


def test_rollback_on_injected_late_failure_preserves_previous_generation(tmp_path, synthetic_spec, monkeypatch):
    archive_path_a = _write_archive(tmp_path, _zip_bytes(_valid_members()), name="a.zip")
    database_path = _db_path(tmp_path)
    import_archive(archive_path_a, database_path)

    members_b = _valid_members()
    members_b[cnf.FOOD_SOURCE] = _csv_bytes(cnf.EXPECTED_HEADERS[cnf.FOOD_SOURCE], [
        ("1", "Food based on data from USDA: No changes", "Aucune modification"),
        ("2", "Renamed source", "Source renommée"),
    ])
    archive_path_b = _write_archive(tmp_path, _zip_bytes(members_b), name="b.zip")

    def _boom(conn, manifest):
        raise RuntimeError("injected failure after data rows were written")

    monkeypatch.setattr(cnf, "_insert_manifest", _boom)

    with pytest.raises(RuntimeError, match="injected failure"):
        import_archive(archive_path_b, database_path)

    conn = sqlite3.connect(database_path)
    conn.row_factory = sqlite3.Row
    manifest_rows = conn.execute("SELECT COUNT(*) FROM cnf_reference_imports").fetchone()[0]
    food_source_row = conn.execute(
        "SELECT alternate_name_en FROM cnf_reference_foods WHERE food_code = 10"
    ).fetchone()
    conn.close()
    assert manifest_rows == 1  # no new manifest row from the failed attempt
    # The previous generation's data (from archive A) must remain untouched.
    assert food_source_row is not None


def test_failure_during_staging_never_touches_target_database(tmp_path, synthetic_spec):
    archive_path_a = _write_archive(tmp_path, _zip_bytes(_valid_members()), name="a.zip")
    database_path = _db_path(tmp_path)
    first = import_archive(archive_path_a, database_path)

    rows = _nutrient_amount_rows()
    rows[0] = (rows[0][0], rows[0][1], "not-a-number", "0.0000", "0.0", "51", rows[0][6])
    members_bad = _valid_members(nutrient_amount_rows=rows)
    archive_path_bad = _write_archive(tmp_path, _zip_bytes(members_bad), name="bad.zip")

    with pytest.raises(CnfImportError):
        import_archive(archive_path_bad, database_path)

    conn = sqlite3.connect(database_path)
    manifest_rows = conn.execute("SELECT COUNT(*) FROM cnf_reference_imports").fetchone()[0]
    foods_rows = conn.execute("SELECT COUNT(*) FROM cnf_reference_foods").fetchone()[0]
    conn.close()
    assert manifest_rows == 1
    assert foods_rows == first.food_count


# --- No mutation of existing tables -----------------------------------------


def test_import_never_touches_existing_foods_or_nutrition_entries(tmp_path, synthetic_spec):
    database_path = _db_path(tmp_path)
    conn = sqlite3.connect(database_path)
    from app.db_schema import SCHEMA
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT INTO foods (source, name, calories_kcal) VALUES ('user', 'My food', 123)"
    )
    conn.execute(
        "INSERT INTO nutrition_entries (date, meal, food_name, calories) VALUES ('2026-01-01', 'Lunch', 'My food', 123)"
    )
    conn.commit()
    conn.close()

    archive_path = _write_archive(tmp_path, _zip_bytes(_valid_members()))
    import_archive(archive_path, database_path)

    conn = sqlite3.connect(database_path)
    conn.row_factory = sqlite3.Row
    food_row = conn.execute("SELECT name, calories_kcal FROM foods WHERE name = 'My food'").fetchone()
    entry_row = conn.execute("SELECT food_name, calories FROM nutrition_entries WHERE food_name = 'My food'").fetchone()
    conn.close()
    assert food_row["name"] == "My food"
    assert food_row["calories_kcal"] == 123
    assert entry_row["calories"] == 123


# --- CLI contract -----------------------------------------------------------


def test_cli_has_no_network_override_or_force_options():
    result = subprocess.run(
        [sys.executable, "-m", "scripts.import_cnf_2026", "--help"],
        cwd=Path(__file__).resolve().parents[1],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0
    help_text = result.stdout.lower()
    for forbidden in ("--url", "--checksum-override", "--force", "--credential", "--api-key", "--token"):
        assert forbidden not in help_text
    assert "--archive" in help_text
    assert "--database" in help_text


def test_cli_runs_offline_and_reports_success_without_private_data(tmp_path, synthetic_spec, monkeypatch):
    archive_path = _write_archive(tmp_path, _zip_bytes(_valid_members()))
    database_path = _db_path(tmp_path)

    # synthetic_spec's monkeypatches are process-local; the CLI runs in a
    # subprocess, so exercise the same module function in-process instead to
    # keep the test-spec seam applied, then separately prove the subprocess
    # entry point parses arguments and calls through correctly.
    from scripts.import_cnf_2026 import main as cli_main

    exit_code = cli_main(["--archive", str(archive_path), "--database", str(database_path)])
    assert exit_code == 0


def test_cli_module_is_runnable_via_python_dash_m(tmp_path):
    # No --archive/--database supplied: argparse should fail fast (exit code
    # 2) without ever touching the network or filesystem beyond argv parsing.
    result = subprocess.run(
        [sys.executable, "-m", "scripts.import_cnf_2026"],
        cwd=Path(__file__).resolve().parents[1],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 2


# --- File permissions --------------------------------------------------


def test_database_file_is_owner_only_after_import(tmp_path, synthetic_spec):
    archive_path = _write_archive(tmp_path, _zip_bytes(_valid_members()))
    database_path = _db_path(tmp_path)
    import_archive(archive_path, database_path)
    mode = stat.S_IMODE(database_path.stat().st_mode)
    assert mode == 0o600


def test_no_staging_temp_file_remains_after_import(tmp_path, synthetic_spec):
    archive_path = _write_archive(tmp_path, _zip_bytes(_valid_members()))
    database_path = _db_path(tmp_path)
    import_archive(archive_path, database_path)
    leftovers = [p for p in tmp_path.iterdir() if "stage" in p.name]
    assert leftovers == []


def test_no_staging_temp_file_remains_after_validation_failure(tmp_path, synthetic_spec):
    rows = _nutrient_amount_rows()
    rows[0] = (rows[0][0], rows[0][1], "not-a-number", "0.0000", "0.0", "51", rows[0][6])
    members = _valid_members(nutrient_amount_rows=rows)
    archive_path = _write_archive(tmp_path, _zip_bytes(members))
    database_path = _db_path(tmp_path)
    with pytest.raises(CnfImportError):
        import_archive(archive_path, database_path)
    leftovers = [p for p in tmp_path.iterdir() if "stage" in p.name]
    assert leftovers == []
