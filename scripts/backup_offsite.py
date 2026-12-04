#!/usr/bin/env python3
"""Replicate the newest authenticated NESS SUITE backup to an off-host rclone remote.

The remote object is immutable from this tool's perspective: this command never
purges remote data. A marker is upgraded to offsite_verified only after rclone
has copied the ciphertext and performed a byte-level remote comparison.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

try:  # package imports for tests
    from .backup_database import (BackupError, _load_key, _private_directory, _sha256_file,
                                   _fsync_directory, _has_symlink_component,
                                   restore_backup, verify_backup)
    from .backup_lock import exclusive_backup_lock
except ImportError:  # pragma: no cover - direct script execution on servers
    from backup_database import (BackupError, _load_key, _private_directory, _sha256_file,
                                  _fsync_directory, _has_symlink_component,
                                  restore_backup, verify_backup)
    from backup_lock import exclusive_backup_lock

ROOT = Path(__file__).resolve().parents[1]
BACKUP_NAME = re.compile(r"^ness-suite-\d{8}T\d{6}Z-[0-9a-f]{8}\.nessbak$")
REMOTE_ROOT = re.compile(r"^[A-Za-z0-9_-]+:[A-Za-z0-9._/-]{1,512}$")


def _private_config(path: Path) -> None:
    if not path.is_absolute() or _has_symlink_component(path):
        raise BackupError("rclone config must be an absolute non-symlink path")
    if not path.is_file() or path.is_symlink() or stat.S_IMODE(path.stat().st_mode) != 0o600:
        raise BackupError("rclone config must be a regular file with exact mode 0600")
    if not os.access(path, os.R_OK):
        raise BackupError("rclone config is not readable by the backup service account")


def _has_symlink_component(path: Path) -> bool:
    try:
        current = Path(path.absolute().anchor)
        for part in path.absolute().parts[1:]:
            current = current / part
            if current.is_symlink():
                return True
        return False
    except OSError:
        return True


def _remote_path(remote_root: str, filename: str) -> str:
    remote_root = remote_root.strip()
    if not REMOTE_ROOT.fullmatch(remote_root):
        raise BackupError("NESS_BACKUP_OFFSITE_REMOTE must be a constrained rclone remote:path")
    remote_path = remote_root.split(":", 1)[1]
    if ".." in remote_path.split("/") or "//" in remote_path:
        raise BackupError("offsite remote path contains an unsafe traversal component")
    return remote_root.rstrip("/") + "/" + filename


def _load_marker(directory: Path) -> tuple[Path, dict]:
    _private_directory(directory)
    marker_path = directory / "latest.json"
    if marker_path.is_symlink() or not marker_path.is_file() or stat.S_IMODE(marker_path.stat().st_mode) != 0o600:
        raise BackupError("latest backup marker is missing or not private mode 0600")
    if marker_path.stat().st_size > 4096:
        raise BackupError("latest backup marker exceeds its size limit")
    try:
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BackupError("latest backup marker is unreadable or malformed") from exc
    if not isinstance(marker, dict) or marker.get("schema_version") != 1 or marker.get("verified") is not True:
        raise BackupError("latest local backup has not passed authenticated verification")
    filename = marker.get("backup_file")
    digest = marker.get("sha256")
    if not isinstance(filename, str) or not BACKUP_NAME.fullmatch(filename) or Path(filename).name != filename:
        raise BackupError("latest backup filename is invalid")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise BackupError("latest backup digest is invalid")
    backup = directory / filename
    if backup.is_symlink() or not backup.is_file() or stat.S_IMODE(backup.stat().st_mode) != 0o600:
        raise BackupError("latest backup file is missing or not private mode 0600")
    if _sha256_file(backup) != digest:
        raise BackupError("local encrypted backup no longer matches its authenticated marker digest")
    return backup, marker


def _atomic_marker(directory: Path, marker: dict) -> None:
    marker_path = directory / "latest.json"
    with exclusive_backup_lock(directory):
        if marker_path.is_symlink() or not marker_path.is_file():
            raise BackupError("refusing to replace a missing or symlinked latest marker")
        try:
            current = json.loads(marker_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BackupError("latest marker changed or became unreadable during offsite sync") from exc
        if (current.get("backup_file") != marker.get("backup_file")
                or current.get("sha256") != marker.get("sha256")
                or current.get("verified") is not True):
            raise BackupError("a newer local backup replaced the target during offsite replication; retry the cycle")
        encoded = json.dumps(marker, sort_keys=True, separators=(",", ":")).encode("utf-8")
        if len(encoded) > 4096:
            raise BackupError("updated backup marker exceeds its size limit")
        fd, temp_name = tempfile.mkstemp(prefix=".ness-backup-offsite-", suffix=".tmp", dir=directory)
        temp_path = Path(temp_name)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_path, marker_path)
            _fsync_directory(directory)
        except Exception:
            temp_path.unlink(missing_ok=True)
            raise


def sync_latest(*, backup_dir: Path, remote_root: str, config_path: Path, key: bytes,
                rclone_binary: str | None = None, runner=subprocess.run) -> dict:
    if not backup_dir.is_absolute():
        raise BackupError("NESS_BACKUP_DIR must be absolute")
    _private_config(config_path)
    binary = rclone_binary or shutil.which("rclone")
    if not binary:
        raise BackupError("rclone binary is unavailable")
    backup, marker = _load_marker(backup_dir)
    # Re-authenticate before any remote operation; a marker alone is not proof.
    verify_backup(backup, key)
    remote_file = _remote_path(remote_root, backup.name)
    copy_cmd = [binary, "copyto", "--config", str(config_path), "--immutable", str(backup), remote_file]
    check_cmd = [binary, "check", "--config", str(config_path), "--download", str(backup), remote_file]
    for command in (copy_cmd, check_cmd):
        try:
            completed = runner(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, check=False, timeout=900)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise BackupError("offsite replication process could not complete") from exc
        if completed.returncode != 0:
            raise BackupError(f"offsite replication or byte verification failed (exit {completed.returncode})")
    # Ensure local ciphertext did not change during the remote copy/check window.
    digest_after = _sha256_file(backup)
    if digest_after != marker["sha256"]:
        raise BackupError("local backup changed during offsite replication")
    marker.update({
        "offsite_verified": True,
        "offsite_target": remote_file,
        "offsite_sha256": digest_after,
        "offsite_verified_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
    })
    _atomic_marker(backup_dir, marker)
    return {"status": "offsite_verified", "backup_file": backup.name, "sha256": digest_after}


def restore_offsite(*, filename: str, remote_root: str, config_path: Path,
                    output: Path, key: bytes, rclone_binary: str | None = None,
                    runner=subprocess.run) -> dict:
    """Restore a named remote backup to a brand-new, private SQLite path.

    The remote ciphertext is staged in a private temporary directory, then
    authenticated (AES-256-GCM) and SQLite-integrity checked by restore_backup.
    Existing output files are never replaced.
    """
    if not isinstance(filename, str) or not BACKUP_NAME.fullmatch(filename) or Path(filename).name != filename:
        raise BackupError("offsite backup filename is invalid")
    if not output.is_absolute() or output.exists() or output.is_symlink():
        raise BackupError("restore output must be an absolute new path; existing files are never replaced")
    if (not output.parent.exists() or not output.parent.is_dir() or output.parent.is_symlink()
            or stat.S_IMODE(output.parent.stat().st_mode) != 0o700
            or _has_symlink_component(output.parent)):
        raise BackupError("restore output parent must be a non-symlink directory with mode 0700")
    _private_config(config_path)
    binary = rclone_binary or shutil.which("rclone")
    if not binary:
        raise BackupError("rclone binary is unavailable")
    remote_file = _remote_path(remote_root, filename)
    stage_dir = Path(tempfile.mkdtemp(prefix=".ness-offsite-restore-", dir=output.parent))
    os.chmod(stage_dir, 0o700)
    staged = stage_dir / filename
    try:
        command = [binary, "copyto", "--config", str(config_path), remote_file, str(staged)]
        try:
            completed = runner(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, check=False, timeout=900)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise BackupError("offsite restore download could not complete") from exc
        if completed.returncode != 0:
            raise BackupError(f"offsite restore download failed (exit {completed.returncode})")
        try:
            info = staged.lstat()
        except OSError as exc:
            raise BackupError("offsite restore did not produce a local backup file") from exc
        if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or info.st_nlink != 1:
            raise BackupError("offsite restore produced a non-regular or linked staging object")
        os.chmod(staged, 0o600, follow_symlinks=False)
        _private_directory(stage_dir)
        restored, metadata = restore_backup(staged, output, key)
        return {"status": "restored_from_offsite", "output": str(restored),
                "backup_file": filename, "database_sha256": metadata["database_sha256"]}
    finally:
        try:
            staged.unlink(missing_ok=True)
        finally:
            stage_dir.rmdir()


def main() -> int:
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env", override=False)
    except ImportError:
        pass
    parser = argparse.ArgumentParser(description="Replicate or recover encrypted NESS SUITE backups")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("sync-latest", help="copy and byte-verify the latest local encrypted backup")
    restore = sub.add_parser("restore-offsite", help="download, authenticate and restore a named remote backup")
    restore.add_argument("filename", help="exact NESS backup filename")
    restore.add_argument("--output", required=True, type=Path, help="new absolute path in an existing mode-0700 directory")
    args = parser.parse_args()
    try:
        config_path = Path(os.environ.get("NESS_RCLONE_CONFIG", "")).expanduser()
        remote = os.environ.get("NESS_BACKUP_OFFSITE_REMOTE", "")
        key = _load_key("NESS_BACKUP_ENCRYPTION_KEY")
        if args.command == "sync-latest":
            backup_dir = Path(os.environ.get("NESS_BACKUP_DIR", "")).expanduser()
            result = sync_latest(backup_dir=backup_dir, remote_root=remote, config_path=config_path, key=key)
        else:
            result = restore_offsite(filename=args.filename, remote_root=remote,
                                     config_path=config_path, output=args.output.expanduser(), key=key)
        print(json.dumps(result, sort_keys=True))
        return 0
    except (BackupError, OSError, ValueError) as exc:
        print(f"[NESS offsite backup] BLOCKED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
