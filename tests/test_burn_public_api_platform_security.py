"""Focused non-Flask security and lifecycle tests for Burn Developer Platform."""
from __future__ import annotations

import hashlib
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
import hmac
import json
import multiprocessing
import socket
import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest

import config
import burn_public_api as api


def _process_rate_hit(args):
    db_path, key, pepper = args
    config.DB_PATH = str(db_path)
    config.BURN_API_KEY_PEPPER = "process-api-key-pepper-at-least-32-bytes"
    config.BURN_API_RATE_LIMIT_PEPPER = pepper
    return api._persistent_rate_ok(key, 20, 60)


def _db(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _license_and_endpoint(conn, *, license_id="lic_platform_01", endpoint_id="endpoint_platform_01", created_at=None):
    now = api._now()
    created_at = created_at or api._iso(now)
    conn.execute(
        "INSERT INTO burn_api_licenses(license_id,secret_hash,status,created_at,activated_at,billing_anchor_at,expires_at) VALUES(?,?, 'active',?,?,?,?)",
        (license_id, "a" * 64, created_at, created_at, created_at, api._iso(now + timedelta(days=30))),
    )
    conn.execute(
        "INSERT INTO burn_api_webhooks(endpoint_id,license_id,url,secret_ciphertext,events_json,enabled,created_at,updated_at) VALUES(?,?,?,?,?,1,?,?)",
        (endpoint_id, license_id, "https://hooks.example.test/events", "encrypted-placeholder", '["drop.created"]', created_at, created_at),
    )
    return license_id, endpoint_id


def _queue(conn, license_id, endpoint_id, *, delivery_id="delivery_platform_01", status="pending", created_at=None):
    now = api._now()
    created_at = created_at or api._iso(now)
    conn.execute(
        "INSERT INTO burn_api_webhook_outbox(delivery_id,endpoint_id,license_id,event_type,payload_json,created_at,status,attempts,next_attempt_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (delivery_id, endpoint_id, license_id, "drop.created", json.dumps({"id": delivery_id, "type": "drop.created", "data": {"drop_id": "drop-test"}}), created_at, status, 0, api._iso(now - timedelta(seconds=1))),
    )


def test_persistent_rate_limiter_is_atomic_across_threads_and_hides_bucket_keys(tmp_path, monkeypatch):
    db_path = tmp_path / "rate-limit.sqlite3"
    api._init_schema(db_path)
    monkeypatch.setattr(config, "DB_PATH", str(db_path))
    monkeypatch.setattr(config, "BURN_API_KEY_PEPPER", "rate-limit-api-key-pepper-at-least-32-bytes")
    monkeypatch.setattr(config, "BURN_API_RATE_LIMIT_PEPPER", "rate-limit-test-pepper-at-least-32-bytes")

    def hit(_index):
        return api._persistent_rate_ok("client-ip:203.0.113.9", 40, 60)

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(hit, range(160)))
    assert sum(results) == 40

    conn = _db(db_path)
    rows = conn.execute("SELECT bucket_hash,tokens,capacity FROM burn_api_rate_buckets").fetchall()
    conn.close()
    assert len(rows) == 1
    assert len(rows[0]["bucket_hash"]) == 64
    assert "203.0.113.9" not in rows[0]["bucket_hash"]
    assert rows[0]["capacity"] == 40
    assert 0.0 <= rows[0]["tokens"] < 1.0


def test_persistent_rate_limiter_is_shared_between_processes(tmp_path, monkeypatch):
    db_path = tmp_path / "rate-processes.sqlite3"
    api._init_schema(db_path)
    pepper = "rate-limit-process-pepper-at-least-32-bytes"
    monkeypatch.setattr(config, "BURN_API_KEY_PEPPER", "process-api-key-pepper-at-least-32-bytes")
    monkeypatch.setattr(config, "BURN_API_RATE_LIMIT_PEPPER", pepper)
    args = [(str(db_path), "global:burn-api-intent", pepper)] * 100
    with ProcessPoolExecutor(max_workers=8, mp_context=multiprocessing.get_context("fork")) as pool:
        results = list(pool.map(_process_rate_hit, args))
    assert sum(results) == 20


