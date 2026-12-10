from __future__ import annotations

from contextlib import closing

import os
import re
import sqlite3
from pathlib import Path

from .db_schema import SCHEMA

DB_PATH = Path(os.environ.get("HEALTH_OS_DB", "health_os.db"))



# Additive columns introduced after the original nutrition_entries table shipped.
# Each is (column_name, column_definition) and is only applied when missing so
# existing production databases migrate forward without data loss or downtime.
_NUTRITION_ENTRY_ADDITIONS = [
    # ``meal`` predates guarded migrations, but including it makes startup
    # robust for very early/minimal databases where CREATE TABLE IF NOT EXISTS
    # cannot fill in missing legacy columns.
    ("meal", "TEXT NOT NULL DEFAULT 'Snacks'"),
    ("sugar_g", "REAL NOT NULL DEFAULT 0"),
    ("saturated_fat_g", "REAL NOT NULL DEFAULT 0"),
    ("sodium_mg", "REAL NOT NULL DEFAULT 0"),
    ("food_id", "INTEGER"),
    ("source", "TEXT NOT NULL DEFAULT 'manual'"),
]

# Additive columns for the favorites/one-tap-reuse slice. Applied only when
# missing so existing catalogs pick up the flag (default 0) and remember the
# last-logged portion (used to pre-fill the review sheet) without data loss.
_FOOD_ADDITIONS = [
    ("is_favorite", "INTEGER NOT NULL DEFAULT 0"),
    ("last_quantity", "REAL"),
    ("last_unit", "TEXT NOT NULL DEFAULT ''"),
    # CNF reference-food promotion (issue #22 phase 2). Both are nullable and
    # populated only for source='cnf' rows; every pre-existing user/OFF/USDA
    # row simply has them NULL, never an assumed value.
    ("source_version", "TEXT"),
    ("source_updated_at", "TEXT"),
]


# Additive columns for the owner's own weekly weight target (S13). Both are
# nullable with no default, so every existing revision keeps reading as "target
# not answered" and no stored row changes meaning. SQLite cannot attach a CHECK
# through ALTER TABLE, so the bounds live in the CREATE TABLE (new databases)
# and app/coaching_profile.py fails closed on read for everything else.
_COACHING_PROFILE_ADDITIONS = [
    ("target_rate_kg_per_week", "REAL"),
    ("goal_weight_kg", "REAL"),
]

# S22 (code review N7): the client's own name for one intended cardio session,
# so a double-tapped Save logs one walk. Nullable, with the same bounds the
# CREATE TABLE in db_schema.py states, so a database that gains the column by
# ALTER TABLE ends up with the same column definition a fresh one is created
# with. Every session logged before S22 keeps a NULL, which the unique index
# below ignores.
_CARDIO_SESSION_ADDITIONS = [
    ("idempotency_key",
     "TEXT CHECK (idempotency_key IS NULL OR length(idempotency_key) BETWEEN 8 AND 200)"),
]


# S42: the same replay key for a workout save. A Finish whose reply is lost is
# sent again with the key it was first sent with, and the second request finds
# the workout the first one stored. Nullable and bounded like cardio's. Unlike
# cardio it is never written into the CREATE TABLE in db_schema.py: workouts
# predates it, so every database -- fresh or old -- gains it by this ALTER and
# the original table definition stays byte-for-byte what it was.
_WORKOUT_ADDITIONS = [
    ("idempotency_key",
     "TEXT CHECK (idempotency_key IS NULL OR length(idempotency_key) BETWEEN 8 AND 200)"),
]


def connect() -> sqlite3.Connection:
    """Return a caller-owned connection; transaction exit alone does not close it.

    App-owned scopes use ``with closing(connect()) as conn, conn:`` so native
    commit/rollback completes before deterministic close. Direct callers retain
    their existing cursor lifetime and must close explicitly.
    """
    conn = sqlite3.connect(DB_PATH, timeout=5.0)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        _secure_database_file_permissions()
        return conn
    except BaseException:
        conn.close()
        raise


def connect_read_only() -> sqlite3.Connection:
    """Open the existing database without creating files or permitting writes."""
    uri = DB_PATH.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA query_only = ON")
        return conn
    except BaseException:
        conn.close()
        raise


def ping(timeout: float = 1.0) -> None:
    """Prove the database opens and its first page reads; raise if it does not.

    Used by the public ``/api/health`` check, so it is read-only, creates no
    file, and reads no row of anyone's data: ``sqlite_master`` is the schema
    catalogue, and touching it makes SQLite read and validate the file header
    (a bare ``SELECT 1`` never opens the file at all). ``timeout`` bounds the
    wait for a lock.
    """
    uri = DB_PATH.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=timeout)) as conn:
        conn.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)}")
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()


