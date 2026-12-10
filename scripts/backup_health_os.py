#!/usr/bin/env python3
"""Create and restore-verify owner-only SQLite backups for Personal Health OS.

Default backup mode is watchdog-friendly: silent on success and prints only
actionable alerts on failure. Use ``--verbose`` for manual verification.
"""
from __future__ import annotations

import argparse
import gzip
import os
import shutil
import sqlite3
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_DB = Path(os.environ.get("HEALTH_OS_DB", "/var/lib/personal-health-os/health_os.db"))
DEFAULT_BACKUP_DIR = Path(os.environ.get("HEALTH_OS_BACKUP_DIR", "/home/owner/backups/personal-health-os"))
OWNER_DIRECTORY_MODE = 0o700
OWNER_FILE_MODE = 0o600


@contextmanager
def _restrictive_umask() -> Iterator[None]:
    previous = os.umask(0o077)
    try:
        yield
    finally:
        os.umask(previous)


def _ensure_owner_only_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=OWNER_DIRECTORY_MODE)
    path.chmod(OWNER_DIRECTORY_MODE)


def _integrity_rows(db_path: Path) -> list[tuple]:
    uri = db_path.resolve().as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=5.0) as connection:
        return connection.execute("PRAGMA integrity_check").fetchall()


def _require_integrity_ok(db_path: Path) -> None:
    rows = _integrity_rows(db_path)
    if rows != [("ok",)]:
        raise RuntimeError(f"SQLite integrity_check failed: {rows!r}")


def _owner_only_existing_backups(backup_dir: Path) -> list[Path]:
    backups = list(backup_dir.glob("health_os_*.db.gz"))
    for artifact in backups:
        artifact.chmod(OWNER_FILE_MODE)
    return backups


def _cleanup_temporary_paths(paths: tuple[Path, ...]) -> list[tuple[Path, Exception]]:
    failures: list[tuple[Path, Exception]] = []
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except Exception as exc:  # noqa: BLE001 - attempt every exact cleanup path
            failures.append((path, exc))
    return failures


def backup(db_path: Path, backup_dir: Path, keep: int, verbose: bool) -> int:
    if not db_path.exists():
        print(f"Health OS backup alert: DB not found at {db_path}")
        return 2

    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    sqlite_backup = backup_dir / f"health_os_{timestamp}.db"
    gz_backup = sqlite_backup.with_suffix(".db.gz")
    gz_partial = gz_backup.with_suffix(gz_backup.suffix + ".part")
    temporary_paths = (
        Path(f"{sqlite_backup}-wal"),
        Path(f"{sqlite_backup}-shm"),
        Path(f"{sqlite_backup}-journal"),
        sqlite_backup,
        gz_partial,
    )
    backups: list[Path] = []
    backup_error: Exception | None = None
    cleanup_failures: list[tuple[Path, Exception]] = []

    try:
        try:
            with _restrictive_umask():
                _ensure_owner_only_directory(backup_dir)
                sqlite_backup.unlink(missing_ok=True)
                gz_partial.unlink(missing_ok=True)

                source_uri = db_path.resolve().as_uri() + "?mode=ro"
                with (
                    sqlite3.connect(source_uri, uri=True, timeout=5.0) as source,
                    sqlite3.connect(sqlite_backup) as destination,
                ):
                    source.backup(destination)
                sqlite_backup.chmod(OWNER_FILE_MODE)
                _require_integrity_ok(sqlite_backup)

                with sqlite_backup.open("rb") as source_file, gzip.open(gz_partial, "wb") as compressed:
                    shutil.copyfileobj(source_file, compressed)
                gz_partial.chmod(OWNER_FILE_MODE)
                os.replace(gz_partial, gz_backup)
                gz_backup.chmod(OWNER_FILE_MODE)

                backups = sorted(
                    _owner_only_existing_backups(backup_dir),
                    key=lambda path: path.stat().st_mtime,
                    reverse=True,
                )
                for old in backups[max(1, keep):]:
                    old.unlink()
        except Exception as exc:  # noqa: BLE001 - watchdog must report every failure
            backup_error = exc
    finally:
        cleanup_failures = _cleanup_temporary_paths(temporary_paths)

    if backup_error is not None:
        suffix = ""
        if cleanup_failures:
            details = "; ".join(f"{path}: {error}" for path, error in cleanup_failures)
            suffix = f"; cleanup also failed: {details}"
        print(f"Health OS backup alert: failed to back up {db_path}: {backup_error}{suffix}")
        return 1
    if cleanup_failures:
        details = "; ".join(f"{path}: {error}" for path, error in cleanup_failures)
        print(f"Health OS backup alert: backup created but plaintext cleanup failed: {details}")
        return 1
    if verbose:
        kept = min(len(backups), max(1, keep))
        print(f"Health OS backup ok: {gz_backup} ({gz_backup.stat().st_size} bytes); kept {kept} backup(s)")
    return 0


def verify_backup(backup_path: Path, verbose: bool, temp_root: Path | None = None) -> int:
    if not backup_path.exists():
        print(f"Health OS restore verification alert: backup not found at {backup_path}")
        return 2

    restore_dir: Path | None = None
    verification_error: Exception | None = None
    try:
        with _restrictive_umask():
            restore_dir = Path(
                tempfile.mkdtemp(
                    prefix="health-os-restore-",
                    dir=str(temp_root) if temp_root is not None else None,
                )
            )
            restore_dir.chmod(OWNER_DIRECTORY_MODE)
            restored_db = restore_dir / "health_os.db"
            with gzip.open(backup_path, "rb") as compressed, restored_db.open("xb") as destination:
                shutil.copyfileobj(compressed, destination)
            restored_db.chmod(OWNER_FILE_MODE)
            _require_integrity_ok(restored_db)
    except Exception as exc:  # noqa: BLE001 - watchdog must report every failure
        verification_error = exc

    cleanup_error: Exception | None = None
    if restore_dir is not None:
        try:
            shutil.rmtree(restore_dir)
            if restore_dir.exists():
                raise OSError(f"temporary restore still exists at {restore_dir}")
        except Exception as exc:  # noqa: BLE001 - plaintext cleanup must fail closed
            cleanup_error = exc

    if verification_error is not None:
        suffix = f"; cleanup also failed: {cleanup_error}" if cleanup_error is not None else ""
        print(
            f"Health OS restore verification alert: failed to verify "
            f"{backup_path}: {verification_error}{suffix}"
        )
        return 1
    if cleanup_error is not None:
        print(
            f"Health OS restore verification alert: verified {backup_path}, "
            f"but plaintext cleanup failed: {cleanup_error}"
        )
        return 1
    if verbose:
        print(f"Health OS restore verification ok: {backup_path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--backup-dir", type=Path, default=DEFAULT_BACKUP_DIR)
    parser.add_argument("--keep", type=int, default=30)
    parser.add_argument("--verify-backup", type=Path)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    if args.verify_backup is not None:
        return verify_backup(args.verify_backup, verbose=args.verbose)
    return backup(args.db, args.backup_dir, max(1, args.keep), args.verbose)


if __name__ == "__main__":
    sys.exit(main())