def test_persistent_rate_limiter_refills_smoothly_and_fails_closed(tmp_path, monkeypatch):
    db_path = tmp_path / "rate-refill.sqlite3"
    api._init_schema(db_path)
    monkeypatch.setattr(config, "BURN_API_KEY_PEPPER", "rate-limit-api-key-pepper-at-least-32-bytes")
    monkeypatch.setattr(config, "BURN_API_RATE_LIMIT_PEPPER", "rate-limit-test-pepper-at-least-32-bytes")

    assert api._persistent_rate_ok("bucket-a", 2, 60, db_path=db_path, now=1000.0)
    assert api._persistent_rate_ok("bucket-a", 2, 60, db_path=db_path, now=1000.0)
    assert not api._persistent_rate_ok("bucket-a", 2, 60, db_path=db_path, now=1000.0)
    assert api._persistent_rate_ok("bucket-a", 2, 60, db_path=db_path, now=1030.0)
    assert not api._persistent_rate_ok("bucket-a", 2, 60, db_path=db_path, now=1030.0)
    # A backwards wall-clock adjustment must not mint fresh tokens.
    assert not api._persistent_rate_ok("bucket-a", 2, 60, db_path=db_path, now=900.0)
    assert not api._persistent_rate_ok("bucket-a", 2, 60, db_path=db_path, now=1030.0)
    assert api._persistent_rate_ok("bucket-a", 2, 60, db_path=db_path, now=1060.0)

    monkeypatch.setattr(config, "BURN_API_RATE_LIMIT_PEPPER", "short")
    assert not api._persistent_rate_ok("bucket-b", 2, 60, db_path=db_path, now=1030.0)
    monkeypatch.setattr(config, "BURN_API_RATE_LIMIT_PEPPER", "rate-limit-api-key-pepper-at-least-32-bytes")
    monkeypatch.setattr(config, "BURN_API_KEY_PEPPER", "rate-limit-api-key-pepper-at-least-32-bytes")
    assert not api._persistent_rate_ok("bucket-c", 2, 60, db_path=db_path, now=1030.0)
    assert not api._persistent_rate_ok("bucket-d", 2, 60, db_path=tmp_path / "missing" / "rate.sqlite3", now=1030.0)


def test_invalid_bearer_attempts_are_throttled_before_database_lookup(monkeypatch):
    monkeypatch.setattr(config, "BURN_API_ENABLED", True)
    calls = []

    class Request:
        headers = {"Authorization": "Bearer malformed-token"}

    class Database:
        def execute(self, *_args, **_kwargs):
            raise AssertionError("invalid bearer must be throttled before credential lookup")

    def rate_ok(key, *, limit, window):
        calls.append((key, limit, window))
        return key != "burn_public_api_ip"

    auth, error = api._authenticate(Request(), Database(), {
        "_rate_ok": rate_ok,
        "_rate_key": lambda value: value,
        "_rate_global": lambda key, *, limit, window: calls.append(("global:" + key, limit, window)) or True,
    })
    assert auth is None
    assert error == ("rate_limited", 429)
    assert calls == [
        ("global:burn_public_api", 600, 60),
        ("burn_public_api_ip", 180, 60),
    ]


def test_webhook_secret_encryption_is_authenticated_and_tenant_bound(monkeypatch):
    monkeypatch.setattr(config, "BURN_API_WEBHOOK_ENCRYPTION_KEY", "ab" * 32)
    encrypted = api._encrypt_webhook_secret("endpoint-a", "license-a", "whsec-test-secret")
    assert api._decrypt_webhook_secret("endpoint-a", "license-a", encrypted) == "whsec-test-secret"
    with pytest.raises(Exception):
        api._decrypt_webhook_secret("endpoint-b", "license-a", encrypted)
    with pytest.raises(Exception):
        api._decrypt_webhook_secret("endpoint-a", "license-b", encrypted)


def test_webhook_encryption_key_requires_exact_256_bit_hex(monkeypatch):
    monkeypatch.setattr(config, "BURN_API_WEBHOOK_ENCRYPTION_KEY", "x" * 64)
    with pytest.raises(RuntimeError):
        api._webhook_encryption_key()
    monkeypatch.setattr(config, "BURN_API_WEBHOOK_ENCRYPTION_KEY", "ab" * 32)
    assert len(api._webhook_encryption_key()) == 32


