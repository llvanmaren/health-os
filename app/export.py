"""One read-only export of everything Health OS holds about its owner.

Health OS is a single-owner app, so "export my data" is the whole database
minus the few tables that are not the owner's own record. The table list is
*derived* from ``sqlite_master`` at request time rather than written down, so a
table added by a later slice is exported the day it ships and can never be
silently left out of the file. The only written-down list is the exclusions,
and each one carries the reason it is not in the export.

Nothing here writes. The caller supplies a read-only connection; this module
only runs ``SELECT``s against it and returns plain Python values.
"""
from __future__ import annotations

import base64
import re
import sqlite3
from datetime import date

from .clock import server_now

# Bumped only when the *shape* of the file changes (the envelope keys or how a
# row is represented), never when a table is added or removed — a reader keyed
# to this number must not be invalidated by ordinary schema growth.
SCHEMA_VERSION = 1

# The four Canadian Nutrient File tables share one reason.
_CNF_REASON = (
    "Shared public reference data (Canadian Nutrient File), not the owner's own "
    "record. It is large, identical for everyone, and re-importable from the "
    "published source; anything the owner actually logged or saved from it is "
    "already in nutrition_entries, foods and personal_food_versions."
)

# Every table the export deliberately leaves out, with the reason. Anything not
# named here is exported in full.
EXCLUDED_TABLES: dict[str, str] = {
    "auth_sessions": (
        "Authentication material: session hashes and CSRF tokens. Exporting it "
        "would put live credentials in a file the owner carries around, and it "
        "holds no health data."
    ),
    "vision_spend_reservations": (
        "Spend-ledger internals for the photo vision gateway — reservations, "
        "monthly caps and token counts. Cost accounting, not the owner's record."
    ),
    "coaching_note_generations": (
        "Spend-ledger internals for the optional weekly note — the per-week "
        "reservation, cap and token counts, plus a cached rephrasing of numbers "
        "the export already contains in full."
    ),
    "cnf_reference_imports": _CNF_REASON,
    "cnf_reference_foods": _CNF_REASON,
    "cnf_reference_aliases": _CNF_REASON,
    "cnf_reference_portions": _CNF_REASON,
}

# Settings keys withheld from the exported ``app_settings`` rows. Matched as a
# pattern rather than a fixed list so a credential key a later slice introduces
# is withheld by default instead of leaking until somebody remembers to add it.
CREDENTIAL_SETTING_KEY = re.compile(r"password|secret|token|credential|_hash\b|\bhash_", re.IGNORECASE)

SETTINGS_TABLE = "app_settings"


def export_filename(today: date | None = None) -> str:
    """``health-os-export-YYYY-MM-DD.json``, dated in the owner's own timezone."""
    day = today or server_now().date()
    return f"health-os-export-{day.isoformat()}.json"


def owner_tables(conn: sqlite3.Connection) -> list[str]:
    """Every real table in this database that belongs in the owner's export.

    Derived from the live schema, so a new table is included automatically.
    SQLite's own bookkeeping tables (``sqlite_sequence`` and friends) are not
    application data and are reserved names the owner cannot create.
    """
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [row[0] for row in rows if row[0] not in EXCLUDED_TABLES]


def _json_value(value: object) -> object:
    """A plain JSON value. Column text is returned verbatim, never reparsed.

    A ``snapshot_json`` column stays the exact string the application stored:
    re-encoding it here would make the export disagree with the row it came
    from. Only ``bytes`` need a representation of their own, and no current
    column is declared BLOB.
    """
    if isinstance(value, bytes):
        return {"base64": base64.b64encode(value).decode("ascii")}
    return value


def _withhold(table: str, row: dict) -> bool:
    return table == SETTINGS_TABLE and bool(CREDENTIAL_SETTING_KEY.search(str(row.get("key", ""))))


def table_rows(conn: sqlite3.Connection, table: str) -> list[dict]:
    """Every row of one table, oldest first, as column-name keyed dicts."""
    cursor = conn.execute(f'SELECT * FROM "{table}" ORDER BY _rowid_')
    columns = [description[0] for description in cursor.description]
    rows = []
    for record in cursor:
        row = {column: _json_value(value) for column, value in zip(columns, record)}
        if not _withhold(table, row):
            rows.append(row)
    return rows


def build_export(conn: sqlite3.Connection) -> dict:
    """The whole export payload. Read-only; writes nothing anywhere."""
    tables = owner_tables(conn)
    return {
        "app": "personal-health-os",
        "schema_version": SCHEMA_VERSION,
        "exported_at": server_now().isoformat(),
        # The file says what it does not contain, so a reader never has to
        # guess whether a missing table is an omission or a decision.
        "excluded_tables": dict(sorted(EXCLUDED_TABLES.items())),
        "withheld_settings_keys": (
            "app_settings rows whose key names a password, secret, token or hash "
            "are withheld; every other setting is exported."
        ),
        "tables": {table: table_rows(conn, table) for table in tables},
    }