def _secure_database_file_permissions() -> None:
    """Correct the database and any existing SQLite sidecars to owner-only."""
    for path in (
        DB_PATH,
        Path(f"{DB_PATH}-wal"),
        Path(f"{DB_PATH}-shm"),
        Path(f"{DB_PATH}-journal"),
    ):
        try:
            path.chmod(0o600)
        except FileNotFoundError:
            continue


def _ensure_columns(conn: sqlite3.Connection, table: str, additions: list[tuple[str, str]]) -> None:
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    for name, definition in additions:
        if name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")


# --- Pantry unit CHECK widening (issue #169 / v76) ---------------------------
#
# The pre-v76 CHECK constraints hard-coded the seven canonical units (plus blank
# for shopping). SQLite cannot alter a CHECK in place, so the two tables are
# rebuilt to accept bounded ``custom:<text>`` keys as well. The rebuild copies
# every column verbatim — ids, timestamps, quantities, thresholds, targets,
# notes, checked state — and restores the AUTOINCREMENT counter, so no id can
# ever be reissued to a different row than the one a receipt already names.
#
# ``pantry_adjustments`` and the immutable ``shopping_purchase_receipts`` are
# never touched. If an existing row holds a unit this contract cannot explain,
# the migration aborts atomically rather than guessing what the user meant.

# Explicit column lists: the copy must be by name, never ``SELECT *``, so a
# column added later can never be silently transposed into the wrong slot.
_UNIT_TABLE_COLUMNS = {
    "pantry_items": (
        "id", "food_id", "name", "category", "unit", "current_quantity",
        "reorder_threshold", "target_quantity", "quality_notes", "active",
        "created_at", "updated_at",
    ),
    "shopping_list_items": (
        "id", "name", "quantity", "unit", "quality_notes", "checked",
        "created_at", "updated_at",
    ),
}

_SCHEMA_INDEX_RE = re.compile(
    r"CREATE INDEX IF NOT EXISTS\s+\w+\s+ON\s+(\w+)\s*\([^)]*\)", re.IGNORECASE
)


class PantryUnitMigrationError(RuntimeError):
    """A pre-v76 row holds a unit the contract refuses to reinterpret."""


def _schema_table_sql(table: str, new_name: str) -> str:
    """Recover one table definition from SCHEMA so the rebuild has one source."""
    marker = f"CREATE TABLE IF NOT EXISTS {table} ("
    start = SCHEMA.index(marker)
    cursor = SCHEMA.index("(", start)
    depth = 0
    in_string = False
    while cursor < len(SCHEMA):
        character = SCHEMA[cursor]
        if in_string:
            in_string = character != "'"
        elif character == "'":
            in_string = True
        elif character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
            if depth == 0:
                body = SCHEMA[SCHEMA.index("(", start): cursor + 1]
                return f"CREATE TABLE {new_name} {body}"
        cursor += 1
    raise PantryUnitMigrationError(f"Could not read the {table} definition from SCHEMA")


def _schema_index_sql(table: str) -> list[str]:
    return [
        match.group(0)
        for match in _SCHEMA_INDEX_RE.finditer(SCHEMA)
        if match.group(1) == table
    ]


_V75_UNIT_CHECKS = {
    "pantry_items": "CHECK (unit IN ('g', 'kg', 'ml', 'l', 'item', 'serving', 'package'))",
    "shopping_list_items": "CHECK (unit IN ('', 'g', 'kg', 'ml', 'l', 'item', 'serving', 'package'))",
}

_V76_UNIT_CHECKS = {
    "pantry_items": """CHECK (
    unit IN ('g', 'kg', 'ml', 'l', 'item', 'serving', 'package')
    OR (unit LIKE 'custom:_%' AND length(unit) <= 47
        AND substr(unit, 8) = trim(substr(unit, 8)))
  )""",
    "shopping_list_items": """CHECK (
    unit IN ('', 'g', 'kg', 'ml', 'l', 'item', 'serving', 'package')
    OR (unit LIKE 'custom:_%' AND length(unit) <= 47
        AND substr(unit, 8) = trim(substr(unit, 8)))
  )""",
}

_SQL_TOKEN_RE = re.compile(
    r"--[^\n]*|'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|"
    r"[A-Za-z_][A-Za-z0-9_]*|\d+(?:\.\d+)?|<=|>=|<>|!=|==|\|\||[-+*/%<>=(),.;]"
)