def test_webhook_url_rejects_non_https_unlisted_private_and_malformed_targets(monkeypatch):
    monkeypatch.setattr(config, "BURN_API_WEBHOOK_ALLOWED_HOSTS", {"hooks.example.test"})
    monkeypatch.setattr(api.socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))])
    assert api._validate_webhook_url("https://hooks.example.test/events")[0] == "hooks.example.test"
    assert api._validate_webhook_url("https://hooks.example.test") == ("hooks.example.test", "/", "8.8.8.8")
    for bad in (
        "http://hooks.example.test/events",
        "https://evil.example.test/events",
        "https://user@hooks.example.test/events",
        "https://hooks.example.test:444/events",
        "https://hooks.example.test/events?token=x",
        "https://hooks.example.test/events#fragment",
        "https://hooks.example.test:bad/events",
        "https://hooks.example.test/events\r\nX-Evil: yes",
        "https://8.8.8.8/events",
    ):
        with pytest.raises(ValueError):
            api._validate_webhook_url(bad)
    monkeypatch.setattr(api.socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))])
    with pytest.raises(ValueError, match="non_public"):
        api._validate_webhook_url("https://hooks.example.test/events")


def test_webhook_signature_binds_endpoint_event_delivery_timestamp_and_exact_body():
    secret = "whsec_example_secret"
    timestamp = "1799999999"
    delivery = "delivery-123"
    event = "drop.created"
    endpoint = "endpoint-456"
    body = b'{"id":"delivery-123","type":"drop.created"}'
    expected_message = b".".join([timestamp.encode(), delivery.encode(), event.encode(), endpoint.encode(), body])
    expected = hmac.new(secret.encode(), expected_message, hashlib.sha256).hexdigest()
    assert api._webhook_signature(secret, timestamp, delivery, event, endpoint, body) == expected
    assert api._webhook_signature(secret, timestamp, delivery, "drop.deleted", endpoint, body) != expected
    assert api._webhook_signature(secret, timestamp, delivery, event, "endpoint-other", body) != expected
    assert api._webhook_signature(secret, timestamp, delivery, event, endpoint, body + b" ") != expected


def test_api_key_usage_is_attributed_by_key_period_day_and_operation(tmp_path):
    db_path = tmp_path / "usage.sqlite3"
    api._init_schema(db_path)
    conn = _db(db_path)
    now = api._now()
    license_id = "lic_usage_01"
    key_id = "key_usage_01"
    stamp = api._iso(now)
    conn.execute(
        "INSERT INTO burn_api_licenses(license_id,secret_hash,status,created_at,activated_at,billing_anchor_at,expires_at) VALUES(?,?, 'active',?,?,?,?)",
        (license_id, "b" * 64, stamp, stamp, stamp, api._iso(now + timedelta(days=30))),
    )
    conn.execute(
        "INSERT INTO burn_api_keys(key_id,license_id,key_hash,label,scopes_json,created_at) VALUES(?,?,?,?,?,?)",
        (key_id, license_id, "c" * 64, "integration", '["drops:read"]', stamp),
    )
    api._record_key_usage(conn, {"license_id": license_id, "key_id": key_id}, now, requests=3, drops=1, byte_count=4096, operation="drops.create")
    period = conn.execute("SELECT * FROM burn_api_key_usage_period WHERE key_id=?", (key_id,)).fetchone()
    daily = conn.execute("SELECT * FROM burn_api_key_usage_daily WHERE key_id=?", (key_id,)).fetchone()
    operation = conn.execute("SELECT * FROM burn_api_key_usage_operations WHERE key_id=?", (key_id,)).fetchone()
    assert (period["requests"], period["drops_created"], period["bytes_uploaded"]) == (3, 1, 4096)
    assert (daily["requests"], daily["drops_created"]) == (3, 1)
    assert operation["operation"] == "drops.create" and operation["requests"] == 3
    conn.close()


