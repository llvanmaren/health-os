"""Synthetic account-erasure and backup-retention rehearsals for issue #247.

This module deliberately contains only test-local prototypes.  It never opens the
runtime database or backup directory; every path is supplied by pytest's ``tmp_path``.
The tests characterize SQLite boundaries that the Gate 0 decision packet must not
assume, and contrast each boundary with an inverted/control case so a no-op
implementation cannot pass.
"""

from __future__ import annotations

import gzip
import os
import sqlite3
from collections.abc import Iterable
from pathlib import Path

import pytest

from scripts import backup_health_os

HEALTH_MARKER_A = b"SYNTHETIC_ACCOUNT_A_HEALTH_PAYLOAD_ISSUE_247"
HEALTH_MARKER_B = b"SYNTHETIC_ACCOUNT_B_HEALTH_PAYLOAD_ISSUE_247"
SQLITE_SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")


def _bytes_contain(path: Path, marker: bytes) -> bool:
    return path.exists() and marker in path.read_bytes()


def _create_cascade_schema(connection: sqlite3.Connection, *, protect_child: bool) -> None:
    connection.executescript(
        """
        PRAGMA foreign_keys = ON;
        CREATE TABLE accounts (
          id TEXT PRIMARY KEY
        );
        CREATE TABLE protected_evidence (
          id INTEGER PRIMARY KEY,
          account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
          payload BLOB NOT NULL
        );
        """
    )
    if protect_child:
        connection.executescript(
            """
            CREATE TRIGGER protected_evidence_no_delete
            BEFORE DELETE ON protected_evidence
            BEGIN
              SELECT RAISE(ABORT, 'protected evidence is immutable');
            END;
            """
        )
    connection.execute("INSERT INTO accounts(id) VALUES ('account-a')")
    connection.execute(
        "INSERT INTO protected_evidence(account_id, payload) VALUES (?, ?)",
        ("account-a", HEALTH_MARKER_A),
    )
    connection.commit()


def test_on_delete_cascade_fires_child_before_delete_immutability_trigger(tmp_path: Path) -> None:
    """Pin SQLite's cascade/trigger interaction instead of inferring it from docs."""
    protected_path = tmp_path / "protected-cascade.db"
    with sqlite3.connect(protected_path) as connection:
        _create_cascade_schema(connection, protect_child=True)

        with pytest.raises(sqlite3.IntegrityError, match="protected evidence is immutable"):
            connection.execute("DELETE FROM accounts WHERE id = 'account-a'")

        # The whole statement rolls back: neither parent nor child was erased.
        assert connection.execute("SELECT id FROM accounts").fetchall() == [("account-a",)]
        assert connection.execute(
            "SELECT account_id, payload FROM protected_evidence"
        ).fetchall() == [("account-a", HEALTH_MARKER_A)]

    # Anti-triviality inversion: the same cascade really does delete both rows when
    # the child guard is absent.  Thus the first result was caused by the trigger,
    # not by a broken foreign key or a DELETE that matched nothing.
    unprotected_path = tmp_path / "unprotected-cascade.db"
    with sqlite3.connect(unprotected_path) as connection:
        _create_cascade_schema(connection, protect_child=False)
        assert connection.execute(
            "DELETE FROM accounts WHERE id = 'account-a'"
        ).rowcount == 1
        assert connection.execute("SELECT COUNT(*) FROM accounts").fetchone() == (0,)
        assert connection.execute("SELECT COUNT(*) FROM protected_evidence").fetchone() == (0,)


