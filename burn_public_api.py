"""Paid, versioned NESS Burn public API.

The API deliberately stores client-encrypted content only. API credentials are
high-entropy bearer secrets whose HMAC digests are stored server-side. A
separate high-entropy license secret controls billing, key issuance and
revocation; it is never accepted as an API bearer token.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import ssl
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import config
from payment_intents import payment_intent_failure_response, load_payment_intent_for_verification, find_payment_checkout
from payment_security import payment_intent_can_be_verified

API_PLAN = "month"
API_PRODUCT = "burn_api"
API_KEY_SCOPES = frozenset({"drops:read", "drops:write", "drops:delete"})
API_KEY_RE = re.compile(r"^nburn_live_([A-Za-z0-9_-]{12})\.([A-Za-z0-9_-]{43})$")
IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{16,128}$")
LICENSE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
LICENSE_SECRET_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
KEY_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,39}$")
WEBHOOK_EVENTS = frozenset({"drop.created", "drop.deleted", "license.renewed", "license.revoked", "key.created", "key.revoked", "ping"})
WEBHOOK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{12,40}$")
SANDBOX_KEY_RE = re.compile(r"^nburn_test_([A-Za-z0-9_-]{12})\.([A-Za-z0-9_-]{43})$")
_PERIOD_SECONDS = 30 * 86400


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None = None) -> str:
    return (value or _now()).astimezone(timezone.utc).isoformat()


def _parse_dt(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _pepper() -> bytes:
    raw = str(getattr(config, "BURN_API_KEY_PEPPER", "") or "").encode("utf-8")
    if len(raw) < 32:
        raise RuntimeError("BURN_API_KEY_PEPPER must contain at least 32 bytes")
    return raw


def _digest(kind: str, value: str) -> str:
    return hmac.new(_pepper(), (kind + "\0" + value).encode("utf-8"), hashlib.sha256).hexdigest()


def _pending_secret_encryption_key() -> bytes:
    """Derive an independent AEAD key for pending one-time license secrets."""
    return hmac.new(_pepper(), b"NESS-BURN-API-PENDING-LICENSE-SECRET-v1", hashlib.sha256).digest()


def _seal_pending_license_secret(secret: str) -> str:
    nonce = os.urandom(12)
    ciphertext = AESGCM(_pending_secret_encryption_key()).encrypt(
        nonce, str(secret).encode("utf-8"), b"NESS-BURN-API-PENDING-SECRET-v1"
    )
    return "v1." + base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii").rstrip("=")


def _open_pending_license_secret(envelope: str | None) -> str | None:
    if not envelope or not str(envelope).startswith("v1."):
        return None
    try:
        encoded = str(envelope)[3:]
        raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        if len(raw) < 12 + 16:
            return None
        plaintext = AESGCM(_pending_secret_encryption_key()).decrypt(
            raw[:12], raw[12:], b"NESS-BURN-API-PENDING-SECRET-v1"
        )
        secret = plaintext.decode("utf-8")
        return secret if LICENSE_SECRET_RE.fullmatch(secret) else None
    except Exception:
        return None


def _valid_license_secret(value: str) -> bool:
    return bool(LICENSE_SECRET_RE.fullmatch(str(value or "")))


def _valid_encryption_envelope(raw: str) -> tuple[bool, str | None]:
    """Validate the existing Burn v1 AES-GCM DEK envelope wire contract."""
    try:
        if not isinstance(raw, str) or not raw or len(raw.encode("utf-8")) > 4096:
            return False, None
        obj = json.loads(raw)
        if not isinstance(obj, dict) or obj.get("v") != 1 or obj.get("alg") != "AES-GCM-256":
            return False, None
        wrap = obj.get("wrap")
        if not isinstance(wrap, dict):
            return False, None
        mode = wrap.get("mode")
        if mode not in {"link", "passphrase"}:
            return False, None

        def decode_field(name: str, expected: int | None = None) -> bytes:
            value = wrap.get(name)
            if not isinstance(value, str) or not value or len(value) > 256:
                raise ValueError("invalid_base64_field")
            decoded = base64.b64decode(value, validate=True)
            if expected is not None and len(decoded) != expected:
                raise ValueError("invalid_base64_length")
            return decoded

        decode_field("iv", 12)
        # A 256-bit DEK wrapped with AES-GCM must be exactly 32 bytes + 16-byte tag.
        decode_field("ct", 48)
        if mode == "passphrase":
            decode_field("salt", 16)
            iterations = wrap.get("iters")
            if isinstance(iterations, bool) or not isinstance(iterations, int) or not 100_000 <= iterations <= 1_000_000:
                return False, None
        return True, mode
    except (ValueError, TypeError, UnicodeError, json.JSONDecodeError):
        return False, None


def _secret_matches(kind: str, supplied: str, expected: str | None) -> bool:
    if not supplied or not expected:
        return False
    try:
        return secrets.compare_digest(_digest(kind, supplied), str(expected))
    except RuntimeError:
        return False


def _body(request) -> dict:
    try:
        if getattr(request, "is_json", False):
            obj = request.get_json(silent=True)
            return obj if isinstance(obj, dict) else {}
    except Exception:
        pass
    try:
        return request.form
    except Exception:
        return {}


def _json_response(jsonify, data: dict, status: int = 200, *, no_store: bool = False):
    response = jsonify(data)
    if hasattr(response, "status_code"):
        response.status_code = status
        if no_store:
            response.headers["Cache-Control"] = "no-store, private"
            response.headers["Pragma"] = "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"
    return (response, status) if not hasattr(response, "status_code") else response


def _init_schema(db_path: str | Path | None = None) -> None:
    path = str(db_path or config.DB_PATH)
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS burn_api_licenses (
                license_id TEXT PRIMARY KEY,
                secret_hash TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK(status IN ('pending','active','revoked')),
                created_at TEXT NOT NULL,
                activated_at TEXT,
                billing_anchor_at TEXT,
                expires_at TEXT,
                last_payment_at TEXT,
                revoked_at TEXT,
                pending_secret_ciphertext TEXT
            );
            CREATE TABLE IF NOT EXISTS burn_api_payments (
                intent_id TEXT PRIMARY KEY,
                license_id TEXT NOT NULL,
                amount_nch INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK(status IN ('pending','paid','cancelled')),
                tx_hash TEXT UNIQUE,
                created_at TEXT NOT NULL,
                paid_at TEXT,
                FOREIGN KEY(license_id) REFERENCES burn_api_licenses(license_id)
            );
            CREATE INDEX IF NOT EXISTS idx_burn_api_payments_license
                ON burn_api_payments(license_id, created_at DESC);
            CREATE TABLE IF NOT EXISTS burn_api_keys (
                key_id TEXT PRIMARY KEY,
                license_id TEXT NOT NULL,
                key_hash TEXT NOT NULL,
                label TEXT NOT NULL,
                scopes_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                last_used_at TEXT,
                revoked_at TEXT,
                FOREIGN KEY(license_id) REFERENCES burn_api_licenses(license_id)
            );
            CREATE INDEX IF NOT EXISTS idx_burn_api_keys_license
                ON burn_api_keys(license_id, revoked_at);
            CREATE TABLE IF NOT EXISTS burn_api_usage (
                license_id TEXT NOT NULL,
                period_start TEXT NOT NULL,
                requests INTEGER NOT NULL DEFAULT 0,
                drops_created INTEGER NOT NULL DEFAULT 0,
                bytes_uploaded INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                PRIMARY KEY(license_id, period_start),
                FOREIGN KEY(license_id) REFERENCES burn_api_licenses(license_id)
            );
            CREATE INDEX IF NOT EXISTS idx_burn_api_usage_updated
                ON burn_api_usage(updated_at);
            CREATE TABLE IF NOT EXISTS burn_api_idempotency (
                license_id TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                request_hash TEXT NOT NULL,
                response_json TEXT NOT NULL,
                response_status INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY(license_id, idempotency_key),
                FOREIGN KEY(license_id) REFERENCES burn_api_licenses(license_id)
            );
            CREATE TABLE IF NOT EXISTS burn_api_key_usage_daily (
                license_id TEXT NOT NULL,
                key_id TEXT NOT NULL,
                day_utc TEXT NOT NULL,
                requests INTEGER NOT NULL DEFAULT 0,
                drops_created INTEGER NOT NULL DEFAULT 0,
                bytes_uploaded INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                PRIMARY KEY(key_id, day_utc),
                FOREIGN KEY(license_id) REFERENCES burn_api_licenses(license_id),
                FOREIGN KEY(key_id) REFERENCES burn_api_keys(key_id)
            );
            CREATE INDEX IF NOT EXISTS idx_burn_api_key_usage_license_day
                ON burn_api_key_usage_daily(license_id, day_utc DESC);
            CREATE TABLE IF NOT EXISTS burn_api_key_usage_period (
                license_id TEXT NOT NULL,
                key_id TEXT NOT NULL,
                period_start TEXT NOT NULL,
                requests INTEGER NOT NULL DEFAULT 0,
                drops_created INTEGER NOT NULL DEFAULT 0,
                bytes_uploaded INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                PRIMARY KEY(key_id, period_start),
                FOREIGN KEY(license_id) REFERENCES burn_api_licenses(license_id),
                FOREIGN KEY(key_id) REFERENCES burn_api_keys(key_id)
            );
            CREATE TABLE IF NOT EXISTS burn_api_key_usage_operations (
                license_id TEXT NOT NULL,
                key_id TEXT NOT NULL,
                day_utc TEXT NOT NULL,
                operation TEXT NOT NULL,
                requests INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(key_id, day_utc, operation),
                FOREIGN KEY(license_id) REFERENCES burn_api_licenses(license_id),
                FOREIGN KEY(key_id) REFERENCES burn_api_keys(key_id)
            );
            CREATE TABLE IF NOT EXISTS burn_api_webhooks (
                endpoint_id TEXT PRIMARY KEY,
                license_id TEXT NOT NULL,
                url TEXT NOT NULL,
                secret_ciphertext TEXT NOT NULL,
                events_json TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_delivery_at TEXT,
                FOREIGN KEY(license_id) REFERENCES burn_api_licenses(license_id)
            );
            CREATE INDEX IF NOT EXISTS idx_burn_api_webhooks_license
                ON burn_api_webhooks(license_id, enabled, created_at DESC);
            CREATE UNIQUE INDEX IF NOT EXISTS ux_burn_api_webhooks_license_url_active
                ON burn_api_webhooks(license_id, url) WHERE enabled=1;
            CREATE TABLE IF NOT EXISTS burn_api_webhook_outbox (
                delivery_id TEXT PRIMARY KEY,
                endpoint_id TEXT NOT NULL,
                license_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK(status IN ('pending','sending','delivered','dead')),
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at TEXT NOT NULL,
                lease_token TEXT,
                lease_until TEXT,
                response_status INTEGER,
                last_error_code TEXT,
                delivered_at TEXT,
                FOREIGN KEY(endpoint_id) REFERENCES burn_api_webhooks(endpoint_id),
                FOREIGN KEY(license_id) REFERENCES burn_api_licenses(license_id)
            );
            CREATE INDEX IF NOT EXISTS idx_burn_api_webhook_outbox_due
                ON burn_api_webhook_outbox(status, next_attempt_at, lease_until);
            CREATE TABLE IF NOT EXISTS burn_api_rate_buckets (
                bucket_hash TEXT PRIMARY KEY,
                tokens REAL NOT NULL,
                capacity INTEGER NOT NULL,
                updated_at REAL NOT NULL,
                touched_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_burn_api_rate_buckets_touched
                ON burn_api_rate_buckets(touched_at);
            CREATE TABLE IF NOT EXISTS burn_api_sandbox_keys (
                key_id TEXT PRIMARY KEY,
                key_hash TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                revoked_at TEXT,
                last_used_at TEXT,
                requests INTEGER NOT NULL DEFAULT 0,
                drops_created INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS burn_api_sandbox_drops (
                drop_id TEXT PRIMARY KEY,
                key_id TEXT NOT NULL,
                metadata_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','deleted','expired')),
                FOREIGN KEY(key_id) REFERENCES burn_api_sandbox_keys(key_id)
            );
            CREATE INDEX IF NOT EXISTS idx_burn_api_sandbox_drops_key
                ON burn_api_sandbox_drops(key_id, created_at DESC);
            CREATE TABLE IF NOT EXISTS burn_api_sandbox_usage_daily (
                key_id TEXT NOT NULL,
                day_utc TEXT NOT NULL,
                requests INTEGER NOT NULL DEFAULT 0,
                drops_created INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                PRIMARY KEY(key_id, day_utc),
                FOREIGN KEY(key_id) REFERENCES burn_api_sandbox_keys(key_id)
            );
            """
        )
        license_columns = {row[1] for row in conn.execute("PRAGMA table_info(burn_api_licenses)").fetchall()}
        if "pending_secret_ciphertext" not in license_columns:
            conn.execute("ALTER TABLE burn_api_licenses ADD COLUMN pending_secret_ciphertext TEXT")
        conn.commit()
    finally:
        conn.close()



def _rate_limit_pepper() -> bytes:
    value = str(getattr(config, "BURN_API_RATE_LIMIT_PEPPER", "") or "").strip()
    if len(value.encode("utf-8")) < 32:
        raise RuntimeError("BURN_API_RATE_LIMIT_PEPPER must contain at least 32 bytes")
    other_secrets = (
        str(getattr(config, "BURN_API_KEY_PEPPER", "") or "").strip(),
        str(getattr(config, "BURN_API_SANDBOX_PEPPER", "") or "").strip(),
        str(getattr(config, "BURN_API_WEBHOOK_ENCRYPTION_KEY", "") or "").strip(),
    )
    if any(secret and secrets.compare_digest(value.lower(), secret.lower()) for secret in other_secrets):
        raise RuntimeError("BURN_API_RATE_LIMIT_PEPPER must be independent from API credentials and webhook keys")
    return value.encode("utf-8")


def _persistent_rate_ok(
    key: str,
    limit: int,
    window: int,
    *,
    db_path: str | Path | None = None,
    now: float | None = None,
) -> bool:
    """Apply a cross-process token-bucket limit using the shared SQLite database.

    The raw bucket key (which may contain a client IP or API key identifier) is
    never persisted. A keyed digest isolates this namespace from other HMAC uses.
    SQLite's write transaction serializes updates across local WSGI workers. Any
    storage/configuration error fails closed; a security limit must not silently
    disappear when its backend is unavailable. This is single-host coordination,
    not a multi-host distributed limiter.
    """
    try:
        capacity = int(limit)
        period = int(window)
        if capacity < 1 or capacity > 100_000 or period < 1 or period > 86_400:
            return False
        raw_key = str(key).encode("utf-8")
        if not raw_key or len(raw_key) > 1024:
            return False
        pepper = _rate_limit_pepper()
        bucket_hash = hmac.new(
            pepper, b"ness-burn-rate-limit-v1\0" + raw_key, hashlib.sha256
        ).hexdigest()
        timestamp = float(time.time() if now is None else now)
        if not (timestamp >= 0 and timestamp < 10**12):
            return False
        path = str(db_path or config.DB_PATH)
        conn = sqlite3.connect(path, timeout=5)
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT tokens,capacity,updated_at FROM burn_api_rate_buckets WHERE bucket_hash=?",
                (bucket_hash,),
            ).fetchone()
            bucket_time = timestamp
            if row is None:
                tokens = float(capacity)
            else:
                previous_tokens = max(0.0, float(row[0]))
                previous_update = float(row[2])
                # Clamp wall-clock rollback: it must never become a free refill.
                bucket_time = max(timestamp, previous_update)
                elapsed = max(0.0, min(bucket_time - previous_update, float(period)))
                tokens = min(float(capacity), previous_tokens + elapsed * capacity / period)
                # Lowering a configured limit takes effect immediately. Increasing
                # it does not grant a free burst; new capacity refills over time.
                if int(row[1]) > capacity:
                    tokens = min(tokens, float(capacity))
            allowed = tokens >= 1.0
            if allowed:
                tokens -= 1.0
            conn.execute(
                """INSERT INTO burn_api_rate_buckets
                       (bucket_hash,tokens,capacity,updated_at,touched_at)
                   VALUES(?,?,?,?,?)
                   ON CONFLICT(bucket_hash) DO UPDATE SET
                       tokens=excluded.tokens,capacity=excluded.capacity,
                       updated_at=excluded.updated_at,touched_at=excluded.touched_at""",
                (bucket_hash, tokens, capacity, bucket_time, bucket_time),
            )
            # Amortized bounded cleanup avoids an unbounded per-request delete.
            if secrets.randbelow(256) == 0:
                conn.execute(
                    """DELETE FROM burn_api_rate_buckets WHERE bucket_hash IN (
                           SELECT bucket_hash FROM burn_api_rate_buckets
                           WHERE touched_at < ? ORDER BY touched_at ASC LIMIT 256
                       )""",
                    (timestamp - 86_400,),
                )
            conn.commit()
            return allowed
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    except (OSError, sqlite3.Error, RuntimeError, TypeError, ValueError, OverflowError):
        return False


def _sandbox_pepper() -> bytes:
    value = str(getattr(config, "BURN_API_SANDBOX_PEPPER", "") or "").strip()
    raw = value.encode("utf-8")
    if len(raw) < 32:
        raise RuntimeError("BURN_API_SANDBOX_PEPPER must contain at least 32 bytes")
    paid_pepper = str(getattr(config, "BURN_API_KEY_PEPPER", "") or "").strip()
    webhook_key = str(getattr(config, "BURN_API_WEBHOOK_ENCRYPTION_KEY", "") or "").strip()
    if (paid_pepper and secrets.compare_digest(value, paid_pepper)) or (webhook_key and secrets.compare_digest(value.lower(), webhook_key.lower())):
        raise RuntimeError("BURN_API_SANDBOX_PEPPER must be independent from production API and webhook keys")
    return raw


def _webhook_encryption_key() -> bytes:
    value = str(getattr(config, "BURN_API_WEBHOOK_ENCRYPTION_KEY", "") or "").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{64}", value):
        raise RuntimeError("BURN_API_WEBHOOK_ENCRYPTION_KEY must be 64 hexadecimal characters")
    paid_pepper = str(getattr(config, "BURN_API_KEY_PEPPER", "") or "").strip()
    sandbox_pepper = str(getattr(config, "BURN_API_SANDBOX_PEPPER", "") or "").strip()
    if (paid_pepper and secrets.compare_digest(value.lower(), paid_pepper.lower())) or (sandbox_pepper and secrets.compare_digest(value.lower(), sandbox_pepper.lower())):
        raise RuntimeError("Webhook encryption key must be independent from API and sandbox peppers")
    return bytes.fromhex(value)


