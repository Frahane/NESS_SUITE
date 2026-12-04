import json
import os
import sqlite3
import subprocess
from pathlib import Path

import pytest

from scripts import backup_database
from scripts.backup_offsite import sync_latest

KEY = b"O" * 32
REMOTE = "ness-offsite:ness-suite/production"


def _database(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE durable (value TEXT NOT NULL)")
    conn.execute("INSERT INTO durable VALUES ('offsite-proof')")
    conn.commit()
    conn.close()
    os.chmod(path, 0o600)


def _fixture(tmp_path: Path, monkeypatch):
    db_dir = tmp_path / "data"
    backup_dir = tmp_path / "backup-volume"
    db_dir.mkdir(mode=0o700)
    backup_dir.mkdir(mode=0o700)
    os.chmod(db_dir, 0o700)
    os.chmod(backup_dir, 0o700)
    database = db_dir / "ness.sqlite3"
    _database(database)
    config = tmp_path / "rclone.conf"
    config.write_text("[ness-offsite]\ntype = s3\n", encoding="utf-8")
    os.chmod(config, 0o600)
    monkeypatch.setattr(backup_database, "_on_separate_storage_device", lambda *_: True)
    backup = backup_database.create_backup(database, backup_dir, KEY)
    return backup_dir, config, backup


def test_offsite_replication_requires_copy_and_byte_verification(tmp_path, monkeypatch):
    backup_dir, config, backup = _fixture(tmp_path, monkeypatch)
    calls = []

    def runner(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0)

    result = sync_latest(
        backup_dir=backup_dir,
        remote_root=REMOTE,
        config_path=config,
        key=KEY,
        rclone_binary="/usr/bin/rclone",
        runner=runner,
    )
    assert result["status"] == "offsite_verified"
    assert [call[0][1] for call in calls] == ["copyto", "check"]
    assert "--immutable" in calls[0][0]
    assert "--download" in calls[1][0]
    assert calls[0][0][-1] == f"{REMOTE}/{backup.name}"
    marker = json.loads((backup_dir / "latest.json").read_text(encoding="utf-8"))
    assert marker["offsite_verified"] is True
    assert marker["offsite_sha256"] == marker["sha256"]


def test_offsite_failure_never_marks_backup_ready(tmp_path, monkeypatch):
    backup_dir, config, _backup = _fixture(tmp_path, monkeypatch)

    def runner(command, **kwargs):
        return subprocess.CompletedProcess(command, 9)

    with pytest.raises(Exception, match="byte verification failed"):
        sync_latest(
            backup_dir=backup_dir,
            remote_root=REMOTE,
            config_path=config,
            key=KEY,
            rclone_binary="/usr/bin/rclone",
            runner=runner,
        )
    marker = json.loads((backup_dir / "latest.json").read_text(encoding="utf-8"))
    assert marker["offsite_verified"] is False


def test_offsite_rejects_insecure_rclone_config_and_remote_traversal(tmp_path, monkeypatch):
    backup_dir, config, _backup = _fixture(tmp_path, monkeypatch)
    os.chmod(config, 0o644)
    with pytest.raises(Exception, match="mode 0600"):
        sync_latest(backup_dir=backup_dir, remote_root=REMOTE, config_path=config, key=KEY,
                    rclone_binary="/usr/bin/rclone", runner=lambda *_a, **_k: None)
    os.chmod(config, 0o600)
    with pytest.raises(Exception, match="traversal|constrained"):
        sync_latest(backup_dir=backup_dir, remote_root="ness-offsite:../escape", config_path=config, key=KEY,
                    rclone_binary="/usr/bin/rclone", runner=lambda *_a, **_k: None)


def test_offsite_remote_verification_does_not_run_shell(tmp_path, monkeypatch):
    backup_dir, config, _backup = _fixture(tmp_path, monkeypatch)
    captured = []

    def runner(command, **kwargs):
        captured.extend(command)
        assert kwargs.get("shell") is None
        return subprocess.CompletedProcess(command, 0)

    sync_latest(backup_dir=backup_dir, remote_root=REMOTE, config_path=config, key=KEY,
                rclone_binary="/usr/bin/rclone", runner=runner)
    assert "copyto" in captured and "check" in captured
    assert "--shell" not in captured


def test_offsite_restore_downloads_authenticates_and_never_overwrites(tmp_path, monkeypatch):
    from scripts.backup_offsite import restore_offsite

    backup_dir, config, backup = _fixture(tmp_path, monkeypatch)
    del backup_dir
    restore_dir = tmp_path / "recovery"
    restore_dir.mkdir(mode=0o700)
    os.chmod(restore_dir, 0o700)
    output = restore_dir / "recovered.sqlite3"

    def runner(command, **kwargs):
        assert command[1] == "copyto"
        assert command[-2] == f"{REMOTE}/{backup.name}"
        assert kwargs.get("shell") is None
        destination = Path(command[-1])
        destination.write_bytes(backup.read_bytes())
        return subprocess.CompletedProcess(command, 0)

    result = restore_offsite(filename=backup.name, remote_root=REMOTE, config_path=config,
                             output=output, key=KEY, rclone_binary="/usr/bin/rclone", runner=runner)
    assert result["status"] == "restored_from_offsite"
    assert output.is_file() and output.stat().st_mode & 0o777 == 0o600
    conn = sqlite3.connect(output)
    assert conn.execute("SELECT value FROM durable").fetchone()[0] == "offsite-proof"
    conn.close()

    with pytest.raises(Exception, match="new path"):
        restore_offsite(filename=backup.name, remote_root=REMOTE, config_path=config,
                        output=output, key=KEY, rclone_binary="/usr/bin/rclone", runner=runner)


def test_offsite_restore_rejects_bad_authentication_and_cleans_staging(tmp_path, monkeypatch):
    from scripts.backup_offsite import restore_offsite

    _backup_dir, config, backup = _fixture(tmp_path, monkeypatch)
    restore_dir = tmp_path / "recovery"
    restore_dir.mkdir(mode=0o700)
    os.chmod(restore_dir, 0o700)
    output = restore_dir / "must-not-exist.sqlite3"

    def runner(command, **kwargs):
        Path(command[-1]).write_bytes(backup.read_bytes())
        return subprocess.CompletedProcess(command, 0)

    with pytest.raises(Exception, match="authentication failed"):
        restore_offsite(filename=backup.name, remote_root=REMOTE, config_path=config,
                        output=output, key=b"X" * 32, rclone_binary="/usr/bin/rclone", runner=runner)
    assert not output.exists()
    assert not list(restore_dir.glob(".ness-offsite-restore-*"))


def test_offsite_restore_rejects_invalid_filename_and_unprivate_destination(tmp_path, monkeypatch):
    from scripts.backup_offsite import restore_offsite

    _backup_dir, config, backup = _fixture(tmp_path, monkeypatch)
    insecure = tmp_path / "insecure"
    insecure.mkdir(mode=0o755)
    os.chmod(insecure, 0o755)
    with pytest.raises(Exception, match="filename is invalid"):
        restore_offsite(filename="../../latest.json", remote_root=REMOTE, config_path=config,
                        output=(insecure / "out.sqlite3").absolute(), key=KEY,
                        rclone_binary="/usr/bin/rclone", runner=lambda *_a, **_k: None)
    with pytest.raises(Exception, match="mode 0700"):
        restore_offsite(filename=backup.name, remote_root=REMOTE, config_path=config,
                        output=(insecure / "out.sqlite3").absolute(), key=KEY,
                        rclone_binary="/usr/bin/rclone", runner=lambda *_a, **_k: None)