def test_webhook_dispatch_delivers_with_fenced_lease(tmp_path, monkeypatch):
    db_path = tmp_path / "dispatch.sqlite3"
    api._init_schema(db_path)
    conn = _db(db_path)
    license_id, endpoint_id = _license_and_endpoint(conn)
    _queue(conn, license_id, endpoint_id)
    conn.commit()
    conn.close()
    monkeypatch.setattr(config, "BURN_API_WEBHOOKS_ENABLED", True)
    monkeypatch.setattr(config, "BURN_API_WEBHOOK_ENCRYPTION_KEY", "cd" * 32)
    monkeypatch.setattr(config, "BURN_API_WEBHOOK_MAX_ATTEMPTS", 3)
    monkeypatch.setattr(api, "_send_webhook_delivery", lambda endpoint, delivery: (204, "http_status"))
    stats = api.process_webhook_outbox(db_path=db_path, limit=1)
    assert stats["claimed"] == 1 and stats["delivered"] == 1
    conn = _db(db_path)
    row = conn.execute("SELECT * FROM burn_api_webhook_outbox WHERE delivery_id='delivery_platform_01'").fetchone()
    assert row["status"] == "delivered"
    assert row["lease_token"] is None and row["lease_until"] is None
    conn.close()


def test_webhook_dispatch_bounded_retries_and_dead_letter(tmp_path, monkeypatch):
    db_path = tmp_path / "retry.sqlite3"
    api._init_schema(db_path)
    conn = _db(db_path)
    license_id, endpoint_id = _license_and_endpoint(conn)
    _queue(conn, license_id, endpoint_id, delivery_id="delivery_retry_01")
    conn.commit()
    conn.close()
    monkeypatch.setattr(config, "BURN_API_WEBHOOKS_ENABLED", True)
    monkeypatch.setattr(config, "BURN_API_WEBHOOK_ENCRYPTION_KEY", "de" * 32)
    monkeypatch.setattr(config, "BURN_API_WEBHOOK_MAX_ATTEMPTS", 2)
    monkeypatch.setattr(api, "_send_webhook_delivery", lambda endpoint, delivery: (503, "http_status"))
    first = api.process_webhook_outbox(db_path=db_path, limit=1)
    assert first["retrying"] == 1
    conn = _db(db_path)
    conn.execute("UPDATE burn_api_webhook_outbox SET next_attempt_at=? WHERE delivery_id=?", (api._iso(api._now() - timedelta(seconds=1)), "delivery_retry_01"))
    conn.commit()
    conn.close()
    second = api.process_webhook_outbox(db_path=db_path, limit=1)
    assert second["dead"] == 1
    conn = _db(db_path)
    row = conn.execute("SELECT status,attempts,last_error_code FROM burn_api_webhook_outbox WHERE delivery_id=?", ("delivery_retry_01",)).fetchone()
    assert row["status"] == "dead" and row["attempts"] == 2 and row["last_error_code"] == "http_503"
    conn.close()


def test_sandbox_and_webhook_housekeeping_run_when_webhooks_disabled(tmp_path, monkeypatch):
    db_path = tmp_path / "cleanup.sqlite3"
    api._init_schema(db_path)
    conn = _db(db_path)
    license_id, endpoint_id = _license_and_endpoint(conn, license_id="lic_cleanup_01", endpoint_id="endpoint_cleanup_01")
    old = api._iso(api._now() - timedelta(days=31))
    _queue(conn, license_id, endpoint_id, delivery_id="delivery_old_01", status="delivered", created_at=old)
    conn.execute("UPDATE burn_api_webhook_outbox SET delivered_at=? WHERE delivery_id=?", (old, "delivery_old_01"))
    conn.execute("INSERT INTO burn_api_sandbox_keys(key_id,key_hash,created_at,expires_at) VALUES('sandbox_cleanup_01','x',?,?)", (old, old))
    conn.execute("INSERT INTO burn_api_sandbox_drops(drop_id,key_id,metadata_json,created_at,expires_at,status) VALUES('sandbox_drop_old','sandbox_cleanup_01','{}',?,?, 'expired')", (old, old))
    conn.execute("INSERT INTO burn_api_sandbox_usage_daily(key_id,day_utc,updated_at) VALUES(?,?,?)", ("sandbox_cleanup_01", "2020-01-01", old))
    conn.commit()
    conn.close()
    monkeypatch.setattr(config, "BURN_API_WEBHOOKS_ENABLED", False)
    stats = api.process_webhook_outbox(db_path=db_path, limit=1)
    assert stats["pruned"] >= 1
    conn = _db(db_path)
    assert conn.execute("SELECT 1 FROM burn_api_webhook_outbox WHERE delivery_id='delivery_old_01'").fetchone() is None
    assert conn.execute("SELECT 1 FROM burn_api_sandbox_drops WHERE drop_id='sandbox_drop_old'").fetchone() is None
    assert conn.execute("SELECT 1 FROM burn_api_sandbox_usage_daily WHERE day_utc='2020-01-01'").fetchone() is None
    conn.close()