def _encrypt_webhook_secret(endpoint_id: str, license_id: str, secret: str) -> str:
    nonce = secrets.token_bytes(12)
    aad = ("ness-burn-webhook-v1\0" + endpoint_id + "\0" + license_id).encode("utf-8")
    ciphertext = AESGCM(_webhook_encryption_key()).encrypt(nonce, secret.encode("utf-8"), aad)
    return base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")


def _decrypt_webhook_secret(endpoint_id: str, license_id: str, value: str) -> str:
    raw = base64.urlsafe_b64decode(str(value).encode("ascii"))
    if len(raw) < 12 + 16:
        raise ValueError("invalid_webhook_secret_ciphertext")
    aad = ("ness-burn-webhook-v1\0" + endpoint_id + "\0" + license_id).encode("utf-8")
    clear = AESGCM(_webhook_encryption_key()).decrypt(raw[:12], raw[12:], aad)
    return clear.decode("utf-8")


def _resolve_public_host(host: str) -> list[str]:
    """Resolve an allowlisted webhook host and reject every non-public answer."""
    try:
        answers = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError("webhook_dns_resolution_failed") from exc
    addresses = sorted({item[4][0].split("%", 1)[0] for item in answers})
    if not addresses:
        raise ValueError("webhook_dns_resolution_empty")
    for value in addresses:
        ip = ipaddress.ip_address(value)
        if not ip.is_global or ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            raise ValueError("webhook_host_resolves_to_non_public_address")
    return addresses


def _validate_webhook_url(url: str) -> tuple[str, str, str]:
    raw = str(url or "").strip()
    if not raw or len(raw) > 2048 or "\\" in raw or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        raise ValueError("invalid_webhook_url")
    try:
        parsed = urlsplit(raw)
        port = parsed.port
        host = (parsed.hostname or "").lower().rstrip(".")
        host.encode("ascii")
    except (ValueError, UnicodeError) as exc:
        raise ValueError("invalid_webhook_url") from exc
    allowed = set(getattr(config, "BURN_API_WEBHOOK_ALLOWED_HOSTS", set()) or set())
    try:
        ipaddress.ip_address(host)
        is_ip_literal = True
    except ValueError:
        is_ip_literal = False
    request_path = parsed.path or "/"
    if (parsed.scheme.lower() != "https" or not host or is_ip_literal or parsed.username or parsed.password or
            port not in (None, 443) or parsed.fragment or parsed.query or
            host not in allowed or not request_path.startswith("/") or
            any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in request_path)):
        raise ValueError("webhook_url_not_allowed")
    addresses = _resolve_public_host(host)
    path = request_path
    return host, path, addresses[0]


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Connect to a prevalidated IP while preserving TLS SNI/certificate checks."""
    def __init__(self, host: str, pinned_ip: str, timeout: float):
        super().__init__(host, port=443, timeout=timeout, context=ssl.create_default_context())
        self._pinned_ip = pinned_ip

    def connect(self):
        raw = socket.create_connection((self._pinned_ip, 443), self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def _record_key_usage(db, auth: dict, now: datetime, *, requests: int = 1, drops: int = 0, byte_count: int = 0, operation: str = "api.request", period_start: str | None = None) -> None:
    day = now.astimezone(timezone.utc).date().isoformat()
    if not period_start:
        license_row = db.execute("SELECT * FROM burn_api_licenses WHERE license_id=?", (auth["license_id"],)).fetchone()
        period_start = _period_start(license_row, now)
    db.execute(
        """INSERT INTO burn_api_key_usage_period(license_id,key_id,period_start,requests,drops_created,bytes_uploaded,updated_at)
           VALUES(?,?,?,?,?,?,?) ON CONFLICT(key_id,period_start) DO UPDATE SET
           requests=requests+excluded.requests,drops_created=drops_created+excluded.drops_created,
           bytes_uploaded=bytes_uploaded+excluded.bytes_uploaded,updated_at=excluded.updated_at""",
        (auth["license_id"], auth["key_id"], period_start, requests, drops, byte_count, _iso(now)),
    )
    db.execute(
        """INSERT INTO burn_api_key_usage_daily(license_id,key_id,day_utc,requests,drops_created,bytes_uploaded,updated_at)
           VALUES(?,?,?,?,?,?,?) ON CONFLICT(key_id,day_utc) DO UPDATE SET
           requests=requests+excluded.requests,drops_created=drops_created+excluded.drops_created,
           bytes_uploaded=bytes_uploaded+excluded.bytes_uploaded,updated_at=excluded.updated_at""",
        (auth["license_id"], auth["key_id"], day, requests, drops, byte_count, _iso(now)),
    )
    db.execute(
        """INSERT INTO burn_api_key_usage_operations(license_id,key_id,day_utc,operation,requests)
           VALUES(?,?,?,?,?) ON CONFLICT(key_id,day_utc,operation) DO UPDATE SET requests=requests+excluded.requests""",
        (auth["license_id"], auth["key_id"], day, str(operation)[:48], requests),
    )


def _queue_webhook_event(db, license_id: str, event_type: str, data: dict) -> int:
    if event_type not in WEBHOOK_EVENTS:
        return 0
    now = _now()
    endpoints = db.execute(
        "SELECT endpoint_id FROM burn_api_webhooks WHERE license_id=? AND enabled=1",
        (license_id,),
    ).fetchall()
    queued = 0
    for endpoint in endpoints:
        endpoint_id = str(endpoint["endpoint_id"])
        row = db.execute("SELECT events_json FROM burn_api_webhooks WHERE endpoint_id=?", (endpoint_id,)).fetchone()
        try:
            events = json.loads(row["events_json"] or "[]") if row else []
        except Exception:
            events = []
        if event_type not in events and "*" not in events:
            continue
        delivery_id = secrets.token_urlsafe(24)
        payload = {"id": delivery_id, "type": event_type, "created_at": _iso(now), "data": data}
        db.execute(
            """INSERT INTO burn_api_webhook_outbox
               (delivery_id,endpoint_id,license_id,event_type,payload_json,created_at,next_attempt_at)
               VALUES(?,?,?,?,?,?,?)""",
            (delivery_id, endpoint_id, license_id, event_type,
             json.dumps(payload, sort_keys=True, separators=(",", ":")), _iso(now), _iso(now)),
        )
        queued += 1
    return queued



def _charge_sandbox(db, key_id: str, *, drops: int = 0) -> tuple[bool, dict]:
    now = _now()
    day = now.date().isoformat()
    try:
        db.execute("BEGIN IMMEDIATE")
        key = db.execute("SELECT * FROM burn_api_sandbox_keys WHERE key_id=?", (key_id,)).fetchone()
        if not key or key["revoked_at"] or (_parse_dt(key["expires_at"]) or now) <= now:
            db.rollback()
            return False, {"error": "invalid_or_expired_sandbox_key"}
        db.execute("INSERT OR IGNORE INTO burn_api_sandbox_usage_daily(key_id,day_utc,updated_at) VALUES(?,?,?)", (key_id, day, _iso(now)))
        usage = db.execute("SELECT * FROM burn_api_sandbox_usage_daily WHERE key_id=? AND day_utc=?", (key_id, day)).fetchone()
        if int(usage["drops_created"]) + drops > int(config.BURN_API_SANDBOX_DROPS_PER_DAY):
            db.rollback()
            return False, {"error": "sandbox_drop_quota_exceeded", "drops_created": int(usage["drops_created"]), "drops_limit": int(config.BURN_API_SANDBOX_DROPS_PER_DAY)}
        db.execute("UPDATE burn_api_sandbox_usage_daily SET requests=requests+1,drops_created=drops_created+?,updated_at=? WHERE key_id=? AND day_utc=?", (drops, _iso(now), key_id, day))
        db.execute("UPDATE burn_api_sandbox_keys SET requests=requests+1,drops_created=drops_created+?,last_used_at=? WHERE key_id=?", (drops, _iso(now), key_id))
        db.commit()
        fresh = db.execute("SELECT * FROM burn_api_sandbox_usage_daily WHERE key_id=? AND day_utc=?", (key_id, day)).fetchone()
        return True, {"requests": int(fresh["requests"]), "drops_created": int(fresh["drops_created"]), "day": day}
    except Exception:
        db.rollback()
        raise


def _revoke_sandbox_session(db, key_id: str) -> bool:
    """Revoke one isolated sandbox credential and invalidate its synthetic drops.

    The operation is idempotent and transactionally fenced from concurrent sandbox
    writes. It never touches paid licenses, production drops or Burn storage.
    """
    try:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT key_id FROM burn_api_sandbox_keys WHERE key_id=?", (key_id,)).fetchone()
        if not row:
            db.rollback()
            return False
        now = _iso(_now())
        changed = db.execute(
            "UPDATE burn_api_sandbox_keys SET revoked_at=COALESCE(revoked_at,?) WHERE key_id=? AND revoked_at IS NULL",
            (now, key_id),
        )
        db.execute(
            "UPDATE burn_api_sandbox_drops SET status='deleted' WHERE key_id=? AND status='active'",
            (key_id,),
        )
        db.commit()
        return bool(changed.rowcount)
    except Exception:
        db.rollback()
        raise


def _sandbox_key_digest(token: str) -> str:
    return hmac.new(_sandbox_pepper(), ("sandbox-api-key\0" + token).encode("utf-8"), hashlib.sha256).hexdigest()


def _period_start(license_row, now: datetime) -> str:
    anchor = _parse_dt(license_row["billing_anchor_at"] or license_row["activated_at"])
    if anchor is None or anchor > now:
        anchor = now
    cycles = max(0, int((now - anchor).total_seconds() // _PERIOD_SECONDS))
    return _iso(anchor + timedelta(seconds=cycles * _PERIOD_SECONDS))


def _usage_row(db, license_row, now: datetime | None = None):
    now = now or _now()
    period = _period_start(license_row, now)
    db.execute(
        "INSERT OR IGNORE INTO burn_api_usage(license_id,period_start,updated_at) VALUES(?,?,?)",
        (license_row["license_id"], period, _iso(now)),
    )
    return db.execute(
        "SELECT * FROM burn_api_usage WHERE license_id=? AND period_start=?",
        (license_row["license_id"], period),
    ).fetchone()


def _request_upload_limit_mb() -> int:
    try:
        configured = int(os.environ.get("MAX_CONTENT_LENGTH_MB", "2048"))
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(64, configured)


def _api_readiness_settings() -> dict[str, str]:
    """Build the normalized runtime view consumed by the shared readiness gate."""
    values = dict(os.environ)
    values.update({
        "BURN_API_ENABLED": "1" if bool(config.BURN_API_ENABLED) else "0",
        "BURN_API_MONTH_PRICE_USDT": str(config.BURN_API_MONTH_PRICE_USDT),
        "BURN_API_MONTH_DAYS": str(config.BURN_API_MONTH_DAYS),
        "BURN_API_KEY_PEPPER": str(config.BURN_API_KEY_PEPPER or ""),
        "BURN_API_RATE_LIMIT_PEPPER": str(config.BURN_API_RATE_LIMIT_PEPPER or ""),
        "BURN_API_SANDBOX_PEPPER": str(getattr(config, "BURN_API_SANDBOX_PEPPER", "") or ""),
        "BURN_API_WEBHOOK_ENCRYPTION_KEY": str(config.BURN_API_WEBHOOK_ENCRYPTION_KEY or ""),
        "BURN_API_MAX_DROP_MB": str(config.BURN_API_MAX_DROP_MB),
        "BURN_API_MONTHLY_BYTES_MB": str(config.BURN_API_MONTHLY_BYTES_MB),
        "NCH_XPUB_ENABLED": "1" if bool(config.NCH_XPUB_ENABLED) else "0",
        "NCH_ACCOUNT_XPUB": str(config.NCH_ACCOUNT_XPUB or ""),
        "NCH_XPUB_WALLET_ID": str(config.NCH_XPUB_WALLET_ID or ""),
        "NCH_PAYMENT_ADDRESS": str(config.NCH_PAYMENT_ADDRESS or ""),
        "NESS_EXPLORER_URLS": ",".join(config.NESS_EXPLORER_URLS),
    })
    return values


def _api_sale_blockers() -> list[str]:
    """Use the shared fail-closed contract for UI, API and local audits."""
    from burn_api_readiness import evaluate_burn_api_readiness

    result = evaluate_burn_api_readiness(
        _api_readiness_settings(),
        month_plan_max_size_mb=int(config.BURN_TIERS["month"]["max_size_mb"]),
    )
    return list(result["blockers"])


def _api_ready_for_sale() -> bool:
    return not _api_sale_blockers()


def _limits() -> dict[str, int]:
    return {
        "requests_per_minute": max(1, int(config.BURN_API_REQUESTS_PER_MINUTE)),
        "requests_per_month": max(1, int(config.BURN_API_MONTHLY_REQUESTS)),
        "drops_per_month": max(1, int(config.BURN_API_MONTHLY_DROPS)),
        "bytes_per_month": max(1, int(config.BURN_API_MONTHLY_BYTES_MB)) * 1024 * 1024,
        "max_keys": max(1, int(config.BURN_API_MAX_KEYS)),
        "max_files_per_drop": max(1, int(config.BURN_API_MAX_FILES_PER_DROP)),
        "max_drop_bytes": max(1, int(config.BURN_API_MAX_DROP_MB)) * 1024 * 1024,
    }


def _license_payload(license_row, usage_row=None) -> dict:
    limits = _limits()
    usage = usage_row or {}
    return {
        "license_id": license_row["license_id"],
        "plan": "month",
        "status": license_row["status"],
        "activated_at": license_row["activated_at"],
        "expires_at": license_row["expires_at"],
        "usage": {
            "period_start": usage["period_start"] if usage else None,
            "requests": int(usage["requests"] or 0) if usage else 0,
            "requests_limit": limits["requests_per_month"],
            "drops_created": int(usage["drops_created"] or 0) if usage else 0,
            "drops_limit": limits["drops_per_month"],
            "bytes_uploaded": int(usage["bytes_uploaded"] or 0) if usage else 0,
            "bytes_limit": limits["bytes_per_month"],
        },
    }


def _create_key_values(label: str, scopes: list[str]) -> tuple[str, str, str, str]:
    key_id = secrets.token_urlsafe(9)
    secret = secrets.token_urlsafe(32)
    token = f"nburn_live_{key_id}.{secret}"
    return key_id, token, _digest("api-key", token), json.dumps(scopes, separators=(",", ":"))


def _insert_key(db, license_id: str, label: str, scopes: list[str], now: datetime) -> dict:
    key_id, token, key_hash, scopes_json = _create_key_values(label, scopes)
    db.execute(
        "INSERT INTO burn_api_keys(key_id,license_id,key_hash,label,scopes_json,created_at) VALUES(?,?,?,?,?,?)",
        (key_id, license_id, key_hash, label, scopes_json, _iso(now)),
    )
    return {"key_id": key_id, "api_key": token, "label": label, "scopes": scopes}


def _license_secret_ok(db, license_id: str, secret: str):
    if not LICENSE_ID_RE.fullmatch(str(license_id or "")) or not _valid_license_secret(secret):
        return None
    row = db.execute("SELECT * FROM burn_api_licenses WHERE license_id=?", (license_id,)).fetchone()
    if not row or row["status"] == "revoked":
        return None
    return row if _secret_matches("license", secret, row["secret_hash"]) else None


def _management_license_auth(db, license_id: str, secret: str):
    """Authenticate recovery operations even after revocation so owners can disable endpoints.

    A revoked license can only use non-activating management actions. Every
    create/rotate/test action independently requires _license_active().
    """
    if not LICENSE_ID_RE.fullmatch(str(license_id or "")) or not _valid_license_secret(secret):
        return None
    row = db.execute("SELECT * FROM burn_api_licenses WHERE license_id=?", (license_id,)).fetchone()
    if not row or not _secret_matches("license", secret, row["secret_hash"]):
        return None
    return row


def _license_active(row, now: datetime | None = None) -> bool:
    now = now or _now()
    if not row:
        return False
    expiry = _parse_dt(row["expires_at"])
    return bool(row["status"] == "active" and expiry and expiry > now)


def _burn_api_paid_settlement_consistent(db, payment, intent, tx_hash: str) -> bool:
    """Verify BURN API paid replay against its exact address receipt and TXID claim."""
    try:
        txid = str(tx_hash or "").strip().lower()
        expected = _strict_positive_nch_amount(intent["amount_nch"])
        payment_amount = _strict_positive_nch_amount(payment["amount_nch"])
        address = str(intent["pay_address"] or "")
        intent_id = str(intent["intent_id"] or "")
        if (not re.fullmatch(r"[0-9a-f]{64}", txid) or not intent_id or not address
                or expected is None or payment_amount != expected
                or str(payment["status"] or "") != "paid"
                or str(payment["tx_hash"] or "").lower() != txid
                or str(intent["status"] or "") != "paid"
                or str(intent["tx_hash"] or "").lower() != txid
                or str(intent["product"] or "").lower() != API_PRODUCT
                or str(intent["plan"] or "") != API_PLAN):
            return False
        receipts = db.execute(
            "SELECT * FROM payment_address_credits WHERE tx_hash=? OR intent_id=?",
            (txid, intent_id),
        ).fetchall()
        if len(receipts) != 1:
            return False
        receipt = receipts[0]
        if not (
            str(receipt["tx_hash"] or "").lower() == txid
            and str(receipt["intent_id"] or "") == intent_id
            and str(receipt["product"] or "").lower() == API_PRODUCT
            and str(receipt["plan"] or "") == API_PLAN
            and str(receipt["pay_address"] or "") == address
            and str(receipt["address_source"] or "").lower() == str(intent["address_source"] or "").lower()
            and str(receipt["wallet_id"] or "") == str(intent["wallet_id"] or "")
            and receipt["derivation_branch"] == intent["derivation_branch"]
            and receipt["derivation_index"] == intent["derivation_index"]
            and int(receipt["expected_amount_nch"]) == expected
            and int(receipt["received_amount_nch"]) >= expected
            and str(receipt["asset_code"] or "") == "FIBER_COIN_HOURS"
            and str(receipt["chain_genesis_hash"] or "") == str(intent["chain_genesis_hash"] or "")
            and int(receipt["block_seq"]) > 0
            and bool(re.fullmatch(r"[0-9a-f]{64}", str(receipt["block_hash"] or "").lower()))
            and int(receipt["confirmations"]) >= 1
            and int(receipt["block_timestamp"]) > 0
        ):
            return False
        outputs = json.loads(receipt["outputs_json"] or "[]")
        received = int(receipt["received_amount_nch"])
        if (not isinstance(outputs, list) or not outputs
                or any(not isinstance(item, dict) or item.get("dst") != address
                       or isinstance(item.get("amount_atomic"), bool)
                       or not isinstance(item.get("amount_atomic"), int)
                       or item["amount_atomic"] <= 0 for item in outputs)
                or sum(item["amount_atomic"] for item in outputs) != received):
            return False
        used = db.execute(
            "SELECT product,intent_id,state FROM used_transactions WHERE tx_hash=?", (txid,)
        ).fetchone()
        if (not used or str(used["product"] or "").lower() != API_PRODUCT
                or str(used["intent_id"] or "") != intent_id
                or str(used["state"] or "consumed") != "consumed"):
            return False
        return True
    except (sqlite3.Error, KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError):
        return False


def _strict_positive_nch_amount(value: Any) -> int | None:
    """Accept only exact positive integer NCH amounts; never truncate fractions."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        amount = Decimal(str(value).strip())
        if (not amount.is_finite() or amount < 1 or
                amount != amount.to_integral_value() or amount > 9_223_372_036_854_775_807):
            return None
        return int(amount)
    except (InvalidOperation, ValueError, TypeError, OverflowError):
        return None


