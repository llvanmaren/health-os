from __future__ import annotations

import gzip
import os
import sqlite3
import stat
from pathlib import Path

import pytest

from app import db
from scripts import backup_health_os


def _make_db(path: Path) -> None:
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY, value TEXT NOT NULL)")
        conn.execute("INSERT INTO sample(value) VALUES ('synthetic')")
        conn.commit()


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_backup_rejects_non_ok_integrity_and_cleans_partial_files(tmp_path, monkeypatch, capsys):
    database = tmp_path / "source.db"
    backups = tmp_path / "backups"
    _make_db(database)
    monkeypatch.setattr(
        backup_health_os,
        "_integrity_rows",
        lambda _path: [("database disk image is malformed",)],
    )

    assert backup_health_os.backup(database, backups, keep=30, verbose=True) == 1

    assert not list(backups.glob("health_os_*.db"))
    assert not list(backups.glob("health_os_*.db.gz"))
    assert not list(backups.glob("*.part"))
    output = capsys.readouterr().out
    assert "backup alert" in output
    assert "malformed" in output
    assert "backup ok" not in output


def test_integrity_check_requires_exactly_one_ok_row(monkeypatch, tmp_path):
    class FakeCursor:
        def fetchall(self):
            return [("ok",), ("database disk image is malformed",)]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, statement):
            assert statement == "PRAGMA integrity_check"
            return FakeCursor()

    monkeypatch.setattr(
        backup_health_os.sqlite3,
        "connect",
        lambda *_args, **_kwargs: FakeConnection(),
    )

    with pytest.raises(RuntimeError, match="integrity_check failed"):
        backup_health_os._require_integrity_ok(tmp_path / "synthetic.db")


def test_backup_and_restore_are_owner_only_and_cleanup_temp_restore(tmp_path, capsys):
    database = tmp_path / "source.db"
    backups = tmp_path / "backups"
    restore_root = tmp_path / "restore"
    restore_root.mkdir()
    # Deliberately permissive shared parent; production code must not chmod it.
    os.chmod(restore_root, 0o777)  # nosec B103
    _make_db(database)

    assert backup_health_os.backup(database, backups, keep=30, verbose=True) == 0
    artifacts = list(backups.glob("health_os_*.db.gz"))
    assert len(artifacts) == 1
    artifact = artifacts[0]
    assert _mode(backups) == 0o700
    assert _mode(artifact) == 0o600
    assert not list(backups.glob("health_os_*.db"))
    assert not list(backups.glob("*.part"))

    assert backup_health_os.verify_backup(artifact, verbose=True, temp_root=restore_root) == 0
    assert list(restore_root.iterdir()) == []
    output = capsys.readouterr().out
    assert "backup ok" in output
    assert "restore verification ok" in output


def test_wal_backup_leaves_only_owner_only_compressed_artifact(tmp_path):
    database = tmp_path / "source.db"
    backups = tmp_path / "backups"
    with sqlite3.connect(database) as connection:
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        connection.execute("CREATE TABLE private_value(value TEXT NOT NULL)")
        connection.execute("INSERT INTO private_value(value) VALUES ('synthetic')")
        connection.commit()

    assert backup_health_os.backup(database, backups, keep=1, verbose=False) == 0

    artifacts = list(backups.iterdir())
    assert len(artifacts) == 1
    assert artifacts[0].name.endswith(".db.gz")
    assert _mode(artifacts[0]) == 0o600
    assert backup_health_os.verify_backup(artifacts[0], verbose=False) == 0


def test_backup_attempts_all_cleanup_paths_after_one_unlink_failure(tmp_path, monkeypatch, capsys):
    database = tmp_path / "source.db"
    backups = tmp_path / "backups"
    _make_db(database)

    require_integrity_ok = backup_health_os._require_integrity_ok

    def create_synthetic_sidecars(path: Path) -> None:
        require_integrity_ok(path)
        Path(f"{path}-wal").write_text("synthetic wal")
        Path(f"{path}-shm").write_text("synthetic shm")

    original_unlink = Path.unlink
    denied_once = False

    def deny_first_wal_unlink(path: Path, *args, **kwargs):
        nonlocal denied_once
        if path.name.endswith(".db-wal") and not denied_once:
            denied_once = True
            raise PermissionError("synthetic cleanup denial")
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(backup_health_os, "_require_integrity_ok", create_synthetic_sidecars)
    monkeypatch.setattr(Path, "unlink", deny_first_wal_unlink)

    assert backup_health_os.backup(database, backups, keep=1, verbose=True) == 1

    names = {artifact.name for artifact in backups.iterdir()}
    assert len([name for name in names if name.endswith(".db.gz")]) == 1
    assert any(name.endswith(".db-wal") for name in names)
    assert not any(name.endswith((".db-shm", ".db-journal", ".db", ".part")) for name in names)
    output = capsys.readouterr().out
    assert "cleanup" in output
    assert "synthetic cleanup denial" in output
    assert "backup ok" not in output