def test_sandbox_pepper_is_separate_from_paid_api_pepper(monkeypatch):
    monkeypatch.setattr(config, "BURN_API_SANDBOX_PEPPER", "sandbox-pepper-material-which-is-not-prod")
    monkeypatch.setattr(config, "BURN_API_KEY_PEPPER", "production-api-pepper-material-which-is-separate")
    token = "nburn_test_key.secret"
    digest = api._sandbox_key_digest(token)
    assert digest != api._digest("api-key", token)
    assert len(digest) == 64


def test_live_openapi_exposes_developer_platform_features():
    spec = api._openapi_document()
    assert spec["openapi"] == "3.1.0"
    assert "/api/burn/api/webhooks" in spec["paths"]
    assert "post" in spec["paths"]["/api/v1/burn/sandbox/session"]
    assert "delete" in spec["paths"]["/api/v1/burn/sandbox/session"]
    assert spec["paths"]["/api/v1/burn/sandbox/session"]["delete"]["security"] == [{"BurnSandboxKey": []}]
    assert "/api/v1/burn/sandbox/drops" in spec["paths"]
    assert "BurnSandboxKey" in spec["components"]["securitySchemes"]


def test_disabled_endpoint_fences_worker_that_returns_after_disable(tmp_path, monkeypatch):
    db_path = tmp_path / "disable-race.sqlite3"
    api._init_schema(db_path)
    conn = _db(db_path)
    license_id, endpoint_id = _license_and_endpoint(conn, license_id="lic_race_01", endpoint_id="endpoint_race_01")
    _queue(conn, license_id, endpoint_id, delivery_id="delivery_race_01")
    conn.commit()
    conn.close()
    monkeypatch.setattr(config, "BURN_API_WEBHOOKS_ENABLED", True)
    monkeypatch.setattr(config, "BURN_API_WEBHOOK_ENCRYPTION_KEY", "ef" * 32)

    def disable_while_in_flight(_endpoint, _delivery):
        racing = _db(db_path)
        racing.execute("BEGIN IMMEDIATE")
        racing.execute("UPDATE burn_api_webhooks SET enabled=0 WHERE endpoint_id=?", (endpoint_id,))
        racing.execute("UPDATE burn_api_webhook_outbox SET status='dead',last_error_code='endpoint_disabled',lease_token=NULL,lease_until=NULL WHERE endpoint_id=? AND status IN ('pending','sending')", (endpoint_id,))
        racing.commit()
        racing.close()
        return 204, "http_status"

    monkeypatch.setattr(api, "_send_webhook_delivery", disable_while_in_flight)
    stats = api.process_webhook_outbox(db_path=db_path, limit=1)
    assert stats["cancelled"] == 1 and stats["delivered"] == 0
    conn = _db(db_path)
    row = conn.execute("SELECT status,last_error_code,lease_token FROM burn_api_webhook_outbox WHERE delivery_id='delivery_race_01'").fetchone()
    assert row["status"] == "dead" and row["last_error_code"] == "endpoint_disabled" and row["lease_token"] is None
    conn.close()


