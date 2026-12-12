#!/usr/bin/env python3
"""NESS Voice operations CLI for Termux and VPS (stdlib-only).

Commands:
  doctor   Read-only SQLite/schema/security diagnostics, including SFU outbox state.
  migrate  Run the idempotent NESS Voice schema migration.
  cleanup  Reconcile expired leases, invitations and durable SFU revocation outbox.
  status   Print the conference lifecycle and billing summary (read-only).

The CLI uses the same DB_PATH loaded by config.py unless --database is supplied.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import stat
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
import voip  # noqa: E402
from voip_conferences import cleanup as cleanup_conferences  # noqa: E402

REQUIRED_TABLES = {
    "voip_identities", "voip_calls", "voip_wallets", "voip_ledger",
    "voip_conferences", "voip_conference_members", "voip_conference_invites",
    "voip_conference_bans", "voip_conference_reports", "voip_conference_audit",
    "voip_conference_billing", "voip_conference_billing_events",
    "voip_conference_media_outbox", "voip_group_subscription_payments",
    "voip_group_subscriptions", "voip_group_subscription_events",
}


def _db_path(value: str | None) -> str:
    return str(Path(value).expanduser()) if value else str(config.DB_PATH)


def _readonly(path: str) -> sqlite3.Connection:
    target = Path(path).expanduser().resolve()
    if not target.is_file():
        raise FileNotFoundError(f"Database does not exist: {target}")
    uri = target.as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _writable(path: str) -> sqlite3.Connection:
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    previous_umask = os.umask(0o077)
    try:
        conn = sqlite3.connect(str(target), timeout=10.0)
    finally:
        os.umask(previous_umask)
    try:
        os.chmod(target, 0o600)
    except OSError:
        conn.close()
        raise
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


def cmd_migrate(path: str) -> int:
    voip.init_voip_schema(path)
    print(f"MIGRATION | PASS | {Path(path).expanduser().resolve()}")
    return cmd_doctor(path, quiet=True)


def _sfu_readiness() -> dict:
    """Report SFU release gates without exposing any credential material."""
    def enabled(name: str) -> bool:
        return os.environ.get(name, "0").strip().lower() in {"1", "true", "yes", "on"}

    try:
        from ness_voice_sfu import client_sdk_artifact_ready, release_ready, server_image_attested
        browser_artifact = bool(client_sdk_artifact_ready())
        server_image = bool(server_image_attested())
        server_release = bool(release_ready())
        adapter_error = None
    except Exception as exc:
        browser_artifact = False
        server_image = False
        server_release = False
        adapter_error = type(exc).__name__
    gates = {
        "group_calls_enabled": enabled("NESS_VOIP_GROUP_CALLS_ENABLED"),
        "server_guardrails_attested": enabled("NESS_VOIP_SFU_GUARDRAILS_CONFIRMED"),
        "server_image_digest_and_attestation_verified": server_image,
        "browser_sdk_flag": enabled("NESS_VOIP_SFU_CLIENT_SDK_READY"),
        "browser_sdk_artifact_sha256_verified": browser_artifact,
        "self_hosted_token_revocation_attested": enabled("NESS_VOIP_SFU_TOKEN_REVOCATION_READY"),
        "server_release_ready": server_release,
    }
    optional_platforms = {
        # This diagnostic applies only to a separately maintained native host.
        # It is deliberately not included in the universal browser/PWA gate.
        "optional_android_native_host_attested": enabled("NESS_VOIP_SFU_ANDROID_HOST_ATTESTED"),
    }
    return {"release_ready": bool(all(gates.values())), "gates": gates,
            "optional_platforms": optional_platforms, "adapter_error": adapter_error}


def _snapshot(conn: sqlite3.Connection) -> dict:
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    missing = sorted(REQUIRED_TABLES - tables)
    if missing:
        raise RuntimeError("Missing required tables: " + ", ".join(missing))
    quick = [r[0] for r in conn.execute("PRAGMA quick_check(1)").fetchall()]
    fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
    journal = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    room_counts = {r[0]: int(r[1]) for r in conn.execute(
        "SELECT state,COUNT(*) FROM voip_conferences GROUP BY state"
    )}
    member_counts = {r[0]: int(r[1]) for r in conn.execute(
        "SELECT member_state,COUNT(*) FROM voip_conference_members GROUP BY member_state"
    )}
    invite_counts = {r[0]: int(r[1]) for r in conn.execute(
        "SELECT CASE WHEN revoked_at IS NOT NULL THEN 'revoked' WHEN expires_at<=? THEN 'expired' "
        "WHEN uses_count>=max_uses THEN 'exhausted' ELSE 'active' END status,COUNT(*) "
        "FROM voip_conference_invites GROUP BY status", (time.time(),)
    )}
    open_reports = int(conn.execute("SELECT COUNT(*) FROM voip_conference_reports WHERE state='open'").fetchone()[0])
    audit_rows = int(conn.execute("SELECT COUNT(*) FROM voip_conference_audit").fetchone()[0])
    media_states = {r[0]: int(r[1]) for r in conn.execute(
        "SELECT media_state,COUNT(*) FROM voip_conferences GROUP BY media_state"
    )}
    outbox_states = {r[0]: int(r[1]) for r in conn.execute(
        "SELECT state,COUNT(*) FROM voip_conference_media_outbox GROUP BY state"
    )}
    billing_events = int(conn.execute("SELECT COUNT(*) FROM voip_conference_billing_events").fetchone()[0])
    now = time.time()
    group_subscriptions = {
        "active": int(conn.execute(
            "SELECT COUNT(*) FROM voip_group_subscriptions s WHERE s.starts_at<=? AND s.expires_at>? "
            "AND NOT EXISTS (SELECT 1 FROM voip_group_subscription_events e "
            "WHERE e.subscription_id=s.subscription_id AND e.action='revoked')", (now, now)
        ).fetchone()[0]),
        "expired": int(conn.execute(
            "SELECT COUNT(*) FROM voip_group_subscriptions s WHERE s.expires_at<=? "
            "AND NOT EXISTS (SELECT 1 FROM voip_group_subscription_events e "
            "WHERE e.subscription_id=s.subscription_id AND e.action='revoked')", (now,)
        ).fetchone()[0]),
        "revoked": int(conn.execute(
            "SELECT COUNT(DISTINCT subscription_id) FROM voip_group_subscription_events WHERE action='revoked'"
        ).fetchone()[0]),
    }
    return {
        "tables": sorted(REQUIRED_TABLES), "quick_check": quick,
        "foreign_key_errors": len(fk_errors), "journal_mode": journal,
        "room_states": room_counts, "member_states": member_counts,
        "media_states": media_states, "media_outbox_states": outbox_states,
        "billing_events": billing_events, "group_subscriptions": group_subscriptions,
        "invite_states": invite_counts, "open_reports": open_reports,
        "audit_events": audit_rows,
        "sfu_readiness": _sfu_readiness(),
    }


def cmd_doctor(path: str, quiet: bool = False) -> int:
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        print(f"DATABASE | MISSING | {p}", file=sys.stderr)
        return 2
    try:
        conn = _readonly(str(p))
        try:
            snapshot = _snapshot(conn)
        finally:
            conn.close()
    except (sqlite3.Error, RuntimeError, OSError) as exc:
        print(f"DOCTOR | FAIL | {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    mode = stat.S_IMODE(p.stat().st_mode)
    shared_storage = str(p).startswith(("/storage/emulated/0/", "/sdcard/", "/storage/self/primary/"))
    checks = [
        (snapshot["quick_check"] == ["ok"], "sqlite_quick_check", snapshot["quick_check"]),
        (snapshot["foreign_key_errors"] == 0, "foreign_key_check", snapshot["foreign_key_errors"]),
        (snapshot["journal_mode"] == "wal", "journal_mode", snapshot["journal_mode"]),
        (os.name == "nt" or mode & 0o077 == 0, "database_permissions_0600", oct(mode)),
    ]
    if not quiet:
        print("NESS VOICE DOCTOR | READ ONLY")
        print(f"PLATFORM | {sys.platform} | Python {sys.version.split()[0]} | SQLite {sqlite3.sqlite_version}")
        print(f"DATABASE | {p}")
        for ok, name, value in checks:
            print(f"{'PASS' if ok else 'FAIL'} | {name} | {value}")
        print("ROOM STATES | " + json.dumps(snapshot["room_states"], sort_keys=True))
        print("MEMBER STATES | " + json.dumps(snapshot["member_states"], sort_keys=True))
        print("INVITE STATES | " + json.dumps(snapshot["invite_states"], sort_keys=True))
        print("MEDIA STATES | " + json.dumps(snapshot["media_states"], sort_keys=True))
        print("MEDIA OUTBOX | " + json.dumps(snapshot["media_outbox_states"], sort_keys=True))
        print(f"BILLING EVENTS | {snapshot['billing_events']} | OPEN REPORTS | {snapshot['open_reports']} | AUDIT EVENTS | {snapshot['audit_events']}")
        print("GROUP SUBSCRIPTIONS | " + json.dumps(snapshot["group_subscriptions"], sort_keys=True))
        print("SFU READINESS | " + json.dumps(snapshot["sfu_readiness"], sort_keys=True))
        if not snapshot["sfu_readiness"]["release_ready"]:
            print("WARNING | Group audio remains fail-closed. Do not set readiness flags without the exact local browser/PWA SDK artifact, token-revocation proof and server guardrail evidence.")
        if snapshot["media_outbox_states"].get("pending", 0):
            print("WARNING | SFU media revocations are pending. Run `python scripts/ness_voice_ops.py cleanup` and verify SFU reachability.")
        if snapshot["media_states"].get("degraded", 0):
            print("WARNING | One or more conference media rooms are degraded; media-token issuance must remain disabled until recovery.")
        if shared_storage:
            print("WARNING | Android shared storage detected. SQLite WAL reliability depends on the storage provider; prefer Termux private storage for the live DB and keep backups on shared storage.")
        if snapshot["journal_mode"] != "wal":
            print("WARNING | Run `python scripts/ness_voice_ops.py migrate` to apply/verify the NESS Voice WAL schema.")
    return 0 if all(ok for ok, _, _ in checks) else 2


def cmd_status(path: str) -> int:
    p = Path(path).expanduser().resolve()
    try:
        conn = _readonly(str(p))
        try:
            snapshot = _snapshot(conn)
        finally:
            conn.close()
    except (sqlite3.Error, RuntimeError, OSError) as exc:
        print(f"STATUS | FAIL | {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    status = {
        "database": str(p),
        "journal_mode": snapshot["journal_mode"],
        "quick_check": snapshot["quick_check"],
        "foreign_key_errors": snapshot["foreign_key_errors"],
        "rooms": snapshot["room_states"],
        "members": snapshot["member_states"],
        "invitations": snapshot["invite_states"],
        "media_states": snapshot["media_states"],
        "media_outbox": snapshot["media_outbox_states"],
        "billing_events": snapshot["billing_events"],
        "group_subscriptions": snapshot["group_subscriptions"],
        "open_reports": snapshot["open_reports"],
        "audit_events": snapshot["audit_events"],
        "sfu_readiness": snapshot["sfu_readiness"],
    }
    print("NESS VOICE STATUS | READ ONLY")
    print(json.dumps(status, ensure_ascii=False, sort_keys=True, indent=2))
    return 0 if snapshot["quick_check"] == ["ok"] and snapshot["foreign_key_errors"] == 0 else 2


def cmd_export_audit(path: str, conference_id: str, output: str) -> int:
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,64}", str(conference_id or "")):
        print("AUDIT EXPORT | FAIL | Invalid conference identifier", file=sys.stderr)
        return 2
    target = Path(output).expanduser().resolve()
    try:
        conn = _readonly(path)
        try:
            exists = conn.execute("SELECT 1 FROM voip_conferences WHERE conference_id=?", (conference_id,)).fetchone()
            if not exists:
                print("AUDIT EXPORT | FAIL | Conference not found", file=sys.stderr)
                return 2
            rows = conn.execute(
                "SELECT id,actor_wallet_id,target_wallet_id,action,details_json,created_at "
                "FROM voip_conference_audit WHERE conference_id=? ORDER BY id ASC", (conference_id,)
            ).fetchall()
            events = []
            for row in rows:
                item = dict(row)
                try:
                    item["details"] = json.loads(item.pop("details_json"))
                except (TypeError, ValueError):
                    item["details"] = {}
                    item.pop("details_json", None)
                events.append(item)
            payload = {
                "schema": "ness-voice-conference-audit-v1",
                "conference_id": conference_id,
                "exported_at": time.time(),
                "event_count": len(events),
                "events": events,
            }
        finally:
            conn.close()
        data = (json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(str(target), flags, 0o600)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        except Exception:
            try:
                target.unlink()
            except OSError:
                pass
            raise
        print("AUDIT EXPORT | PASS")
        print(f"CONFERENCE | {conference_id}")
        print(f"EVENTS | {len(events)}")
        print(f"OUTPUT | {target}")
        print(f"MODE | {oct(target.stat().st_mode & 0o777)} | no overwrite")
        print(f"SHA256 | {hashlib.sha256(data).hexdigest()}")
        return 0
    except FileExistsError:
        print("AUDIT EXPORT | FAIL | Output already exists; choose a new path", file=sys.stderr)
        return 2
    except (sqlite3.Error, OSError, RuntimeError) as exc:
        print(f"AUDIT EXPORT | FAIL | {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


def cmd_cleanup(path: str) -> int:
    conn = _writable(path)
    try:
        result = cleanup_conferences(conn)
        conn.commit()
        print("CONFERENCE CLEANUP | PASS | " + json.dumps(result, sort_keys=True))
    except Exception as exc:
        conn.rollback()
        print(f"CONFERENCE CLEANUP | FAIL | {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    finally:
        conn.close()
    return cmd_doctor(path, quiet=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="NESS Voice Termux/VPS operations")
    parser.add_argument("--database", help="Override DB_PATH (default: config.DB_PATH)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="Read-only database and conference audit")
    sub.add_parser("status", help="Read-only conference counts and database status")
    sub.add_parser("migrate", help="Apply the idempotent NESS Voice schema")
    sub.add_parser("cleanup", help="Release expired conference leases and invitations")
    export = sub.add_parser("export-audit", help="Export a private immutable conference audit JSON")
    export.add_argument("--conference-id", required=True)
    export.add_argument("--output", required=True)
    args = parser.parse_args()
    path = _db_path(args.database)
    if args.command == "doctor":
        return cmd_doctor(path)
    if args.command == "status":
        return cmd_status(path)
    if args.command == "migrate":
        return cmd_migrate(path)
    if args.command == "cleanup":
        return cmd_cleanup(path)
    if args.command == "export-audit":
        return cmd_export_audit(path, args.conference_id, args.output)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