def _normalize_schema_sql(sql: str) -> tuple[str, ...]:
    """Tokenize DDL while preserving quoted values and identifier order."""
    tokens = [
        (
            token[1:-1].replace('""', '"').lower()
            if token.startswith('"')
            else token if token.startswith("'")
            else token.lower()
        )
        for token in _SQL_TOKEN_RE.findall(sql)
        if not token.startswith("--") and token != ";"
    ]
    normalized = []
    cursor = 0
    while cursor < len(tokens):
        if tokens[cursor:cursor + 3] == ["if", "not", "exists"]:
            cursor += 3
            continue
        normalized.append(tokens[cursor])
        cursor += 1
    return tuple(normalized)


def _expected_unit_schema(version: str) -> dict[tuple[str, str], tuple[str, ...]]:
    expected = {}
    for table in _UNIT_TABLE_COLUMNS:
        table_sql = _schema_table_sql(table, table)
        if version == "v75":
            table_sql = table_sql.replace(_V76_UNIT_CHECKS[table], _V75_UNIT_CHECKS[table])
        expected[("table", table)] = _normalize_schema_sql(table_sql)
        for index_sql in _schema_index_sql(table):
            index_match = re.search(
                r"CREATE INDEX IF NOT EXISTS\s+(\w+)", index_sql, re.IGNORECASE
            )
            if index_match is None:
                raise PantryUnitMigrationError("Could not read an index definition from SCHEMA")
            index_name = index_match.group(1)
            expected[("index", index_name)] = _normalize_schema_sql(index_sql)
    return expected


