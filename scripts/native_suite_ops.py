#!/usr/bin/env python3
"""Run privacy-safe Native Suite notification diagnostics/reconciliation.

Examples:
  python scripts/native_suite_ops.py diagnose
  python scripts/native_suite_ops.py reconcile                 # read-only plan
  python scripts/native_suite_ops.py reconcile --apply --backup /secure/ness-before-reconcile.sqlite3
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from native_suite_operations import (  # noqa: E402
    diagnose_connection,
    reconcile_connection,
)


def _connect(path: Path, *, read_only: bool) -> sqlite3.Connection:
    if read_only:
        # Path.as_uri performs correct escaping for spaces, '#', '?' and Unicode.
        uri = path.resolve().as_uri() + "?mode=ro"
        connection = sqlite3.connect(uri, uri=True, timeout=5)
    else:
        connection = sqlite3.connect(str(path), timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout=5000")
    if not read_only:
        connection.execute("PRAGMA foreign_keys=ON")
    return connection


def _create_verified_backup(database: Path, destination: Path) -> None:
    """Create an exclusive mode-0600 online backup and verify its integrity."""
    destination = destination.expanduser().resolve()
    database = database.expanduser().resolve()
    if destination == database:
        raise ValueError("Backup path must differ from the live database.")
    destination.parent.mkdir(parents=True, exist_ok=True)

    # O_EXCL closes the check-then-create race and mode=0600 protects the file
    # from its first byte, not merely after SQLite has finished writing it.
    fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    source = None
    target = None
    try:
        source = _connect(database, read_only=True)
        target = sqlite3.connect(str(destination), timeout=5)
        source.backup(target)
        result = target.execute("PRAGMA integrity_check").fetchone()
        if not result or result[0] != "ok":
            raise RuntimeError("SQLite backup integrity verification failed.")
        target.commit()
        # Ensure the backup is durable before applying any live mutation.
        target.execute("PRAGMA journal_mode=DELETE")
        target.close()
        target = None
        with destination.open("rb") as handle:
            os.fsync(handle.fileno())
    except Exception:
        if target is not None:
            target.close()
        destination.unlink(missing_ok=True)
        raise
    finally:
        if source is not None:
            source.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="NESS SUITE native notification operations")
    parser.add_argument("command", choices=("diagnose", "reconcile"))
    parser.add_argument("--db", type=Path, default=None, help="SQLite DB path (defaults to config.DB_PATH)")
    parser.add_argument("--apply", action="store_true", help="Apply safe, deterministic reconciliation changes")
    parser.add_argument("--backup", type=Path, help="Required pre-change SQLite backup path when --apply is used")
    args = parser.parse_args()

    if args.command == "diagnose" and (args.apply or args.backup):
        parser.error("diagnose is strictly read-only; --apply/--backup are only valid with reconcile")
    if args.command == "reconcile" and args.backup and not args.apply:
        parser.error("--backup is only valid together with --apply")
    if args.command == "reconcile" and args.apply and not args.backup:
        parser.error("--apply requires --backup <new-file-path>")

    try:
        if args.db is None:
            from config import DB_PATH
            database = Path(DB_PATH).expanduser().resolve()
        else:
            database = args.db.expanduser().resolve()
        if not database.is_file():
            raise FileNotFoundError(f"Database file does not exist: {database}")

        backup_callback = None
        if args.command == "reconcile" and args.apply:
            backup = args.backup.expanduser().resolve()
            if backup == database:
                raise ValueError("Backup path must differ from the live database.")
            # Runs after BEGIN IMMEDIATE is acquired, so the online backup and
            # subsequent repair refer to one serialized pre-change DB snapshot.
            backup_callback = lambda: _create_verified_backup(database, backup)

        from notifications import (  # noqa: PLC0415
            _native_suite_decrypt_token,
            _native_suite_storage_key,
            _native_suite_transport_configured,
        )
        key_available = _native_suite_storage_key() is not None
        decoder = _native_suite_decrypt_token if key_available else None

        connection = _connect(database, read_only=not (args.command == "reconcile" and args.apply))
        try:
            if args.command == "diagnose":
                result = diagnose_connection(
                    connection,
                    token_decoder=decoder,
                    token_key_available=key_available,
                    transport_status={
                        "fcm": _native_suite_transport_configured("fcm"),
                        "apns": _native_suite_transport_configured("apns"),
                    },
                )
            else:
                result = reconcile_connection(
                    connection,
                    apply=bool(args.apply),
                    token_decoder=decoder,
                    token_key_available=key_available,
                    before_apply=backup_callback,
                )
        finally:
            connection.close()
        print(json.dumps(result, indent=2, sort_keys=True))
        if args.command == "diagnose":
            return 2 if result["status"] == "critical" else 1 if result["status"] == "degraded" else 0
        return 0
    except Exception as exc:
        # Do not print exception messages: DB paths or driver errors can expose
        # deployment details. The exception class is enough for operator triage.
        print(json.dumps({"success": False, "error": type(exc).__name__}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