def _create_e2_schema(connection: sqlite3.Connection, *, conditioned: bool = True) -> None:
    connection.executescript(
        """
        PRAGMA foreign_keys = ON;
        CREATE TABLE accounts (
          id TEXT PRIMARY KEY,
          display_name TEXT NOT NULL
        );
        CREATE TABLE erasure_authorizations (
          account_id TEXT PRIMARY KEY REFERENCES accounts(id),
          authorized_at TEXT NOT NULL
        );
        CREATE TABLE protected_canonical (
          id INTEGER PRIMARY KEY,
          account_id TEXT NOT NULL REFERENCES accounts(id),
          payload BLOB NOT NULL
        );
        CREATE TABLE protected_evidence (
          id INTEGER PRIMARY KEY,
          account_id TEXT NOT NULL REFERENCES accounts(id),
          payload BLOB NOT NULL
        );
        """
    )
    when_clause = "" if not conditioned else """
        WHEN NOT EXISTS (
          SELECT 1 FROM erasure_authorizations
          WHERE account_id = OLD.account_id
        )
    """
    for table in ("protected_canonical", "protected_evidence"):
        connection.executescript(
            f"""
            CREATE TRIGGER {table}_no_delete
            BEFORE DELETE ON {table}
            {when_clause}
            BEGIN
              SELECT RAISE(ABORT, 'account data is immutable without erasure authorization');
            END;
            """
        )


def _seed_e2_accounts(connection: sqlite3.Connection) -> None:
    connection.executemany(
        "INSERT INTO accounts(id, display_name) VALUES (?, ?)",
        (("account-a", "Synthetic A"), ("account-b", "Synthetic B")),
    )
    for table in ("protected_canonical", "protected_evidence"):
        connection.executemany(
            f"INSERT INTO {table}(account_id, payload) VALUES (?, ?)",
            (("account-a", HEALTH_MARKER_A), ("account-b", HEALTH_MARKER_B)),
        )
    connection.commit()


def _erase_e2_account(connection: sqlite3.Connection, account_id: str) -> None:
    """Test-local E2 prototype: authorize, delete children, then identity."""
    connection.execute("BEGIN IMMEDIATE")
    try:
        authorized = connection.execute(
            "SELECT 1 FROM erasure_authorizations WHERE account_id = ?",
            (account_id,),
        ).fetchone()
        if authorized is None:
            raise PermissionError("account erasure is not authorized")
        # Explicit child-first order works without relying on cascade order.
        connection.execute("DELETE FROM protected_evidence WHERE account_id = ?", (account_id,))
        connection.execute("DELETE FROM protected_canonical WHERE account_id = ?", (account_id,))
        connection.execute("DELETE FROM erasure_authorizations WHERE account_id = ?", (account_id,))
        connection.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
    except BaseException:
        connection.rollback()
        raise
    connection.commit()


def test_e2_conditioned_authorization_erases_only_the_authorized_account(tmp_path: Path) -> None:
    database = tmp_path / "conditioned-e2.db"
    with sqlite3.connect(database) as connection:
        _create_e2_schema(connection)
        _seed_e2_accounts(connection)

        # Ordinary direct deletion retains the current immutability boundary.
        with pytest.raises(sqlite3.IntegrityError, match="without erasure authorization"):
            connection.execute("DELETE FROM protected_evidence WHERE account_id = 'account-a'")
        connection.rollback()

        # Authorization is account-scoped; A's authorization does not unlock B.
        connection.execute(
            "INSERT INTO erasure_authorizations(account_id, authorized_at) VALUES (?, ?)",
            ("account-a", "2030-01-01T00:00:00Z"),
        )
        connection.commit()
        with pytest.raises(sqlite3.IntegrityError, match="without erasure authorization"):
            connection.execute("DELETE FROM protected_evidence WHERE account_id = 'account-b'")
        connection.rollback()

        _erase_e2_account(connection, "account-a")

        assert connection.execute("SELECT id FROM accounts ORDER BY id").fetchall() == [
            ("account-b",)
        ]
        for table in ("protected_canonical", "protected_evidence"):
            assert connection.execute(
                f"SELECT account_id, payload FROM {table} ORDER BY account_id"
            ).fetchall() == [("account-b", HEALTH_MARKER_B)]
        assert connection.execute("SELECT * FROM erasure_authorizations").fetchall() == []
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []

        # The surviving account remains protected after A's authorization is consumed.
        with pytest.raises(sqlite3.IntegrityError, match="without erasure authorization"):
            connection.execute("DELETE FROM protected_canonical WHERE account_id = 'account-b'")
        connection.rollback()

    # Anti-triviality inversion: authorization cannot bypass an unconditional
    # immutability trigger.  The conditioned WHEN clause is therefore material.
    unconditional = tmp_path / "unconditional-e2.db"
    with sqlite3.connect(unconditional) as connection:
        _create_e2_schema(connection, conditioned=False)
        _seed_e2_accounts(connection)
        connection.execute(
            "INSERT INTO erasure_authorizations(account_id, authorized_at) VALUES (?, ?)",
            ("account-a", "2030-01-01T00:00:00Z"),
        )
        connection.commit()
        with pytest.raises(sqlite3.IntegrityError, match="without erasure authorization"):
            _erase_e2_account(connection, "account-a")
        assert connection.execute("SELECT COUNT(*) FROM accounts").fetchone() == (2,)