def _unit_schema_state(conn: sqlite3.Connection) -> str:
    """Classify only exact fresh, shipped-v75, or intended-v76 schemas."""
    rows = conn.execute(
        "SELECT type, name, sql FROM sqlite_master "
        "WHERE (tbl_name IN ('pantry_items', 'shopping_list_items') "
        "OR name IN ('pantry_items', 'shopping_list_items') "
        "OR name LIKE '%_v76_rebuild') AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    if not rows:
        return "fresh"
    actual = {
        (row[0], row[1]): _normalize_schema_sql(row[2] or "")
        for row in rows
    }
    for version in ("v75", "v76"):
        if actual == _expected_unit_schema(version):
            return version
    object_names = ", ".join(sorted(name for _kind, name in actual))
    raise PantryUnitMigrationError(
        "Pantry unit schema is not an exact supported v75 or v76 shape "
        f"({object_names or 'no recognized objects'}); refusing to write"
    )


def _assert_units_are_migratable(conn: sqlite3.Connection, table: str, *, allow_blank: bool) -> None:
    """Fail closed: never normalize or guess an unexpected stored unit."""
    from .pantry import PantryValidation, normalize_unit_key

    unexpected = []
    for (unit,) in conn.execute(f"SELECT DISTINCT unit FROM {table}"):  # noqa: S608 - fixed table names
        if isinstance(unit, str):
            try:
                normalized = normalize_unit_key(unit, allow_blank=allow_blank)
            except PantryValidation:
                pass
            else:
                # Migration is preservation-only. Even a valid alias or a custom
                # value needing whitespace cleanup would rewrite meaning if we
                # accepted it here, so only already-normalized keys may pass.
                if normalized == unit:
                    continue
        unexpected.append(unit)
    if unexpected:
        sample = ", ".join(sorted(repr(value)[:48] for value in unexpected)[:5])
        raise PantryUnitMigrationError(
            f"{table} holds {len(unexpected)} unit value(s) the v76 unit contract "
            f"cannot interpret ({sample}). Refusing to migrate: correct them "
            f"explicitly rather than letting a migration guess a quantity's meaning."
        )


def _rebuild_unit_table(conn: sqlite3.Connection, table: str) -> None:
    columns = ", ".join(_UNIT_TABLE_COLUMNS[table])
    temporary = f"{table}_v76_rebuild"
    try:
        sequence_row = conn.execute(
            "SELECT seq FROM sqlite_sequence WHERE name = ?", (table,)
        ).fetchone()
    except sqlite3.OperationalError:
        sequence_row = None
    conn.execute(f"DROP TABLE IF EXISTS {temporary}")
    conn.execute(_schema_table_sql(table, temporary))
    conn.execute(f"INSERT INTO {temporary}({columns}) SELECT {columns} FROM {table}")  # noqa: S608
    conn.execute(f"DROP TABLE {table}")
    conn.execute(f"ALTER TABLE {temporary} RENAME TO {table}")
    for statement in _schema_index_sql(table):
        conn.execute(statement)
    if sequence_row is not None:
        # Preserve id allocation exactly: a deleted shopping row's id must not be
        # handed to a new row that an existing receipt would then appear to name.
        conn.execute(
            "INSERT OR REPLACE INTO sqlite_sequence(name, seq) VALUES (?, ?)",
            (table, sequence_row[0]),
        )


def _widen_pantry_unit_checks(conn: sqlite3.Connection) -> None:
    """Guarded, atomic, idempotent widening of the two unit CHECK constraints."""
    # Foreign keys must be off across a drop/rename rebuild, and the pragma is a
    # no-op inside a transaction, so it is toggled around the whole unit of work.
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        # The read-only startup classification is only an early preflight. DDL
        # and row validity must be rechecked after acquiring the write lock so a
        # concurrent startup/schema change cannot race validation and rebuild.
        locked_state = _unit_schema_state(conn)
        if locked_state == "v76":
            conn.execute("COMMIT")
            return
        if locked_state != "v75":
            raise PantryUnitMigrationError(
                f"Expected a supported v75 unit schema under lock, got {locked_state!r}"
            )
        for table in ("pantry_items", "shopping_list_items"):
            _assert_units_are_migratable(
                conn, table, allow_blank=table == "shopping_list_items"
            )
        for table in ("pantry_items", "shopping_list_items"):
            _rebuild_unit_table(conn, table)
        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise PantryUnitMigrationError(
                f"Pantry unit migration would orphan {len(violations)} row(s); rolled back"
            )
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def _drop_column_if_exists(conn: sqlite3.Connection, table: str, column: str) -> None:
    """Purge a field removed by a tightened privacy contract."""
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column in existing:
        conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect()) as conn, conn:
        unit_schema_state = _unit_schema_state(conn)
        if unit_schema_state == "v75":
            # Both schema and every stored key are validated before WAL or any
            # CREATE statement can modify the database.
            for table in ("pantry_items", "shopping_list_items"):
                _assert_units_are_migratable(
                    conn, table, allow_blank=table == "shopping_list_items"
                )
        journal_mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        if str(journal_mode).lower() != "wal":
            raise RuntimeError(f"Could not enable SQLite WAL mode: {journal_mode!r}")
        conn.executescript(SCHEMA)
        if unit_schema_state == "v75":
            _widen_pantry_unit_checks(conn)
        _drop_column_if_exists(conn, "vision_spend_reservations", "provider_request_id")
        _ensure_columns(conn, "nutrition_entries", _NUTRITION_ENTRY_ADDITIONS)
        _ensure_columns(conn, "foods", _FOOD_ADDITIONS)
        _ensure_columns(
            conn, "coaching_profile_revisions", _COACHING_PROFILE_ADDITIONS
        )
        _ensure_columns(conn, "cardio_sessions", _CARDIO_SESSION_ADDITIONS)
        _ensure_columns(conn, "workouts", _WORKOUT_ADDITIONS)
        # Indexes over migration-added columns are created here (not in SCHEMA)
        # so they never reference a column an older DB has not gained yet.
        conn.execute("CREATE INDEX IF NOT EXISTS idx_foods_favorite ON foods(is_favorite)")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_nutrition_entries_meal_food "
            "ON nutrition_entries(meal, food_id)"
        )
        # One logged session per replay key. SQLite treats NULLs as distinct in
        # a unique index, so every pre-S22 session — and every session saved by
        # a client too old to send a key — is unaffected by it.
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_cardio_sessions_idempotency_key "
            "ON cardio_sessions(idempotency_key)"
        )
        # One saved workout per replay key (S42), on the same terms: NULL keys
        # stay distinct, so every pre-S42 workout and every save from a shell
        # too old to send a key is unaffected.
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_workouts_idempotency_key "
            "ON workouts(idempotency_key)"
        )
        # One promoted catalog row per exact CNF identity/release. Partial so
        # it constrains only source='cnf' rows and never affects uniqueness
        # for user/OFF/USDA rows, which may freely share a source_id/barcode.
        # Guarded like the other migration-added indexes: an already-minimal
        # legacy table that predates even source/source_id is left alone
        # rather than failing startup on a column it never had.
        existing_food_columns = {row["name"] for row in conn.execute("PRAGMA table_info(foods)").fetchall()}
        if {"source", "source_id", "source_version"} <= existing_food_columns:
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_foods_cnf_source_identity "
                "ON foods(source_id, source_version) WHERE source = 'cnf'"
            )
    # Health data must never remain readable by other local users. Do not chmod
    # the parent: tests and supported deployments may place the DB under a
    # shared parent such as /tmp.
    _secure_database_file_permissions()
