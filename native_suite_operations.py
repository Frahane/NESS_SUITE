"""Read-only diagnostics and explicit, conservative reconciliation for NESS Suite push.

The module deliberately avoids provider calls and never returns raw device IDs,
wallet IDs, tokens, ciphertext, APNs topics, or untrusted error strings.
Reconciliation is opt-in and limited to deterministic local invariants.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import time
from typing import Any, Callable

ALLOWED_SERVICES = {"tempmail", "burn", "pay", "ssh", "storage", "wormhole"}
ALLOWED_EVENTS = {
    ("tempmail", "new_message"),
    ("burn", "drop_accessed"),
    ("pay", "payment_received"),
    ("ssh", "key_activated"),
    ("ssh", "license_activated"),
    ("storage", "object_created"),
    ("wormhole", "license_activated"),
}
PROVIDER_BY_PLATFORM = {"android": "fcm", "ios": "apns"}
MAX_ATTEMPTS = 4


def _fingerprint(value: object) -> str:
    raw = str(value or "").encode("utf-8", "replace")
    return hashlib.sha256(raw).hexdigest()[:20]


def _provider_token_valid(provider: str, token: str) -> bool:
    import re
    if provider == "fcm":
        return bool(re.fullmatch(r"[A-Za-z0-9:._-]{8,4096}", token))
    if provider == "apns":
        return bool(re.fullmatch(r"(?:[0-9a-fA-F]{2}){32,64}", token))
    return False


def _parse_services(raw: object) -> tuple[set[str], bool]:
    try:
        value = json.loads(str(raw or "[]"))
    except (TypeError, ValueError):
        return set(), False
    if not isinstance(value, list) or not value:
        return set(), False
    if any(not isinstance(item, str) or item not in ALLOWED_SERVICES for item in value):
        return set(), False
    if len(set(value)) != len(value):
        return set(), False
    return set(value), True


def ensure_ops_schema(conn: sqlite3.Connection) -> None:
    """Create the non-sensitive audit ledger used only by explicit reconciliation."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS ness_native_suite_ops_audit (
            audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
            operation_id TEXT NOT NULL,
            action TEXT NOT NULL,
            finding_code TEXT NOT NULL,
            resource_fingerprint TEXT NOT NULL,
            occurred_at REAL NOT NULL,
            metadata_json TEXT NOT NULL DEFAULT '{}'
        );
        CREATE INDEX IF NOT EXISTS idx_ness_native_suite_ops_audit_time
            ON ness_native_suite_ops_audit(occurred_at);
        CREATE INDEX IF NOT EXISTS idx_ness_native_suite_ops_audit_operation
            ON ness_native_suite_ops_audit(operation_id,audit_id);
        """
    )


def _add_finding(findings: list[dict[str, Any]], severity: str, code: str,
                 resource_type: str, resource_id: object, *, service: str | None = None,
                 provider: str | None = None, action: str | None = None) -> None:
    item: dict[str, Any] = {
        "severity": severity,
        "code": code,
        "resource_type": resource_type,
        "fingerprint": _fingerprint(resource_id),
    }
    if service in ALLOWED_SERVICES:
        item["service"] = service
    if provider in {"fcm", "apns"}:
        item["provider"] = provider
    if action:
        item["recommended_action"] = action
    findings.append(item)


def diagnose_connection(
    conn: sqlite3.Connection,
    *,
    now: float | None = None,
    token_decoder: Callable[[str, str, str], str] | None = None,
    token_key_available: bool = False,
    transport_status: dict[str, bool] | None = None,
) -> dict[str, Any]:
    """Return a bounded, privacy-safe snapshot of Native Suite delivery health."""
    stamp = float(time.time() if now is None else now)
    conn.row_factory = sqlite3.Row
    findings: list[dict[str, Any]] = []

    registrations = conn.execute(
        "SELECT r.*,d.wallet_id AS paired_wallet_id,d.platform AS paired_platform,"
        "d.app_id AS paired_app_id,d.state AS paired_state "
        "FROM ness_native_suite_push_registrations r "
        "LEFT JOIN voip_native_devices d ON d.device_id=r.device_id"
    ).fetchall()
    registration_counts = {"active": 0, "revoked": 0, "invalid": 0}

    for row in registrations:
        device_id = str(row["device_id"])
        state = str(row["state"] or "unknown")
        if state in registration_counts:
            registration_counts[state] += 1
        if row["paired_state"] is None:
            _add_finding(findings, "critical", "registration_device_missing", "registration", device_id,
                         provider=row["provider"], action="revoke_registration_and_suppress_queue")
            continue
        if row["paired_state"] != "active":
            _add_finding(findings, "high", "registration_device_inactive", "registration", device_id,
                         provider=row["provider"], action="revoke_registration_and_suppress_queue")
        if (row["wallet_id"] != row["paired_wallet_id"] or
                row["platform"] != row["paired_platform"] or
                row["app_id"] != row["paired_app_id"] or
                PROVIDER_BY_PLATFORM.get(str(row["paired_platform"] or "")) != row["provider"]):
            _add_finding(findings, "critical", "registration_identity_mismatch", "registration", device_id,
                         provider=row["provider"], action="revoke_registration_and_suppress_queue")
        selected, valid_services = _parse_services(row["services_json"])
        if not valid_services:
            _add_finding(findings, "high", "registration_consent_invalid", "registration", device_id,
                         provider=row["provider"], action="invalidate_registration_and_suppress_queue")
        if row["state"] == "active" and row["last_success_at"] is None:
            _add_finding(findings, "info", "provider_never_accepted", "registration", device_id,
                         provider=row["provider"], action="verify_device_and_provider_configuration")
        elif row["state"] == "active" and row["last_success_at"] is not None:
            age = stamp - float(row["last_success_at"])
            if age > 90 * 86400:
                _add_finding(findings, "warning", "provider_success_stale", "registration", device_id,
                             provider=row["provider"], action="verify_token_lifecycle_on_device")

        if token_key_available and token_decoder and row["state"] == "active":
            try:
                token = token_decoder(str(row["token_ciphertext"]), device_id, str(row["provider"]))
            except Exception:
                # An authentication failure can also mean the operator deployed
                # the wrong storage key. Never label it tampering or auto-revoke.
                _add_finding(findings, "warning", "registration_token_decryption_failed", "registration", device_id,
                             provider=row["provider"], action="verify_storage_key_before_token_repair")
            else:
                if not _provider_token_valid(str(row["provider"]), token):
                    _add_finding(findings, "critical", "registration_token_format_invalid", "registration", device_id,
                                 provider=row["provider"], action="invalidate_registration_and_suppress_queue")
                else:
                    digest = hashlib.sha256(token.encode("ascii")).hexdigest()
                    if not hmac.compare_digest(digest, str(row["token_hash"])):
                        _add_finding(findings, "critical", "registration_token_hash_mismatch", "registration", device_id,
                                     provider=row["provider"], action="invalidate_registration_and_suppress_queue")

    if registration_counts["active"] and not token_key_available:
        _add_finding(findings, "critical", "token_storage_key_unavailable", "system", "native-suite-storage-key",
                     action="restore_the_exact_32_byte_storage_key_before_dispatch")

    active_by_provider = {
        provider: sum(1 for row in registrations if row["state"] == "active" and row["provider"] == provider)
        for provider in ("fcm", "apns")
    }
    for provider, active_count in active_by_provider.items():
        if active_count and not bool((transport_status or {}).get(provider, False)):
            _add_finding(findings, "high", "active_registration_transport_unavailable", "provider",
                         f"{provider}:{active_count}", provider=provider,
                         action="restore_provider_configuration_without_revoking_devices")

    outbox_counts: dict[str, int] = {}
    outbox = conn.execute(
        "SELECT o.*,r.state AS registration_state,r.services_json,d.state AS device_state "
        "FROM ness_native_suite_notification_outbox o "
        "LEFT JOIN ness_native_suite_push_registrations r ON r.device_id=o.device_id "
        "LEFT JOIN voip_native_devices d ON d.device_id=o.device_id"
    ).fetchall()
    for row in outbox:
        state = str(row["state"] or "unknown")
        outbox_counts[state] = outbox_counts.get(state, 0) + 1
        event_id = str(row["event_id"])
        if state == "dead":
            _add_finding(findings, "warning", "outbox_dead_letter", "event", event_id,
                         service=str(row["service"]), action="inspect_bounded_attempt_journal")
        if state == "pending" and float(row["created_at"] or stamp) <= stamp - 15 * 60 and \
                float(row["next_attempt_at"] or stamp) <= stamp:
            _add_finding(findings, "warning", "outbox_pending_backlog", "event", event_id,
                         service=str(row["service"]), action="inspect_dispatcher_and_provider_readiness")
        if state == "pending" and int(row["attempts"] or 0) >= MAX_ATTEMPTS:
            _add_finding(findings, "warning", "outbox_retry_budget_exhausted", "event", event_id,
                         service=str(row["service"]), action="dead_letter_event")
        if state == "pending" and (row["lease_token"] or row["lease_until"] is not None):
            _add_finding(findings, "warning", "outbox_pending_has_lease_metadata", "event", event_id,
                         service=str(row["service"]), action="clear_stale_lease_metadata")
        if state in {"pending", "sending"}:
            if float(row["expires_at"] or 0) <= stamp:
                _add_finding(findings, "warning", "outbox_expired_but_unsettled", "event", event_id,
                             service=str(row["service"]), action="mark_expired")
            if row["registration_state"] != "active" or row["device_state"] != "active":
                _add_finding(findings, "high", "outbox_without_active_authorization", "event", event_id,
                             service=str(row["service"]), action="suppress_event")
            selected, valid_services = _parse_services(row["services_json"])
            if not valid_services or str(row["service"]) not in selected:
                _add_finding(findings, "high", "outbox_consent_not_valid", "event", event_id,
                             service=str(row["service"]), action="suppress_event")
            if (str(row["service"]), str(row["event_type"])) not in ALLOWED_EVENTS:
                _add_finding(findings, "high", "outbox_event_not_allowlisted", "event", event_id,
                             service=str(row["service"]), action="suppress_event")
            if state == "sending" and (
                    not row["lease_token"] or row["lease_until"] is None or
                    float(row["lease_until"] or 0) <= stamp):
                code = "outbox_lease_missing" if not row["lease_token"] or row["lease_until"] is None else "outbox_lease_expired"
                _add_finding(findings, "warning", code, "event", event_id,
                             service=str(row["service"]), action="recover_or_dead_letter")

    receipt_rows = conn.execute(
        "SELECT x.event_id,x.device_id,x.provider,x.updated_at,o.event_id AS matching_event "
        "FROM ness_native_suite_notification_receipts x "
        "LEFT JOIN ness_native_suite_notification_outbox o "
        "ON o.event_id=x.event_id AND o.device_id=x.device_id"
    ).fetchall()
    orphan_receipts = 0
    for row in receipt_rows:
        if row["matching_event"] is None:
            orphan_receipts += 1
            receipt_age = stamp - float(row["updated_at"] or 0)
            retention_expected = receipt_age >= 7 * 86400
            _add_finding(findings, "info" if retention_expected else "warning",
                         "receipt_parent_expired_by_retention" if retention_expected else "orphan_receipt",
                         "receipt", f"{row['event_id']}:{row['device_id']}", provider=row["provider"],
                         action="none_retention_expected" if retention_expected else "review_database_integrity")

    severity_counts = {key: 0 for key in ("critical", "high", "warning", "info")}
    for item in findings:
        severity_counts[item["severity"]] += 1
    status = "critical" if severity_counts["critical"] else "degraded" if (
        severity_counts["high"] or severity_counts["warning"]
    ) else "healthy"
    report = {
        "schema_version": 1,
        "generated_at": int(stamp),
        "status": status,
        "summary": {
            "registrations": registration_counts,
            "outbox": dict(sorted(outbox_counts.items())),
            "receipts": {"total": len(receipt_rows), "orphaned": orphan_receipts},
            "findings": severity_counts,
        },
        "transports": {
            provider: {"configured": bool((transport_status or {}).get(provider, False))}
            for provider in ("fcm", "apns")
        },
        "key_material": {"token_decryption_available": bool(token_key_available)},
        "findings": findings[:2000],
        "findings_truncated": max(0, len(findings) - 2000),
        "semantics": {
            "provider_accepted_is_not_device_receipt": True,
            "received_and_opened_are_application_callbacks_only": True,
            "os_presentation_is_not_claimed": True,
        },
    }
    return report


def reconcile_connection(
    conn: sqlite3.Connection,
    *,
    now: float | None = None,
    apply: bool = False,
    token_decoder: Callable[[str, str, str], str] | None = None,
    token_key_available: bool = False,
    before_apply: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Plan or apply deterministic corrections under a serialized DB snapshot.

    Apply mode creates the audit schema first, then obtains ``BEGIN IMMEDIATE``
    *before reading repair candidates*. This is essential: planning from a stale
    snapshot and later applying by event ID can otherwise overwrite a newer
    consent or lease transition. The optional callback runs under that lock and
    before the first repair read; the CLI uses it to create a matching pre-change
    backup. A caller-owned transaction is rejected rather than silently committed.
    """
    if before_apply is not None and not apply:
        raise ValueError("before_apply is only valid in apply mode")
    if not apply:
        return _reconcile_connection_snapshot(
            conn, now=now, apply=False, token_decoder=token_decoder,
            token_key_available=token_key_available,
        )

    if conn.in_transaction:
        raise RuntimeError("reconciliation requires a connection without an active transaction")
    ensure_ops_schema(conn)
    conn.execute("BEGIN IMMEDIATE")
    try:
        if before_apply is not None:
            before_apply()
        result = _reconcile_connection_snapshot(
            conn, now=now, apply=True, token_decoder=token_decoder,
            token_key_available=token_key_available,
        )
        conn.commit()
        return result
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise


def _reconcile_connection_snapshot(
    conn: sqlite3.Connection,
    *,
    now: float | None,
    apply: bool,
    token_decoder: Callable[[str, str, str], str] | None,
    token_key_available: bool,
) -> dict[str, Any]:
    """Build and, when already transaction-locked, apply the repair plan."""
    stamp = float(time.time() if now is None else now)
    conn.row_factory = sqlite3.Row
    actions: list[dict[str, Any]] = []
    mutations: list[tuple[str, str, str, str]] = []
    operation_id = __import__("secrets").token_urlsafe(18) if apply else None

    registrations = conn.execute(
        "SELECT r.*,d.wallet_id AS paired_wallet_id,d.platform AS paired_platform,"
        "d.app_id AS paired_app_id,d.state AS paired_state "
        "FROM ness_native_suite_push_registrations r "
        "LEFT JOIN voip_native_devices d ON d.device_id=r.device_id "
        "WHERE r.state='active'"
    ).fetchall()

    invalid_registrations: set[str] = set()
    for row in registrations:
        device_id = str(row["device_id"])
        selected, valid_services = _parse_services(row["services_json"])
        reason = None
        target_state = "revoked"
        if row["paired_state"] is None or row["paired_state"] != "active":
            reason = "registration_device_inactive"
        elif (row["wallet_id"] != row["paired_wallet_id"] or
              row["platform"] != row["paired_platform"] or
              row["app_id"] != row["paired_app_id"] or
              PROVIDER_BY_PLATFORM.get(str(row["paired_platform"] or "")) != row["provider"]):
            reason = "registration_identity_mismatch"
        elif not valid_services:
            reason = "registration_consent_invalid"
            target_state = "invalid"
        elif token_key_available and token_decoder:
            try:
                token = token_decoder(str(row["token_ciphertext"]), device_id, str(row["provider"]))
                if not _provider_token_valid(str(row["provider"]), token):
                    reason = "registration_token_format_invalid"
                    target_state = "invalid"
                else:
                    digest = hashlib.sha256(token.encode("ascii")).hexdigest()
                    if not hmac.compare_digest(digest, str(row["token_hash"])):
                        reason = "registration_token_hash_mismatch"
                        target_state = "invalid"
            except Exception:
                # A decryption failure may mean the operator deployed the wrong
                # key. Never destroy the registration based on an ambiguous key error.
                pass
        if reason:
            invalid_registrations.add(device_id)
            actions.append({
                "action": "set_registration_state",
                "finding_code": reason,
                "resource_type": "registration",
                "fingerprint": _fingerprint(device_id),
                "target_state": target_state,
            })
            mutations.append(("registration", device_id, reason, target_state))

    if apply and actions:
        for _, device_id, reason, target_state in mutations:
            conn.execute(
                "UPDATE ness_native_suite_push_registrations SET state=?,revoked_at=?,updated_at=? "
                "WHERE device_id=? AND state='active'",
                (target_state, stamp, stamp, device_id),
            )
            suppressed_cursor = conn.execute(
                "UPDATE ness_native_suite_notification_outbox SET state='suppressed',"
                "lease_until=NULL,lease_token=NULL,last_error='authorization reconciled' "
                "WHERE device_id=? AND state IN ('pending','sending')",
                (device_id,),
            )
            conn.execute(
                "INSERT INTO ness_native_suite_ops_audit "
                "(operation_id,action,finding_code,resource_fingerprint,occurred_at,metadata_json) "
                "VALUES(?,?,?,?,?,?)",
                (operation_id, "registration_quarantined", reason, _fingerprint(device_id), stamp,
                 json.dumps({"target_state": target_state,
                             "suppressed_events": max(0, int(suppressed_cursor.rowcount or 0))},
                            separators=(",", ":"))),
            )

    # Re-read queue after registration quarantine was applied (or planned).
    queue = conn.execute(
        "SELECT o.*,r.state AS registration_state,r.services_json,d.state AS device_state "
        "FROM ness_native_suite_notification_outbox o "
        "LEFT JOIN ness_native_suite_push_registrations r ON r.device_id=o.device_id "
        "LEFT JOIN voip_native_devices d ON d.device_id=o.device_id "
        "WHERE o.state IN ('pending','sending')"
    ).fetchall()

    queue_actions: list[tuple[str, str, str]] = []
    for row in queue:
        event_id = str(row["event_id"])
        device_id = str(row["device_id"])
        state = str(row["state"])
        reason = None
        target = None
        if float(row["expires_at"] or 0) <= stamp:
            reason, target = "outbox_expired_but_unsettled", "expired"
        elif (device_id in invalid_registrations or row["registration_state"] != "active" or
              row["device_state"] != "active"):
            reason, target = "outbox_without_active_authorization", "suppressed"
        else:
            selected, valid_services = _parse_services(row["services_json"])
            if not valid_services or str(row["service"]) not in selected:
                reason, target = "outbox_consent_not_valid", "suppressed"
            elif (str(row["service"]), str(row["event_type"])) not in ALLOWED_EVENTS:
                reason, target = "outbox_event_not_allowlisted", "suppressed"
            elif state == "pending" and int(row["attempts"] or 0) >= MAX_ATTEMPTS:
                reason, target = "outbox_retry_budget_exhausted", "dead"
            elif state == "pending" and (row["lease_token"] or row["lease_until"] is not None):
                reason, target = "outbox_pending_has_lease_metadata", "pending"
            elif state == "sending" and (
                    not row["lease_token"] or row["lease_until"] is None or
                    float(row["lease_until"] or 0) <= stamp):
                target = "dead" if int(row["attempts"] or 0) >= MAX_ATTEMPTS else "pending"
                reason = "outbox_lease_recovered"
        if reason and target:
            actions.append({
                "action": "set_event_state",
                "finding_code": reason,
                "resource_type": "event",
                "fingerprint": _fingerprint(event_id),
                "from_state": state,
                "target_state": target,
            })
            queue_actions.append((event_id, reason, target))

    if apply and queue_actions:
        for event_id, reason, target in queue_actions:
            conn.execute(
                "UPDATE ness_native_suite_notification_outbox SET state=?,"
                "lease_until=NULL,lease_token=NULL,"
                "next_attempt_at=CASE WHEN ?='pending' THEN ? ELSE next_attempt_at END,"
                "last_error=? WHERE event_id=? AND state IN ('pending','sending')",
                (target, target, stamp, reason, event_id),
            )
            conn.execute(
                "INSERT INTO ness_native_suite_ops_audit "
                "(operation_id,action,finding_code,resource_fingerprint,occurred_at,metadata_json) "
                "VALUES(?,?,?,?,?,?)",
                (operation_id, "event_reconciled", reason, _fingerprint(event_id), stamp,
                 json.dumps({"target_state": target}, separators=(",", ":"))),
            )

    if apply and (mutations or queue_actions):
        conn.execute("DELETE FROM ness_native_suite_ops_audit WHERE occurred_at<?", (stamp - 90 * 86400,))

    return {
        "schema_version": 1,
        "mode": "apply" if apply else "dry_run",
        "generated_at": int(stamp),
        "planned_actions": len(actions),
        "applied_actions": len(mutations) + len(queue_actions) if apply else 0,
        "actions": actions[:2000],
        "actions_truncated": max(0, len(actions) - 2000),
        "safety": {
            "provider_calls_performed": False,
            "consent_granted_or_reenabled": False,
            "registrations_activated": False,
            "ambiguous_token_decryption_failures_mutated": False,
        },
    }
