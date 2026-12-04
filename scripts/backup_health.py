"""Readiness gate for a recent, verified encrypted NESS SUITE backup."""
from __future__ import annotations

import json
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path

BACKUP_NAME = re.compile(r"^ness-suite-\d{8}T\d{6}Z-[0-9a-f]{8}\.nessbak$")


def _has_symlink_component(path: Path) -> bool:
    try:
        current = Path(path.anchor)
        for part in path.parts[1:]:
            current = current / part
            if current.is_symlink():
                return True
        return False
    except OSError:
        return True


def inspect_backup_health(backup_dir: str | Path, database_path: str | Path,
                          *, required_remote: str, now: datetime | None = None,
                          max_age_seconds: int = 36 * 3600) -> tuple[bool, str]:
    try:
        directory = Path(backup_dir).expanduser()
        database = Path(database_path).expanduser()
        if not directory.is_absolute() or not database.is_absolute():
            return False, "backup_paths_not_absolute"
        if (_has_symlink_component(directory) or _has_symlink_component(database.parent)
                or not directory.is_dir() or not database.parent.is_dir()):
            return False, "backup_paths_not_real_directories"
        if stat.S_IMODE(directory.stat().st_mode) != 0o700:
            return False, "backup_directory_permissions"
        if directory.stat().st_dev == database.parent.stat().st_dev:
            return False, "backup_volume_not_separate"
        marker = directory / "latest.json"
        if marker.is_symlink() or not marker.is_file() or stat.S_IMODE(marker.stat().st_mode) != 0o600:
            return False, "backup_marker_missing_or_permissive"
        if marker.stat().st_size > 4096:
            return False, "backup_marker_too_large"
        payload = json.loads(marker.read_text(encoding="utf-8"))
        if (not isinstance(payload, dict) or payload.get("schema_version") != 1
                or payload.get("verified") is not True):
            return False, "backup_marker_invalid"
        name = payload.get("backup_file")
        if not isinstance(name, str) or not BACKUP_NAME.fullmatch(name) or Path(name).name != name:
            return False, "backup_filename_invalid"
        digest = payload.get("sha256")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            return False, "backup_digest_invalid"
        backup = directory / name
        if backup.is_symlink() or not backup.is_file() or stat.S_IMODE(backup.stat().st_mode) != 0o600:
            return False, "backup_file_missing_or_permissive"
        if backup.stat().st_size <= 64:
            return False, "backup_file_too_small"
        if payload.get("backup_device") != directory.stat().st_dev:
            return False, "backup_device_changed"
        if payload.get("database_device") != database.parent.stat().st_dev:
            return False, "database_device_changed"
        if payload.get("backup_device") == payload.get("database_device"):
            return False, "backup_volume_not_separate"
        if (not required_remote or payload.get("offsite_verified") is not True
                or payload.get("offsite_sha256") != digest
                or not isinstance(payload.get("offsite_target"), str)
                or not payload.get("offsite_target", "").startswith(required_remote.rstrip("/") + "/")):
            return False, "offsite_backup_not_verified"
        try:
            offsite_verified_at = datetime.fromisoformat(str(payload.get("offsite_verified_at", "")).replace("Z", "+00:00"))
        except ValueError:
            return False, "offsite_verification_timestamp_invalid"
        if offsite_verified_at.tzinfo is None:
            return False, "offsite_verification_timestamp_invalid"
        offsite_age = ((now or datetime.now(timezone.utc)) - offsite_verified_at.astimezone(timezone.utc)).total_seconds()
        if offsite_age < -300 or offsite_age > max_age_seconds:
            return False, "offsite_backup_verification_stale"
        created = datetime.fromisoformat(str(payload.get("created_at", "")).replace("Z", "+00:00"))
        if created.tzinfo is None:
            return False, "backup_timestamp_not_timezone_aware"
        current = now or datetime.now(timezone.utc)
        age = (current - created.astimezone(timezone.utc)).total_seconds()
        if age < -300 or age > max_age_seconds:
            return False, "backup_not_recent"
        # The local writer authenticates GCM/SQLite, while the offsite writer
        # downloads and compares the remote ciphertext before setting this marker.
        # Readiness intentionally remains O(1); scheduled backup cycles do the costly proof.
        return True, "verified_local_and_offsite_backup_recent"
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return False, "backup_health_check_failed"