def _commit_api_payment_activation(
    db, *, license_id: str, license_secret: str, intent_id: str, tx_hash: str,
    verified_intent, chain: dict, subscription_days: int, claim_transaction,
    record_address_credit=None, payment_intent_policy=None, snapshot_unchanged=None,
) -> tuple[dict | None, tuple[str, int] | None]:
    """Commit a verified NCH payment and its entitlement as one SQLite transaction.

    Chain I/O must happen before this function. Every value that influenced that
    external verification is compared with the locked database snapshot before
    claiming the TXID. The global transaction claim, payment states, license
    extension, default key and webhook outbox events commit or roll back together.
    """
    db.execute("BEGIN IMMEDIATE")

    def reject(code: str, status: int = 409):
        db.rollback()
        return None, (code, status)

    try:
        current_payment = db.execute(
            "SELECT * FROM burn_api_payments WHERE intent_id=? AND license_id=?",
            (intent_id, license_id),
        ).fetchone()
        current_intent = load_payment_intent_for_verification(db, intent_id=intent_id, product=API_PRODUCT)
        current_account = db.execute(
            "SELECT * FROM burn_api_licenses WHERE license_id=?", (license_id,),
        ).fetchone()

        if (not current_payment or current_payment["status"] != "pending" or
                not current_intent or current_intent["status"] not in ("pending", "expired") or
                not current_account or current_account["status"] == "revoked" or
                (current_intent["plan"] or "") != API_PLAN or
                not _secret_matches("license", license_secret, current_account["secret_hash"])):
            return reject("payment_state_changed")
        if snapshot_unchanged and not snapshot_unchanged(current_intent, verified_intent):
            return reject("payment_intent_changed")
        if payment_intent_policy:
            allowed, _late_xpub = payment_intent_policy(db, current_intent, product=API_PRODUCT)
            if not allowed:
                return reject("payment_intent_not_recoverable", 410)
        elif not payment_intent_can_be_verified(current_intent):
            return reject("payment_intent_not_recoverable", 410)

        # The explorer result is valid only for the exact immutable payment
        # parameters fetched before network I/O. Never activate against a
        # payment address/amount/expiry that changed while verification ran.
        snapshot_fields = ("amount_nch", "pay_address", "created_at", "expires_at", "plan")
        if any(str(current_intent[field]) != str(verified_intent[field]) for field in snapshot_fields):
            return reject("payment_intent_changed")
        payment_amount = _strict_positive_nch_amount(current_payment["amount_nch"])
        intent_amount = _strict_positive_nch_amount(current_intent["amount_nch"])
        expected_amount = _strict_positive_nch_amount(verified_intent["amount_nch"])
        if (payment_amount is None or intent_amount is None or expected_amount is None or
                payment_amount != intent_amount or intent_amount != expected_amount):
            return reject("payment_amount_mismatch")

        now = _now()
        actual_nch = int(chain.get("hours_received") or 0)
        if actual_nch < intent_amount:
            return reject("payment_amount_mismatch", 402)
        if not claim_transaction(
            db, tx_hash, API_PRODUCT, amount_nch=actual_nch, intent_id=intent_id,
            block_seq=chain.get("block_seq"), block_hash=chain.get("block_hash"),
            confirmations=chain.get("confirmations"),
        ):
            return reject("transaction_already_used")
        if record_address_credit:
            record_address_credit(
                db, intent=current_intent, tx_hash=tx_hash, chain=chain,
                product=API_PRODUCT, plan=API_PLAN, fulfillment_reference=license_id,
            )

        base = _parse_dt(current_account["expires_at"])
        if base is None or base <= now:
            base = now
            anchor = now
        else:
            anchor = (_parse_dt(current_account["billing_anchor_at"]) or
                      _parse_dt(current_account["activated_at"]) or now)
        new_expiry = base + timedelta(days=int(subscription_days))
        license_update = db.execute(
            """UPDATE burn_api_licenses SET status='active',activated_at=COALESCE(activated_at,?),
               billing_anchor_at=?,expires_at=?,last_payment_at=?,pending_secret_ciphertext=NULL
               WHERE license_id=? AND status<>'revoked'""",
            (_iso(now), _iso(anchor), _iso(new_expiry), _iso(now), license_id),
        )
        if license_update.rowcount != 1:
            return reject("license_state_changed")

        payment_update = db.execute(
            "UPDATE burn_api_payments SET status='paid',tx_hash=?,paid_at=? WHERE intent_id=? AND license_id=? AND status='pending'",
            (tx_hash, _iso(now), intent_id, license_id),
        )
        intent_update = db.execute(
            "UPDATE payment_intents SET status='paid',tx_hash=?,verified_at=? WHERE intent_id=? AND status IN ('pending','expired') AND product=?",
            (tx_hash, _iso(now), intent_id, API_PRODUCT),
        )
        if payment_update.rowcount != 1 or intent_update.rowcount != 1:
            return reject("payment_state_changed")

        active_key_count = int(db.execute(
            "SELECT COUNT(*) FROM burn_api_keys WHERE license_id=? AND revoked_at IS NULL",
            (license_id,),
        ).fetchone()[0])
        key = (_insert_key(db, license_id, "default", sorted(API_KEY_SCOPES), now)
               if active_key_count == 0 else None)
        _queue_webhook_event(db, license_id, "license.renewed", {
            "expires_at": _iso(new_expiry), "paid_at": _iso(now), "amount_nch": actual_nch,
        })
        if key:
            _queue_webhook_event(db, license_id, "key.created", {
                "key_id": key["key_id"], "label": "default", "scopes": sorted(API_KEY_SCOPES),
            })
        db.commit()
        return {"expires_at": _iso(new_expiry), "amount_nch": actual_nch,
                "keys_preserved": key is None, **(key or {})}, None
    except Exception:
        db.rollback()
        raise


def _authenticate(request, db, deps):
    if not config.BURN_API_ENABLED:
        return None, ("api_disabled", 503)
    # Charge anonymous source/service buckets before parsing or querying a
    # presented credential. Invalid bearer guesses must not bypass throttling.
    rate_ok = deps["_rate_ok"]
    rate_key = deps["_rate_key"]
    global_limiter = deps.get("_rate_global")
    if global_limiter and not global_limiter("burn_public_api", limit=600, window=60):
        return None, ("service_busy", 503)
    if not rate_ok(rate_key("burn_public_api_ip"), limit=180, window=60):
        return None, ("rate_limited", 429)
    authorization = str(request.headers.get("Authorization") or "")
    if not authorization.startswith("Bearer "):
        return None, ("missing_api_key", 401)
    token = authorization[7:].strip()
    match = API_KEY_RE.fullmatch(token)
    if not match:
        return None, ("invalid_api_key", 401)
    key_id = match.group(1)
    try:
        key_hash = _digest("api-key", token)
    except RuntimeError:
        return None, ("api_not_configured", 503)
    row = db.execute(
        """SELECT k.key_id,k.key_hash,k.license_id,k.scopes_json,k.revoked_at,
                  l.status AS license_status,l.expires_at,l.activated_at,l.billing_anchor_at
             FROM burn_api_keys k JOIN burn_api_licenses l ON l.license_id=k.license_id
            WHERE k.key_id=?""",
        (key_id,),
    ).fetchone()
    if not row or row["revoked_at"] or not secrets.compare_digest(key_hash, str(row["key_hash"])):
        return None, ("invalid_api_key", 401)
    if not _license_active({"status": row["license_status"], "expires_at": row["expires_at"]}):
        return None, ("api_subscription_inactive", 402)
    try:
        scopes = json.loads(row["scopes_json"] or "[]")
    except Exception:
        return None, ("invalid_api_key_scopes", 401)
    if not isinstance(scopes, list) or any(not isinstance(scope, str) or scope not in API_KEY_SCOPES for scope in scopes):
        return None, ("invalid_api_key_scopes", 401)
    # This bucket is keyed by the API key itself, not key+IP: rotating source
    # IPs must not multiply a single key's configured request budget.
    if not rate_ok("burn_public_api_key:" + key_id, limit=_limits()["requests_per_minute"], window=60):
        return None, ("rate_limited", 429)
    return {"key_id": key_id, "license_id": row["license_id"], "scopes": set(scopes)}, None


def _charge_usage(db, auth: dict, *, requests: int = 1, drops: int = 0, byte_count: int = 0, operation: str = "api.request") -> tuple[bool, dict | None]:
    now = _now()
    limits = _limits()
    try:
        db.execute("BEGIN IMMEDIATE")
        license_row = db.execute("SELECT * FROM burn_api_licenses WHERE license_id=?", (auth["license_id"],)).fetchone()
        key_row = db.execute(
            "SELECT revoked_at FROM burn_api_keys WHERE key_id=? AND license_id=?",
            (auth["key_id"], auth["license_id"]),
        ).fetchone()
        if not _license_active(license_row, now) or not key_row or key_row["revoked_at"]:
            db.rollback()
            return False, None
        usage = _usage_row(db, license_row, now)
        req_after = int(usage["requests"]) + requests
        drops_after = int(usage["drops_created"]) + drops
        bytes_after = int(usage["bytes_uploaded"]) + byte_count
        if (req_after > limits["requests_per_month"] or
                drops_after > limits["drops_per_month"] or
                bytes_after > limits["bytes_per_month"]):
            db.rollback()
            return False, {"requests": int(usage["requests"]), "drops_created": int(usage["drops_created"]), "bytes_uploaded": int(usage["bytes_uploaded"])}
        db.execute(
            "UPDATE burn_api_usage SET requests=?,drops_created=?,bytes_uploaded=?,updated_at=? WHERE license_id=? AND period_start=?",
            (req_after, drops_after, bytes_after, _iso(now), auth["license_id"], usage["period_start"]),
        )
        db.execute("UPDATE burn_api_keys SET last_used_at=? WHERE key_id=?", (_iso(now), auth["key_id"]))
        _record_key_usage(db, auth, now, requests=requests, drops=drops, byte_count=byte_count, operation=operation, period_start=usage["period_start"])
        db.commit()
        return True, {"requests": req_after, "drops_created": drops_after, "bytes_uploaded": bytes_after, "period_start": usage["period_start"]}
    except Exception:
        db.rollback()
        raise


def _require_scope(auth: dict, scope: str):
    return scope in auth["scopes"]