def test_secure_delete_scrubs_new_pages_but_old_wal_frames_need_truncation(tmp_path: Path) -> None:
    """Observe both the useful secure-delete boundary and its WAL limitation."""
    database = tmp_path / "secure-delete.db"
    marker = b"SYNTHETIC_SECURE_DELETE_WAL_MARKER_ISSUE_247"
    wal = Path(f"{database}-wal")

    connection = sqlite3.connect(database)
    try:
        assert connection.execute("PRAGMA journal_mode = WAL").fetchone() == ("wal",)
        connection.execute("PRAGMA wal_autocheckpoint = 0")
        assert connection.execute("PRAGMA secure_delete = ON").fetchone() == (1,)
        connection.execute("CREATE TABLE private_rows(payload BLOB NOT NULL)")
        connection.execute("INSERT INTO private_rows(payload) VALUES (?)", (marker,))
        connection.commit()
        assert _bytes_contain(wal, marker), "control: the synthetic payload must reach the WAL"

        connection.execute("DELETE FROM private_rows")
        connection.commit()
        assert connection.execute("SELECT COUNT(*) FROM private_rows").fetchone() == (0,)
        assert not _bytes_contain(database, marker)
        # secure_delete overwrites the deleted cell in its new frame; it does not
        # retroactively rewrite the older insertion frame already in the WAL.
        assert _bytes_contain(wal, marker)

        assert connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() == (0, 0, 0)
        assert wal.exists() and wal.stat().st_size == 0
        assert not _bytes_contain(database, marker)
        assert not _bytes_contain(wal, marker)
    finally:
        connection.close()


def test_vacuum_scrubs_deleted_marker_that_secure_delete_off_leaves_in_pages(tmp_path: Path) -> None:
    """VACUUM is the explicit alternative when deletion used secure_delete=OFF."""
    database = tmp_path / "vacuum-policy.db"
    marker = b"SYNTHETIC_VACUUM_PAGE_MARKER_ISSUE_247"
    with sqlite3.connect(database) as connection:
        assert connection.execute("PRAGMA journal_mode = DELETE").fetchone() == ("delete",)
        assert connection.execute("PRAGMA secure_delete = OFF").fetchone() == (0,)
        connection.execute("CREATE TABLE private_rows(payload BLOB NOT NULL)")
        connection.execute("INSERT INTO private_rows(payload) VALUES (?)", (marker,))
        connection.commit()
        assert _bytes_contain(database, marker)

        connection.execute("DELETE FROM private_rows")
        connection.commit()
        assert connection.execute("SELECT COUNT(*) FROM private_rows").fetchone() == (0,)
        assert _bytes_contain(database, marker), (
            "anti-triviality: without secure_delete/VACUUM the deleted marker should remain in "
            "a scratch page"
        )

        connection.execute("VACUUM")
        assert not _bytes_contain(database, marker)
        assert connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


def _erase_e1_account_files(
    *,
    account_id: str,
    account_database: Path,
    backup_directory: Path,
    global_database: Path,
    keep_health_free_receipt: bool,
) -> None:
    """Test-local E1 prototype; callers must close account DB connections first."""
    for path in (
        account_database,
        *(Path(f"{account_database}{suffix}") for suffix in SQLITE_SIDECAR_SUFFIXES),
    ):
        path.unlink(missing_ok=True)

    backup_prefix = f"account-{account_id}_"
    for backup in backup_directory.iterdir():
        if backup.is_file() and backup.name.startswith(backup_prefix):
            backup.unlink()

    with sqlite3.connect(global_database) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("DELETE FROM sessions WHERE account_id = ?", (account_id,))
        connection.execute("DELETE FROM identities WHERE id = ?", (account_id,))
        if keep_health_free_receipt:
            connection.execute(
                "INSERT INTO erasure_receipts(erased_account_id, erased_at) VALUES (?, ?)",
                (account_id, "2030-01-02T00:00:00Z"),
            )
        connection.commit()


