from datetime import datetime, timedelta, timezone
import sqlite3
import os
import subprocess
import sys

import app
from payment_security import payment_intent_is_live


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


def test_confirmation_policy_cannot_be_configured_below_six():
    env = dict(os.environ)
    env["PAYMENT_MIN_CONFIRMATIONS"] = "1"
    result = subprocess.run(
        [sys.executable, "-c", "import config; print(config.PAYMENT_MIN_CONFIRMATIONS)"],
        cwd=app.BASE_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "6"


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