def test_webhook_receiver_reference_rejects_replay_and_body_substitution(tmp_path, monkeypatch):
    from examples import ness_burn_webhook_receiver as receiver
    import time

    endpoint_id = "endpoint-ref-001"
    secret = "whsec_receiver_test_secret_material"
    monkeypatch.setattr(receiver, "ENDPOINT_ID", endpoint_id)
    monkeypatch.setattr(receiver, "SIGNING_SECRET", secret)
    monkeypatch.setattr(receiver, "DB_PATH", tmp_path / "receiver.sqlite3")
    receiver.init_db()
    timestamp = str(int(time.time()))
    delivery_id = "delivery-ref-0001"
    event_type = "drop.created"
    body = json.dumps({"id": delivery_id, "type": event_type, "data": {"drop_id": "drop-1"}}, separators=(",", ":")).encode()
    headers = {
        "X-Ness-Webhook-Endpoint": endpoint_id,
        "X-Ness-Webhook-Event": event_type,
        "X-Ness-Webhook-Delivery": delivery_id,
        "X-Ness-Webhook-Timestamp": timestamp,
        "X-Ness-Webhook-Signature": "v1=" + api._webhook_signature(secret, timestamp, delivery_id, event_type, endpoint_id, body),
    }
    assert receiver.verify_and_record(headers, body) == (True, False)
    assert receiver.verify_and_record(headers, body) == (True, True)

    substituted = json.dumps({"id": delivery_id, "type": event_type, "data": {"drop_id": "other-drop"}}, separators=(",", ":")).encode()
    forged = dict(headers)
    forged["X-Ness-Webhook-Signature"] = "v1=" + api._webhook_signature(secret, timestamp, delivery_id, event_type, endpoint_id, substituted)
    with pytest.raises(ValueError, match="different content"):
        receiver.verify_and_record(forged, substituted)


def test_webhook_unique_endpoint_url_is_enforced_per_license(tmp_path):
    db_path = tmp_path / "unique-endpoint.sqlite3"
    api._init_schema(db_path)
    conn = _db(db_path)
    license_id, _endpoint_id = _license_and_endpoint(conn, license_id="lic_unique_01", endpoint_id="endpoint_unique_01")
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO burn_api_webhooks(endpoint_id,license_id,url,secret_ciphertext,events_json,enabled,created_at,updated_at) VALUES(?,?,?,?,?,1,?,?)",
            ("endpoint_unique_02", license_id, "https://hooks.example.test/events", "cipher", '["drop.created"]', api._iso(), api._iso()),
        )
    conn.rollback()
    # A disabled endpoint may be recreated with a fresh secret, but two active
    # endpoints for the same URL are never allowed concurrently.
    conn.execute("UPDATE burn_api_webhooks SET enabled=0 WHERE endpoint_id='endpoint_unique_01'")
    conn.execute(
        "INSERT INTO burn_api_webhooks(endpoint_id,license_id,url,secret_ciphertext,events_json,enabled,created_at,updated_at) VALUES(?,?,?,?,?,1,?,?)",
        ("endpoint_unique_02", license_id, "https://hooks.example.test/events", "cipher-new", '["drop.created"]', api._iso(), api._iso()),
    )
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM burn_api_webhooks WHERE license_id=? AND url=? AND enabled=1", (license_id, "https://hooks.example.test/events")).fetchone()[0] == 1
    conn.close()


def test_webhook_and_sandbox_secret_material_must_be_independent(monkeypatch):
    monkeypatch.setattr(config, "BURN_API_KEY_PEPPER", "paid-api-pepper-distinct-secret-material")
    monkeypatch.setattr(config, "BURN_API_WEBHOOK_ENCRYPTION_KEY", "ab" * 32)
    monkeypatch.setattr(config, "BURN_API_SANDBOX_PEPPER", "ab" * 32)
    with pytest.raises(RuntimeError, match="independent"):
        api._sandbox_pepper()
    monkeypatch.setattr(config, "BURN_API_SANDBOX_PEPPER", "sandbox-secret-material-distinct-012345")
    monkeypatch.setattr(config, "BURN_API_WEBHOOK_ENCRYPTION_KEY", "65" * 32)
    monkeypatch.setattr(config, "BURN_API_KEY_PEPPER", "65" * 32)
    with pytest.raises(RuntimeError, match="independent"):
        api._webhook_encryption_key()