def test_backup_cleans_plaintext_after_interrupt(tmp_path, monkeypatch):
    database = tmp_path / "source.db"
    backups = tmp_path / "backups"
    _make_db(database)

    def interrupt_after_copy(_path: Path) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(backup_health_os, "_require_integrity_ok", interrupt_after_copy)

    with pytest.raises(KeyboardInterrupt):
        backup_health_os.backup(database, backups, keep=1, verbose=False)

    assert backups.exists()
    assert list(backups.iterdir()) == []


def test_verify_backup_rejects_corrupt_gzip_and_cleans_temp_restore(tmp_path, capsys):
    corrupt = tmp_path / "corrupt.db.gz"
    corrupt.write_bytes(b"not a gzip stream")
    restore_root = tmp_path / "restore"
    restore_root.mkdir()

    assert backup_health_os.verify_backup(corrupt, verbose=True, temp_root=restore_root) == 1

    assert list(restore_root.iterdir()) == []
    output = capsys.readouterr().out
    assert "restore verification alert" in output
    assert "restore verification ok" not in output


def test_verify_backup_reports_cleanup_failure_before_success(tmp_path, monkeypatch, capsys):
    database = tmp_path / "source.db"
    backups = tmp_path / "backups"
    restore_root = tmp_path / "restore"
    restore_root.mkdir()
    _make_db(database)
    assert backup_health_os.backup(database, backups, keep=1, verbose=False) == 0
    artifact = next(backups.glob("health_os_*.db.gz"))

    def fail_cleanup(_path):
        return None

    monkeypatch.setattr(backup_health_os.shutil, "rmtree", fail_cleanup)

    assert backup_health_os.verify_backup(artifact, verbose=True, temp_root=restore_root) == 1
    output = capsys.readouterr().out
    assert "cleanup" in output
    assert "verification ok" not in output
    assert any(restore_root.iterdir())


def test_backup_retention_keeps_newest_requested_count(tmp_path):
    database = tmp_path / "source.db"
    backups = tmp_path / "backups"
    _make_db(database)
    backups.mkdir()
    old = []
    for index in range(3):
        path = backups / f"health_os_2026010{index + 1}T000000Z.db.gz"
        path.write_bytes(gzip.compress(b"old"))
        os.utime(path, (index + 1, index + 1))
        old.append(path)

    assert backup_health_os.backup(database, backups, keep=2, verbose=False) == 0

    remaining = sorted(
        backups.glob("health_os_*.db.gz"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    assert len(remaining) == 2
    assert any(path.name not in {item.name for item in old} for path in remaining)
    assert all(_mode(path) == 0o600 for path in remaining)


def test_init_db_corrects_database_file_to_owner_only(tmp_path, monkeypatch):
    database = tmp_path / "health.db"
    parent_mode = _mode(tmp_path)
    _make_db(database)
    os.chmod(database, 0o644)
    monkeypatch.setattr(db, "DB_PATH", database)

    db.init_db()

    assert _mode(database) == 0o600
    assert _mode(tmp_path) == parent_mode


def test_init_db_corrects_existing_wal_sidecars_without_chmodding_parent(tmp_path, monkeypatch):
    database = tmp_path / "health.db"
    parent_mode = _mode(tmp_path)
    connection = sqlite3.connect(database)
    try:
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        connection.execute("CREATE TABLE private_value(value TEXT NOT NULL)")
        connection.execute("INSERT INTO private_value(value) VALUES ('synthetic')")
        connection.commit()
        wal = Path(f"{database}-wal")
        shm = Path(f"{database}-shm")
        assert wal.exists() and shm.exists()
        os.chmod(database, 0o644)
        os.chmod(wal, 0o644)
        os.chmod(shm, 0o644)
        monkeypatch.setattr(db, "DB_PATH", database)

        db.init_db()

        assert _mode(database) == 0o600
        assert _mode(wal) == 0o600
        assert _mode(shm) == 0o600
        assert _mode(tmp_path) == parent_mode
    finally:
        connection.close()
