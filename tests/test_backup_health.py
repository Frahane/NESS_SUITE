import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from scripts.backup_health import inspect_backup_health


def test_readiness_requires_recent_private_backup_on_distinct_device(tmp_path):
    backup_root = Path("/dev/shm")
    if not backup_root.exists() or os.stat(backup_root).st_dev == os.stat(tmp_path).st_dev:
        pytest.skip("test environment does not expose a second filesystem")
    db_dir = tmp_path / "data"
    db_dir.mkdir(mode=0o700)
    os.chmod(db_dir, 0o700)
    database = db_dir / "db.sqlite3"
    database.write_bytes(b"db")
    os.chmod(database, 0o600)
    backup_dir = backup_root / f"ness-health-test-{os.getpid()}"
    backup_dir.mkdir(mode=0o700)
    os.chmod(backup_dir, 0o700)
    try:
        filename = "ness-suite-20261130T120000Z-abcdef12.nessbak"
        backup = backup_dir / filename
        backup.write_bytes(b"N" * 256)
        os.chmod(backup, 0o600)
        now = datetime.now(timezone.utc)
        payload = {
            "schema_version": 1,
            "verified": True,
            "created_at": now.isoformat().replace("+00:00", "Z"),
            "backup_file": filename,
            "sha256": "a" * 64,
            "backup_device": backup_dir.stat().st_dev,
            "database_device": db_dir.stat().st_dev,
            "offsite_verified": True,
            "offsite_target": "ness-offsite:ness-suite/production/" + filename,
            "offsite_sha256": "a" * 64,
            "offsite_verified_at": now.isoformat().replace("+00:00", "Z"),
        }
        marker = backup_dir / "latest.json"
        marker.write_text(json.dumps(payload), encoding="utf-8")
        os.chmod(marker, 0o600)
        assert inspect_backup_health(backup_dir, database, required_remote="ness-offsite:ness-suite/production", now=now)[0] is True
        assert inspect_backup_health(backup_dir, database, required_remote="ness-offsite:ness-suite/production", now=now + timedelta(hours=37))[0] is False
        payload["backup_device"] = payload["database_device"]
        marker.write_text(json.dumps(payload), encoding="utf-8")
        os.chmod(marker, 0o600)
        assert inspect_backup_health(backup_dir, database, required_remote="ness-offsite:ness-suite/production", now=now)[0] is False
    finally:
        for item in backup_dir.iterdir():
            item.unlink()
        backup_dir.rmdir()
