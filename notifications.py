"""NESS SUITE shared Web Push and notification outbox.

Push payloads are deliberately metadata-minimal: event identifiers and an
allow-listed event classification only. They are wake-up hints, never proof of
an application event or authorization to read the underlying resource.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from urllib.parse import urlparse

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except Exception:  # fail closed: notifications cannot be registered without encryption
    AESGCM = None

from config import DB_PATH

_DEVICE_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_PUSH_SUFFIXES = (".push.services.mozilla.com", ".fcm.googleapis.com", ".push.apple.com")
_ALLOWED_SERVICES = {"tempmail", "burn", "pay", "ssh", "storage", "wormhole"}
_NATIVE_SUITE_CONSENT_VERSION = "suite-alerts-v1"
_NATIVE_SUITE_PROVIDERS = {"android": "fcm", "ios": "apns"}
_NATIVE_SUITE_EVENT_LEASE_SECONDS = 45
_NATIVE_SUITE_MAX_ATTEMPTS = 4
_EVENT_RULES = {
    ("tempmail", "new_message"): {"path": "/", "title": "New message received", "body": "Your NESS TempMail inbox has received a new message."},
    # Burn increments its download quota before the response stream begins. The
    # notification therefore reports an authorized access, not a completed
    # transfer, which may still fail later at the network/client layer.
    ("burn", "drop_accessed"): {"path": "/burn", "title": "Burn share accessed", "body": "A download was authorized for one of your NESS Burn shares."},
    ("pay", "payment_received"): {"path": "/invoice", "title": "Payment confirmed", "body": "A NESS Pay transaction was verified and recorded."},
    ("ssh", "key_activated"): {"path": "/ssh-access", "title": "SSH key activated", "body": "Your SSH public key activation was confirmed."},
    ("ssh", "license_activated"): {"path": "/ssh-access", "title": "SSH access updated", "body": "Your NESS SSH access license is active."},
    ("storage", "object_created"): {"path": "/storage", "title": "NESS Storage object created", "body": "A new private object was created in your NESS Storage workspace."},
    ("wormhole", "license_activated"): {"path": "/wormhole", "title": "NESS Wormhole access activated", "body": "A paid NESS Wormhole tool license was activated or extended."},
    # Internal, user-triggered diagnostics event. It is never a selectable
    # product service and is eligible only for a subscription with >=1 service
    # explicitly enabled.
    ("system", "test"): {"path": "/suite", "title": "NESS SUITE test alert", "body": "A test alert reached the NESS SUITE notification worker on this device."},
}
_PUSH_HTTP_TIMEOUT_SECONDS = 10
# One event is claimed per dispatcher pass. Its at-most-eight endpoints are sent
# concurrently with a 10 s per-request timeout; 60 s leaves scheduler/DB margin.
_PUSH_EVENT_LEASE_SECONDS = 60
_PUSH_MAX_CONCURRENT_ENDPOINTS = 8

_deps: dict = {}
_worker_started = False
_worker_lock = threading.Lock()


def device_id_from_owner_key(owner_key: str | None, namespace: str) -> str:
    """Return a validated bare device ID from a namespaced product owner key.

    Product tables store owner IDs as ``<namespace>:<device-id>`` while the
    outbox intentionally accepts only the bare browser device ID. Requiring
    the exact namespace prevents malformed owner records from being routed to
    an unrelated device.
    """
    value = str(owner_key or "").strip()
    prefix = str(namespace or "").strip().lower() + ":"
    if prefix == ":" or not value.startswith(prefix):
        return ""
    device = value[len(prefix):]
    return device if _DEVICE_RE.fullmatch(device) else ""


def _b64u_decode(value: str) -> bytes:
    value = str(value or "").strip()
    if not value or not _B64URL_RE.fullmatch(value):
        raise ValueError("Invalid base64url value")
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _b64u_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _storage_key() -> bytes | None:
    # Keep the established operator key name so existing Voice installations
    # can share one protected key without re-registering their own VAPID keys.
    raw = os.environ.get("NESS_VOIP_PUSH_STORAGE_KEY", "").strip()
    try:
        key = _b64u_decode(raw)
        return key if len(key) == 32 else None
    except Exception:
        return None


def _encrypt_auth_secret(secret: str) -> str:
    key = _storage_key()
    if not key or AESGCM is None:
        raise RuntimeError("Push subscription encryption is unavailable")
    nonce = secrets.token_bytes(12)
    cipher = AESGCM(key).encrypt(nonce, secret.encode("ascii"), b"NESS-SUITE-PUSH-AUTH-v1")
    return _b64u_encode(nonce + cipher)


def _decrypt_auth_secret(value: str) -> str:
    key = _storage_key()
    if not key or AESGCM is None:
        raise RuntimeError("Push subscription encryption is unavailable")
    raw = _b64u_decode(value)
    if len(raw) < 29:
        raise ValueError("Invalid encrypted push secret")
    return AESGCM(key).decrypt(raw[:12], raw[12:], b"NESS-SUITE-PUSH-AUTH-v1").decode("ascii")


def _push_configured() -> bool:
    """Use the shared readiness probe; never advertise an undeliverable channel."""
    try:
        from webpush_runtime import webpush_ready
        return webpush_ready()
    except Exception:
        return False


def _endpoint_allowed(endpoint: str) -> bool:
    try:
        parsed = urlparse(endpoint)
        host = (parsed.hostname or "").lower().rstrip(".")
        if parsed.scheme != "https" or not host or parsed.username or parsed.password:
            return False
        if parsed.port not in (None, 443) or host == "localhost" or host.endswith(".localhost"):
            return False
        try:
            ipaddress.ip_address(host)
            return False
        except ValueError:
            pass
        return any(host == suffix.lstrip(".") or host.endswith(suffix) for suffix in _PUSH_SUFFIXES)
    except Exception:
        return False


def init_schema() -> None:
    conn = sqlite3.connect(DB_PATH, timeout=5)
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS ness_push_subscriptions (
            subscription_id TEXT PRIMARY KEY,
            device_id TEXT NOT NULL,
            endpoint TEXT NOT NULL UNIQUE,
            p256dh TEXT NOT NULL,
            auth_secret TEXT NOT NULL,
            services_json TEXT NOT NULL DEFAULT '[\"tempmail\",\"burn\",\"pay\",\"ssh\"]',
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            last_success_at REAL,
            revoked_at REAL
        );
        CREATE INDEX IF NOT EXISTS idx_ness_push_device ON ness_push_subscriptions(device_id, revoked_at);
        CREATE TABLE IF NOT EXISTS ness_notification_outbox (
            event_id TEXT PRIMARY KEY,
            dedupe_key TEXT NOT NULL UNIQUE,
            device_id TEXT NOT NULL,
            service TEXT NOT NULL,
            event_type TEXT NOT NULL,
            target_subscription_id TEXT,
            expires_at REAL NOT NULL,
            state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','sending','sent','expired','dead')),
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt_at REAL NOT NULL,
            lease_until REAL,
            created_at REAL NOT NULL,
            last_error TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_ness_notification_due ON ness_notification_outbox(state,next_attempt_at,expires_at);
        CREATE TABLE IF NOT EXISTS ness_notification_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT NOT NULL,
            subscription_id TEXT NOT NULL,
            attempted_at REAL NOT NULL,
            outcome TEXT NOT NULL,
            http_status INTEGER
        );
        CREATE TABLE IF NOT EXISTS ness_notification_client_receipts (
            event_id TEXT NOT NULL REFERENCES ness_notification_outbox(event_id) ON DELETE CASCADE,
            stage TEXT NOT NULL CHECK(stage IN ('notification_posted','notification_failed')),
            created_at REAL NOT NULL,
            PRIMARY KEY(event_id,stage)
        );
        CREATE INDEX IF NOT EXISTS idx_ness_notification_attempts_event_sub_outcome
            ON ness_notification_attempts(event_id, subscription_id, outcome);
        """)
        # Additive schema migration: internal test alerts are scoped to the
        # exact subscription that requested them. Business events leave this
        # nullable and fan out to that device's opted-in endpoints.
        columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(ness_notification_outbox)")}
        if "target_subscription_id" not in columns:
            try:
                conn.execute("ALTER TABLE ness_notification_outbox ADD COLUMN target_subscription_id TEXT")
            except sqlite3.OperationalError as exc:
                # Multiple app workers may race this additive migration during
                # a rolling restart. Suppress only the duplicate-column race.
                if "duplicate column name" not in str(exc).lower():
                    raise
        conn.execute("CREATE INDEX IF NOT EXISTS idx_ness_notification_target ON ness_notification_outbox(target_subscription_id,state)")
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS ness_native_suite_push_registrations (
            registration_id TEXT PRIMARY KEY,
            device_id TEXT NOT NULL UNIQUE REFERENCES voip_native_devices(device_id) ON DELETE CASCADE,
            wallet_id TEXT NOT NULL,
            platform TEXT NOT NULL CHECK(platform IN ('android','ios')),
            app_id TEXT NOT NULL,
            provider TEXT NOT NULL CHECK(provider IN ('fcm','apns')),
            token_ciphertext TEXT NOT NULL,
            token_hash TEXT NOT NULL,
            services_json TEXT NOT NULL,
            consent_version TEXT NOT NULL,
            consented_at REAL NOT NULL,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            last_success_at REAL,
            state TEXT NOT NULL DEFAULT 'active' CHECK(state IN ('active','revoked','invalid')),
            revoked_at REAL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_ness_native_suite_token_unique
            ON ness_native_suite_push_registrations(provider,token_hash) WHERE state='active';
        CREATE INDEX IF NOT EXISTS idx_ness_native_suite_wallet
            ON ness_native_suite_push_registrations(wallet_id,state,updated_at);
        CREATE TABLE IF NOT EXISTS ness_native_suite_push_challenges (
            challenge_id TEXT PRIMARY KEY,
            wallet_id TEXT NOT NULL,
            device_id TEXT NOT NULL,
            provider TEXT NOT NULL,
            token_hash TEXT NOT NULL,
            services_hash TEXT NOT NULL,
            consent_version TEXT NOT NULL,
            challenge_hash TEXT NOT NULL,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL,
            consumed_at REAL
        );
        CREATE INDEX IF NOT EXISTS idx_ness_native_suite_challenge_expiry
            ON ness_native_suite_push_challenges(expires_at,consumed_at);
        CREATE TABLE IF NOT EXISTS ness_native_suite_push_nonces (
            device_id TEXT NOT NULL,
            nonce_hash TEXT NOT NULL,
            created_at REAL NOT NULL,
            PRIMARY KEY(device_id,nonce_hash)
        );
        CREATE TABLE IF NOT EXISTS ness_native_suite_notification_outbox (
            event_id TEXT PRIMARY KEY,
            dedupe_key TEXT NOT NULL,
            device_id TEXT NOT NULL,
            service TEXT NOT NULL,
            event_type TEXT NOT NULL,
            expires_at REAL NOT NULL,
            state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','sending','provider_accepted','expired','dead','suppressed')),
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt_at REAL NOT NULL,
            lease_until REAL,
            lease_token TEXT,
            created_at REAL NOT NULL,
            last_error TEXT,
            UNIQUE(device_id,dedupe_key)
        );
        CREATE INDEX IF NOT EXISTS idx_ness_native_suite_notification_due
            ON ness_native_suite_notification_outbox(state,next_attempt_at,expires_at);
        CREATE TABLE IF NOT EXISTS ness_native_suite_notification_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT NOT NULL,
            device_id TEXT NOT NULL,
            provider TEXT NOT NULL,
            attempted_at REAL NOT NULL,
            outcome TEXT NOT NULL,
            http_status INTEGER
        );
        CREATE INDEX IF NOT EXISTS idx_ness_native_suite_attempt_event
            ON ness_native_suite_notification_attempts(event_id,device_id,attempted_at);
        CREATE TABLE IF NOT EXISTS ness_native_suite_notification_receipts (
            event_id TEXT NOT NULL,
            device_id TEXT NOT NULL,
            provider TEXT NOT NULL CHECK(provider IN ('fcm','apns')),
            received_at REAL,
            opened_at REAL,
            updated_at REAL NOT NULL,
            PRIMARY KEY(event_id,device_id,provider)
        );
        CREATE INDEX IF NOT EXISTS idx_ness_native_suite_receipt_device
            ON ness_native_suite_notification_receipts(device_id,updated_at);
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
        """)
        # Fenced leases prevent a late worker from completing an event after a
        # revoke, a retry claim, or another worker's recovery. Keep this additive
        # so an existing deployment can roll forward without rebuilding its DB.
        native_outbox_columns = {
            str(row[1]) for row in conn.execute(
                "PRAGMA table_info(ness_native_suite_notification_outbox)"
            )
        }
        if "lease_token" not in native_outbox_columns:
            try:
                conn.execute(
                    "ALTER TABLE ness_native_suite_notification_outbox ADD COLUMN lease_token TEXT"
                )
            except sqlite3.OperationalError as exc:
                # Multiple workers can race an additive migration at startup.
                if "duplicate column name" not in str(exc).lower():
                    raise
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_ness_native_suite_notification_lease "
            "ON ness_native_suite_notification_outbox(state,lease_until)"
        )
        conn.commit()
    finally:
        conn.close()



def _native_suite_services(value: object) -> list[str]:
    if not isinstance(value, list) or not 1 <= len(value) <= len(_ALLOWED_SERVICES):
        raise ValueError("At least one supported NESS service must be selected")
    if any(not isinstance(item, str) or item not in _ALLOWED_SERVICES for item in value):
        raise ValueError("Unsupported NESS service preference")
    normalized = sorted(set(value))
    if len(normalized) != len(value):
        raise ValueError("Duplicate NESS service preference")
    return normalized


def _native_suite_services_hash(services: list[str]) -> str:
    import hashlib
    return hashlib.sha256(",".join(_native_suite_services(services)).encode("ascii")).hexdigest()


def _native_suite_token_hash(token: str) -> str:
    import hashlib
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _native_suite_storage_key() -> bytes | None:
    try:
        raw = _b64u_decode(os.environ.get("NESS_NATIVE_SUITE_PUSH_STORAGE_KEY", "").strip())
        return raw if len(raw) == 32 else None
    except Exception:
        return None


def _native_suite_encrypt_token(token: str, device_id: str, provider: str) -> str:
    key = _native_suite_storage_key()
    if AESGCM is None or key is None:
        raise RuntimeError("Native Suite token encryption is not configured")
    nonce = secrets.token_bytes(12)
    aad = f"NESS-SUITE-NATIVE-PUSH-v1:{provider}:{device_id}".encode("ascii")
    ciphertext = AESGCM(key).encrypt(nonce, token.encode("ascii"), aad)
    return "v1." + _b64u_encode(nonce + ciphertext)


def _native_suite_decrypt_token(value: str, device_id: str, provider: str) -> str:
    key = _native_suite_storage_key()
    if AESGCM is None or key is None:
        raise RuntimeError("Native Suite token decryption is not configured")
    version, encoded = str(value).split(".", 1)
    if version != "v1":
        raise ValueError("Unknown native Suite token envelope")
    raw = _b64u_decode(encoded)
    if len(raw) < 28:
        raise ValueError("Invalid native Suite token envelope")
    aad = f"NESS-SUITE-NATIVE-PUSH-v1:{provider}:{device_id}".encode("ascii")
    return AESGCM(key).decrypt(raw[:12], raw[12:], aad).decode("ascii")


def _native_suite_challenge_message(device_id: str, provider: str, token_hash: str,
                                    services_hash: str, consent_version: str,
                                    nonce: str, timestamp: int) -> bytes:
    return ("NESS-SUITE-NATIVE-PUSH-CHALLENGE-v1\n" + "\n".join((
        device_id, provider, token_hash, services_hash, consent_version, nonce, str(int(timestamp))
    ))).encode("ascii")


def _native_suite_registration_message(wallet_id: str, device_id: str, challenge_id: str,
                                       challenge: str, expires_at: int, provider: str,
                                       token_hash: str, services_hash: str,
                                       consent_version: str) -> bytes:
    fields = (wallet_id, device_id, challenge_id, challenge, str(int(expires_at)), provider,
              token_hash, services_hash, consent_version)
    return ("NESS-SUITE-NATIVE-PUSH-REGISTER-v1\n" + "\n".join(fields)).encode("ascii")


def _native_suite_revoke_message(device_id: str, nonce: str, timestamp: int) -> bytes:
    return ("NESS-SUITE-NATIVE-PUSH-REVOKE-v1\n" + device_id + "\n" + nonce + "\n" + str(int(timestamp))).encode("ascii")


def _native_suite_acknowledgement_message(wallet_id: str, device_id: str, event_id: str,
                                          provider: str, ack_type: str, nonce: str,
                                          timestamp: int) -> bytes:
    """Domain-separated device receipt proof; never a provider/presentation claim."""
    fields = (wallet_id, device_id, event_id, provider, ack_type, nonce, str(int(timestamp)))
    return ("NESS-SUITE-NATIVE-PUSH-ACK-v1\n" + "\n".join(fields)).encode("ascii")


def _native_suite_verify(public_jwk: dict, message: bytes, signature: str) -> bool:
    verifier = _deps.get("_native_verify_signature")
    return bool(callable(verifier) and verifier(public_jwk, message, signature))


def _native_suite_rate(action: str, limit: int = 30) -> int:
    rate_ok, rate_key, rate_global = _deps.get("_rate_ok"), _deps.get("_rate_key"), _deps.get("_rate_global")
    if not all(callable(item) for item in (rate_ok, rate_key, rate_global)):
        return 503
    if not rate_global(f"native_suite_{action}", limit=3000, window=60):
        return 503
    return 200 if rate_ok(rate_key(f"native_suite_{action}"), limit=limit, window=60) else 429


def _native_suite_transport_configured(provider: str) -> bool:
    if not _native_suite_storage_key():
        return False
    if provider == "fcm":
        if not os.environ.get("NESS_FCM_PROJECT_ID", "").strip():
            return False
        try:
            import google.auth  # noqa: F401
            from google.auth.transport.requests import Request  # noqa: F401
            return True
        except Exception:
            return False
    if provider == "apns":
        key_path = os.environ.get("NESS_APNS_AUTH_KEY_PATH", "").strip()
        key_id = os.environ.get("NESS_APNS_KEY_ID", "").strip()
        team_id = os.environ.get("NESS_APNS_TEAM_ID", "").strip()
        sandbox = os.environ.get("NESS_APNS_USE_SANDBOX", "0").strip()
        alert_topic = os.environ.get("NESS_APNS_ALERT_TOPIC", "").strip()
        if not key_path or not os.path.isabs(key_path) or \
           not re.fullmatch(r"[A-Z0-9]{10}", key_id) or not re.fullmatch(r"[A-Z0-9]{10}", team_id) or \
           sandbox not in {"0", "1"}:
            return False
        if alert_topic and (len(alert_topic) > 255 or not all(
            part and part.replace("-", "").isalnum() for part in alert_topic.split(".")
        )):
            return False
        try:
            import httpx
            import h2  # noqa: F401 -- httpx must actually have HTTP/2 support installed.
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric import ec
            if not os.path.isfile(key_path):
                return False
            # Constructing an HTTP/2 client verifies the installed httpx+h2
            # runtime without making an outbound call during readiness checks.
            with httpx.Client(http2=True, timeout=1.0):
                pass
            if os.path.getsize(key_path) > 16_384:
                return False
            with open(key_path, "rb") as handle:
                key_bytes = handle.read(16_385)
            key = serialization.load_pem_private_key(key_bytes, password=None)
            return isinstance(key, ec.EllipticCurvePrivateKey) and isinstance(key.curve, ec.SECP256R1)
        except Exception:
            return False
    return False


def _native_suite_topic_matches(provider: str, app_id: str) -> bool:
    if provider != "apns":
        return True
    configured_topic = os.environ.get("NESS_APNS_ALERT_TOPIC", "").strip()
    return not configured_topic or configured_topic == str(app_id or "")


def _native_suite_remaining_ttl(expires_at: float, *, now: float | None = None) -> int:
    """Return whole remaining seconds, or zero when the business event expired.

    Never turn an expired event into a one-second provider message. The client
    still checks the signed event expiry because provider TTL is only a hint.
    """
    stamp = time.time() if now is None else float(now)
    remaining = int(float(expires_at) - stamp)
    return max(0, min(7 * 86400, remaining))


def _native_suite_removed_services(
    previous_services: set[str],
    selected_services: list[str],
    *,
    previous_active: bool,
    previous_valid: bool,
) -> set[str]:
    """Determine which pre-existing event classes must be permanently fenced.

    No prior active grant, or an unparseable prior grant, means there is no
    trustworthy consent basis for any already-queued event. A fresh consent
    registration may authorize future events only.
    """
    if not previous_active or not previous_valid:
        return set(_ALLOWED_SERVICES)
    return (set(previous_services) - set(selected_services)) & _ALLOWED_SERVICES


def _suppress_native_suite_services(conn, device_id: str, removed_services: set[str]) -> int:
    """Permanently suppress queued events when explicit service consent is removed."""
    suppressed = 0
    for service in sorted(removed_services & _ALLOWED_SERVICES):
        cursor = conn.execute(
            "UPDATE ness_native_suite_notification_outbox SET state='suppressed',"
            "lease_until=NULL,lease_token=NULL,last_error='service consent withdrawn' "
            "WHERE device_id=? AND service=? AND state IN ('pending','sending')",
            (device_id, service),
        )
        suppressed += max(0, int(cursor.rowcount or 0))
    return suppressed


def _native_suite_receipt_timestamps(ack_type: str, stamp: float) -> tuple[float | None, float | None]:
    """Keep app callback evidence independent: opening is not synthesized receipt."""
    return (stamp if ack_type == "received" else None,
            stamp if ack_type == "opened" else None)


def _native_suite_dispatch_once() -> None:
    """Dispatch one native Suite event with fenced leases and revoke-safe commits.

    The provider call remains outside the SQLite write transaction. A unique
    lease token fences the completion path so a slow/late worker cannot revive
    an event that another worker reclaimed or a user/device revoked.
    """
    conn = sqlite3.connect(DB_PATH, timeout=3)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=3000")
    try:
        now = time.time()
        conn.execute("BEGIN IMMEDIATE")
        # Recover crashed workers without granting them an unlimited retry
        # budget. A lease abandoned on the last allowed attempt is terminal.
        conn.execute(
            "UPDATE ness_native_suite_notification_outbox SET "
            "state=CASE WHEN expires_at<=? THEN 'expired' "
            "WHEN attempts>=? THEN 'dead' ELSE 'pending' END, "
            "lease_until=NULL,lease_token=NULL, "
            "last_error=CASE WHEN expires_at<=? THEN 'event expired during dispatch' "
            "WHEN attempts>=? THEN 'dispatcher lease retries exhausted' "
            "ELSE 'dispatcher lease recovered' END "
            "WHERE state='sending' AND (lease_until IS NULL OR lease_until<=?)",
            (now, _NATIVE_SUITE_MAX_ATTEMPTS, now, _NATIVE_SUITE_MAX_ATTEMPTS, now),
        )
        row = conn.execute(
            "SELECT * FROM ness_native_suite_notification_outbox "
            "WHERE state='pending' AND next_attempt_at<=? AND expires_at>? "
            "ORDER BY created_at LIMIT 1",
            (now, now),
        ).fetchone()
        event = None
        if row:
            lease_token = secrets.token_urlsafe(24)
            lease_until = now + _NATIVE_SUITE_EVENT_LEASE_SECONDS
            claimed = conn.execute(
                "UPDATE ness_native_suite_notification_outbox "
                "SET state='sending',attempts=attempts+1,lease_until=?,lease_token=? "
                "WHERE event_id=? AND state='pending'",
                (lease_until, lease_token, row["event_id"]),
            )
            if claimed.rowcount == 1:
                event = dict(row)
                event["attempts"] = int(row["attempts"]) + 1
                event["lease_token"] = lease_token
        conn.commit()

        if event:
            provider = "unknown"
            outcome, status = "suppressed", None
            send_allowed = False
            token = None
            app_id = ""

            # Re-read the outbox, registration and paired-device identity under
            # a write lock immediately before crossing the provider boundary.
            # This closes the previous claim->network gap for already-committed
            # revocations and consent changes.
            conn.execute("BEGIN IMMEDIATE")
            live = conn.execute(
                "SELECT o.state AS outbox_state,o.lease_token,o.lease_until,o.expires_at, "
                "o.service,o.event_type,r.provider,r.app_id,r.token_ciphertext,"
                "r.services_json,r.state AS registration_state,r.platform AS registration_platform,"
                "d.platform AS paired_platform,d.app_id AS paired_app_id,d.state AS device_state "
                "FROM ness_native_suite_notification_outbox o "
                "LEFT JOIN ness_native_suite_push_registrations r ON r.device_id=o.device_id "
                "LEFT JOIN voip_native_devices d ON d.device_id=o.device_id "
                "WHERE o.event_id=? AND o.device_id=?",
                (event["event_id"], event["device_id"]),
            ).fetchone()
            gate_now = time.time()
            if not live or live["outbox_state"] != "sending" or live["lease_token"] != event["lease_token"]:
                outcome = "stale_claim"
            elif live["expires_at"] is None or float(live["expires_at"]) <= gate_now:
                conn.execute(
                    "UPDATE ness_native_suite_notification_outbox SET state='expired',"
                    "lease_until=NULL,lease_token=NULL,last_error='event expired before provider submission' "
                    "WHERE event_id=? AND state='sending' AND lease_token=?",
                    (event["event_id"], event["lease_token"]),
                )
                outcome = "expired"
            elif live["lease_until"] is None or float(live["lease_until"]) <= gate_now:
                outcome = "stale_claim"
            elif live["registration_state"] != "active" or live["device_state"] != "active":
                conn.execute(
                    "UPDATE ness_native_suite_notification_outbox SET state='suppressed',"
                    "lease_until=NULL,lease_token=NULL,last_error=NULL "
                    "WHERE event_id=? AND state='sending' AND lease_token=?",
                    (event["event_id"], event["lease_token"]),
                )
                outcome = "suppressed"
            else:
                provider = str(live["provider"] or "unknown")
                expected_provider = _NATIVE_SUITE_PROVIDERS.get(str(live["paired_platform"] or ""))
                registration_matches_device = (
                    provider == expected_provider and
                    str(live["registration_platform"] or "") == str(live["paired_platform"] or "") and
                    str(live["app_id"] or "") == str(live["paired_app_id"] or "")
                )
                try:
                    selected = json.loads(live["services_json"] or "[]")
                except Exception:
                    selected = []
                if not registration_matches_device or not _service_preference_allows(
                    selected, str(live["service"]), str(live["event_type"])
                ):
                    conn.execute(
                        "UPDATE ness_native_suite_notification_outbox SET state='suppressed',"
                        "lease_until=NULL,lease_token=NULL,last_error=NULL "
                        "WHERE event_id=? AND state='sending' AND lease_token=?",
                        (event["event_id"], event["lease_token"]),
                    )
                    outcome = "suppressed"
                elif not _native_suite_topic_matches(provider, str(live["app_id"] or "")):
                    # Operator misconfiguration is recoverable; never invalidate
                    # a paired device merely because the APNs topic changed.
                    outcome = "retry"
                elif not _native_suite_transport_configured(provider):
                    outcome = "retry"
                else:
                    try:
                        token = _native_suite_decrypt_token(
                            str(live["token_ciphertext"]), event["device_id"], provider
                        )
                        app_id = str(live["app_id"])
                        send_allowed = True
                    except Exception:
                        outcome = "retry"
            conn.commit()

            if send_allowed:
                try:
                    from native_suite_push_delivery import send
                    payload = {
                        "type": "ness_suite_notification",
                        "service": event["service"],
                        "event_type": event["event_type"],
                        "event_id": event["event_id"],
                        "expires_at": str(int(event["expires_at"])),
                    }
                    remaining_ttl = _native_suite_remaining_ttl(float(event["expires_at"]))
                    if remaining_ttl <= 0:
                        outcome, status = "expired", None
                    else:
                        outcome, status = send(provider, token, app_id, payload, remaining_ttl)
                except Exception:
                    outcome, status = "retry", None

            stamp = time.time()
            conn.execute("BEGIN IMMEDIATE")
            current = conn.execute(
                "SELECT state,lease_token,lease_until,expires_at FROM "
                "ness_native_suite_notification_outbox WHERE event_id=? AND device_id=?",
                (event["event_id"], event["device_id"]),
            ).fetchone()
            owns_lease = bool(
                current and current["state"] == "sending" and
                current["lease_token"] == event["lease_token"] and
                current["lease_until"] is not None and float(current["lease_until"]) > stamp
            )
            attempt_outcome = outcome
            if not owns_lease:
                if outcome == "accepted" and current and current["state"] in {"suppressed", "expired", "dead"}:
                    attempt_outcome = f"accepted_after_{current['state']}"
                elif outcome == "accepted":
                    attempt_outcome = "accepted_after_lease_lost"
                elif outcome not in {"stale_claim", "suppressed", "expired"}:
                    attempt_outcome = f"{outcome}_after_lease_lost"
            conn.execute(
                "INSERT INTO ness_native_suite_notification_attempts "
                "(event_id,device_id,provider,attempted_at,outcome,http_status) VALUES(?,?,?,?,?,?)",
                (event["event_id"], event["device_id"], provider, stamp, attempt_outcome, status),
            )

            if owns_lease:
                if float(current["expires_at"]) <= stamp or outcome == "expired":
                    conn.execute(
                        "UPDATE ness_native_suite_notification_outbox SET state='expired',"
                        "lease_until=NULL,lease_token=NULL,last_error='event expired during provider dispatch' "
                        "WHERE event_id=? AND state='sending' AND lease_token=?",
                        (event["event_id"], event["lease_token"]),
                    )
                elif outcome == "accepted":
                    registration_live = conn.execute(
                        "SELECT 1 FROM ness_native_suite_push_registrations r "
                        "JOIN voip_native_devices d ON d.device_id=r.device_id "
                        "WHERE r.device_id=? AND r.state='active' AND d.state='active' "
                        "AND r.provider=? AND r.platform=d.platform AND r.app_id=d.app_id",
                        (event["device_id"], provider),
                    ).fetchone()
                    if registration_live:
                        conn.execute(
                            "UPDATE ness_native_suite_push_registrations SET last_success_at=?,updated_at=? "
                            "WHERE device_id=? AND state='active' AND provider=?",
                            (stamp, stamp, event["device_id"], provider),
                        )
                        conn.execute(
                            "UPDATE ness_native_suite_notification_outbox SET state='provider_accepted',"
                            "lease_until=NULL,lease_token=NULL,last_error=NULL "
                            "WHERE event_id=? AND state='sending' AND lease_token=?",
                            (event["event_id"], event["lease_token"]),
                        )
                    else:
                        conn.execute(
                            "UPDATE ness_native_suite_notification_outbox SET state='suppressed',"
                            "lease_until=NULL,lease_token=NULL,last_error=NULL "
                            "WHERE event_id=? AND state='sending' AND lease_token=?",
                            (event["event_id"], event["lease_token"]),
                        )
                elif outcome == "invalid":
                    conn.execute(
                        "UPDATE ness_native_suite_push_registrations SET state='invalid',revoked_at=?,updated_at=? "
                        "WHERE device_id=? AND state='active' AND provider=?",
                        (stamp, stamp, event["device_id"], provider),
                    )
                    conn.execute(
                        "UPDATE ness_native_suite_notification_outbox SET state='dead',"
                        "lease_until=NULL,lease_token=NULL,last_error='provider rejected registration token' "
                        "WHERE event_id=? AND state='sending' AND lease_token=?",
                        (event["event_id"], event["lease_token"]),
                    )
                    # No further queued event can use a token the provider has
                    # definitively invalidated. Other in-flight workers are fenced.
                    conn.execute(
                        "UPDATE ness_native_suite_notification_outbox SET state='suppressed',"
                        "lease_until=NULL,lease_token=NULL,last_error='native registration token invalid' "
                        "WHERE device_id=? AND event_id<>? AND state IN ('pending','sending')",
                        (event["device_id"], event["event_id"]),
                    )
                elif outcome == "suppressed":
                    conn.execute(
                        "UPDATE ness_native_suite_notification_outbox SET state='suppressed',"
                        "lease_until=NULL,lease_token=NULL,last_error=NULL "
                        "WHERE event_id=? AND state='sending' AND lease_token=?",
                        (event["event_id"], event["lease_token"]),
                    )
                elif outcome == "stale_claim":
                    # No state mutation: a newer claim owns the row.
                    pass
                else:
                    attempts = int(event["attempts"])
                    if attempts >= _NATIVE_SUITE_MAX_ATTEMPTS or float(current["expires_at"]) <= stamp + 1:
                        conn.execute(
                            "UPDATE ness_native_suite_notification_outbox SET state='dead',"
                            "lease_until=NULL,lease_token=NULL,last_error='provider retries exhausted' "
                            "WHERE event_id=? AND state='sending' AND lease_token=?",
                            (event["event_id"], event["lease_token"]),
                        )
                    else:
                        conn.execute(
                            "UPDATE ness_native_suite_notification_outbox SET state='pending',"
                            "lease_until=NULL,lease_token=NULL,next_attempt_at=?,last_error='provider delivery failed' "
                            "WHERE event_id=? AND state='sending' AND lease_token=?",
                            (stamp + min(300, 2 ** (attempts + 2)), event["event_id"], event["lease_token"]),
                        )
            conn.commit()

        cleanup = time.time()
        conn.execute(
            "UPDATE ness_native_suite_notification_outbox SET state='expired',"
            "lease_until=NULL,lease_token=NULL "
            "WHERE state IN ('pending','sending') AND expires_at<=?",
            (cleanup,),
        )
        conn.execute("DELETE FROM ness_native_suite_push_challenges WHERE expires_at<? OR consumed_at IS NOT NULL", (cleanup - 300,))
        conn.execute("DELETE FROM ness_native_suite_push_nonces WHERE created_at<?", (cleanup - 600,))
        conn.execute("DELETE FROM ness_native_suite_notification_outbox WHERE state IN ('provider_accepted','expired','dead','suppressed') AND created_at<?", (cleanup - 14 * 86400,))
        conn.execute("DELETE FROM ness_native_suite_notification_attempts WHERE attempted_at<?", (cleanup - 14 * 86400,))
        conn.execute("DELETE FROM ness_native_suite_notification_receipts WHERE updated_at<?", (cleanup - 30 * 86400,))
        conn.commit()
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        print(f"[NESS NATIVE SUITE PUSH] dispatcher error: {type(exc).__name__}")
    finally:
        conn.close()


def enqueue_notification(db, device_id: str | None, service: str, event_type: str,
                         dedupe_key: str | None = None, *, ttl_seconds: int = 72 * 3600) -> bool:
    """Atomically enqueue opted-in Web Push and native Suite deliveries.

    The business transaction owns this call. Each transport gets an independent
    outbox row, so Web Push configuration cannot suppress a native registration
    and provider failures cannot affect the underlying business operation.
    """
    device = str(device_id or "")
    service = str(service or "").lower()
    event_type = str(event_type or "").lower()
    if not _DEVICE_RE.fullmatch(device) or (service, event_type) not in _EVENT_RULES or service == "system":
        return False
    try:
        subscriptions = db.execute(
            "SELECT services_json FROM ness_push_subscriptions WHERE device_id=? AND revoked_at IS NULL", (device,)
        ).fetchall()
    except sqlite3.Error:
        subscriptions = []
    web_subscribed = False
    for subscription in subscriptions:
        try:
            raw = subscription["services_json"] if isinstance(subscription, sqlite3.Row) else subscription[0]
            selected = json.loads(raw or "[]")
            if _service_preference_allows(selected, service, event_type):
                web_subscribed = True
                break
        except Exception:
            continue
    try:
        native_rows = db.execute(
            "SELECT services_json FROM ness_native_suite_push_registrations r "
            "JOIN voip_native_devices d ON d.device_id=r.device_id "
            "WHERE r.device_id=? AND r.state='active' AND d.state='active'", (device,)
        ).fetchall()
    except sqlite3.Error:
        native_rows = []
    native_subscribed = False
    for registration in native_rows:
        try:
            raw = registration["services_json"] if isinstance(registration, sqlite3.Row) else registration[0]
            if _service_preference_allows(json.loads(raw or "[]"), service, event_type):
                native_subscribed = True
                break
        except Exception:
            continue
    if not web_subscribed and not native_subscribed:
        return False
    if dedupe_key is None or not str(dedupe_key).strip():
        dedupe_key = f"{service}:{event_type}:{secrets.token_urlsafe(18)}"
    dedupe = str(dedupe_key).strip()
    if len(dedupe) > 240:
        import hashlib
        dedupe = f"{service}:{event_type}:sha256:{hashlib.sha256(dedupe.encode('utf-8')).hexdigest()}"
    now = time.time()
    expires_at = now + max(60, min(int(ttl_seconds), 7 * 86400))
    queued = False
    if web_subscribed and _push_configured():
        event_id = secrets.token_urlsafe(24)
        cur = db.execute(
            """INSERT OR IGNORE INTO ness_notification_outbox
               (event_id,dedupe_key,device_id,service,event_type,expires_at,state,attempts,next_attempt_at,created_at)
               VALUES(?,?,?,?,?,?,'pending',0,?,?)""",
            (event_id, dedupe, device, service, event_type, expires_at, now, now),
        )
        queued = queued or cur.rowcount == 1
    if native_subscribed:
        registrations = db.execute(
            "SELECT r.services_json FROM ness_native_suite_push_registrations r "
            "JOIN voip_native_devices d ON d.device_id=r.device_id "
            "WHERE r.device_id=? AND r.state='active' AND d.state='active'", (device,)
        ).fetchall()
        for registration in registrations:
            try:
                raw = registration["services_json"] if isinstance(registration, sqlite3.Row) else registration[0]
                if not _service_preference_allows(json.loads(raw or "[]"), service, event_type):
                    continue
            except Exception:
                continue
            event_id = secrets.token_urlsafe(24)
            cur = db.execute(
                """INSERT OR IGNORE INTO ness_native_suite_notification_outbox
                   (event_id,dedupe_key,device_id,service,event_type,expires_at,state,attempts,next_attempt_at,created_at)
                   VALUES(?,?,?,?,?,?,'pending',0,?,?)""",
                (event_id, dedupe, device, service, event_type, expires_at, now, now),
            )
            queued = queued or cur.rowcount == 1
    return queued


def _service_preference_allows(selected: object, service: str, event_type: str) -> bool:
    """Apply the subscription's current opt-in at dispatch time as well.

    The internal test event is allowed only when at least one real product
    service is enabled; it can never bypass an all-disabled preference set.
    """
    if not isinstance(selected, list):
        return False
    selected_services = {str(item).lower() for item in selected if str(item).lower() in _ALLOWED_SERVICES}
    if (service, event_type) == ("system", "test"):
        return bool(selected_services)
    return service in selected_services


def enqueue_test_notification(db, device_id: str | None, endpoint: str) -> str | None:
    """Queue a metadata-free test for this exact browser endpoint.

    The opaque event ID is returned to the requesting installation so the UI
    can follow the provider attempt and the Service Worker's presentation
    receipt without treating provider acceptance as proof of device display.
    """
    device = str(device_id or "")
    target = str(endpoint or "")
    if not _DEVICE_RE.fullmatch(device) or len(target) > 2048 or not _endpoint_allowed(target):
        return None
    if not _push_configured():
        return None
    row = db.execute(
        """SELECT subscription_id,services_json FROM ness_push_subscriptions
           WHERE device_id=? AND endpoint=? AND revoked_at IS NULL""",
        (device, target),
    ).fetchone()
    if not row:
        return None
    try:
        if isinstance(row, sqlite3.Row):
            subscription_id = str(row["subscription_id"] or "")
            raw = row["services_json"]
        else:
            subscription_id, raw = str(row[0] or ""), row[1]
        selected = json.loads(raw or "[]")
    except Exception:
        return None
    if not _service_preference_allows(selected, "system", "test"):
        return None
    now = time.time()
    event_id = secrets.token_urlsafe(24)
    dedupe = f"system:test:{device}:{secrets.token_urlsafe(18)}"
    cur = db.execute(
        """INSERT OR IGNORE INTO ness_notification_outbox
           (event_id,dedupe_key,device_id,service,event_type,target_subscription_id,expires_at,state,attempts,next_attempt_at,created_at)
           VALUES(?,?,?,'system','test',?,?,'pending',0,?,?)""",
        (event_id, dedupe, device, subscription_id, now + 300, now, now),
    )
    return event_id if cur.rowcount == 1 else None


def _dispatch_once() -> None:
    """Dispatch native service alerts independently, then Web Push if configured.

    A single-event lease avoids the old failure mode where 20 events were
    leased at once but processed serially, allowing later leases to expire
    before their HTTP requests even began. The per-device subscription cap is
    eight, matching the bounded fan-out worker count below.
    """
    try:
        _native_suite_dispatch_once()
    except Exception as exc:
        print(f"[NESS NATIVE SUITE PUSH] dispatcher error: {type(exc).__name__}")
    if not _push_configured():
        return
    try:
        from pywebpush import webpush
    except Exception:
        return
    private_key = os.environ.get("NESS_VOIP_VAPID_PRIVATE_KEY", "").strip()
    subject = os.environ.get("NESS_VOIP_VAPID_SUBJECT", "").strip()
    conn = sqlite3.connect(DB_PATH, timeout=3)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=3000")
    try:
        now = time.time()
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "UPDATE ness_notification_outbox SET state='pending',lease_until=NULL "
            "WHERE state='sending' AND lease_until<=?", (now,)
        )
        row = conn.execute(
            "SELECT * FROM ness_notification_outbox "
            "WHERE state='pending' AND next_attempt_at<=? AND expires_at>? "
            "ORDER BY created_at LIMIT 1", (now, now)
        ).fetchone()
        event = None
        if row:
            claimed = conn.execute(
                "UPDATE ness_notification_outbox SET state='sending',attempts=attempts+1,lease_until=? "
                "WHERE event_id=? AND state='pending'",
                (now + _PUSH_EVENT_LEASE_SECONDS, row["event_id"]),
            )
            if claimed.rowcount == 1:
                event = dict(row)
        conn.commit()

        if event:
            target_subscription_id = str(event.get("target_subscription_id") or "")
            if target_subscription_id:
                subs = conn.execute(
                    "SELECT * FROM ness_push_subscriptions WHERE device_id=? AND subscription_id=? AND revoked_at IS NULL",
                    (event["device_id"], target_subscription_id),
                ).fetchall()
            else:
                subs = conn.execute(
                    "SELECT * FROM ness_push_subscriptions WHERE device_id=? AND revoked_at IS NULL",
                    (event["device_id"],),
                ).fetchall()
            sent_rows = conn.execute(
                "SELECT subscription_id FROM ness_notification_attempts "
                "WHERE event_id=? AND outcome='sent'", (event["event_id"],)
            ).fetchall()
            already_sent = {str(item[0]) for item in sent_rows}
            any_sent = bool(already_sent)
            any_failed = False
            eligible = []
            for sub in subs:
                subscription_id = str(sub["subscription_id"])
                if subscription_id in already_sent:
                    continue
                try:
                    selected = json.loads(sub["services_json"] or "[]")
                except Exception:
                    selected = []
                if not _service_preference_allows(selected, event["service"], event["event_type"]):
                    continue
                if not _endpoint_allowed(sub["endpoint"]):
                    eligible.append((subscription_id, sub["endpoint"], "gone", None, True))
                    continue
                eligible.append((subscription_id, sub["endpoint"], None, None, False))

            payload = json.dumps({
                "type": "suite_event",
                "event_id": event["event_id"],
                "service": event["service"],
                "event_type": event["event_type"],
                "expires_at": int(event["expires_at"]),
            }, separators=(",", ":"))

            def send_to_subscription(item):
                subscription_id, endpoint, pre_outcome, pre_status, revoke = item[:5]
                if pre_outcome:
                    return subscription_id, endpoint, pre_outcome, pre_status, revoke
                outcome, status, revoke = "failed", None, False
                try:
                    response = webpush(
                        subscription_info={
                            "endpoint": endpoint,
                            "keys": {
                                "p256dh": item[5]["p256dh"],
                                "auth": _decrypt_auth_secret(item[5]["auth_secret"]),
                            },
                        },
                        data=payload,
                        vapid_private_key=private_key,
                        vapid_claims={"sub": subject},
                        ttl=max(0, min(3600, int(event["expires_at"] - time.time()))),
                        timeout=_PUSH_HTTP_TIMEOUT_SECONDS,
                    )
                    status = getattr(response, "status_code", 201)
                    if isinstance(status, int) and 200 <= status < 300:
                        outcome = "sent"
                    elif status in (404, 410):
                        outcome, revoke = "gone", True
                except Exception as exc:
                    response = getattr(exc, "response", None)
                    status = getattr(response, "status_code", None)
                    if status in (404, 410):
                        outcome, revoke = "gone", True
                return subscription_id, endpoint, outcome, status, revoke

            # At most eight active subscriptions can exist per device. Sending
            # them concurrently keeps one event well inside its 60 s lease,
            # while preventing unbounded thread or request fan-out.
            pending = []
            with ThreadPoolExecutor(max_workers=_PUSH_MAX_CONCURRENT_ENDPOINTS,
                                    thread_name_prefix="ness-push-endpoint") as pool:
                future_map = {}
                for item in eligible:
                    if item[2] is not None:
                        pending.append(send_to_subscription(item + (None,)))
                    else:
                        sub = next(entry for entry in subs if str(entry["subscription_id"]) == item[0])
                        future = pool.submit(send_to_subscription, item + (sub,))
                        future_map[future] = item
                for future in as_completed(future_map):
                    try:
                        pending.append(future.result())
                    except Exception:
                        item = future_map[future]
                        pending.append((item[0], item[1], "failed", None, False))

            # Persist each endpoint outcome before finalizing the outbox record.
            # A crash between provider acceptance and this commit can still
            # cause an at-least-once duplicate; the stable event tag replaces
            # duplicate UI notifications rather than claiming exactly-once.
            for subscription_id, endpoint, outcome, status, revoke in pending:
                stamp = time.time()
                if outcome == "sent":
                    any_sent = True
                    conn.execute(
                        "UPDATE ness_push_subscriptions SET last_success_at=?,updated_at=? "
                        "WHERE subscription_id=?", (stamp, stamp, subscription_id)
                    )
                elif outcome == "failed":
                    any_failed = True
                if revoke:
                    conn.execute(
                        "UPDATE ness_push_subscriptions SET revoked_at=?,updated_at=? "
                        "WHERE subscription_id=?", (stamp, stamp, subscription_id)
                    )
                conn.execute(
                    "INSERT INTO ness_notification_attempts "
                    "(event_id,subscription_id,attempted_at,outcome,http_status) VALUES(?,?,?,?,?)",
                    (event["event_id"], subscription_id, stamp, outcome, status),
                )

            # No registered subscriber or no selected service is a terminal
            # no-op, not a retry loop. This outbox is not a durable inbox.
            if not subs or (not any_sent and not any_failed):
                conn.execute(
                    "UPDATE ness_notification_outbox SET state='sent',lease_until=NULL,last_error=NULL "
                    "WHERE event_id=? AND state='sending'", (event["event_id"],)
                )
            elif any_sent and not any_failed:
                conn.execute(
                    "UPDATE ness_notification_outbox SET state='sent',lease_until=NULL,last_error=NULL "
                    "WHERE event_id=? AND state='sending'", (event["event_id"],)
                )
            else:
                attempts = int(event["attempts"]) + 1
                if attempts >= 4:
                    conn.execute(
                        "UPDATE ness_notification_outbox SET state='dead',lease_until=NULL,last_error='delivery attempts exhausted' "
                        "WHERE event_id=? AND state='sending'", (event["event_id"],)
                    )
                else:
                    conn.execute(
                        "UPDATE ness_notification_outbox SET state='pending',lease_until=NULL,next_attempt_at=?,last_error='delivery failed' "
                        "WHERE event_id=? AND state='sending'",
                        (time.time() + min(60, 2 ** attempts), event["event_id"])
                    )
            conn.commit()

        cleanup = time.time()
        conn.execute(
            "UPDATE ness_notification_outbox SET state='expired',lease_until=NULL "
            "WHERE state IN ('pending','sending') AND expires_at<=?", (cleanup,)
        )
        conn.execute(
            "DELETE FROM ness_notification_outbox WHERE state IN ('sent','expired','dead') AND created_at<?",
            (cleanup - 14 * 86400,)
        )
        conn.execute("DELETE FROM ness_notification_attempts WHERE attempted_at<?", (cleanup - 14 * 86400,))
        conn.execute(
            "DELETE FROM ness_push_subscriptions WHERE revoked_at IS NOT NULL AND revoked_at<?",
            (cleanup - 30 * 86400,)
        )
        conn.commit()
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        print(f"[NESS PUSH] dispatcher error: {type(exc).__name__}")
    finally:
        conn.close()


def _start_dispatcher() -> None:
    global _worker_started
    with _worker_lock:
        if _worker_started:
            return
        _worker_started = True
    def loop():
        while True:
            try:
                _dispatch_once()
            except Exception:
                pass
            time.sleep(2.0)
    threading.Thread(target=loop, name="ness-suite-push", daemon=True).start()


def register(app, deps: dict) -> None:
    global _deps
    _deps = deps
    init_schema()
    _mount_routes(app)
    # Keep the worker independent of Web Push: native FCM/APNs may be configured
    # even when browser VAPID is not. It sleeps only when neither transport is deployable.
    if _push_configured() or _native_suite_transport_configured("fcm") or _native_suite_transport_configured("apns"):
        _start_dispatcher()


def _mount_routes(app) -> None:
    request = _deps["request"]
    jsonify = _deps["jsonify"]


    @app.route("/api/notifications/native/challenge", methods=["POST"])
    def native_suite_push_challenge():
        rate_status = _native_suite_rate("challenge", 30)
        if rate_status != 200:
            return jsonify({"success": False, "error": "Native Suite registration is busy or rate limited."}), rate_status
        body = request.get_json(silent=True) or {}
        expected = {"device_id", "provider", "token_hash", "services", "consent_version", "nonce", "device_timestamp", "device_signature"}
        if not isinstance(body, dict) or set(body) != expected:
            return jsonify({"success": False, "error": "Native Suite challenge schema is invalid."}), 400
        device_id = str(body.get("device_id") or "")
        provider = str(body.get("provider") or "")
        token_hash = str(body.get("token_hash") or "")
        nonce = str(body.get("nonce") or "")
        signature = str(body.get("device_signature") or "")
        consent_version = str(body.get("consent_version") or "")
        timestamp = body.get("device_timestamp")
        try:
            services = _native_suite_services(body.get("services"))
            services_hash = _native_suite_services_hash(services)
            nonce_bytes = _b64u_decode(nonce)
        except Exception:
            return jsonify({"success": False, "error": "Native Suite registration proof is invalid."}), 400
        if not re.fullmatch(r"nd_[A-Za-z0-9_-]{27}", device_id) or provider not in {"fcm", "apns"} or \
           not re.fullmatch(r"[0-9a-f]{64}", token_hash) or consent_version != _NATIVE_SUITE_CONSENT_VERSION or \
           isinstance(timestamp, bool) or not isinstance(timestamp, int) or abs(int(time.time()) - timestamp) > 120 or \
           len(nonce_bytes) != 24 or len(signature) > 256:
            return jsonify({"success": False, "error": "Native Suite registration proof is invalid or expired."}), 400
        if not _native_suite_storage_key() or not _native_suite_transport_configured(provider):
            return jsonify({"success": False, "error": "Native Suite provider or token encryption is not configured."}), 503
        db = _deps["get_db"]()
        device = db.execute("SELECT wallet_id,platform,app_id,public_jwk,state FROM voip_native_devices WHERE device_id=?", (device_id,)).fetchone()
        expected_provider = _NATIVE_SUITE_PROVIDERS.get(str(device["platform"])) if device else None
        if not device or device["state"] != "active" or expected_provider != provider:
            return jsonify({"success": False, "error": "An active paired native device for this provider is required."}), 403
        if not _native_suite_topic_matches(provider, str(device["app_id"] or "")):
            return jsonify({"success": False, "error": "The configured APNs alert topic does not match this app identity."}), 503
        message = ("NESS-SUITE-NATIVE-PUSH-CHALLENGE-v1\n" + "\n".join((
            device_id, provider, token_hash, services_hash, consent_version, nonce, str(timestamp)
        ))).encode("ascii")
        if not _native_suite_verify(json.loads(device["public_jwk"]), message, signature):
            return jsonify({"success": False, "error": "Native Suite device proof rejected."}), 401
        now = int(time.time())
        challenge_id = secrets.token_urlsafe(24)
        challenge = secrets.token_urlsafe(32)
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM ness_native_suite_push_nonces WHERE created_at<?", (now - 600,))
            db.execute("INSERT INTO ness_native_suite_push_nonces(device_id,nonce_hash,created_at) VALUES(?,?,?)",
                       (device_id, __import__("hashlib").sha256(nonce.encode("ascii")).hexdigest(), now))
            db.execute("DELETE FROM ness_native_suite_push_challenges WHERE expires_at<? OR consumed_at IS NOT NULL", (now - 300,))
            db.execute("INSERT INTO ness_native_suite_push_challenges(challenge_id,wallet_id,device_id,provider,token_hash,services_hash,consent_version,challenge_hash,created_at,expires_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (challenge_id, device["wallet_id"], device_id, provider, token_hash, services_hash,
                        consent_version, __import__("hashlib").sha256(challenge.encode("ascii")).hexdigest(), now, now + 120))
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback()
            return jsonify({"success": False, "error": "Native Suite challenge request was replayed."}), 409
        except sqlite3.Error:
            db.rollback()
            return jsonify({"success": False, "error": "Could not issue Native Suite challenge."}), 500
        return jsonify({"success": True, "challenge_id": challenge_id, "challenge": challenge,
                        "expires_at": now + 120, "device_id": device_id, "provider": provider,
                        "token_hash": token_hash, "services_hash": services_hash,
                        "consent_version": consent_version})

    @app.route("/api/notifications/native/register", methods=["POST"])
    def native_suite_push_register():
        status = _native_suite_rate("register", 20)
        if status != 200:
            return jsonify({"success": False, "error": "Native Suite registration is busy or rate limited."}), status
        body = request.get_json(silent=True) or {}
        expected = {"device_id", "challenge_id", "challenge", "expires_at", "provider", "token", "services", "consent_version", "device_signature"}
        if not isinstance(body, dict) or set(body) != expected:
            return jsonify({"success": False, "error": "Native Suite registration schema is invalid."}), 400
        device_id = str(body.get("device_id") or "")
        challenge_id = str(body.get("challenge_id") or "")
        challenge = str(body.get("challenge") or "")
        provider = str(body.get("provider") or "")
        token = str(body.get("token") or "")
        signature = str(body.get("device_signature") or "")
        expiry = body.get("expires_at")
        consent_version = str(body.get("consent_version") or "")
        try:
            services = _native_suite_services(body.get("services"))
            services_hash = _native_suite_services_hash(services)
            challenge_bytes = _b64u_decode(challenge)
            token_hash = _native_suite_token_hash(token)
        except Exception:
            return jsonify({"success": False, "error": "Native Suite registration material is invalid."}), 400
        token_valid = (bool(re.fullmatch(r"[A-Za-z0-9:._-]{8,4096}", token)) if provider == "fcm"
                       else bool(re.fullmatch(r"[0-9a-fA-F]{64,128}", token)) if provider == "apns" else False)
        if not re.fullmatch(r"nd_[A-Za-z0-9_-]{27}", device_id) or not re.fullmatch(r"[A-Za-z0-9_-]{20,80}", challenge_id) or \
           len(challenge_bytes) != 32 or not token_valid or isinstance(expiry, bool) or not isinstance(expiry, int) or \
           consent_version != _NATIVE_SUITE_CONSENT_VERSION or len(signature) > 256:
            return jsonify({"success": False, "error": "Native Suite registration material is invalid."}), 400
        db = _deps["get_db"]()
        row = db.execute("SELECT c.*,d.public_jwk,d.state AS device_state,d.platform,d.app_id,d.wallet_id AS device_wallet_id "
                         "FROM ness_native_suite_push_challenges c JOIN voip_native_devices d ON d.device_id=c.device_id "
                         "WHERE c.challenge_id=? AND c.device_id=?", (challenge_id, device_id)).fetchone()
        now = int(time.time())
        if not row or row["consumed_at"] is not None or int(row["expires_at"]) != expiry or expiry < now or expiry > now + 120:
            return jsonify({"success": False, "error": "Native Suite challenge is missing, expired or consumed."}), 409
        if row["device_state"] != "active" or row["device_wallet_id"] != row["wallet_id"] or \
           row["provider"] != provider or row["token_hash"] != token_hash or \
           row["services_hash"] != services_hash or row["consent_version"] != consent_version or \
           not secrets.compare_digest(str(row["challenge_hash"]), __import__("hashlib").sha256(challenge.encode("ascii")).hexdigest()):
            return jsonify({"success": False, "error": "Native Suite challenge context mismatch."}), 401
        if _NATIVE_SUITE_PROVIDERS.get(str(row["platform"])) != provider:
            return jsonify({"success": False, "error": "Native Suite provider does not match paired platform."}), 400
        if not _native_suite_topic_matches(provider, str(row["app_id"] or "")):
            return jsonify({"success": False, "error": "The configured APNs alert topic does not match this app identity."}), 503
        signed_message = ("NESS-SUITE-NATIVE-PUSH-REGISTER-v1\n" + "\n".join((
            str(row["wallet_id"]), device_id, challenge_id, challenge, str(expiry), provider,
            token_hash, services_hash, consent_version
        ))).encode("ascii")
        if not _native_suite_verify(json.loads(row["public_jwk"]), signed_message, signature):
            return jsonify({"success": False, "error": "Native Suite registration signature rejected."}), 401
        try:
            encrypted = _native_suite_encrypt_token(token, device_id, provider)
        except Exception:
            return jsonify({"success": False, "error": "Native Suite token encryption is unavailable."}), 503
        stamp = time.time()
        try:
            db.execute("BEGIN IMMEDIATE")
            challenge_update = db.execute("UPDATE ness_native_suite_push_challenges SET consumed_at=? WHERE challenge_id=? AND consumed_at IS NULL AND expires_at>=?",
                                          (stamp, challenge_id, stamp))
            device_live = db.execute("SELECT 1 FROM voip_native_devices WHERE device_id=? AND wallet_id=? AND state='active'",
                                     (device_id, row["wallet_id"])).fetchone()
            if challenge_update.rowcount != 1 or not device_live:
                db.rollback()
                return jsonify({"success": False, "error": "Native Suite registration proof was already used or device revoked."}), 409
            previous = db.execute(
                "SELECT services_json FROM ness_native_suite_push_registrations WHERE device_id=? AND state='active'",
                (device_id,),
            ).fetchone()
            previous_services = set()
            previous_services_valid = True
            if previous:
                try:
                    previous_value = json.loads(previous["services_json"] or "[]")
                    previous_services_valid = (
                        isinstance(previous_value, list) and 1 <= len(previous_value) <= len(_ALLOWED_SERVICES) and
                        all(isinstance(item, str) and item in _ALLOWED_SERVICES for item in previous_value) and
                        len(set(previous_value)) == len(previous_value)
                    )
                    if previous_services_valid:
                        previous_services = set(previous_value)
                except Exception:
                    previous_services_valid = False
            # A malformed previous consent document cannot authorize queued
            # events; fail closed before activating the replacement preference.
            # A registration created after revocation/invalidity, or after a
            # malformed prior grant, cannot inherit any old queued event.
            removed_services = _native_suite_removed_services(
                previous_services, services,
                previous_active=bool(previous), previous_valid=previous_services_valid,
            )
            db.execute("INSERT INTO ness_native_suite_push_registrations "
                       "(registration_id,device_id,wallet_id,platform,app_id,provider,token_ciphertext,token_hash,services_json,consent_version,consented_at,created_at,updated_at,state,revoked_at) "
                       "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'active',NULL) "
                       "ON CONFLICT(device_id) DO UPDATE SET wallet_id=excluded.wallet_id,platform=excluded.platform,app_id=excluded.app_id,provider=excluded.provider,token_ciphertext=excluded.token_ciphertext,token_hash=excluded.token_hash,services_json=excluded.services_json,consent_version=excluded.consent_version,consented_at=excluded.consented_at,updated_at=excluded.updated_at,state='active',revoked_at=NULL",
                       (secrets.token_urlsafe(18), device_id, row["wallet_id"], row["platform"], row["app_id"], provider,
                        encrypted, token_hash, json.dumps(services, separators=(",", ":")), consent_version, stamp, stamp, stamp))
            # Consent withdrawal is irreversible for already-enqueued events.
            # A later re-enable must not resurrect alerts queued before the user
            # explicitly disabled that service.
            suppressed_events = _suppress_native_suite_services(db, device_id, removed_services)
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback()
            return jsonify({"success": False, "error": "This provider token is already registered to another active installation."}), 409
        except sqlite3.Error:
            db.rollback()
            return jsonify({"success": False, "error": "Could not persist Native Suite registration."}), 500
        return jsonify({"success": True, "registered": True, "provider": provider,
                        "token_hash": token_hash, "services": services,
                        "suppressed_withdrawn_service_events": suppressed_events,
                        "consent_version": consent_version, "state": "active"})

    @app.route("/api/notifications/native/revoke", methods=["POST"])
    def native_suite_push_revoke():
        status = _native_suite_rate("revoke", 12)
        if status != 200:
            return jsonify({"success": False, "error": "Native Suite revocation is busy or rate limited."}), status
        body = request.get_json(silent=True) or {}
        expected = {"device_id", "nonce", "device_timestamp", "device_signature"}
        if not isinstance(body, dict) or set(body) != expected:
            return jsonify({"success": False, "error": "Native Suite revocation schema is invalid."}), 400
        device_id, nonce, signature = str(body.get("device_id") or ""), str(body.get("nonce") or ""), str(body.get("device_signature") or "")
        timestamp = body.get("device_timestamp")
        try: nonce_bytes = _b64u_decode(nonce)
        except Exception: nonce_bytes = b""
        if not re.fullmatch(r"nd_[A-Za-z0-9_-]{27}", device_id) or len(nonce_bytes) != 24 or \
           isinstance(timestamp, bool) or not isinstance(timestamp, int) or abs(int(time.time()) - timestamp) > 120:
            return jsonify({"success": False, "error": "Native Suite revocation proof is invalid."}), 400
        db = _deps["get_db"]()
        device = db.execute("SELECT wallet_id,public_jwk,state FROM voip_native_devices WHERE device_id=?", (device_id,)).fetchone()
        if not device or device["state"] != "active":
            return jsonify({"success": True, "revoked": True})
        message = _native_suite_revoke_message(device_id, nonce, timestamp)
        if not _native_suite_verify(json.loads(device["public_jwk"]), message, signature):
            return jsonify({"success": False, "error": "Native Suite revocation signature rejected."}), 401
        now = time.time()
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO ness_native_suite_push_nonces(device_id,nonce_hash,created_at) VALUES(?,?,?)",
                       (device_id, __import__("hashlib").sha256(nonce.encode("ascii")).hexdigest(), now))
            db.execute("UPDATE ness_native_suite_push_registrations SET state='revoked',revoked_at=?,updated_at=? WHERE device_id=? AND state='active'",
                       (now, now, device_id))
            db.execute("UPDATE ness_native_suite_notification_outbox SET state='suppressed',lease_until=NULL,lease_token=NULL WHERE device_id=? AND state IN ('pending','sending')",
                       (device_id,))
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback()
            return jsonify({"success": False, "error": "Native Suite revocation request was replayed."}), 409
        except sqlite3.Error:
            db.rollback()
            return jsonify({"success": False, "error": "Could not revoke Native Suite registration."}), 500
        return jsonify({"success": True, "revoked": True})

    @app.route("/api/notifications/native/acknowledge", methods=["POST"])
    def native_suite_push_acknowledge():
        """Record a signed app callback, not an OS display or human-attention receipt."""
        status = _native_suite_rate("acknowledge", 120)
        if status != 200:
            return jsonify({"success": False, "error": "Native Suite acknowledgement is busy or rate limited."}), status
        body = request.get_json(silent=True) or {}
        expected = {"device_id", "event_id", "provider", "ack_type", "nonce",
                    "device_timestamp", "device_signature"}
        if not isinstance(body, dict) or set(body) != expected:
            return jsonify({"success": False, "error": "Native Suite acknowledgement schema is invalid."}), 400

        device_id = str(body.get("device_id") or "")
        event_id = str(body.get("event_id") or "")
        provider = str(body.get("provider") or "")
        ack_type = str(body.get("ack_type") or "")
        nonce = str(body.get("nonce") or "")
        signature = str(body.get("device_signature") or "")
        timestamp = body.get("device_timestamp")
        try:
            nonce_bytes = _b64u_decode(nonce)
        except Exception:
            nonce_bytes = b""
        if not re.fullmatch(r"nd_[A-Za-z0-9_-]{27}", device_id) or \
           not re.fullmatch(r"[A-Za-z0-9_-]{16,96}", event_id) or \
           provider not in {"fcm", "apns"} or ack_type not in {"received", "opened"} or \
           len(nonce_bytes) != 24 or len(signature) > 256 or \
           isinstance(timestamp, bool) or not isinstance(timestamp, int) or \
           abs(int(time.time()) - timestamp) > 120:
            return jsonify({"success": False, "error": "Native Suite acknowledgement proof is invalid."}), 400

        db = _deps["get_db"]()
        device = db.execute(
            "SELECT wallet_id,platform,app_id,public_jwk,state FROM voip_native_devices WHERE device_id=?",
            (device_id,)
        ).fetchone()
        if not device or device["state"] != "active" or \
           _NATIVE_SUITE_PROVIDERS.get(str(device["platform"])) != provider:
            return jsonify({"success": False, "error": "Native Suite acknowledgement device is unavailable."}), 409

        message = _native_suite_acknowledgement_message(
            str(device["wallet_id"]), device_id, event_id, provider, ack_type, nonce, timestamp
        )
        if not _native_suite_verify(json.loads(device["public_jwk"]), message, signature):
            return jsonify({"success": False, "error": "Native Suite acknowledgement signature rejected."}), 401

        now = time.time()
        nonce_hash = __import__("hashlib").sha256(nonce.encode("ascii")).hexdigest()
        try:
            db.execute("BEGIN IMMEDIATE")
            registration = db.execute(
                "SELECT wallet_id,platform,app_id,provider,services_json,state "
                "FROM ness_native_suite_push_registrations WHERE device_id=?",
                (device_id,)
            ).fetchone()
            event = db.execute(
                "SELECT service,event_type,state,expires_at FROM ness_native_suite_notification_outbox "
                "WHERE event_id=? AND device_id=?",
                (event_id, device_id)
            ).fetchone()
            if not registration or registration["state"] != "active" or \
               registration["wallet_id"] != device["wallet_id"] or \
               registration["platform"] != device["platform"] or \
               registration["app_id"] != device["app_id"] or registration["provider"] != provider or \
               not event or event["state"] not in {"sending", "provider_accepted"} or \
               float(event["expires_at"]) <= now:
                db.rollback()
                return jsonify({"success": False, "error": "Native Suite event is not eligible for acknowledgement."}), 409
            try:
                selected = json.loads(registration["services_json"] or "[]")
            except Exception:
                selected = []
            if not _service_preference_allows(selected, str(event["service"]), str(event["event_type"])):
                db.rollback()
                return jsonify({"success": False, "error": "Native Suite event consent is no longer active."}), 409

            db.execute(
                "INSERT INTO ness_native_suite_push_nonces(device_id,nonce_hash,created_at) VALUES(?,?,?)",
                (device_id, nonce_hash, now)
            )
            # An opened callback is not silently promoted into a received
            # callback. Keep the two independently evidenced timestamps.
            received_at, opened_at = _native_suite_receipt_timestamps(ack_type, now)
            db.execute(
                "INSERT INTO ness_native_suite_notification_receipts "
                "(event_id,device_id,provider,received_at,opened_at,updated_at) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(event_id,device_id,provider) DO UPDATE SET "
                "received_at=COALESCE(ness_native_suite_notification_receipts.received_at,excluded.received_at), "
                "opened_at=COALESCE(ness_native_suite_notification_receipts.opened_at,excluded.opened_at), "
                "updated_at=excluded.updated_at",
                (event_id, device_id, provider, received_at, opened_at, now)
            )
            db.commit()
        except sqlite3.IntegrityError:
            db.rollback()
            return jsonify({"success": False, "error": "Native Suite acknowledgement was replayed."}), 409
        except sqlite3.Error:
            db.rollback()
            return jsonify({"success": False, "error": "Could not persist Native Suite acknowledgement."}), 500

        return jsonify({"success": True, "acknowledged": True, "event_id": event_id,
                        "ack_type": ack_type, "semantics": "application_callback_only"})

    @app.route("/api/notifications/config", methods=["GET"])
    def notification_config():
        public_key = os.environ.get("NESS_VOIP_VAPID_PUBLIC_KEY", "").strip()
        configured = _push_configured()
        return jsonify({
            "success": True,
            "supported": configured,
            "public_key": public_key if configured else None,
            "transport": "web-push",
            "scope": "browser-pwa",
            # Native Suite alerts use independent signed FCM (Android) and
            # ordinary APNs (iOS) registrations. PushKit remains Voice-only.
            "native_service_notifications": (
                _native_suite_transport_configured("fcm") or _native_suite_transport_configured("apns")
            ),
            "native_android_service_notifications": _native_suite_transport_configured("fcm"),
            "native_ios_service_notifications": _native_suite_transport_configured("apns"),
            "native_service_notification_scope": "paired-native-device-opt-in",
            "native_call_alerts": "managed-separately-in-ness-voice",
            "services": [
                {"id": "tempmail", "label": "NESS TempMail", "event": "New message delivered", "description": "When a new email is stored in a mailbox linked to this device."},
                {"id": "burn", "label": "NESS Burn", "event": "Share accessed", "description": "When a recipient claims a download from one of your Burn shares."},
                {"id": "pay", "label": "NESS Pay", "event": "Payment confirmed", "description": "When an invoice payment is verified on-chain and committed as paid."},
                {"id": "ssh", "label": "SSH Access", "event": "Key or license activated", "description": "When an SSH key activation or paid access license is committed."},
                {"id": "storage", "label": "NESS Storage", "event": "Private object created", "description": "When a new private storage object is successfully committed to your workspace."},
                {"id": "wormhole", "label": "NESS Wormhole", "event": "Tool access activated", "description": "When a paid Wormhole tool license is activated or extended."},
            ],
        })

    @app.route("/api/notifications/subscribe", methods=["POST"])
    def notification_subscribe():
        device_id = (request.headers.get("X-Device-Id") or "").strip()
        if not _DEVICE_RE.fullmatch(device_id):
            return jsonify({"success": False, "error": "A valid NESS device identifier is required."}), 400
        if not _push_configured():
            return jsonify({"success": False, "error": "Notifications are temporarily unavailable. Please try again later."}), 503
        body = request.get_json(silent=True) or {}
        sub = body.get("subscription") if isinstance(body, dict) else None
        if not isinstance(sub, dict):
            return jsonify({"success": False, "error": "Invalid browser subscription."}), 400
        endpoint = str(sub.get("endpoint") or "")
        keys = sub.get("keys") if isinstance(sub.get("keys"), dict) else {}
        p256dh = str(keys.get("p256dh") or "")
        auth_secret = str(keys.get("auth") or "")
        if len(endpoint) > 2048 or not _endpoint_allowed(endpoint) or not (32 <= len(p256dh) <= 200) or not (16 <= len(auth_secret) <= 100):
            return jsonify({"success": False, "error": "Unsupported or invalid browser push subscription."}), 400
        try:
            p256dh_bytes = _b64u_decode(p256dh)
            auth_bytes = _b64u_decode(auth_secret)
            if (_b64u_encode(p256dh_bytes) != p256dh or _b64u_encode(auth_bytes) != auth_secret
                    or len(p256dh_bytes) != 65 or p256dh_bytes[0] != 4 or len(auth_bytes) != 16):
                raise ValueError("Invalid or non-canonical Web Push key encoding")
            from cryptography.hazmat.primitives.asymmetric import ec
            ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), p256dh_bytes)
            encrypted_secret = _encrypt_auth_secret(auth_secret)
        except Exception:
            return jsonify({"success": False, "error": "Could not validate or protect the subscription."}), 400
        services = body.get("services", [])
        if not isinstance(services, list) or len(services) > len(_ALLOWED_SERVICES):
            return jsonify({"success": False, "error": "Invalid notification preferences."}), 400
        selected = sorted(set(str(s).lower() for s in services if str(s).lower() in _ALLOWED_SERVICES))
        if len(selected) != len(set(str(s).lower() for s in services)):
            # Reject unknown values rather than silently enabling or changing them.
            return jsonify({"success": False, "error": "Unknown notification service preference."}), 400
        rate_global = _deps.get("_rate_global")
        rate_ok = _deps.get("_rate_ok")
        if rate_global and not rate_global("suite_push_subscribe", limit=120, window=60):
            return jsonify({"success": False, "error": "Notification service is busy."}), 503
        if rate_ok and not rate_ok(f"suite_push_subscribe:{device_id}", limit=8, window=3600):
            return jsonify({"success": False, "error": "Too many notification setting changes. Try later."}), 429
        now = time.time()
        sid = secrets.token_urlsafe(18)
        db = _deps["get_db"]()
        try:
            db.execute("BEGIN IMMEDIATE")
            active = int(db.execute("SELECT COUNT(*) FROM ness_push_subscriptions WHERE device_id=? AND revoked_at IS NULL", (device_id,)).fetchone()[0])
            existing = db.execute("SELECT 1 FROM ness_push_subscriptions WHERE endpoint=? AND device_id=? AND revoked_at IS NULL", (endpoint, device_id)).fetchone()
            if not existing and active >= 8:
                db.rollback()
                return jsonify({"success": False, "error": "This device has reached the eight-subscription limit."}), 409
            db.execute("UPDATE ness_push_subscriptions SET revoked_at=?,updated_at=? WHERE endpoint=? AND device_id<>? AND revoked_at IS NULL", (now, now, endpoint, device_id))
            db.execute("""INSERT INTO ness_push_subscriptions
                (subscription_id,device_id,endpoint,p256dh,auth_secret,services_json,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?)
                ON CONFLICT(endpoint) DO UPDATE SET device_id=excluded.device_id,p256dh=excluded.p256dh,
                auth_secret=excluded.auth_secret,services_json=excluded.services_json,updated_at=excluded.updated_at,revoked_at=NULL""",
                (sid, device_id, endpoint, p256dh, encrypted_secret, json.dumps(selected), now, now))
            db.commit()
        except sqlite3.Error:
            db.rollback()
            return jsonify({"success": False, "error": "Could not register this device."}), 500
        return jsonify({"success": True, "registered": True, "services": selected})

    @app.route("/api/notifications/status", methods=["POST"])
    def notification_status():
        rate_global = _deps.get("_rate_global")
        rate_ok = _deps.get("_rate_ok")
        if rate_global and not rate_global("suite_push_status", limit=300, window=60):
            return jsonify({"success": False, "error": "Notification status service is busy."}), 503
        if rate_ok and not rate_ok("suite_push_status", limit=120, window=60):
            return jsonify({"success": False, "error": "Too many notification status checks."}), 429
        device_id = (request.headers.get("X-Device-Id") or "").strip()
        if not _DEVICE_RE.fullmatch(device_id):
            return jsonify({"success": False, "error": "A valid NESS device identifier is required."}), 400
        body = request.get_json(silent=True) or {}
        endpoint = str(body.get("endpoint") or "")[:2048] if isinstance(body, dict) else ""
        db = _deps["get_db"]()
        rows = db.execute("SELECT endpoint,services_json FROM ness_push_subscriptions WHERE device_id=? AND revoked_at IS NULL", (device_id,)).fetchall()
        current = next((r for r in rows if endpoint and r["endpoint"] == endpoint), None)
        services = []
        if current:
            try:
                services = json.loads(current["services_json"] or "[]")
            except Exception:
                services = []
        return jsonify({"success": True, "registered": bool(rows), "endpoint_registered": bool(current),
                        "services": services, "devices": len(rows), "transport_configured": _push_configured()})

    @app.route("/api/notifications/test", methods=["POST"])
    def notification_test():
        rate_global = _deps.get("_rate_global")
        rate_ok = _deps.get("_rate_ok")
        device_id = (request.headers.get("X-Device-Id") or "").strip()
        if not _DEVICE_RE.fullmatch(device_id):
            return jsonify({"success": False, "error_code": "INVALID_DEVICE_ID",
                            "error": "This installation could not be identified. Reload NESS SUITE and try again."}), 400
        if not _push_configured():
            return jsonify({"success": False, "error_code": "WEB_PUSH_NOT_CONFIGURED",
                            "error": "The notification service is temporarily unavailable. No test alert was queued."}), 503
        body = request.get_json(silent=True) or {}
        endpoint = str(body.get("endpoint") or "")[:2048] if isinstance(body, dict) else ""
        if not endpoint or not _endpoint_allowed(endpoint):
            return jsonify({"success": False, "error_code": "INVALID_PUSH_ENDPOINT",
                            "error": "This browser does not provide a valid notification subscription. Re-enable device alerts and try again."}), 400
        db = _deps["get_db"]()
        # Diagnose setup errors before consuming a test-attempt allowance. A
        # disabled product-alert selection must not look like a transient send
        # failure, and a stale endpoint must be re-subscribed rather than retried.
        subscription = db.execute(
            "SELECT services_json FROM ness_push_subscriptions "
            "WHERE device_id=? AND endpoint=? AND revoked_at IS NULL LIMIT 1",
            (device_id, endpoint),
        ).fetchone()
        if not subscription:
            return jsonify({"success": False, "error_code": "PUSH_SUBSCRIPTION_NOT_REGISTERED",
                            "error": "This installation is not registered for NESS SUITE service alerts. Enable device alerts again before testing."}), 409
        try:
            selected_services = json.loads(subscription["services_json"] or "[]")
        except Exception:
            selected_services = []
        if not _service_preference_allows(selected_services, "system", "test"):
            return jsonify({"success": False, "error_code": "NO_SERVICE_ALERTS_ENABLED",
                            "error": "Select at least one NESS service in Device settings before testing general service notifications. NESS Voice call alerts are configured separately."}), 409

        if rate_global and not rate_global("suite_push_test", limit=120, window=60):
            return jsonify({"success": False, "error_code": "TEST_SERVICE_BUSY",
                            "error": "The test service is receiving too many requests. Wait briefly, then try again."}), 503
        rate_key = _deps.get("_rate_key")
        # Test clicks are common during initial setup. Permit several checks in
        # a short window while retaining an IP-level abuse ceiling; do not use
        # the former three-per-hour device cap which made normal diagnostics
        # appear intermittently broken.
        if rate_ok and rate_key and not rate_ok(rate_key("suite_push_test"), limit=30, window=3600):
            return jsonify({"success": False, "error_code": "TEST_NETWORK_RATE_LIMITED",
                            "error": "Too many test alerts have been requested from this network. Wait a little before trying again."}), 429
        if rate_ok and not rate_ok(f"suite_push_test:{device_id}", limit=8, window=600):
            return jsonify({"success": False, "error_code": "TEST_DEVICE_RATE_LIMITED",
                            "error": "Eight test alerts have already been requested from this installation in the last ten minutes. Wait before testing again."}), 429
        try:
            db.execute("BEGIN IMMEDIATE")
            event_id = enqueue_test_notification(db, device_id, endpoint)
            if not event_id:
                db.rollback()
                return jsonify({"success": False, "error_code": "TEST_ALERT_NOT_QUEUED",
                                "error": "The test alert could not be added to the delivery queue. Refresh Device settings and try again."}), 409
            db.commit()
        except sqlite3.Error:
            db.rollback()
            return jsonify({"success": False, "error_code": "TEST_QUEUE_STORAGE_ERROR",
                            "error": "The notification queue is temporarily unavailable. No test alert was queued."}), 503
        return jsonify({"success": True, "queued": True, "event_id": event_id,
                        "delivery": "pending", "expires_in_seconds": 300}), 202

    @app.route("/api/notifications/test/status", methods=["POST"])
    def notification_test_status():
        rate_global = _deps.get("_rate_global")
        rate_ok = _deps.get("_rate_ok")
        if rate_global and not rate_global("suite_push_test_status", limit=240, window=60):
            return jsonify({"success": False, "error_code": "TEST_STATUS_BUSY",
                            "error": "Test status is temporarily busy."}), 503
        device_id = (request.headers.get("X-Device-Id") or "").strip()
        body = request.get_json(silent=True) or {}
        event_id = str(body.get("event_id") or "")[:100] if isinstance(body, dict) else ""
        if not _DEVICE_RE.fullmatch(device_id) or not re.fullmatch(r"[A-Za-z0-9_-]{20,100}", event_id):
            return jsonify({"success": False, "error_code": "INVALID_TEST_REFERENCE",
                            "error": "The test reference is invalid. Start a new test from this installation."}), 400
        if rate_ok and not rate_ok(f"suite_push_test_status:{device_id}", limit=30, window=60):
            return jsonify({"success": False, "error_code": "TEST_STATUS_RATE_LIMITED",
                            "error": "Too many status checks. Wait briefly and try again."}), 429
        db = _deps["get_db"]()
        event = db.execute(
            "SELECT event_id,state,attempts,expires_at FROM ness_notification_outbox "
            "WHERE event_id=? AND device_id=? AND service='system' AND event_type='test'",
            (event_id, device_id),
        ).fetchone()
        if not event:
            return jsonify({"success": False, "error_code": "TEST_REFERENCE_NOT_FOUND",
                            "error": "This test is no longer available. Start a new test."}), 404
        attempt = db.execute(
            "SELECT outcome,http_status,attempted_at FROM ness_notification_attempts "
            "WHERE event_id=? ORDER BY attempted_at DESC,id DESC LIMIT 1", (event_id,)
        ).fetchone()
        receipt = db.execute(
            "SELECT stage,created_at FROM ness_notification_client_receipts "
            "WHERE event_id=? ORDER BY created_at DESC LIMIT 1", (event_id,)
        ).fetchone()
        return jsonify({
            "success": True,
            "state": str(event["state"]),
            "attempts": int(event["attempts"] or 0),
            "expires_at": int(float(event["expires_at"])),
            "last_outcome": str(attempt["outcome"]) if attempt else None,
            "http_status": int(attempt["http_status"]) if attempt and attempt["http_status"] is not None else None,
            "provider_accepted": bool(attempt and attempt["outcome"] == "sent"),
            "client_receipt": str(receipt["stage"]) if receipt else None,
        })

    @app.route("/api/notifications/test/receipt", methods=["POST"])
    def notification_test_receipt():
        # The event ID is a one-use, unguessable 192-bit receipt capability.
        # Service Workers cannot read localStorage to attach the page's device
        # header; event ownership is therefore validated through the outbox.
        rate_global = _deps.get("_rate_global")
        if rate_global and not rate_global("suite_push_test_receipt", limit=600, window=60):
            return jsonify({"success": False}), 429
        body = request.get_json(silent=True) or {}
        event_id = str(body.get("event_id") or "")[:100] if isinstance(body, dict) else ""
        stage = str(body.get("stage") or "") if isinstance(body, dict) else ""
        if (not re.fullmatch(r"[A-Za-z0-9_-]{20,100}", event_id)
                or stage not in {"notification_posted", "notification_failed"}):
            return jsonify({"success": False}), 400
        db = _deps["get_db"]()
        event = db.execute(
            "SELECT expires_at FROM ness_notification_outbox "
            "WHERE event_id=? AND service='system' AND event_type='test'", (event_id,)
        ).fetchone()
        if not event or time.time() > float(event["expires_at"]) + 120:
            return jsonify({"success": False}), 404
        db.execute(
            "INSERT OR IGNORE INTO ness_notification_client_receipts(event_id,stage,created_at) VALUES(?,?,?)",
            (event_id, stage, time.time()),
        )
        db.commit()
        return jsonify({"success": True, "recorded": True})

    @app.route("/api/notifications/unsubscribe", methods=["POST"])
    def notification_unsubscribe():
        rate_global = _deps.get("_rate_global")
        rate_ok = _deps.get("_rate_ok")
        if rate_global and not rate_global("suite_push_unsubscribe", limit=120, window=60):
            return jsonify({"success": False, "error": "Notification service is busy."}), 503
        if rate_ok and not rate_ok("suite_push_unsubscribe", limit=60, window=3600):
            return jsonify({"success": False, "error": "Too many notification setting changes. Try later."}), 429
        device_id = (request.headers.get("X-Device-Id") or "").strip()
        if not _DEVICE_RE.fullmatch(device_id):
            return jsonify({"success": False, "error": "A valid NESS device identifier is required."}), 400
        body = request.get_json(silent=True) or {}
        endpoint = str(body.get("endpoint") or "")[:2048] if isinstance(body, dict) else ""
        if not endpoint or len(endpoint) > 2048 or not _endpoint_allowed(endpoint):
            return jsonify({"success": False, "error": "Invalid subscription endpoint."}), 400
        db = _deps["get_db"]()
        now = time.time()
        db.execute("UPDATE ness_push_subscriptions SET revoked_at=?,updated_at=? WHERE device_id=? AND endpoint=? AND revoked_at IS NULL",
                   (now, now, device_id, endpoint))
        db.commit()
        return jsonify({"success": True, "revoked": True})