def _write_account_database(path: Path, marker: bytes) -> None:
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE health_records(payload BLOB NOT NULL)")
        connection.execute("INSERT INTO health_records(payload) VALUES (?)", (marker,))
        connection.commit()


def test_e1_file_scoped_erasure_removes_database_sidecars_backups_and_identity(tmp_path: Path) -> None:
    accounts = tmp_path / "accounts"
    backups = tmp_path / "backups"
    accounts.mkdir()
    backups.mkdir()
    account_a = accounts / "account-a.db"
    account_b = accounts / "account-b.db"
    global_database = tmp_path / "global-identity.db"
    _write_account_database(account_a, HEALTH_MARKER_A)
    _write_account_database(account_b, HEALTH_MARKER_B)

    # Sidecars are named exactly as SQLite names them.  They are synthetic because
    # SQLite may automatically remove real WAL/SHM files when the last connection
    # closes; E1 must still remove remnants if any survive a crash/checkpoint.
    account_a_artifacts = [account_a]
    for suffix in SQLITE_SIDECAR_SUFFIXES:
        sidecar = Path(f"{account_a}{suffix}")
        sidecar.write_bytes(b"sidecar:" + HEALTH_MARKER_A)
        account_a_artifacts.append(sidecar)
    account_b_wal = Path(f"{account_b}-wal")
    account_b_wal.write_bytes(b"sidecar:" + HEALTH_MARKER_B)

    account_a_backups = []
    for sequence in range(2):
        backup = backups / f"account-account-a_2030010{sequence + 1}.db.gz"
        backup.write_bytes(gzip.compress(HEALTH_MARKER_A))
        account_a_backups.append(backup)
    account_b_backup = backups / "account-account-b_20300101.db.gz"
    account_b_backup.write_bytes(gzip.compress(HEALTH_MARKER_B))

    with sqlite3.connect(global_database) as connection:
        connection.executescript(
            """
            PRAGMA foreign_keys = ON;
            CREATE TABLE identities (id TEXT PRIMARY KEY, login_name TEXT NOT NULL);
            CREATE TABLE sessions (
              token TEXT PRIMARY KEY,
              account_id TEXT NOT NULL REFERENCES identities(id)
            );
            CREATE TABLE erasure_receipts (
              id INTEGER PRIMARY KEY,
              erased_account_id TEXT NOT NULL,
              erased_at TEXT NOT NULL
            );
            """
        )
        connection.executemany(
            "INSERT INTO identities(id, login_name) VALUES (?, ?)",
            (("account-a", "synthetic-a"), ("account-b", "synthetic-b")),
        )
        connection.executemany(
            "INSERT INTO sessions(token, account_id) VALUES (?, ?)",
            (("token-a", "account-a"), ("token-b", "account-b")),
        )
        connection.commit()

    # Anti-triviality: every required A target exists before erasure, as do B
    # controls that must not be removed.
    assert all(path.exists() for path in (*account_a_artifacts, *account_a_backups))
    account_b_before = account_b.read_bytes()
    account_b_wal_before = account_b_wal.read_bytes()
    account_b_backup_before = account_b_backup.read_bytes()

    _erase_e1_account_files(
        account_id="account-a",
        account_database=account_a,
        backup_directory=backups,
        global_database=global_database,
        keep_health_free_receipt=True,
    )

    assert all(not path.exists() for path in (*account_a_artifacts, *account_a_backups))
    assert account_b.read_bytes() == account_b_before
    assert account_b_wal.read_bytes() == account_b_wal_before
    assert account_b_backup.read_bytes() == account_b_backup_before
    with sqlite3.connect(global_database) as connection:
        assert connection.execute("SELECT id FROM identities").fetchall() == [("account-b",)]
        assert connection.execute("SELECT token, account_id FROM sessions").fetchall() == [
            ("token-b", "account-b")
        ]
        assert connection.execute(
            "SELECT erased_account_id, erased_at FROM erasure_receipts"
        ).fetchall() == [("account-a", "2030-01-02T00:00:00Z")]
        receipt_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(erasure_receipts)")
        }
        assert receipt_columns == {"id", "erased_account_id", "erased_at"}
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    assert HEALTH_MARKER_A not in global_database.read_bytes()