def _upload_fingerprint(files: list[dict], enc_meta: str, *, allow_view: bool, allow_download: bool, burn_after: bool) -> str:
    """Bind one idempotency key to exact ciphertext, metadata and drop policy."""
    payload = {
        "v": 1,
        "files": files,
        "enc_meta": json.loads(enc_meta),
        "allow_view": bool(allow_view),
        "allow_download": bool(allow_download),
        "burn_after": bool(burn_after),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _fsync_directory(path: Path) -> None:
    """Persist directory entry changes where the platform supports it."""
    if os.name == "nt":
        return
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    fd = os.open(str(path), flags)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _read_files_from_request(fr, staging_dir: Path, tier: dict, max_files: int) -> tuple[list[dict], int]:
    uploaded = fr.files.getlist("files") or []
    if not uploaded and fr.files.get("file"):
        uploaded = [fr.files.get("file")]
    if not uploaded:
        raise ValueError("no_files")
    if len(uploaded) > max_files:
        raise ValueError("too_many_files")
    max_bytes = int(tier["max_size_mb"]) * 1024 * 1024
    total = 0
    files: list[dict] = []
    used_names: set[str] = set()
    for item in uploaded:
        filename = _deps_sanitize(item.filename or "file.bin")
        stem, ext = os.path.splitext(filename)
        candidate = filename
        suffix = 1
        while candidate.lower() in used_names:
            candidate = f"{stem}_{suffix}{ext}"
            suffix += 1
        used_names.add(candidate.lower())
        path = staging_dir / candidate
        size = 0
        digest = hashlib.sha256()
        try:
            with path.open("xb") as target:
                while True:
                    chunk = item.stream.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    total += len(chunk)
                    if size > max_bytes or total > max_bytes:
                        raise ValueError("drop_size_exceeded")
                    digest.update(chunk)
                    target.write(chunk)
                target.flush()
                os.fsync(target.fileno())
        except Exception:
            raise
        if size < 29:
            raise ValueError("ciphertext_too_small")
        files.append({
            "filename": candidate,
            "size": size,
            "content_type": str(item.mimetype or "application/octet-stream")[:120],
            "sha256": digest.hexdigest(),
        })
    return files, total


def _deps_sanitize(filename: str) -> str:
    helper = _ACTIVE_DEPS.get("_sanitize_filename")
    return helper(filename) if callable(helper) else re.sub(r"[^A-Za-z0-9_.() -]", "_", os.path.basename(filename))[:180] or "file.bin"


_ACTIVE_DEPS: dict = {}


def public_catalog() -> dict:
    """Public developer catalogue with NCH-only pricing and exact safe blockers.

    A valid price quote remains visible even while sales are closed by missing
    operator secrets or payment configuration. Price discovery and purchase
    authorization are deliberately separate contracts.
    """
    blockers = _api_sale_blockers()
    quote = {"status": "unavailable"}
    try:
        from catalog_pricing import quote_catalog_prices
        quote = quote_catalog_prices("burn_api").get("quotes", {}).get("month", {})
    except Exception:
        quote = {"status": "unavailable"}
    amount_nch = quote.get("amount_nch") if quote.get("status") == "quoted" else None
    if config.BURN_API_ENABLED and not amount_nch and "nch_price_unavailable" not in blockers:
        # Price discovery is independent of sale-readiness. Report both the
        # static operator blockers and the absence of a valid live NCH quote.
        blockers.append("nch_price_unavailable")
    return {
        "enabled": bool(config.BURN_API_ENABLED),
        "available": bool(not blockers and amount_nch),
        "availability_reasons": blockers,
        "plan": API_PLAN,
        "label": "Developer API Month",
        "price_nch": amount_nch,
        "price_status": quote.get("status", "unavailable"),
        "settlement_asset": "NCH",
        "duration_days": int(config.BURN_API_MONTH_DAYS),
        "limits": _limits(),
        "drop_plan": "month",
        "drop_ttl_minutes": int(config.BURN_TIERS["month"]["ttl_minutes"]),
        "drop_max_size_mb": min(int(config.BURN_TIERS["month"]["max_size_mb"]), int(config.BURN_API_MAX_DROP_MB)),
        "drop_max_downloads": int(config.BURN_TIERS["month"]["max_downloads"]),
        "docs_path": "/api/v1/burn/openapi.json",
        "sandbox_enabled": bool(getattr(config, "BURN_API_SANDBOX_ENABLED", False)),
        "webhooks_enabled": bool(getattr(config, "BURN_API_WEBHOOKS_ENABLED", False)),
    }


def register(app, deps: dict) -> None:
    global _ACTIVE_DEPS
    _ACTIVE_DEPS = deps
    _init_schema()
    get_db = deps["get_db"]
    jsonify = deps["jsonify"]
    request = deps["request"]
    HAS_FLASK = deps["HAS_FLASK"]
    # Burn API traffic must be governed by a shared limiter, not per-process
    # counters. The app-level limiter remains available to unrelated routes.
    def rate_ok(key, limit=10, window=60):
        return _persistent_rate_ok(key, limit, window)

    rate_key = deps["_rate_key"]

    def global_limiter(key, limit=100, window=60):
        return _persistent_rate_ok("global:" + str(key), limit, window)
    deps = dict(deps)
    deps["_rate_ok"] = rate_ok
    deps["_rate_global"] = global_limiter
    persist_intent = deps["persist_payment_intent"]
    client_device_id = deps.get("_client_device_id")
    verify_nch = deps["verify_nch_payment_on_chain"]
    ExplorerUnavailable = deps["ExplorerUnavailable"]
    PaymentVerificationError = deps["PaymentVerificationError"]
    normalize_txid = deps["_normalize_txid"]
    plausible_txid = deps["_is_plausible_txid"]
    explorer_payload = deps["_explorer_unavailable_payload"]
    tx_already_used = deps["_tx_already_used"]
    claim_tx = deps["_claim_tx"]
    intent_policy = deps.get("_payment_intent_verification_policy")
    record_address_credit = deps.get("_record_payment_address_credit")
    persist_address_credit = deps.get("_persist_verified_payment_address_credit")
    snapshot_unchanged = deps.get("_payment_intent_snapshot_unchanged")

    def get_secret(body, key):
        try:
            return str(body.get(key) or "").strip()
        except Exception:
            return ""

    def management_auth(db, body):
        license_id = get_secret(body, "license_id")
        license_secret = get_secret(body, "license_secret")
        try:
            return _management_license_auth(db, license_id, license_secret)
        except RuntimeError:
            return None

    def create_management_key(db, license_row, label, scopes):
        now = _now()
        if not _license_active(license_row, now):
            return None, "subscription_inactive"
        label = str(label or "default").strip()
        if not KEY_LABEL_RE.fullmatch(label):
            return None, "invalid_key_label"
        if not isinstance(scopes, list) or not scopes or len(scopes) > len(API_KEY_SCOPES):
            return None, "invalid_scopes"
        scopes = sorted(set(str(s) for s in scopes))
        if not set(scopes).issubset(API_KEY_SCOPES):
            return None, "invalid_scopes"
        try:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT * FROM burn_api_licenses WHERE license_id=?", (license_row["license_id"],)).fetchone()
            if not _license_active(current, now):
                db.rollback()
                return None, "subscription_inactive"
            active_count = int(db.execute(
                "SELECT COUNT(*) FROM burn_api_keys WHERE license_id=? AND revoked_at IS NULL",
                (license_row["license_id"],),
            ).fetchone()[0])
            if active_count >= _limits()["max_keys"]:
                db.rollback()
                return None, "key_limit_reached"
            result = _insert_key(db, license_row["license_id"], label, scopes, now)
            _queue_webhook_event(db, license_row["license_id"], "key.created", {"key_id": result["key_id"], "label": label, "scopes": scopes})
            db.commit()
            return result, None
        except Exception:
            db.rollback()
            raise

    @app.route("/api/burn/api/intent", methods=["POST"])
    def api_burn_api_intent():
        if not config.BURN_API_ENABLED:
            return _json_response(jsonify, {"success": False, "error": "api_disabled"}, 503, no_store=True)
        readiness_blockers = _api_sale_blockers()
        if readiness_blockers:
            return _json_response(jsonify, {
                "success": False,
                "error": "api_sale_not_ready",
                "availability_reasons": readiness_blockers,
                "message": "Developer API purchasing is paused because one or more operator prerequisites are incomplete. Review the readiness requirements shown in the Burn Developer Platform.",
            }, 503, no_store=True)
        try:
            _pepper()
            _rate_limit_pepper()
        except RuntimeError:
            # Defensive invariant: runtime operations must still fail closed if
            # a process-level configuration changes after catalog evaluation.
            return _json_response(jsonify, {"success": False, "error": "api_not_configured"}, 503, no_store=True)
        body = _body(request)
        license_id = get_secret(body, "license_id")
        license_secret = get_secret(body, "license_secret")
        checkout_key = get_secret(body, "checkout_key")
        if not checkout_key or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", checkout_key):
            return _json_response(jsonify, {"success": False, "error": "invalid_checkout_key"}, 400)
        device_id = str(client_device_id() if callable(client_device_id) else "anon").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", device_id):
            return _json_response(jsonify, {"success": False, "error": "device_identity_required_for_checkout_recovery"}, 403)
        if global_limiter and not global_limiter("burn_api_intent", limit=60, window=300):
            return _json_response(jsonify, {"success": False, "error": "service_busy"}, 503)
        if not rate_ok(rate_key("burn_api_intent"), limit=5, window=300):
            return _json_response(jsonify, {"success": False, "error": "rate_limited"}, 429)
        db = get_db()
        is_new = not license_id and not license_secret
        if bool(license_id) != bool(license_secret):
            return _json_response(jsonify, {"success": False, "error": "invalid_license_credentials"}, 400)
        if is_new:
            checkout_owner = f"burn_api:{device_id}"
            proposed_license_id = secrets.token_urlsafe(18)
            proposed_license_secret = secrets.token_urlsafe(32)
            proposed_secret_hash = _digest("license", proposed_license_secret)
            proposed_secret_ciphertext = _seal_pending_license_secret(proposed_license_secret)
        else:
            account = _license_secret_ok(db, license_id, license_secret)
            if not account:
                return _json_response(jsonify, {"success": False, "error": "invalid_license_credentials"}, 403)
            if account["status"] == "revoked":
                return _json_response(jsonify, {"success": False, "error": "license_revoked"}, 403)
            checkout_owner = f"burn_api:{device_id}:{license_id}"
            proposed_license_id = license_id
            proposed_license_secret = None
            proposed_secret_hash = None
            proposed_secret_ciphertext = None

        now = _now()
        try:
            # Recover an existing immutable checkout before reading the live market.
            # This guarantees that a market outage cannot strand an already-issued address.
            created = find_payment_checkout(
                db, product=API_PRODUCT, plan=API_PLAN,
                checkout_key=checkout_key, checkout_owner=checkout_owner,
            )
            if created is not None:
                payment = db.execute(
                    "SELECT * FROM burn_api_payments WHERE intent_id=?", (created["intent_id"],)
                ).fetchone()
                if not payment:
                    raise RuntimeError("Mapped Burn API payment intent has no payment binding")
                if int(payment["amount_nch"]) != int(created["amount_nch"]):
                    raise RuntimeError("Mapped Burn API payment amount conflicts with its intent")
                if not is_new and str(payment["license_id"]) != license_id:
                    raise RuntimeError("Burn API checkout key is bound to another license")
                actual_license_id = str(payment["license_id"])
                stored_account = db.execute(
                    "SELECT * FROM burn_api_licenses WHERE license_id=?", (actual_license_id,)
                ).fetchone()
                if not stored_account or stored_account["status"] == "revoked":
                    raise RuntimeError("Mapped Burn API license is missing or revoked")
                if is_new:
                    recovered_secret = _open_pending_license_secret(stored_account["pending_secret_ciphertext"])
                    if stored_account["status"] == "pending" and not recovered_secret:
                        raise RuntimeError("Pending Burn API recovery secret is unavailable")
                else:
                    recovered_secret = None
            else:
                from catalog_pricing import quote_catalog_item
                pricing_snapshot = quote_catalog_item("burn_api", API_PLAN)
                amount = int(pricing_snapshot["settlement_amount"])
                expires = now + timedelta(minutes=15)
                proposed_intent_id = secrets.token_urlsafe(24)
                # The permanent checkout-key mapping, immutable USDT quote, and
                # license/payment binding share one atomic SQLite transaction.
                created = persist_intent(
                    db, intent_id=proposed_intent_id, product=API_PRODUCT, plan=API_PLAN,
                    amount_nch=amount, created_at=_iso(now), expires_at=_iso(expires), commit=False,
                    checkout_key=checkout_key, checkout_owner=checkout_owner,
                    pricing_snapshot=pricing_snapshot,
                )
                actual_license_id = proposed_license_id
                recovered_secret = proposed_license_secret
                if is_new:
                    db.execute(
                        "INSERT INTO burn_api_licenses(license_id,secret_hash,status,created_at,pending_secret_ciphertext) "
                        "VALUES(?,?,'pending',?,?)",
                        (actual_license_id, proposed_secret_hash, _iso(now), proposed_secret_ciphertext),
                    )
                db.execute(
                    "INSERT INTO burn_api_payments(intent_id,license_id,amount_nch,created_at) VALUES(?,?,?,?)",
                    (created["intent_id"], actual_license_id, amount, _iso(now)),
                )
                db.commit()
        except Exception as exc:
            db.rollback()
            print(f"[BURN-API] checkout creation failed: {type(exc).__name__}")
            if isinstance(exc, (ValueError, RuntimeError)) and "checkout" in str(exc).lower():
                return _json_response(jsonify, {"success": False, "error": "checkout_recovery_conflict", "message": "This saved payment session cannot be safely resumed. Do not pay again; contact support."}, 409)
            from catalog_pricing import CatalogPricingError
            if isinstance(exc, CatalogPricingError):
                return _json_response(jsonify, {"success": False, "error": exc.code, "message": str(exc)}, 503)
            payload, status = payment_intent_failure_response("burn_api_checkout", exc)
            return _json_response(jsonify, payload, status)

        result = {
            "success": True, "product": API_PRODUCT, "plan": API_PLAN,
            "intent_id": created["intent_id"], "license_id": actual_license_id,
            "amount_nch": created["amount_nch"], "amount_asset": "NCH",
            "pay_address": created["pay_address"],
            "expires_at": created["expires_at"], "status": created.get("status", "pending"),
            "address_source": created.get("address_source", "unknown"),
            "recoverable_after_expiry": created.get("address_source") == "xpub",
            "resumed": bool(created.get("resumed")),
            "subscription_days": int(config.BURN_API_MONTH_DAYS),
        }
        if is_new and recovered_secret:
            result["license_secret"] = recovered_secret
        response = _json_response(jsonify, result, no_store=True)
        return response

    @app.route("/api/burn/api/verify", methods=["POST"])
    def api_burn_api_verify():
        if not callable(record_address_credit):
            return _json_response(jsonify, {"success": False, "error": "payment_address_credit_ledger_unavailable"}, 503)
        body = _body(request)
        license_id = get_secret(body, "license_id")
        license_secret = get_secret(body, "license_secret")
        intent_id = get_secret(body, "intent_id")
        tx_hash = normalize_txid(get_secret(body, "tx_hash"))
        if not LICENSE_ID_RE.fullmatch(license_id) or not _valid_license_secret(license_secret) or not intent_id or not plausible_txid(tx_hash):
            return _json_response(jsonify, {"success": False, "error": "invalid_payment_request"}, 400)
        if global_limiter and not global_limiter("burn_api_verify", limit=90, window=300):
            return _json_response(jsonify, {"success": False, "error": "service_busy"}, 503)
        if not rate_ok(rate_key("burn_api_verify"), limit=8, window=300):
            return _json_response(jsonify, {"success": False, "error": "rate_limited"}, 429)
        db = get_db()
        try:
            account = _license_secret_ok(db, license_id, license_secret)
        except RuntimeError:
            return _json_response(jsonify, {"success": False, "error": "api_not_configured"}, 503)
        if not account:
            return _json_response(jsonify, {"success": False, "error": "invalid_license_credentials"}, 403)
        payment = db.execute(
            "SELECT * FROM burn_api_payments WHERE intent_id=? AND license_id=?",
            (intent_id, license_id),
        ).fetchone()
        intent = load_payment_intent_for_verification(db, intent_id=intent_id, product=API_PRODUCT)
        if not payment or not intent or (intent["plan"] or "") != API_PLAN:
            return _json_response(jsonify, {"success": False, "error": "payment_intent_not_found"}, 404)
        now = _now()
        if payment["status"] == "paid":
            if payment["tx_hash"] != tx_hash:
                return _json_response(jsonify, {"success": False, "error": "payment_already_settled"}, 409)
            if not _burn_api_paid_settlement_consistent(db, payment, intent, tx_hash):
                return _json_response(jsonify, {
                    "success": False,
                    "error": "burn_api_payment_settlement_integrity_mismatch",
                    "message": "The subscription is marked paid, but its permanent address receipt and TXID replay claim do not agree. Do not pay again; contact support with the same transaction hash.",
                    "recovery_required": True,
                    "txid": tx_hash,
                }, 503, no_store=True)
            # Replaying a successful verification must be side-effect free.
            # In particular, a browser/network retry must never revoke working
            # integrations. If the one-time key response was lost, the owner
            # must use the explicit, auditable key-rotation operation instead.
            if not _license_active(account, now):
                return _json_response(jsonify, {"success": False, "error": "subscription_inactive"}, 402)
            return _json_response(jsonify, {
                "success": True, "already_verified": True, "keys_preserved": True,
                "receipt_verified": True, "replay_ledger_verified": True,
                "license_id": license_id, "expires_at": account["expires_at"],
                "message": "Payment was already verified. Existing API keys were not changed.",
            }, no_store=True)
        allowed, late_xpub = intent_policy(db, intent, product=API_PRODUCT) if intent_policy else (payment_intent_can_be_verified(intent), False)
        if payment["status"] != "pending" or intent["status"] not in ("pending", "expired") or not allowed:
            return _json_response(jsonify, {"success": False, "error": "payment_intent_expired_or_not_recoverable"}, 410)
        payment_amount = _strict_positive_nch_amount(payment["amount_nch"])
        intent_amount = _strict_positive_nch_amount(intent["amount_nch"])
        if payment_amount is None or intent_amount is None or payment_amount != intent_amount:
            return _json_response(jsonify, {"success": False, "error": "payment_amount_mismatch"}, 409)
        if tx_already_used(db, tx_hash, product=API_PRODUCT, intent_id=intent_id):
            return _json_response(jsonify, {"success": False, "error": "transaction_already_used"}, 409)
        try:
            chain = verify_nch(
                tx_hash, expected_address=intent["pay_address"],
                min_hours=intent_amount, exact_amount=False,
                not_before=intent["created_at"],
                expected_chain_genesis_hash=intent["chain_genesis_hash"],
                allow_late_xpub_recovery=late_xpub,
            )
        except ExplorerUnavailable as exc:
            return _json_response(jsonify, deps["_explorer_unavailable_payload"](exc), 503)
        except PaymentVerificationError as exc:
            return _json_response(jsonify, {"success": False, "error": str(exc), "explorer_ok": True}, getattr(exc, "http_status", 400))
        try:
            if not callable(persist_address_credit):
                raise RuntimeError("Durable payment receipt service unavailable")
            persist_address_credit(db, intent=intent, tx_hash=tx_hash, chain=chain,
                                   product=API_PRODUCT, plan=API_PLAN,
                                   fulfillment_reference=license_id)
        except Exception as exc:
            db.rollback()
            print(f"[BURN-API] address receipt could not be committed: {type(exc).__name__}")
            return _json_response(jsonify, {"success": False, "error": "payment_verified_receipt_pending_recovery", "recovery_required": True, "txid": tx_hash}, 503)
        try:
            activated, activation_error = _commit_api_payment_activation(
                db, license_id=license_id, license_secret=license_secret, intent_id=intent_id,
                tx_hash=tx_hash, verified_intent=intent, chain=chain,
                subscription_days=int(config.BURN_API_MONTH_DAYS), claim_transaction=claim_tx,
                record_address_credit=record_address_credit,
                payment_intent_policy=intent_policy,
                snapshot_unchanged=snapshot_unchanged,
            )
        except Exception as exc:
            print(f"[BURN-API] activation transaction failed: {type(exc).__name__}")
            return _json_response(jsonify, {"success": False, "error": "activation_commit_failed"}, 500)
        if activation_error:
            code, status = activation_error
            return _json_response(jsonify, {"success": False, "error": code}, status)
        return _json_response(jsonify, {
            "success": True, "recovered": False, "license_id": license_id,
            "license_secret": license_secret, **(activated or {}),
        }, no_store=True)

    @app.route("/api/burn/api/status", methods=["POST"])
    def api_burn_api_status():
        try:
            _pepper()
        except RuntimeError:
            return _json_response(jsonify, {"success": False, "error": "api_not_configured"}, 503)
        if not rate_ok(rate_key("burn_api_management_status"), limit=30, window=60):
            return _json_response(jsonify, {"success": False, "error": "rate_limited"}, 429)
        if global_limiter and not global_limiter("burn_api_management_status", limit=120, window=60):
            return _json_response(jsonify, {"success": False, "error": "service_busy"}, 503)
        body = _body(request)
        db = get_db()
        account = management_auth(db, body)
        if not account:
            return _json_response(jsonify, {"success": False, "error": "invalid_license_credentials"}, 403)
        now = _now()
        usage = None
        if account["activated_at"]:
            usage = _usage_row(db, account, now)
            db.commit()
        return _json_response(jsonify, {"success": True, **_license_payload(account, usage)}, no_store=True)

    @app.route("/api/burn/api/keys", methods=["POST"])
    def api_burn_api_keys():
        try:
            _pepper()
        except RuntimeError:
            return _json_response(jsonify, {"success": False, "error": "api_not_configured"}, 503)
        body = _body(request)
        if not rate_ok(rate_key("burn_api_management"), limit=20, window=60):
            return _json_response(jsonify, {"success": False, "error": "rate_limited"}, 429)
        if global_limiter and not global_limiter("burn_api_management", limit=90, window=60):
            return _json_response(jsonify, {"success": False, "error": "service_busy"}, 503)
        db = get_db()
        account = management_auth(db, body)
        if not account:
            return _json_response(jsonify, {"success": False, "error": "invalid_license_credentials"}, 403)
        action = str(body.get("action") or "create").strip().lower()
        if action not in {"list", "create", "revoke", "rotate", "revoke_license"}:
            return _json_response(jsonify, {"success": False, "error": "invalid_action"}, 400)
        if action == "list":
            rows = db.execute(
                "SELECT key_id,label,scopes_json,created_at,last_used_at,revoked_at FROM burn_api_keys WHERE license_id=? ORDER BY created_at DESC LIMIT 50",
                (account["license_id"],),
            ).fetchall()
            now = _now()
            anchor = _period_start(account, now)
            period_day = anchor[:10]
            since_day = (now - timedelta(days=13)).date().isoformat()
            key_items = []
            for r in rows:
                current = db.execute(
                    """SELECT COALESCE(SUM(requests),0) requests,COALESCE(SUM(drops_created),0) drops_created,
                              COALESCE(SUM(bytes_uploaded),0) bytes_uploaded
                         FROM burn_api_key_usage_period WHERE key_id=? AND period_start=?""",
                    (r["key_id"], anchor),
                ).fetchone()
                daily = db.execute(
                    "SELECT day_utc,requests,drops_created,bytes_uploaded FROM burn_api_key_usage_daily WHERE key_id=? AND day_utc>=? ORDER BY day_utc ASC",
                    (r["key_id"], since_day),
                ).fetchall()
                operations = db.execute(
                    "SELECT operation,SUM(requests) requests FROM burn_api_key_usage_operations WHERE key_id=? AND day_utc>=? GROUP BY operation ORDER BY requests DESC LIMIT 12",
                    (r["key_id"], period_day),
                ).fetchall()
                key_items.append({
                    "key_id": r["key_id"], "label": r["label"], "scopes": json.loads(r["scopes_json"] or "[]"),
                    "created_at": r["created_at"], "last_used_at": r["last_used_at"], "revoked_at": r["revoked_at"],
                    "usage": {"requests": int(current["requests"]), "drops_created": int(current["drops_created"]), "bytes_uploaded": int(current["bytes_uploaded"])},
                    "daily": [{"day": x["day_utc"], "requests": int(x["requests"]), "drops_created": int(x["drops_created"]), "bytes_uploaded": int(x["bytes_uploaded"])} for x in daily],
                    "operations": [{"operation": x["operation"], "requests": int(x["requests"])} for x in operations],
                })
            return _json_response(jsonify, {"success": True, "period_start": anchor, "keys": key_items}, no_store=True)
        if action in {"create", "rotate"} and not config.BURN_API_ENABLED:
            return _json_response(jsonify, {"success": False, "error": "api_disabled"}, 503)
        if action == "revoke_license":
            now_iso = _iso()
            try:
                db.execute("BEGIN IMMEDIATE")
                changed = db.execute(
                    "UPDATE burn_api_licenses SET status='revoked',revoked_at=? WHERE license_id=? AND status<>'revoked'",
                    (now_iso, account["license_id"]),
                )
                if changed.rowcount:
                    db.execute(
                        "UPDATE burn_api_keys SET revoked_at=? WHERE license_id=? AND revoked_at IS NULL",
                        (now_iso, account["license_id"]),
                    )
                    _queue_webhook_event(db, account["license_id"], "license.revoked", {"revoked_at": now_iso})
                db.commit()
            except Exception:
                db.rollback()
                return _json_response(jsonify, {"success": False, "error": "license_revocation_failed"}, 500)
            return _json_response(jsonify, {"success": True, "license_id": account["license_id"], "revoked": bool(changed.rowcount)})
        if action == "revoke":
            key_id = get_secret(body, "key_id")
            now_iso = _iso()
            try:
                db.execute("BEGIN IMMEDIATE")
                changed = db.execute(
                    "UPDATE burn_api_keys SET revoked_at=? WHERE key_id=? AND license_id=? AND revoked_at IS NULL",
                    (now_iso, key_id, account["license_id"]),
                )
                if changed.rowcount:
                    _queue_webhook_event(db, account["license_id"], "key.revoked", {"key_id": key_id, "revoked_at": now_iso})
                db.commit()
            except Exception:
                db.rollback()
                return _json_response(jsonify, {"success": False, "error": "key_revocation_failed"}, 500, no_store=True)
            if not changed.rowcount:
                return _json_response(jsonify, {"success": False, "error": "key_not_found_or_revoked"}, 404, no_store=True)
            return _json_response(jsonify, {"success": True, "key_id": key_id, "revoked": True}, no_store=True)
        if action == "rotate":
            try:
                db.execute("BEGIN IMMEDIATE")
                current = db.execute("SELECT * FROM burn_api_licenses WHERE license_id=?", (account["license_id"],)).fetchone()
                if not _license_active(current):
                    db.rollback()
                    return _json_response(jsonify, {"success": False, "error": "subscription_inactive"}, 402)
                now_rotate = _now()
                db.execute("UPDATE burn_api_keys SET revoked_at=? WHERE license_id=? AND revoked_at IS NULL", (_iso(now_rotate), account["license_id"]))
                _queue_webhook_event(db, account["license_id"], "key.revoked", {"reason": "key_rotation", "revoked_at": _iso(now_rotate)})
                key = _insert_key(db, account["license_id"], "rotated-default", sorted(API_KEY_SCOPES), now_rotate)
                _queue_webhook_event(db, account["license_id"], "key.created", {"key_id": key["key_id"], "label": key["label"], "scopes": key["scopes"]})
                db.commit()
            except Exception:
                db.rollback()
                return _json_response(jsonify, {"success": False, "error": "key_rotation_failed"}, 500)
            return _json_response(jsonify, {"success": True, "license_id": account["license_id"], **key}, no_store=True)
        key, error = create_management_key(
            db, account, get_secret(body, "label") or "integration",
            body.get("scopes") if isinstance(body.get("scopes"), list) else sorted(API_KEY_SCOPES),
        )
        if error:
            status = 402 if error == "subscription_inactive" else 409 if error == "key_limit_reached" else 400
            return _json_response(jsonify, {"success": False, "error": error}, status)
        return _json_response(jsonify, {"success": True, "license_id": account["license_id"], **key}, no_store=True)

    @app.route("/api/burn/api/webhooks", methods=["POST"])
    def api_burn_api_webhooks():
        body = _body(request)
        if not rate_ok(rate_key("burn_api_webhooks"), limit=20, window=60):
            return _json_response(jsonify, {"success": False, "error": "rate_limited"}, 429, no_store=True)
        db = get_db()
        account = management_auth(db, body)
        if not account:
            return _json_response(jsonify, {"success": False, "error": "invalid_license_credentials"}, 403, no_store=True)
        action = str(body.get("action") or "list").strip().lower()
        if action == "list":
            rows = db.execute(
                """SELECT w.endpoint_id,w.url,w.events_json,w.enabled,w.created_at,w.last_delivery_at,
                          (SELECT COUNT(*) FROM burn_api_webhook_outbox o WHERE o.endpoint_id=w.endpoint_id AND o.status='pending') pending,
                          (SELECT COUNT(*) FROM burn_api_webhook_outbox o WHERE o.endpoint_id=w.endpoint_id AND o.status='delivered') delivered,
                          (SELECT COUNT(*) FROM burn_api_webhook_outbox o WHERE o.endpoint_id=w.endpoint_id AND o.status='dead') failed
                     FROM burn_api_webhooks w WHERE w.license_id=? ORDER BY w.created_at DESC LIMIT 20""",
                (account["license_id"],),
            ).fetchall()
            return _json_response(jsonify, {"success": True, "webhooks": [
                {"endpoint_id": r["endpoint_id"], "url": r["url"], "events": json.loads(r["events_json"] or "[]"),
                 "enabled": bool(r["enabled"]), "created_at": r["created_at"], "last_delivery_at": r["last_delivery_at"],
                 "pending": int(r["pending"]), "delivered": int(r["delivered"]), "failed": int(r["failed"])} for r in rows
            ]}, no_store=True)
        if action == "create":
            if not config.BURN_API_WEBHOOKS_ENABLED:
                return _json_response(jsonify, {"success": False, "error": "webhooks_disabled"}, 503, no_store=True)
            if not _license_active(account):
                return _json_response(jsonify, {"success": False, "error": "subscription_inactive"}, 402, no_store=True)
            try:
                _webhook_encryption_key()
            except RuntimeError:
                return _json_response(jsonify, {"success": False, "error": "webhook_encryption_not_configured"}, 503, no_store=True)
            url = str(body.get("url") or "").strip()
            events = body.get("events")
            if not isinstance(events, list) or not events or len(events) > len(WEBHOOK_EVENTS) or any(not isinstance(x, str) for x in events):
                return _json_response(jsonify, {"success": False, "error": "invalid_webhook_events"}, 400, no_store=True)
            events = sorted(set(events))
            if not set(events).issubset(WEBHOOK_EVENTS - {"ping"}):
                return _json_response(jsonify, {"success": False, "error": "invalid_webhook_events"}, 400, no_store=True)
            try:
                _validate_webhook_url(url)
            except ValueError as exc:
                return _json_response(jsonify, {"success": False, "error": str(exc)}, 400, no_store=True)
            endpoint_id = secrets.token_urlsafe(15)
            signing_secret = "whsec_" + secrets.token_urlsafe(32)
            try:
                encrypted = _encrypt_webhook_secret(endpoint_id, account["license_id"], signing_secret)
            except RuntimeError:
                return _json_response(jsonify, {"success": False, "error": "webhook_encryption_not_configured"}, 503, no_store=True)
            now_iso = _iso()
            try:
                db.execute("BEGIN IMMEDIATE")
                current_license = db.execute("SELECT * FROM burn_api_licenses WHERE license_id=?", (account["license_id"],)).fetchone()
                if not _license_active(current_license):
                    db.rollback()
                    return _json_response(jsonify, {"success": False, "error": "subscription_inactive"}, 402, no_store=True)
                count = int(db.execute("SELECT COUNT(*) FROM burn_api_webhooks WHERE license_id=? AND enabled=1", (account["license_id"],)).fetchone()[0])
                if count >= int(getattr(config, "BURN_API_MAX_WEBHOOKS", 10)):
                    db.rollback()
                    return _json_response(jsonify, {"success": False, "error": "webhook_limit_reached"}, 409, no_store=True)
                db.execute(
                    """INSERT INTO burn_api_webhooks(endpoint_id,license_id,url,secret_ciphertext,events_json,enabled,created_at,updated_at)
                       VALUES(?,?,?,?,?,1,?,?)""",
                    (endpoint_id, account["license_id"], url, encrypted, json.dumps(events, separators=(",", ":")), now_iso, now_iso),
                )
                db.commit()
            except sqlite3.IntegrityError:
                db.rollback()
                return _json_response(jsonify, {"success": False, "error": "webhook_endpoint_already_exists"}, 409, no_store=True)
            return _json_response(jsonify, {"success": True, "endpoint_id": endpoint_id, "url": url, "events": events, "signing_secret": signing_secret, "message": "Signing secret is shown once. Store it in your secret manager."}, 201, no_store=True)
        endpoint_id = str(body.get("endpoint_id") or "").strip()
        if not WEBHOOK_ID_RE.fullmatch(endpoint_id):
            return _json_response(jsonify, {"success": False, "error": "invalid_endpoint_id"}, 400, no_store=True)
        if action in {"delete", "disable"}:
            try:
                db.execute("BEGIN IMMEDIATE")
                changed = db.execute("UPDATE burn_api_webhooks SET enabled=0,updated_at=? WHERE endpoint_id=? AND license_id=? AND enabled=1", (_iso(), endpoint_id, account["license_id"]))
                if changed.rowcount:
                    db.execute("UPDATE burn_api_webhook_outbox SET status='dead',last_error_code='endpoint_disabled',lease_token=NULL,lease_until=NULL WHERE endpoint_id=? AND license_id=? AND status IN ('pending','sending')", (endpoint_id, account["license_id"]))
                db.commit()
            except Exception:
                db.rollback()
                return _json_response(jsonify, {"success": False, "error": "webhook_disable_failed"}, 500, no_store=True)
            if not changed.rowcount:
                return _json_response(jsonify, {"success": False, "error": "webhook_not_found_or_disabled"}, 404, no_store=True)
            return _json_response(jsonify, {"success": True, "endpoint_id": endpoint_id, "enabled": False}, no_store=True)
        if action == "test":
            if not bool(getattr(config, "BURN_API_WEBHOOKS_ENABLED", False)):
                return _json_response(jsonify, {"success": False, "error": "webhooks_disabled"}, 503, no_store=True)
            try:
                _webhook_encryption_key()
            except RuntimeError:
                return _json_response(jsonify, {"success": False, "error": "webhook_encryption_not_configured"}, 503, no_store=True)
            if not _license_active(account):
                return _json_response(jsonify, {"success": False, "error": "subscription_inactive"}, 402, no_store=True)
            try:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT enabled FROM burn_api_webhooks WHERE endpoint_id=? AND license_id=?", (endpoint_id, account["license_id"])).fetchone()
                if not row or not row["enabled"]:
                    db.rollback()
                    return _json_response(jsonify, {"success": False, "error": "webhook_not_found_or_disabled"}, 404, no_store=True)
                delivery_id = secrets.token_urlsafe(24)
                now_ping = _now()
                payload = {"id": delivery_id, "type": "ping", "created_at": _iso(now_ping), "data": {"endpoint_id": endpoint_id, "test": True}}
                db.execute(
                    """INSERT INTO burn_api_webhook_outbox
                       (delivery_id,endpoint_id,license_id,event_type,payload_json,created_at,next_attempt_at)
                       VALUES(?,?,?,?,?,?,?)""",
                    (delivery_id, endpoint_id, account["license_id"], "ping", json.dumps(payload, sort_keys=True, separators=(",", ":")), _iso(now_ping), _iso(now_ping)),
                )
                queued = True
                db.commit()
            except Exception:
                db.rollback()
                return _json_response(jsonify, {"success": False, "error": "webhook_test_queue_failed"}, 500, no_store=True)
            return _json_response(jsonify, {"success": True, "endpoint_id": endpoint_id, "queued": bool(queued)}, 202, no_store=True)
        return _json_response(jsonify, {"success": False, "error": "invalid_action"}, 400, no_store=True)

    @app.route("/api/v1/burn/sandbox/session", methods=["POST", "DELETE"])
    def api_burn_sandbox_session():
        if not bool(getattr(config, "BURN_API_SANDBOX_ENABLED", False)):
            return _json_response(jsonify, {"success": False, "error": "sandbox_disabled"}, 404, no_store=True)
        try:
            _sandbox_pepper()
        except RuntimeError:
            return _json_response(jsonify, {"success": False, "error": "sandbox_not_configured"}, 503, no_store=True)
        if request.method == "DELETE":
            auth, response = sandbox_auth_or_response(allow_revoked=True)
            if response is not None:
                return response
            try:
                changed = _revoke_sandbox_session(auth["db"], auth["key_id"])
            except Exception:
                return _json_response(jsonify, {"success": False, "error": "sandbox_revoke_failed"}, 500, no_store=True)
            return _json_response(jsonify, {
                "success": True,
                "mode": "isolated_sandbox",
                "revoked": True,
                "already_revoked": not changed,
                "synthetic_drops_invalidated": True,
            }, no_store=True)
        if not rate_ok(rate_key("burn_api_sandbox_session"), limit=5, window=3600):
            return _json_response(jsonify, {"success": False, "error": "sandbox_session_rate_limited"}, 429, no_store=True)
        key_id = secrets.token_urlsafe(9)
        secret = secrets.token_urlsafe(32)
        token = f"nburn_test_{key_id}.{secret}"
        now = _now()
        expires = now + timedelta(hours=int(config.BURN_API_SANDBOX_TTL_HOURS))
        db = get_db()
        try:
            db.execute("INSERT INTO burn_api_sandbox_keys(key_id,key_hash,created_at,expires_at) VALUES(?,?,?,?)", (key_id, _sandbox_key_digest(token), _iso(now), _iso(expires)))
            db.commit()
        except Exception:
            db.rollback()
            return _json_response(jsonify, {"success": False, "error": "sandbox_session_unavailable"}, 503, no_store=True)
        return _json_response(jsonify, {"success": True, "api_key": token, "expires_at": _iso(expires), "mode": "isolated_sandbox", "note": "Synthetic test data only. No NCH payment or production Burn storage is used."}, 201, no_store=True)

    def sandbox_auth_or_response(*, allow_revoked: bool = False):
        if not bool(getattr(config, "BURN_API_SANDBOX_ENABLED", False)):
            return None, _json_response(jsonify, {"success": False, "error": "sandbox_disabled"}, 404, no_store=True)
        auth = str(request.headers.get("Authorization") or "")
        if not auth.startswith("Bearer "):
            return None, _json_response(jsonify, {"success": False, "error": "missing_sandbox_key"}, 401, no_store=True)
        token = auth[7:].strip()
        match = SANDBOX_KEY_RE.fullmatch(token)
        if not match:
            return None, _json_response(jsonify, {"success": False, "error": "invalid_sandbox_key"}, 401, no_store=True)
        try:
            digest = _sandbox_key_digest(token)
        except RuntimeError:
            return None, _json_response(jsonify, {"success": False, "error": "sandbox_not_configured"}, 503, no_store=True)
        db = get_db()
        row = db.execute("SELECT * FROM burn_api_sandbox_keys WHERE key_id=?", (match.group(1),)).fetchone()
        if (
            not row
            or (row["revoked_at"] and not allow_revoked)
            or not secrets.compare_digest(digest, str(row["key_hash"]))
            or ((_parse_dt(row["expires_at"]) or _now()) <= _now() and not allow_revoked)
        ):
            return None, _json_response(jsonify, {"success": False, "error": "invalid_or_expired_sandbox_key"}, 401, no_store=True)
        if global_limiter and not global_limiter("burn_api_sandbox", limit=300, window=60):
            return None, _json_response(jsonify, {"success": False, "error": "sandbox_service_busy"}, 503, no_store=True)
        if not rate_ok(rate_key("burn_api_sandbox_ip"), limit=90, window=60):
            return None, _json_response(jsonify, {"success": False, "error": "sandbox_ip_rate_limited"}, 429, no_store=True)
        if not rate_ok(rate_key("burn_api_sandbox_key:" + match.group(1)), limit=int(config.BURN_API_SANDBOX_REQUESTS_PER_MINUTE), window=60):
            return None, _json_response(jsonify, {"success": False, "error": "sandbox_rate_limited"}, 429, no_store=True)
        return {"key_id": match.group(1), "row": row, "db": db}, None

    @app.route("/api/v1/burn/sandbox/status", methods=["GET"])
    def api_burn_sandbox_status():
        auth, response = sandbox_auth_or_response()
        if response is not None:
            return response
        db = auth["db"]
        ok, usage = _charge_sandbox(db, auth["key_id"])
        if not ok:
            return _json_response(jsonify, {"success": False, **usage}, 401, no_store=True)
        row = db.execute("SELECT * FROM burn_api_sandbox_keys WHERE key_id=?", (auth["key_id"],)).fetchone()
        return _json_response(jsonify, {"success": True, "mode": "isolated_sandbox", "expires_at": row["expires_at"], "usage": {**usage, "requests_per_minute_limit": int(config.BURN_API_SANDBOX_REQUESTS_PER_MINUTE), "drops_limit": int(config.BURN_API_SANDBOX_DROPS_PER_DAY)}}, no_store=True)

    @app.route("/api/v1/burn/sandbox/drops", methods=["GET", "POST"])
    def api_burn_sandbox_drops():
        auth, response = sandbox_auth_or_response()
        if response is not None:
            return response
        db = auth["db"]
        key_id = auth["key_id"]
        if request.method == "POST":
            body = _body(request)
            allowed = {"filename", "size_bytes", "content_type"}
            if set(body.keys()) - allowed or not isinstance(body.get("filename"), str):
                return _json_response(jsonify, {"success": False, "error": "invalid_sandbox_payload", "allowed_fields": sorted(allowed)}, 400, no_store=True)
            raw_size = body.get("size_bytes", 1024)
            if type(raw_size) is not int:
                return _json_response(jsonify, {"success": False, "error": "invalid_size_bytes"}, 400, no_store=True)
            size = raw_size
            if size < 1 or size > 10 * 1024 * 1024:
                return _json_response(jsonify, {"success": False, "error": "sandbox_size_out_of_range"}, 400, no_store=True)
            if len(body["filename"]) > 255:
                return _json_response(jsonify, {"success": False, "error": "sandbox_filename_too_long"}, 400, no_store=True)
            filename = re.sub(r"[^A-Za-z0-9_. -]", "_", body["filename"]).strip()[:120]
            if not filename:
                return _json_response(jsonify, {"success": False, "error": "invalid_filename"}, 400, no_store=True)
            try:
                db.execute("BEGIN IMMEDIATE")
                current = db.execute("SELECT * FROM burn_api_sandbox_keys WHERE key_id=? AND revoked_at IS NULL", (key_id,)).fetchone()
                if not current or (_parse_dt(current["expires_at"]) or _now()) <= _now():
                    db.rollback()
                    return _json_response(jsonify, {"success": False, "error": "invalid_or_expired_sandbox_key"}, 401, no_store=True)
                now = _now()
                day = now.date().isoformat()
                db.execute("INSERT OR IGNORE INTO burn_api_sandbox_usage_daily(key_id,day_utc,updated_at) VALUES(?,?,?)", (key_id, day, _iso(now)))
                day_usage = db.execute("SELECT * FROM burn_api_sandbox_usage_daily WHERE key_id=? AND day_utc=?", (key_id, day)).fetchone()
                if int(day_usage["drops_created"]) >= int(config.BURN_API_SANDBOX_DROPS_PER_DAY):
                    db.rollback()
                    return _json_response(jsonify, {"success": False, "error": "sandbox_drop_quota_exceeded"}, 429, no_store=True)
                drop_id = "sbx_" + secrets.token_urlsafe(16)
                expires = min(_parse_dt(current["expires_at"]), now + timedelta(hours=int(config.BURN_API_SANDBOX_TTL_HOURS)))
                raw_content_type = body.get("content_type", "application/octet-stream")
                if not isinstance(raw_content_type, str) or len(raw_content_type) > 100 or not re.fullmatch(r"[A-Za-z0-9.+-]+/[A-Za-z0-9.+-]+", raw_content_type):
                    db.rollback()
                    return _json_response(jsonify, {"success": False, "error": "invalid_content_type"}, 400, no_store=True)
                content_type = raw_content_type
                metadata = {"filename": filename, "size_bytes": size, "content_type": content_type, "simulated": True}
                db.execute("INSERT INTO burn_api_sandbox_drops(drop_id,key_id,metadata_json,created_at,expires_at) VALUES(?,?,?,?,?)", (drop_id, key_id, json.dumps(metadata, separators=(",", ":")), _iso(now), _iso(expires)))
                db.execute("UPDATE burn_api_sandbox_usage_daily SET requests=requests+1,drops_created=drops_created+1,updated_at=? WHERE key_id=? AND day_utc=?", (_iso(now), key_id, day))
                db.execute("UPDATE burn_api_sandbox_keys SET requests=requests+1,drops_created=drops_created+1,last_used_at=? WHERE key_id=?", (_iso(now), key_id))
                db.commit()
            except Exception:
                db.rollback()
                return _json_response(jsonify, {"success": False, "error": "sandbox_operation_failed"}, 500, no_store=True)
            return _json_response(jsonify, {"success": True, "mode": "isolated_sandbox", "drop": {"id": drop_id, **metadata, "created_at": _iso(now), "expires_at": _iso(expires)}}, 201, no_store=True)
        ok, usage = _charge_sandbox(db, key_id)
        if not ok:
            return _json_response(jsonify, {"success": False, **usage}, 401, no_store=True)
        rows = db.execute("SELECT * FROM burn_api_sandbox_drops WHERE key_id=? AND status='active' AND expires_at>? ORDER BY created_at DESC LIMIT 50", (key_id, _iso())).fetchall()
        return _json_response(jsonify, {"success": True, "mode": "isolated_sandbox", "items": [{"id": r["drop_id"], **json.loads(r["metadata_json"]), "created_at": r["created_at"], "expires_at": r["expires_at"]} for r in rows]}, no_store=True)

    @app.route("/api/v1/burn/sandbox/drops/<drop_id>", methods=["GET", "DELETE"])
    def api_burn_sandbox_drop(drop_id):
        auth, response = sandbox_auth_or_response()
        if response is not None:
            return response
        if not re.fullmatch(r"sbx_[A-Za-z0-9_-]{12,40}", str(drop_id or "")):
            return _json_response(jsonify, {"success": False, "error": "drop_not_found"}, 404, no_store=True)
        db = auth["db"]
        row = db.execute("SELECT * FROM burn_api_sandbox_drops WHERE drop_id=? AND key_id=?", (drop_id, auth["key_id"])).fetchone()
        if not row:
            return _json_response(jsonify, {"success": False, "error": "drop_not_found"}, 404, no_store=True)
        ok, usage = _charge_sandbox(db, auth["key_id"])
        if not ok:
            return _json_response(jsonify, {"success": False, **usage}, 401, no_store=True)
        if request.method == "DELETE":
            db.execute("UPDATE burn_api_sandbox_drops SET status='deleted' WHERE drop_id=? AND key_id=?", (drop_id, auth["key_id"]))
            db.commit()
            return _json_response(jsonify, {"success": True, "id": drop_id, "deleted": True, "mode": "isolated_sandbox"}, no_store=True)
        db.commit()
        if row["status"] != "active" or (_parse_dt(row["expires_at"]) or _now()) <= _now():
            return _json_response(jsonify, {"success": False, "error": "drop_expired"}, 410, no_store=True)
        return _json_response(jsonify, {"success": True, "mode": "isolated_sandbox", "drop": {"id": row["drop_id"], **json.loads(row["metadata_json"]), "created_at": row["created_at"], "expires_at": row["expires_at"]}}, no_store=True)

    @app.route("/api/v1/burn/openapi.json", methods=["GET"])
    def api_burn_openapi():
        return jsonify(_openapi_document())

    @app.route("/api/v1/burn/catalog", methods=["GET"])
    def api_burn_catalog():
        """Public commercial catalog; safe to cache briefly, contains no secrets."""
        if global_limiter and not global_limiter("burn_api_catalog", limit=300, window=60):
            return _json_response(jsonify, {"success": False, "error": "service_busy"}, 503)
        if not rate_ok(rate_key("burn_api_catalog"), limit=120, window=60):
            return _json_response(jsonify, {"success": False, "error": "rate_limited"}, 429)
        response = jsonify({"success": True, "product": public_catalog()})
        if hasattr(response, "headers"):
            response.headers["Cache-Control"] = "public, max-age=60"
            response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def api_auth_or_response(required_scope: str | None = None):
        db = get_db()
        auth, error = _authenticate(request, db, deps)
        if error:
            code, status = error
            return None, _json_response(jsonify, {"success": False, "error": code}, status)
        if required_scope and not _require_scope(auth, required_scope):
            return None, _json_response(jsonify, {"success": False, "error": "insufficient_scope", "required_scope": required_scope}, 403)
        return auth, None

    def charge_or_response(db, auth, *, operation: str = "api.request", **kwargs):
        ok, usage = _charge_usage(db, auth, operation=operation, **kwargs)
        if not ok:
            if usage is None:
                return None, _json_response(jsonify, {"success": False, "error": "api_authorization_changed"}, 401)
            return None, _json_response(jsonify, {"success": False, "error": "monthly_quota_exceeded", "usage": usage, "limits": _limits()}, 429)
        return usage, None

    @app.route("/api/v1/burn/status", methods=["GET"])
    def api_v1_burn_status():
        auth, response = api_auth_or_response()
        if response is not None:
            return response
        db = get_db()
        usage, response = charge_or_response(db, auth, operation="status.read")
        if response is not None:
            return response
        license_row = db.execute("SELECT * FROM burn_api_licenses WHERE license_id=?", (auth["license_id"],)).fetchone()
        usage_row = db.execute("SELECT * FROM burn_api_usage WHERE license_id=? AND period_start=?", (auth["license_id"], usage["period_start"])).fetchone()
        return jsonify({"success": True, "license": _license_payload(license_row, usage_row), "limits": _limits()})

    @app.route("/api/v1/burn/drops", methods=["GET", "POST"])
    def api_v1_burn_drops():
        if request.method == "GET":
            auth, response = api_auth_or_response("drops:read")
            if response is not None:
                return response
            db = get_db()
            usage, response = charge_or_response(db, auth, operation="drops.list")
            if response is not None:
                return response
            try:
                limit = max(1, min(50, int(request.args.get("limit", 20))))
            except Exception:
                return _json_response(jsonify, {"success": False, "error": "invalid_limit"}, 400)
            cursor = str(request.args.get("before") or "").strip()
            if cursor and len(cursor) > 64:
                return _json_response(jsonify, {"success": False, "error": "invalid_cursor"}, 400)
            sql = """SELECT public_token,plan,created_at,expires_at,max_downloads,download_count,
                      burn_after,status,files_json,allow_view,allow_download,total_bytes
                 FROM burn_drops WHERE creator_key=? AND status='active' AND expires_at>?"""
            args: list[Any] = ["burnapi:" + auth["license_id"], _iso()]
            if cursor:
                sql += " AND created_at < ?"
                args.append(cursor)
            sql += " ORDER BY created_at DESC LIMIT ?"
            args.append(limit)
            rows = db.execute(sql, tuple(args)).fetchall()
            return jsonify({"success": True, "items": [_drop_payload(r) for r in rows], "limit": limit, "usage": usage})

        auth, response = api_auth_or_response("drops:write")
        if response is not None:
            return response
        if not HAS_FLASK:
            return _json_response(jsonify, {"success": False, "error": "flask_required_for_multipart_upload"}, 503)
        from flask import request as fr
        idempotency_key = str(fr.headers.get("Idempotency-Key") or "").strip()
        if not IDEMPOTENCY_KEY_RE.fullmatch(idempotency_key):
            return _json_response(jsonify, {"success": False, "error": "idempotency_key_required_or_invalid"}, 400)
        allow_view_raw = str(fr.form.get("allow_view") or "1")
        allow_download_raw = str(fr.form.get("allow_download") or "1")
        burn_after_raw = str(fr.form.get("burn_after") or "0")
        if allow_view_raw not in {"0", "1"} or allow_download_raw not in {"0", "1"} or burn_after_raw not in {"0", "1"}:
            return _json_response(jsonify, {"success": False, "error": "invalid_drop_policy"}, 400)
        allow_view = allow_view_raw == "1"
        allow_download = allow_download_raw == "1"
        burn_after = burn_after_raw == "1"
        tier = config.BURN_TIERS["month"]
        api_max_bytes = min(int(tier["max_size_mb"]) * 1024 * 1024, _limits()["max_drop_bytes"])
        api_tier = {**tier, "max_size_mb": max(1, api_max_bytes // (1024 * 1024))}
        max_bytes = api_max_bytes
        if fr.content_length and fr.content_length > max_bytes + 512 * 1024:
            return _json_response(jsonify, {"success": False, "error": "request_too_large"}, 413)
        if not rate_ok(rate_key("burn_api_create"), limit=12, window=60):
            return _json_response(jsonify, {"success": False, "error": "rate_limited"}, 429)
        raw_meta = fr.form.get("enc_meta")
        parse_meta = deps.get("_parse_enc_meta")
        enc_meta = parse_meta(raw_meta) if callable(parse_meta) else None
        if not enc_meta:
            return _json_response(jsonify, {"success": False, "error": "client_encryption_envelope_required"}, 400)
        envelope_ok, mode = _valid_encryption_envelope(enc_meta)
        if not envelope_ok:
            return _json_response(jsonify, {"success": False, "error": "invalid_client_encryption_envelope"}, 400)
        password = (fr.form.get("password") or "").strip()
        # API v1 is link-wrapped only: the decryption secret never crosses the
        # server boundary. Password-mode upload remains available in the Burn UI.
        if mode != "link" or password:
            return _json_response(jsonify, {"success": False, "error": "api_requires_link_encryption"}, 400)
        storage_root = Path(config.BURN_STORAGE_DIR)
        if storage_root.is_symlink():
            return _json_response(jsonify, {"success": False, "error": "burn_storage_path_invalid"}, 503)
        storage_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not storage_root.is_dir():
            return _json_response(jsonify, {"success": False, "error": "burn_storage_path_invalid"}, 503)
        staging_parent = storage_root / ".api-staging"
        if staging_parent.is_symlink():
            return _json_response(jsonify, {"success": False, "error": "burn_staging_path_invalid"}, 503)
        staging_parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(staging_parent, 0o700)
        staging = staging_parent / secrets.token_urlsafe(18)
        staging.mkdir(mode=0o700)
        final_dir = None
        try:
            files, total = _read_files_from_request(fr, staging, api_tier, _limits()["max_files_per_drop"])
            fingerprint = _upload_fingerprint(
                files, enc_meta, allow_view=allow_view,
                allow_download=allow_download, burn_after=burn_after,
            )
            now = _now()
            expires = now + timedelta(minutes=int(tier["ttl_minutes"]))
            db = get_db()
            try:
                # Serialize idempotency lookup, quota accounting, file publication,
                # and drop creation. The bulk upload is already staged outside the
                # write lock; only the final atomic directory rename happens here.
                db.execute("BEGIN IMMEDIATE")
                live = db.execute(
                    """SELECT k.revoked_at,l.* FROM burn_api_keys k JOIN burn_api_licenses l
                         ON l.license_id=k.license_id WHERE k.key_id=? AND l.license_id=?""",
                    (auth["key_id"], auth["license_id"]),
                ).fetchone()
                if not live or live["revoked_at"] or not _license_active(live, now):
                    db.rollback()
                    raise PermissionError("api_authorization_changed")
                usage = _usage_row(db, live, now)
                limits = _limits()
                previous = db.execute(
                    "SELECT request_hash,response_json,response_status FROM burn_api_idempotency WHERE license_id=? AND idempotency_key=?",
                    (auth["license_id"], idempotency_key),
                ).fetchone()
                if previous:
                    if not secrets.compare_digest(str(previous["request_hash"]), fingerprint):
                        db.rollback()
                        return _json_response(jsonify, {"success": False, "error": "idempotency_key_reused_with_different_request"}, 409)
                    if int(usage["requests"]) + 1 > limits["requests_per_month"]:
                        db.rollback()
                        return _json_response(jsonify, {"success": False, "error": "monthly_quota_exceeded"}, 429)
                    db.execute(
                        "UPDATE burn_api_usage SET requests=requests+1,updated_at=? WHERE license_id=? AND period_start=?",
                        (_iso(now), auth["license_id"], usage["period_start"]),
                    )
                    db.execute("UPDATE burn_api_keys SET last_used_at=? WHERE key_id=?", (_iso(now), auth["key_id"]))
                    _record_key_usage(db, auth, now, operation="drops.create", period_start=usage["period_start"])
                    db.commit()
                    replay = json.loads(previous["response_json"])
                    response = _json_response(jsonify, replay, int(previous["response_status"]), no_store=True)
                    if hasattr(response, "headers"):
                        response.headers["Idempotency-Replayed"] = "true"
                    return response
                if (int(usage["requests"]) + 1 > limits["requests_per_month"] or
                        int(usage["drops_created"]) + 1 > limits["drops_per_month"] or
                        int(usage["bytes_uploaded"]) + total > limits["bytes_per_month"]):
                    db.rollback()
                    raise OverflowError("monthly_quota_exceeded")

                token = secrets.token_urlsafe(24)
                final_dir = Path(deps["_drop_dir"](token))
                final_dir.parent.mkdir(parents=True, exist_ok=True)
                if final_dir.exists() or final_dir.is_symlink():
                    raise RuntimeError("drop_path_collision")
                os.replace(staging, final_dir)
                _fsync_directory(final_dir.parent)
                _fsync_directory(staging_parent)
                meta_files = [dict(item) for item in files]
                db.execute(
                    "UPDATE burn_api_usage SET requests=requests+1,drops_created=drops_created+1,bytes_uploaded=bytes_uploaded+?,updated_at=? WHERE license_id=? AND period_start=?",
                    (total, _iso(now), auth["license_id"], usage["period_start"]),
                )
                db.execute("UPDATE burn_api_keys SET last_used_at=? WHERE key_id=?", (_iso(now), auth["key_id"]))
                _record_key_usage(db, auth, now, drops=1, byte_count=total, operation="drops.create", period_start=usage["period_start"])
                db.execute(
                    """INSERT INTO burn_drops
                       (public_token,plan,created_at,expires_at,max_downloads,burn_after,password_hash,
                        total_bytes,files_json,status,allow_view,allow_download,creator_key,enc_meta)
                       VALUES(?,?,?,?,?,?,?,?,?,'active',?,?,?,?)""",
                    (token, "month", _iso(now), _iso(expires), int(tier["max_downloads"]),
                     1 if burn_after else 0, None, total,
                     json.dumps(meta_files, separators=(",", ":")),
                     1 if allow_view else 0, 1 if allow_download else 0,
                     "burnapi:" + auth["license_id"], enc_meta),
                )
                response_data = {
                    "success": True, "token": token, "plan": "month", "created_at": _iso(now),
                    "expires_at": _iso(expires), "max_downloads": int(tier["max_downloads"]),
                    "files": meta_files, "total_bytes": total,
                    "share_path": f"/burn/d/{token}", "encrypted": True,
                    "enc_meta": json.loads(enc_meta),
                    "note": "Append your client-held link key as URL fragment #k=...; never send it to this API.",
                }
                db.execute(
                    "INSERT INTO burn_api_idempotency(license_id,idempotency_key,request_hash,response_json,response_status,created_at) VALUES(?,?,?,?,201,?)",
                    (auth["license_id"], idempotency_key, fingerprint,
                     json.dumps(response_data, separators=(",", ":")), _iso(now)),
                )
                _queue_webhook_event(db, auth["license_id"], "drop.created", {
                    "drop_id": token, "created_at": _iso(now), "expires_at": _iso(expires),
                    "total_bytes": total, "file_count": len(meta_files),
                })
                db.commit()
            except Exception:
                db.rollback()
                raise
            return _json_response(jsonify, response_data, 201, no_store=True)
        except ValueError as exc:
            shutil.rmtree(staging, ignore_errors=True)
            if final_dir and final_dir.exists():
                shutil.rmtree(final_dir, ignore_errors=True)
            code = str(exc)
            status = 413 if code == "drop_size_exceeded" else 400
            return _json_response(jsonify, {"success": False, "error": code}, status)
        except OverflowError:
            if final_dir and final_dir.exists():
                shutil.rmtree(final_dir, ignore_errors=True)
            return _json_response(jsonify, {"success": False, "error": "monthly_quota_exceeded"}, 429)
        except PermissionError:
            if final_dir and final_dir.exists():
                shutil.rmtree(final_dir, ignore_errors=True)
            return _json_response(jsonify, {"success": False, "error": "api_authorization_changed"}, 401)
        except Exception as exc:
            if final_dir and final_dir.exists():
                shutil.rmtree(final_dir, ignore_errors=True)
            print(f"[BURN-API] drop creation failed: {type(exc).__name__}")
            return _json_response(jsonify, {"success": False, "error": "drop_creation_failed"}, 500)
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)

    @app.route("/api/v1/burn/drops/<token>", methods=["GET", "DELETE"])
    def api_v1_burn_drop(token):
        if request.method == "GET":
            auth, response = api_auth_or_response("drops:read")
        else:
            auth, response = api_auth_or_response("drops:delete")
        if response is not None:
            return response
        db = get_db()
        usage, response = charge_or_response(db, auth, operation=("drops.read" if request.method == "GET" else "drops.delete"))
        if response is not None:
            return response
        owner = "burnapi:" + auth["license_id"]
        row = db.execute("SELECT * FROM burn_drops WHERE public_token=? AND creator_key=?", (token, owner)).fetchone()
        if not row:
            return _json_response(jsonify, {"success": False, "error": "drop_not_found"}, 404)
        if request.method == "DELETE":
            if row["status"] not in ("active", "burned", "expired"):
                return _json_response(jsonify, {"success": False, "error": "drop_state_invalid"}, 409)
            deps["_destroy_drop"](db, row)
            try:
                db.execute("BEGIN IMMEDIATE")
                _queue_webhook_event(db, auth["license_id"], "drop.deleted", {"drop_id": token, "deleted_at": _iso()})
                db.commit()
            except Exception:
                db.rollback()
                # Drop revocation is authoritative; webhook enqueue failure is surfaced
                # in diagnostics and never rolls back deletion or revives the drop.
                print("[BURN-API] webhook enqueue failed: drop.deleted")
            return jsonify({"success": True, "token": token, "revoked": True})
        if row["status"] != "active" or (_parse_dt(row["expires_at"]) or _now()) <= _now():
            return _json_response(jsonify, {"success": False, "error": "drop_expired"}, 410)
        return jsonify({"success": True, "drop": _drop_payload(row), "enc_meta": json.loads(row["enc_meta"] or "{}")})

    @app.route("/api/v1/burn/health", methods=["GET"])
    def api_v1_burn_health():
        """Unauthenticated liveness only; reveals no provider or infrastructure details."""
        return jsonify({"success": True, "service": "ness-burn-public-api", "version": "v1"})



def _webhook_signature(secret: str, timestamp: str, delivery_id: str, event_type: str, endpoint_id: str, body: bytes) -> str:
    """Return the v1 signature binding timestamp, delivery, event, endpoint and exact body."""
    signed = (timestamp.encode("ascii") + b"." + delivery_id.encode("ascii") + b"." +
              event_type.encode("ascii") + b"." + endpoint_id.encode("ascii") + b"." + body)
    return hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()


def _send_webhook_delivery(endpoint, delivery) -> tuple[int, str]:
    """Deliver one webhook over HTTPS to a DNS-pinned, operator-allowlisted host."""
    endpoint_id = str(endpoint["endpoint_id"])
    license_id = str(endpoint["license_id"])
    secret = _decrypt_webhook_secret(endpoint_id, license_id, endpoint["secret_ciphertext"])
    host, path, pinned_ip = _validate_webhook_url(endpoint["url"])
    payload = json.loads(delivery["payload_json"])
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    timestamp = str(int(time.time()))
    delivery_id = str(delivery["delivery_id"])
    event_type = str(delivery["event_type"])
    signature = _webhook_signature(secret, timestamp, delivery_id, event_type, endpoint_id, body)
    connection = _PinnedHTTPSConnection(host, pinned_ip, timeout=float(config.BURN_API_WEBHOOK_TIMEOUT_SEC))
    try:
        connection.request("POST", path, body=body, headers={
            "Content-Type": "application/json",
            "Content-Length": str(len(body)),
            "User-Agent": "NESS-Burn-Webhooks/1.0",
            "X-Ness-Webhook-Endpoint": endpoint_id,
            "X-Ness-Webhook-Event": event_type,
            "X-Ness-Webhook-Delivery": delivery_id,
            "X-Ness-Webhook-Timestamp": timestamp,
            "X-Ness-Webhook-Signature": "v1=" + signature,
            "Idempotency-Key": delivery_id,
        })
        response = connection.getresponse()
        # Drain a bounded amount only; response body is neither logged nor persisted.
        response.read(8192)
        return int(response.status), "http_status"
    finally:
        connection.close()


def process_webhook_outbox(*, db_path: str | Path | None = None, limit: int = 10) -> dict[str, int]:
    """Dispatch a bounded number of due webhooks. Safe to run in every WSGI worker.

    SQLite fenced leases ensure only one process owns a delivery at a time. No
    redirects are followed, no environment proxy is used, and connections are
    pinned to a freshly validated public DNS address while TLS still verifies
    the allowlisted hostname.
    """
    stats = {"claimed": 0, "delivered": 0, "retrying": 0, "dead": 0, "blocked": 0, "cancelled": 0, "pruned": 0}
    path = str(db_path or config.DB_PATH)
    # Sandbox expiry and bounded webhook retention are housekeeping duties, not
    # conditional on whether the operator has enabled outbound webhooks.
    cleanup_conn = sqlite3.connect(path, timeout=5)
    try:
        cleanup_conn.execute("PRAGMA busy_timeout=5000")
        cleanup_conn.execute("PRAGMA foreign_keys=ON")
        cleanup_conn.execute("BEGIN IMMEDIATE")
        now_iso = _iso()
        cleanup_conn.execute("UPDATE burn_api_sandbox_drops SET status='expired' WHERE status='active' AND expires_at<=?", (now_iso,))
        cutoff_sandbox = _iso(_now() - timedelta(days=7))
        stats["pruned"] += max(0, int(cleanup_conn.execute("DELETE FROM burn_api_sandbox_drops WHERE status<>'active' AND expires_at<=?", (cutoff_sandbox,)).rowcount))
        cutoff_daily = (_now() - timedelta(days=30)).date().isoformat()
        stats["pruned"] += max(0, int(cleanup_conn.execute("DELETE FROM burn_api_sandbox_usage_daily WHERE day_utc<?", (cutoff_daily,)).rowcount))
        cutoff_sandbox_keys = _iso(_now() - timedelta(days=7))
        cleanup_conn.execute(
            "DELETE FROM burn_api_sandbox_usage_daily WHERE key_id IN (SELECT key_id FROM burn_api_sandbox_keys WHERE expires_at<? OR revoked_at<?)",
            (cutoff_sandbox_keys, cutoff_sandbox_keys),
        )
        stats["pruned"] += max(0, int(cleanup_conn.execute("DELETE FROM burn_api_sandbox_keys WHERE expires_at<? OR revoked_at<?", (cutoff_sandbox_keys, cutoff_sandbox_keys)).rowcount))
        cutoff_webhooks = _iso(_now() - timedelta(days=30))
        stats["pruned"] += max(0, int(cleanup_conn.execute("DELETE FROM burn_api_webhook_outbox WHERE status IN ('delivered','dead') AND created_at<?", (cutoff_webhooks,)).rowcount))
        cutoff_usage_daily = (_now() - timedelta(days=90)).date().isoformat()
        stats["pruned"] += max(0, int(cleanup_conn.execute("DELETE FROM burn_api_key_usage_daily WHERE day_utc<?", (cutoff_usage_daily,)).rowcount))
        stats["pruned"] += max(0, int(cleanup_conn.execute("DELETE FROM burn_api_key_usage_operations WHERE day_utc<?", (cutoff_usage_daily,)).rowcount))
        cutoff_usage_period = _iso(_now() - timedelta(days=400))
        stats["pruned"] += max(0, int(cleanup_conn.execute("DELETE FROM burn_api_key_usage_period WHERE updated_at<?", (cutoff_usage_period,)).rowcount))
        cleanup_conn.commit()
    except sqlite3.OperationalError:
        cleanup_conn.rollback()
        stats["blocked"] += 1
    finally:
        cleanup_conn.close()
    if not bool(getattr(config, "BURN_API_WEBHOOKS_ENABLED", False)):
        return stats
    try:
        _webhook_encryption_key()
    except RuntimeError:
        stats["blocked"] += 1
        return stats
    max_attempts = int(getattr(config, "BURN_API_WEBHOOK_MAX_ATTEMPTS", 8))
    for _ in range(max(1, min(50, int(limit)))):
        conn = sqlite3.connect(path, timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        delivery = None
        lease_token = secrets.token_urlsafe(24)
        now = _now()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE burn_api_webhook_outbox SET status='pending',lease_token=NULL,lease_until=NULL WHERE status='sending' AND lease_until IS NOT NULL AND lease_until<=?",
                (_iso(now),),
            )
            candidate = conn.execute(
                """SELECT * FROM burn_api_webhook_outbox
                     WHERE status='pending' AND next_attempt_at<=?
                     ORDER BY next_attempt_at ASC,created_at ASC LIMIT 1""",
                (_iso(now),),
            ).fetchone()
            if not candidate:
                conn.commit()
                break
            endpoint = conn.execute(
                "SELECT * FROM burn_api_webhooks WHERE endpoint_id=?",
                (candidate["endpoint_id"],),
            ).fetchone()
            if not endpoint or not endpoint["enabled"]:
                conn.execute("UPDATE burn_api_webhook_outbox SET status='dead',last_error_code='endpoint_disabled' WHERE delivery_id=?", (candidate["delivery_id"],))
                conn.commit()
                stats["dead"] += 1
                continue
            if int(candidate["attempts"]) >= max_attempts:
                conn.execute("UPDATE burn_api_webhook_outbox SET status='dead',last_error_code='attempt_budget_exhausted' WHERE delivery_id=?", (candidate["delivery_id"],))
                conn.commit()
                stats["dead"] += 1
                continue
            conn.execute(
                """UPDATE burn_api_webhook_outbox SET status='sending',attempts=attempts+1,
                   lease_token=?,lease_until=? WHERE delivery_id=? AND status='pending'""",
                (lease_token, _iso(now + timedelta(seconds=60)), candidate["delivery_id"]),
            )
            conn.commit()
            stats["claimed"] += 1
            delivery = conn.execute("SELECT * FROM burn_api_webhook_outbox WHERE delivery_id=?", (candidate["delivery_id"],)).fetchone()
            endpoint = conn.execute("SELECT * FROM burn_api_webhooks WHERE endpoint_id=?", (candidate["endpoint_id"],)).fetchone()
        except Exception:
            conn.rollback()
            stats["blocked"] += 1
            conn.close()
            break
        try:
            status, outcome = _send_webhook_delivery(endpoint, delivery)
            if 200 <= status < 300:
                finalized = conn.execute(
                    """UPDATE burn_api_webhook_outbox SET status='delivered',response_status=?,last_error_code=NULL,
                       delivered_at=?,lease_token=NULL,lease_until=NULL WHERE delivery_id=? AND lease_token=? AND status='sending'""",
                    (status, _iso(), delivery["delivery_id"], lease_token),
                )
                if finalized.rowcount:
                    conn.execute("UPDATE burn_api_webhooks SET last_delivery_at=?,updated_at=? WHERE endpoint_id=?", (_iso(), _iso(), endpoint["endpoint_id"]))
                    stats["delivered"] += 1
                else:
                    # Endpoint disable/revocation may have fenced this worker while
                    # the remote HTTP request was in flight. Never report a stale ack.
                    stats["cancelled"] += 1
                conn.commit()
            else:
                permanent = 400 <= status < 500 and status not in {408, 425, 429}
                attempts = int(delivery["attempts"])
                dead = permanent or attempts >= max_attempts
                retry_at = _now() + timedelta(seconds=min(3600, 2 ** min(attempts, 11)))
                finalized = conn.execute(
                    """UPDATE burn_api_webhook_outbox SET status=?,response_status=?,last_error_code=?,
                       next_attempt_at=?,lease_token=NULL,lease_until=NULL WHERE delivery_id=? AND lease_token=? AND status='sending'""",
                    ("dead" if dead else "pending", status, "http_" + str(status), _iso(retry_at), delivery["delivery_id"], lease_token),
                )
                conn.commit()
                if finalized.rowcount:
                    stats["dead" if dead else "retrying"] += 1
                else:
                    stats["cancelled"] += 1
        except ValueError as exc:
            code = str(exc)[:64]
            attempts = int(delivery["attempts"])
            transient_dns = code in {"webhook_dns_resolution_failed", "webhook_dns_resolution_empty"}
            dead = not transient_dns or attempts >= max_attempts
            retry_at = _now() + timedelta(seconds=min(3600, 2 ** min(attempts, 11)))
            finalized = conn.execute(
                """UPDATE burn_api_webhook_outbox SET status=?,last_error_code=?,next_attempt_at=?,
                   lease_token=NULL,lease_until=NULL WHERE delivery_id=? AND lease_token=? AND status='sending'""",
                ("dead" if dead else "pending", code, _iso(retry_at), delivery["delivery_id"], lease_token),
            )
            conn.commit()
            if finalized.rowcount:
                stats["dead" if dead else "retrying"] += 1
            else:
                stats["cancelled"] += 1
        except Exception as exc:
            attempts = int(delivery["attempts"])
            dead = attempts >= max_attempts
            retry_at = _now() + timedelta(seconds=min(3600, 2 ** min(attempts, 11)))
            finalized = conn.execute(
                """UPDATE burn_api_webhook_outbox SET status=?,last_error_code=?,next_attempt_at=?,
                   lease_token=NULL,lease_until=NULL WHERE delivery_id=? AND lease_token=? AND status='sending'""",
                ("dead" if dead else "pending", type(exc).__name__[:64], _iso(retry_at), delivery["delivery_id"], lease_token),
            )
            conn.commit()
            if finalized.rowcount:
                stats["dead" if dead else "retrying"] += 1
            else:
                stats["cancelled"] += 1
        finally:
            conn.close()
    return stats


def _drop_payload(row) -> dict:
    try:
        files = json.loads(row["files_json"] or "[]")
    except Exception:
        files = []
    return {
        "token": row["public_token"], "plan": row["plan"],
        "created_at": row["created_at"], "expires_at": row["expires_at"],
        "status": row["status"], "max_downloads": int(row["max_downloads"]),
        "download_count": int(row["download_count"]),
        "downloads_remaining": max(0, int(row["max_downloads"]) - int(row["download_count"])),
        "burn_after": bool(row["burn_after"]), "allow_view": bool(row["allow_view"]),
        "allow_download": bool(row["allow_download"]), "total_bytes": int(row["total_bytes"]),
        "files": files, "share_path": f"/burn/d/{row['public_token']}",
    }


def _openapi_document() -> dict:
    """Return the published OpenAPI 3.1 contract from the live route model."""
    error = {
        "type": "object",
        "required": ["success", "error"],
        "properties": {
            "success": {"const": False},
            "error": {"type": "string"},
            "message": {"type": "string"},
        },
    }
    license_credentials = {
        "type": "object",
        "required": ["license_id", "license_secret"],
        "properties": {
            "license_id": {"type": "string", "minLength": 20, "maxLength": 64},
            "license_secret": {"type": "string", "minLength": 43, "maxLength": 43, "writeOnly": True},
        },
    }
    bearer = [{"BurnApiKey": []}]
    sandbox_bearer = [{"BurnSandboxKey": []}]
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "NESS Burn Public API",
            "version": "1.0.0",
            "description": (
                "Paid 30-day Developer API Month entitlement. Payments settle in NCH. "
                "API uploads must be encrypted client-side; link decryption keys remain "
                "in recipient URL fragments and are never sent to this service."
            ),
            "contact": {"name": "NESS Burn API Operations"},
        },
        "servers": [{"url": "/", "description": "Current NESS Suite origin; HTTPS is required in production."}],
        "tags": [
            {"name": "Commercial", "description": "NCH purchase, verification and license management."},
            {"name": "Developer API", "description": "Versioned, license-scoped Burn resources."},
            {"name": "Webhooks", "description": "Signed event subscriptions and delivery lifecycle."},
            {"name": "Sandbox", "description": "Isolated synthetic test environment; never settles NCH or creates production drops."},
        ],
        "components": {
            "securitySchemes": {
                "BurnApiKey": {"type": "http", "scheme": "bearer", "bearerFormat": "nburn_live_<key-id>.<secret>"},
                "BurnSandboxKey": {"type": "http", "scheme": "bearer", "bearerFormat": "nburn_test_<key-id>.<secret>"}
            },
            "schemas": {
                "Error": error,
                "LicenseCredentials": license_credentials,
                "BurnApiCatalog": {
                    "type": "object",
                    "required": ["enabled", "available", "availability_reasons", "plan", "price_nch", "price_status", "settlement_asset", "duration_days", "limits"], 
                    "properties": {
                        "enabled": {"type": "boolean", "description": "Operator sales/API switch."},
                        "available": {"type": "boolean", "description": "True only when every sale-readiness prerequisite is satisfied."},
                        "availability_reasons": {
                            "type": "array", "items": {"type": "string", "enum": [
                                "sales_disabled", "key_pepper_missing",
                                "rate_limit_pepper_missing_or_reused", "price_not_positive",
                                "pricing_oracle_disabled", "pricing_activation_unconfirmed",
                                "subscription_term_invalid", "upload_limit_mismatch",
                                "monthly_quota_below_drop_limit", "treasury_xpub_missing",
                                "treasury_xpub_wallet_id_missing", "treasury_address_missing",
                                "chain_explorer_https_invalid", "nch_price_unavailable",
                            ]},
                            "description": "Safe reason codes; never contains secret values.",
                        },
                        "plan": {"const": "month"}, "label": {"type": "string"},
                        "price_nch": {"type": ["string", "null"], "pattern": "^[0-9]+$"},
                        "price_status": {"type": "string", "enum": ["quoted", "unavailable"]},
                        "settlement_asset": {"const": "NCH"},
                        "duration_days": {"const": 30},
                        "limits": {
                            "type": "object", "properties": {
                                "requests_per_minute": {"type": "integer"},
                                "requests_per_month": {"type": "integer"},
                                "drops_per_month": {"type": "integer"},
                                "bytes_per_month": {"type": "integer"},
                                "max_keys": {"type": "integer"},
                                "max_files_per_drop": {"type": "integer"},
                                "max_drop_bytes": {"type": "integer"},
                            },
                        },
                        "drop_plan": {"const": "month"},
                        "drop_ttl_minutes": {"type": "integer"},
                        "drop_max_size_mb": {"type": "integer"},
                        "drop_max_downloads": {"type": "integer"},
                        "docs_path": {"type": "string"},
                    },
                },
                "PaymentIntentRequest": {
                    "type": "object", "additionalProperties": False,
                    "properties": {
                        "license_id": {"type": "string", "minLength": 20, "maxLength": 64},
                        "license_secret": {"type": "string", "minLength": 43, "maxLength": 43, "writeOnly": True},
                        "checkout_key": {"type": "string", "minLength": 32, "maxLength": 128, "writeOnly": True},
                    },
                    "required": ["checkout_key"],
                    "description": "Send checkout_key plus no license credentials for a new license, or checkout_key plus both credentials for renewal. Repeating the same key for the same device and license resumes the exact intent.",
                },
                "PaymentIntent": {
                    "type": "object", "required": ["success", "intent_id", "license_id", "amount_nch", "pay_address", "expires_at"],
                    "properties": {
                        "success": {"const": True}, "product": {"const": "burn_api"}, "plan": {"const": "month"},
                        "intent_id": {"type": "string"}, "license_id": {"type": "string"},
                        "license_secret": {"type": "string", "writeOnly": True, "description": "Only returned for a new license."},
                        "amount_nch": {"type": "integer", "minimum": 1}, "pay_address": {"type": "string"},
                        "expires_at": {"type": "string", "format": "date-time"},
                        "status": {"type": "string", "enum": ["pending", "paid", "expired", "cancelled"]},
                        "resumed": {"type": "boolean"}, "subscription_days": {"const": 30},
                    },
                },
                "PaymentVerificationRequest": {
                    "type": "object", "required": ["license_id", "license_secret", "intent_id", "tx_hash"],
                    "properties": {
                        "license_id": {"type": "string"}, "license_secret": {"type": "string", "writeOnly": True},
                        "intent_id": {"type": "string"}, "tx_hash": {"type": "string", "pattern": "^[a-fA-F0-9]{64}$"},
                    },
                },
                "ApiKeyIssue": {
                    "type": "object", "required": ["key_id", "api_key", "label", "scopes"],
                    "properties": {
                        "key_id": {"type": "string"}, "api_key": {"type": "string", "writeOnly": True},
                        "label": {"type": "string"}, "scopes": {"type": "array", "items": {"type": "string", "enum": sorted(API_KEY_SCOPES)}},
                    },
                },
                "KeyUsage": {
                    "type": "object", "properties": {
                        "requests": {"type": "integer", "minimum": 0},
                        "drops_created": {"type": "integer", "minimum": 0},
                        "bytes_uploaded": {"type": "integer", "minimum": 0},
                    },
                },
                "WebhookCreateRequest": {
                    "type": "object", "required": ["license_id", "license_secret", "action", "url", "events"],
                    "properties": {
                        "license_id": {"type": "string"}, "license_secret": {"type": "string", "writeOnly": True},
                        "action": {"const": "create"}, "url": {"type": "string", "format": "uri", "pattern": "^https://"},
                        "events": {"type": "array", "minItems": 1, "uniqueItems": True, "items": {"type": "string", "enum": sorted(WEBHOOK_EVENTS - {"ping"})}},
                    },
                },
                "WebhookDelivery": {
                    "type": "object", "properties": {
                        "endpoint_id": {"type": "string"}, "url": {"type": "string", "format": "uri"},
                        "events": {"type": "array", "items": {"type": "string"}}, "enabled": {"type": "boolean"},
                        "pending": {"type": "integer"}, "delivered": {"type": "integer"}, "failed": {"type": "integer"},
                    },
                },
                "SandboxSession": {
                    "type": "object", "required": ["success", "api_key", "expires_at", "mode"],
                    "properties": {"success": {"const": True}, "api_key": {"type": "string", "writeOnly": True}, "expires_at": {"type": "string", "format": "date-time"}, "mode": {"const": "isolated_sandbox"}},
                },
                "SandboxDropRequest": {
                    "type": "object", "additionalProperties": False, "required": ["filename"],
                    "properties": {"filename": {"type": "string", "maxLength": 120}, "size_bytes": {"type": "integer", "minimum": 1, "maximum": 10485760}, "content_type": {"type": "string", "maxLength": 100}},
                    "description": "Metadata-only simulated drop. No file bytes or production storage are accepted.",
                },
                "DropFile": {
                    "type": "object", "properties": {
                        "filename": {"type": "string"}, "size": {"type": "integer"},
                        "content_type": {"type": "string"}, "sha256": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
                    },
                },
                "Drop": {
                    "type": "object", "properties": {
                        "token": {"type": "string"}, "plan": {"const": "month"},
                        "created_at": {"type": "string", "format": "date-time"},
                        "expires_at": {"type": "string", "format": "date-time"},
                        "status": {"type": "string"}, "files": {"type": "array", "items": {"$ref": "#/components/schemas/DropFile"}},
                        "share_path": {"type": "string"}, "total_bytes": {"type": "integer"},
                    },
                },
                "DropCreated": {
                    "type": "object", "required": ["success", "token", "plan", "files", "share_path", "encrypted"],
                    "properties": {
                        "success": {"const": True}, "token": {"type": "string"}, "plan": {"const": "month"},
                        "created_at": {"type": "string", "format": "date-time"}, "expires_at": {"type": "string", "format": "date-time"},
                        "max_downloads": {"type": "integer"}, "files": {"type": "array", "items": {"$ref": "#/components/schemas/DropFile"}},
                        "total_bytes": {"type": "integer"}, "share_path": {"type": "string"}, "encrypted": {"const": True},
                        "enc_meta": {"type": "object"}, "note": {"type": "string"},
                    },
                },
                "DropDetailResponse": {
                    "type": "object", "required": ["success", "drop", "enc_meta"],
                    "properties": {"success": {"const": True}, "drop": {"$ref": "#/components/schemas/Drop"}, "enc_meta": {"type": "object"}},
                },
                "DropListResponse": {
                    "type": "object", "required": ["success", "items", "limit"],
                    "properties": {"success": {"const": True}, "items": {"type": "array", "items": {"$ref": "#/components/schemas/Drop"}}, "limit": {"type": "integer"}, "usage": {"type": "object"}},
                },
                "DropDeleteResponse": {
                    "type": "object", "required": ["success", "token", "revoked"],
                    "properties": {"success": {"const": True}, "token": {"type": "string"}, "revoked": {"const": True}},
                },
            },
            "parameters": {
                "DropToken": {"name": "token", "in": "path", "required": True, "schema": {"type": "string", "minLength": 20, "maxLength": 64}},
            },
        },
        "paths": {
            "/api/burn/api/intent": {
                "post": {
                    "tags": ["Commercial"], "operationId": "createBurnApiMonthIntent", "summary": "Create or renew Developer API Month",
                    "description": "Creates a 15-minute NCH payment intent. New license recovery secret is returned once; store it offline before payment. Price is configured by the operator.",
                    "requestBody": {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/PaymentIntentRequest"}}}},
                    "responses": {
                        "200": {"description": "Unique NCH payment intent", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/PaymentIntent"}}}},
                        "403": {"description": "Invalid license credentials"}, "429": {"description": "Intent rate limit"},
                        "503": {
                            "description": "API sales are disabled or sale readiness has blockers",
                            "content": {"application/json": {"schema": {
                                "type": "object",
                                "required": ["success", "error"],
                                "properties": {
                                    "success": {"const": False},
                                    "error": {"type": "string", "enum": ["api_disabled", "api_sale_not_ready", "api_not_configured"]},
                                    "availability_reasons": {"type": "array", "items": {"type": "string"}},
                                    "message": {"type": "string"},
                                },
                            }}}
                        },
                    },
                }
            },
            "/api/burn/api/verify": {
                "post": {
                    "tags": ["Commercial"], "operationId": "verifyBurnApiMonthPayment", "summary": "Verify an NCH payment and activate the entitlement",
                    "description": "Verifies the supplied transaction against the configured NCH explorer, then rechecks the exact payment amount, receiving address and expiry under a SQLite write lock before atomically claiming the TXID and committing the license, payment, key and webhook outbox. Repeating an already successful verification is side-effect free and never rotates keys. Use the explicit key rotation operation if a one-time key response was lost.",
                    "requestBody": {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/PaymentVerificationRequest"}}}},
                    "responses": {"200": {"description": "Activated, renewed or already verified"}, "400": {"description": "Invalid transaction request"}, "403": {"description": "Invalid recovery credentials"}, "409": {"description": "Transaction already used or verified payment snapshot, amount or state changed"}, "410": {"description": "Payment intent expired"}, "503": {"description": "NCH explorer unavailable"}},
                }
            },
            "/api/burn/api/status": {
                "post": {
                    "tags": ["Commercial"], "operationId": "getBurnApiLicenseStatus", "summary": "Read license and usage status",
                    "requestBody": {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/LicenseCredentials"}}}},
                    "responses": {"200": {"description": "License and period usage"}, "403": {"description": "Invalid recovery credentials"}},
                }
            },
            "/api/burn/api/keys": {
                "post": {
                    "tags": ["Commercial"], "operationId": "manageBurnApiKeys", "summary": "Create, list, revoke or rotate keys; revoke license",
                    "description": "JSON body includes license_id, license_secret and action. Create additionally accepts label and scopes; revoke accepts key_id. Rotate revokes all active keys and returns one new key. Revoke_license is permanent.",
                    "requestBody": {"required": True, "content": {"application/json": {"schema": {"allOf": [{"$ref": "#/components/schemas/LicenseCredentials"}], "properties": {"action": {"type": "string", "enum": ["list", "create", "revoke", "rotate", "revoke_license"]}, "key_id": {"type": "string"}, "label": {"type": "string"}, "scopes": {"type": "array", "items": {"type": "string", "enum": sorted(API_KEY_SCOPES)}}}}}}},
                    "responses": {"200": {"description": "Management operation result; newly issued key appears only once"}, "402": {"description": "Subscription inactive"}, "403": {"description": "Invalid recovery credentials"}, "409": {"description": "Active key limit reached"}},
                }
            },
            "/api/burn/api/webhooks": {
                "post": {
                    "tags": ["Webhooks"],
                    "operationId": "manageBurnApiWebhooks",
                    "summary": "List, create, test or disable signed webhook endpoints",
                    "description": "Management uses license recovery credentials. Create returns the HMAC signing secret once. HTTPS URLs must use an exact operator-allowlisted hostname that resolves only to public IP addresses. Delivery pins the connection to a validated IP and never follows redirects.",
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": {
                            "type": "object",
                            "required": ["license_id", "license_secret", "action"],
                            "properties": {
                                "license_id": {"type": "string"},
                                "license_secret": {"type": "string", "writeOnly": True},
                                "action": {"type": "string", "enum": ["list", "create", "test", "disable"]},
                                "endpoint_id": {"type": "string"},
                                "url": {"type": "string", "format": "uri"},
                                "events": {"type": "array", "items": {"type": "string", "enum": sorted(WEBHOOK_EVENTS - {"ping"})}},
                            },
                        }}}
                    },
                    "responses": {
                        "200": {"description": "Endpoint listing or management result"},
                        "201": {"description": "Endpoint created; signing secret displayed once"},
                        "202": {"description": "Test delivery queued"},
                        "400": {"description": "Invalid or non-allowlisted endpoint"},
                        "402": {"description": "Subscription inactive"},
                        "403": {"description": "Invalid license credentials"},
                        "503": {"description": "Webhook capability disabled or encryption key missing"},
                    },
                }
            },
            "/api/v1/burn/sandbox/session": {
                "post": {
                    "tags": ["Sandbox"],
                    "operationId": "createBurnSandboxSession",
                    "summary": "Create a short-lived isolated test credential",
                    "description": "Operator-controlled feature. No NCH settlement, paid license, real file upload or production Burn drop is created.",
                    "responses": {
                        "201": {"description": "Sandbox bearer key displayed once", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/SandboxSession"}}}},
                        "404": {"description": "Sandbox disabled"},
                        "429": {"description": "Session creation rate limited"},
                    },
                },
                "delete": {
                    "tags": ["Sandbox"],
                    "operationId": "revokeBurnSandboxSession",
                    "summary": "Revoke a sandbox credential and invalidate its synthetic drops",
                    "security": sandbox_bearer,
                    "responses": {
                        "200": {"description": "Credential revoked; repeated calls are idempotent"},
                        "401": {"description": "Invalid sandbox token"},
                        "404": {"description": "Sandbox disabled"},
                    },
                },
            },
            "/api/v1/burn/sandbox/status": {
                "get": {"tags": ["Sandbox"], "operationId": "getBurnSandboxStatus", "security": sandbox_bearer,
                        "responses": {"200": {"description": "Sandbox-only usage and expiry"}, "401": {"description": "Invalid sandbox token"}}}
            },
            "/api/v1/burn/sandbox/drops": {
                "get": {"tags": ["Sandbox"], "operationId": "listBurnSandboxDrops", "security": sandbox_bearer,
                        "responses": {"200": {"description": "Synthetic sandbox records only"}, "401": {"description": "Invalid sandbox token"}}},
                "post": {"tags": ["Sandbox"], "operationId": "createBurnSandboxDrop", "security": sandbox_bearer,
                         "requestBody": {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/SandboxDropRequest"}}}},
                         "responses": {"201": {"description": "Synthetic metadata-only drop"}, "400": {"description": "Invalid sandbox input"}, "429": {"description": "Sandbox daily quota exceeded"}}},
            },
            "/api/v1/burn/sandbox/drops/{drop_id}": {
                "get": {"tags": ["Sandbox"], "operationId": "getBurnSandboxDrop", "security": sandbox_bearer,
                        "parameters": [{"name": "drop_id", "in": "path", "required": True, "schema": {"type": "string"}}],
                        "responses": {"200": {"description": "Synthetic drop details"}, "404": {"description": "Not found"}, "410": {"description": "Expired"}}},
                "delete": {"tags": ["Sandbox"], "operationId": "deleteBurnSandboxDrop", "security": sandbox_bearer,
                           "parameters": [{"name": "drop_id", "in": "path", "required": True, "schema": {"type": "string"}}],
                           "responses": {"200": {"description": "Synthetic drop deleted"}, "404": {"description": "Not found"}}},
            },
            "/api/v1/burn/openapi.json": {"get": {"tags": ["Developer API"], "operationId": "getBurnApiOpenApi", "summary": "Read the OpenAPI contract", "responses": {"200": {"description": "OpenAPI 3.1 document"}}}},
            "/api/v1/burn/catalog": {"get": {"tags": ["Developer API"], "operationId": "getBurnApiCatalog", "summary": "Read public Developer API Month price, availability and quotas", "responses": {"200": {"description": "Public commercial catalog and safe sale-readiness reason codes; contains no credentials", "content": {"application/json": {"schema": {"type": "object", "required": ["success", "product"], "properties": {"success": {"const": True}, "product": {"$ref": "#/components/schemas/BurnApiCatalog"}}}}}}, "429": {"description": "Rate limit"}}}},
            "/api/v1/burn/health": {"get": {"tags": ["Developer API"], "operationId": "burnApiLiveness", "summary": "Public liveness only", "responses": {"200": {"description": "Process is serving requests"}}}},
            "/api/v1/burn/status": {
                "get": {"tags": ["Developer API"], "operationId": "getBurnApiUsage", "security": bearer, "summary": "Read current license usage and limits", "responses": {"200": {"description": "License and quotas"}, "401": {"description": "Invalid API key"}, "402": {"description": "Subscription inactive"}, "429": {"description": "Quota or rate limit"}}}
            },
            "/api/v1/burn/drops": {
                "get": {
                    "tags": ["Developer API"], "operationId": "listBurnDrops", "security": bearer, "summary": "List active drops owned by this license",
                    "parameters": [{"name": "limit", "in": "query", "schema": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20}}, {"name": "before", "in": "query", "schema": {"type": "string", "maxLength": 64, "format": "date-time"}}],
                    "responses": {"200": {"description": "Owned active drops", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/DropListResponse"}}}}, "401": {"description": "Invalid API key"}, "403": {"description": "Missing drops:read scope"}, "429": {"description": "Quota or rate limit"}},
                },
                "post": {
                    "tags": ["Developer API"], "operationId": "createBurnDrop", "security": bearer, "summary": "Create a client-encrypted Month drop",
                    "description": "API v1 accepts link-mode envelope only. The AES-GCM link key must remain client-side and be appended to the share URL fragment. The server does not receive it.",
                    "parameters": [{"name": "Idempotency-Key", "in": "header", "required": True, "description": "Unique key for this logical upload. Repeating the exact same ciphertext/envelope/policy returns the original result without creating or charging a second drop; reusing the key with a different request returns 409.", "schema": {"type": "string", "minLength": 16, "maxLength": 128, "pattern": "^[A-Za-z0-9._:-]+$"}}],
                    "requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {"type": "object", "required": ["files", "enc_meta"], "properties": {"files": {"type": "array", "items": {"type": "string", "format": "binary"}}, "enc_meta": {"type": "string", "description": "JSON serialized Burn v1 AES-GCM-256 link envelope"}, "allow_view": {"type": "string", "enum": ["0", "1"], "default": "1"}, "allow_download": {"type": "string", "enum": ["0", "1"], "default": "1"}, "burn_after": {"type": "string", "enum": ["0", "1"], "default": "0"}}}}}},
                    "responses": {"201": {"description": "Drop created or idempotently replayed", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/DropCreated"}}}}, "400": {"description": "Invalid multipart request or encryption envelope"}, "401": {"description": "Invalid API key or authorization changed during upload"}, "402": {"description": "Subscription inactive"}, "403": {"description": "Missing drops:write scope"}, "413": {"description": "Request too large"}, "409": {"description": "Idempotency key reused with a different request"}, "429": {"description": "Quota or rate limit"}, "503": {"description": "Storage unavailable"}},
                },
            },
            "/api/v1/burn/drops/{token}": {
                "get": {"tags": ["Developer API"], "operationId": "getBurnDrop", "security": bearer, "summary": "Get metadata for an owned drop", "parameters": [{"$ref": "#/components/parameters/DropToken"}], "responses": {"200": {"description": "Drop metadata", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/DropDetailResponse"}}}}, "401": {"description": "Invalid API key"}, "403": {"description": "Missing drops:read scope"}, "404": {"description": "Drop not found"}, "410": {"description": "Drop expired"}}},
                "delete": {"tags": ["Developer API"], "operationId": "deleteBurnDrop", "security": bearer, "summary": "Destroy an owned drop", "parameters": [{"$ref": "#/components/parameters/DropToken"}], "responses": {"200": {"description": "Drop destroyed", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/DropDeleteResponse"}}}}, "401": {"description": "Invalid API key"}, "403": {"description": "Missing drops:delete scope"}, "404": {"description": "Drop not found"}, "409": {"description": "Invalid drop state"}}},
            },
        },
    }

