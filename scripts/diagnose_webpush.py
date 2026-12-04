#!/usr/bin/env python3
"""Read-only Web Push diagnostics for NESS Suite / NESS Voice.

Never prints VAPID material, subscription endpoints, device IDs or encrypted
subscription secrets. Browser permission and service-worker state must be
checked in the browser; --origin classifies only the supplied browser origin.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import sqlite3
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _origin_security(value: str) -> dict[str, str]:
    if not value:
        return {"status": "NOT_PROVIDED", "detail": "Browser origin was not supplied."}
    parsed = urlsplit(value)
    host = (parsed.hostname or "").lower()
    loopback = host in {"localhost", "localhost.", "::1"} or host.startswith("127.")
    secure = parsed.scheme.lower() == "https" or (parsed.scheme.lower() == "http" and loopback)
    return {
        "status": "SECURE_CONTEXT_EXPECTED" if secure else "HTTPS_REQUIRED",
        "detail": "HTTPS origin" if parsed.scheme.lower() == "https" else (
            "Loopback development origin; localhost/127.0.0.1 are treated as potentially trustworthy" if loopback
            else "Non-loopback HTTP is not a secure browser context; configure HTTPS"
        ),
    }


def _table_stats(conn: sqlite3.Connection, table: str, state_column: str = "state") -> dict:
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    if not exists:
        return {"present": False}
    columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    result = {"present": True}
    if state_column in columns:
        rows = conn.execute(f"SELECT {state_column},COUNT(*) FROM {table} GROUP BY {state_column}").fetchall()
        result["states"] = {str(row[0]): int(row[1]) for row in rows}
    else:
        row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
        result["rows"] = int(row[0])
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", default="", help="Browser URL, e.g. http://127.0.0.1:5000 or https://suite.example.com")
    args = parser.parse_args(argv)
    try:
        from private_env import load_application_environment
        load_application_environment(ROOT / ".env")
        import config
        from webpush_runtime import webpush_runtime_status
        status = webpush_runtime_status()
    except Exception as exc:
        print(json.dumps({"runtime": "ERROR", "error_type": type(exc).__name__}, indent=2))
        return 2

    report = {
        "python": platform.python_version(),
        "interpreter": sys.executable,
        "project_root": str(ROOT),
        "runtime_ready": bool(status.get("ready")),
        "runtime_enabled": bool(status.get("enabled")),
        "runtime_reason": str(status.get("reason", "unknown")),
        "permission_policy": status.get("permission_policy"),
        "browser_origin": _origin_security(args.origin),
        "database": {},
    }
    try:
        database_path = Path(config.DB_PATH)
        if not database_path.is_file():
            report["database"] = {"status": "NOT_INITIALIZED", "detail": "Payment/notification database does not exist yet; diagnostic did not create it."}
        else:
            conn = sqlite3.connect(f"file:{database_path.resolve()}?mode=ro", uri=True, timeout=8)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=8000")
            report["database"] = {
                "suite_subscriptions": _table_stats(conn, "ness_push_subscriptions", "revoked_at"),
                "suite_outbox": _table_stats(conn, "ness_notification_outbox", "state"),
                "suite_attempts": _table_stats(conn, "ness_notification_attempts", "outcome"),
                "voice_subscriptions": _table_stats(conn, "voip_push_subscriptions", "revoked_at"),
                "voice_outbox": _table_stats(conn, "voip_push_outbox", "state"),
                "voice_attempts": _table_stats(conn, "voip_push_attempts", "outcome"),
            }
            voice_cols = {row[1] for row in conn.execute("PRAGMA table_info(voip_push_outbox)")}
            if {"state", "reminder_next_at", "reminder_count", "expires_at"}.issubset(voice_cols):
                diagnostic_now = time.time()
                reminder_row = conn.execute(
                    "SELECT COUNT(*), "
                    "SUM(CASE WHEN reminder_next_at<=? THEN 1 ELSE 0 END), "
                    "COALESCE(SUM(reminder_count),0) "
                    "FROM voip_push_outbox WHERE state='sent' "
                    "AND reminder_next_at IS NOT NULL AND expires_at>?",
                    (diagnostic_now, diagnostic_now),
                ).fetchone()
                report["database"]["voice_reminders"] = {
                    "scheduled": int(reminder_row[0] or 0),
                    "due": int(reminder_row[1] or 0),
                    "reminders_emitted_for_live_events": int(reminder_row[2] or 0),
                }
            receipt_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='voip_push_client_receipts'"
            ).fetchone()
            if receipt_table:
                receipt_rows = conn.execute(
                    "SELECT source,stage,COUNT(*) FROM voip_push_client_receipts "
                    "WHERE created_at>=? GROUP BY source,stage ORDER BY source,stage",
                    (time.time() - 86400,),
                ).fetchall()
                report["voice_client_receipts_24h"] = {
                    f"{row[0]}:{row[1]}": int(row[2]) for row in receipt_rows
                }
            else:
                report["voice_client_receipts_24h"] = {"status": "NOT_AVAILABLE_IN_OLD_SCHEMA"}
            # Recent provider outcomes are safe to show only as numeric HTTP status
            # and result class; never expose endpoint, subscription or device IDs.
            for key, table in (("suite_latest_attempts", "ness_notification_attempts"), ("voice_latest_attempts", "voip_push_attempts")):
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                    cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
                    if {"attempted_at", "outcome", "http_status"}.issubset(cols):
                        rows = conn.execute(f"SELECT outcome,http_status FROM {table} ORDER BY attempted_at DESC LIMIT 5").fetchall()
                        report[key] = [{"outcome": row[0], "http_status": row[1]} for row in rows]
            conn.close()
    except sqlite3.Error as exc:
        report["database"] = {"error_type": type(exc).__name__}
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if status.get("ready") else 1


if __name__ == "__main__":
    raise SystemExit(main())