def _expire_backups_by_age(
    paths: Iterable[Path], *, now_epoch: float, retention_seconds: float
) -> list[Path]:
    """Test-local candidate: remove artifacts strictly older than the window."""
    cutoff = now_epoch - retention_seconds
    removed = []
    for path in paths:
        if path.stat().st_mtime < cutoff:
            path.unlink()
            removed.append(path)
    return removed


def _set_mtime(path: Path, epoch: float) -> None:
    os.utime(path, (epoch, epoch))


def test_time_based_retention_expires_old_backups_without_a_new_backup_run(tmp_path: Path) -> None:
    backup_directory = tmp_path / "time-retention"
    backup_directory.mkdir()
    now = 2_000_000_000.0
    retention = 30 * 24 * 60 * 60
    old = backup_directory / "account-a_old.db.gz"
    boundary = backup_directory / "account-a_boundary.db.gz"
    fresh = backup_directory / "account-a_fresh.db.gz"
    for path in (old, boundary, fresh):
        path.write_bytes(gzip.compress(path.name.encode()))
    _set_mtime(old, now - retention - 1)
    _set_mtime(boundary, now - retention)
    _set_mtime(fresh, now - retention + 1)

    # No backup is created here: this is the stopped-schedule case.  A standalone
    # expiry pass still removes the artifact beyond the declared day window.
    removed = _expire_backups_by_age(
        list(backup_directory.glob("*.db.gz")),
        now_epoch=now,
        retention_seconds=retention,
    )

    assert removed == [old]
    assert not old.exists()
    assert boundary.exists() and fresh.exists()

    # Anti-triviality inversion: moving a surviving file one second beyond the
    # cutoff causes the same candidate to remove it.
    _set_mtime(fresh, now - retention - 1)
    assert _expire_backups_by_age(
        [fresh], now_epoch=now, retention_seconds=retention
    ) == [fresh]
    assert not fresh.exists()


def test_current_backup_rotation_is_count_based_and_can_keep_ancient_files(tmp_path: Path) -> None:
    database = tmp_path / "source.db"
    backup_directory = tmp_path / "count-retention"
    backup_directory.mkdir()
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE synthetic_data(payload TEXT NOT NULL)")
        connection.execute("INSERT INTO synthetic_data VALUES ('synthetic only')")
        connection.commit()

    ancient = []
    for sequence in range(2):
        path = backup_directory / f"health_os_2000010{sequence + 1}T000000Z.db.gz"
        path.write_bytes(gzip.compress(b"ancient synthetic backup"))
        _set_mtime(path, sequence + 1.0)
        ancient.append(path)

    # Exact current script behavior: one new backup plus two ancient artifacts is
    # at the keep=3 count, so age alone deletes nothing.
    assert backup_health_os.backup(database, backup_directory, keep=3, verbose=False) == 0
    retained = list(backup_directory.glob("health_os_*.db.gz"))
    assert len(retained) == 3
    assert all(path.exists() for path in ancient)

    # Advancing the observation clock without scheduling another backup has no
    # effect under count rotation; the same old files can survive indefinitely.
    far_future = 4_000_000_000.0
    assert all(path.exists() for path in ancient)

    # Anti-triviality/control: the time-based candidate removes those same files
    # even though the directory remains below the current count limit.
    removed = _expire_backups_by_age(
        retained,
        now_epoch=far_future,
        retention_seconds=30 * 24 * 60 * 60,
    )
    assert set(ancient).issubset(set(removed))
    assert all(not path.exists() for path in ancient)
