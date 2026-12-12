from datetime import datetime, timedelta, timezone
import sqlite3
import os
import subprocess
import sys

import app
from payment_security import payment_intent_is_live, payment_intent_can_be_verified


def test_payment_intent_lifecycle_accepts_valid_utc_values():
    now = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)
    intent = {
        "created_at": (now - timedelta(minutes=1)).isoformat(),
        "expires_at": (now + timedelta(minutes=14)).isoformat(),
    }
    assert payment_intent_is_live(intent, now=now)


def test_payment_intent_lifecycle_accepts_legacy_naive_utc_values():
    now = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)
    intent = {
        "created_at": "2026-11-24T11:59:00",
        "expires_at": "2026-11-24T12:15:00",
    }
    assert payment_intent_is_live(intent, now=now)


def test_payment_intent_expiration_boundary_is_closed():
    now = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)
    intent = {
        "created_at": (now - timedelta(minutes=15)).isoformat(),
        "expires_at": now.isoformat(),
    }
    assert not payment_intent_is_live(intent, now=now)


def test_payment_intent_rejects_malformed_missing_or_inverted_timestamps():
    now = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)
    assert not payment_intent_is_live(None, now=now)
    assert not payment_intent_is_live({"created_at": now.isoformat()}, now=now)
    assert not payment_intent_is_live({"created_at": "garbage", "expires_at": "2099-01-01T00:00:00Z"}, now=now)
    assert not payment_intent_is_live({
        "created_at": (now + timedelta(minutes=5)).isoformat(),
        "expires_at": (now + timedelta(minutes=4)).isoformat(),
    }, now=now)


def test_database_connections_use_full_synchronous_durability(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "DB_PATH", str(tmp_path / "durability.sqlite3"))
    db = app._open_db()
    try:
        assert db.execute("PRAGMA synchronous").fetchone()[0] == 2
    finally:
        db.close()


def test_confirmation_policy_never_allows_zero_confirmations():
    env = dict(os.environ)
    env["PAYMENT_MIN_CONFIRMATIONS"] = "0"
    result = subprocess.run(
        [sys.executable, "-c", "import config; print(config.PAYMENT_MIN_CONFIRMATIONS)"],
        cwd=app.BASE_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "1"


def test_confirmation_policy_allows_a_stricter_operator_value():
    env = dict(os.environ)
    env["PAYMENT_MIN_CONFIRMATIONS"] = "12"
    result = subprocess.run(
        [sys.executable, "-c", "import config; print(config.PAYMENT_MIN_CONFIRMATIONS)"],
        cwd=app.BASE_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "12"


def test_expired_xpub_intent_can_be_recovered_but_static_address_cannot():
    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    created = (now - timedelta(hours=2)).isoformat()
    expires = (now - timedelta(hours=1)).isoformat()
    xpub_intent = {
        "status": "expired", "created_at": created, "expires_at": expires,
        "address_source": "xpub", "wallet_id": "privateness-treasury",
        "derivation_branch": 0, "derivation_index": 7,
    }
    static_intent = dict(xpub_intent, address_source="legacy", wallet_id=None,
                         derivation_branch=None, derivation_index=None)
    assert payment_intent_can_be_verified(xpub_intent, now=now)
    assert not payment_intent_can_be_verified(static_intent, now=now)


def test_pending_expired_xpub_and_bad_derivation_path_fail_closed():
    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    base = {
        "status": "pending", "created_at": (now - timedelta(hours=2)).isoformat(),
        "expires_at": (now - timedelta(hours=1)).isoformat(),
        "address_source": "xpub", "wallet_id": "privateness-treasury",
        "derivation_branch": 0, "derivation_index": 7,
    }
    assert payment_intent_can_be_verified(base, now=now)
    assert not payment_intent_can_be_verified(dict(base, derivation_branch=1), now=now)
    assert not payment_intent_can_be_verified(dict(base, wallet_id=""), now=now)