def test_housekeeping_removes_expired_sandbox_key_without_foreign_key_leaks(tmp_path, monkeypatch):
    db_path = tmp_path / "sandbox-key-retention.sqlite3"
    api._init_schema(db_path)
    conn = _db(db_path)
    old = api._iso(api._now() - timedelta(days=10))
    expiry = api._iso(api._now() - timedelta(days=8))
    conn.execute("INSERT INTO burn_api_sandbox_keys(key_id,key_hash,created_at,expires_at) VALUES(?,?,?,?)", ("sandbox_expired_01", "x", old, expiry))
    conn.execute("INSERT INTO burn_api_sandbox_usage_daily(key_id,day_utc,updated_at) VALUES(?,?,?)", ("sandbox_expired_01", (api._now() - timedelta(days=9)).date().isoformat(), old))
    conn.commit()
    conn.close()
    monkeypatch.setattr(config, "BURN_API_WEBHOOKS_ENABLED", False)
    stats = api.process_webhook_outbox(db_path=db_path, limit=1)
    assert stats["pruned"] >= 1
    conn = _db(db_path)
    assert conn.execute("SELECT 1 FROM burn_api_sandbox_keys WHERE key_id='sandbox_expired_01'").fetchone() is None
    assert conn.execute("SELECT 1 FROM burn_api_sandbox_usage_daily WHERE key_id='sandbox_expired_01'").fetchone() is None
    conn.close()


def test_revoked_license_recovery_secret_remains_valid_for_non_activating_management(monkeypatch, tmp_path):
    db_path = tmp_path / "revoked-management.sqlite3"
    api._init_schema(db_path)
    monkeypatch.setattr(config, "BURN_API_KEY_PEPPER", "paid-api-pepper-material-long-enough-for-tests")
    license_id = "license_revoked_0123456789"
    recovery = "R" * 43
    conn = _db(db_path)
    now = api._now()
    stamp = api._iso(now)
    conn.execute(
        "INSERT INTO burn_api_licenses(license_id,secret_hash,status,created_at,revoked_at) VALUES(?,?,'revoked',?,?)",
        (license_id, api._digest("license", recovery), stamp, stamp),
    )
    authenticated = api._management_license_auth(conn, license_id, recovery)
    assert authenticated is not None and authenticated["status"] == "revoked"
    assert api._license_secret_ok(conn, license_id, recovery) is None
    assert not api._license_active(authenticated)
    conn.close()


def test_revoke_sandbox_session_is_idempotent_and_invalidates_only_synthetic_drops(tmp_path):
    db_path = tmp_path / "sandbox-revoke.sqlite3"
    api._init_schema(db_path)
    conn = _db(db_path)
    conn.execute("CREATE TABLE burn_drops(id TEXT PRIMARY KEY, marker TEXT NOT NULL)")
    conn.execute("INSERT INTO burn_drops(id,marker) VALUES('production-drop-sentinel','untouched')")
    now = api._iso(api._now())
    conn.execute(
        "INSERT INTO burn_api_sandbox_keys(key_id,key_hash,created_at,expires_at) VALUES(?,?,?,?)",
        ("sandbox_revoke_01", "a" * 64, now, api._iso(api._now() + timedelta(hours=1))),
    )
    conn.execute(
        "INSERT INTO burn_api_sandbox_drops(drop_id,key_id,metadata_json,created_at,expires_at,status) VALUES(?,?,?,?,?,'active')",
        ("sbx_sandbox_revoke_0001", "sandbox_revoke_01", '{"filename":"fake.txt"}', now, api._iso(api._now() + timedelta(hours=1))),
    )
    conn.commit()
    assert api._revoke_sandbox_session(conn, "sandbox_revoke_01") is True
    assert api._revoke_sandbox_session(conn, "sandbox_revoke_01") is False
    key = conn.execute("SELECT revoked_at FROM burn_api_sandbox_keys WHERE key_id=?", ("sandbox_revoke_01",)).fetchone()
    drop = conn.execute("SELECT status FROM burn_api_sandbox_drops WHERE drop_id=?", ("sbx_sandbox_revoke_0001",)).fetchone()
    assert key["revoked_at"]
    assert drop["status"] == "deleted"
    assert conn.execute("SELECT marker FROM burn_drops WHERE id='production-drop-sentinel'").fetchone()[0] == "untouched"
    conn.close()


def test_sandbox_template_exposes_explicit_revoke_and_webhook_operator_state():
    template = Path("templates/burn.html").read_text(encoding="utf-8")
    assert 'id="btn-revoke-burn-api-sandbox-key"' in template
    assert "Webhook delivery is disabled by the operator" in template
