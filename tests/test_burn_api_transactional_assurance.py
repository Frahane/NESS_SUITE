"""SQLite-only transactional tests for NESS BURN payment activation."""
from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier

import pytest
import config
import burn_public_api as api


LICENSE_ID = "license_transactional_0001"
LICENSE_SECRET = "S" * 43
TX_HASH = "a" * 64


def _connection(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


def _claim(db, tx_hash, product, amount_nch=None, *, intent_id=None,
           block_seq=None, block_hash=None, confirmations=None):
    try:
        db.execute(
            """INSERT INTO used_transactions
               (tx_hash,product,intent_id,amount_nch,block_seq,block_hash,confirmations)
               VALUES(?,?,?,?,?,?,?)""",
            (tx_hash, product, intent_id, amount_nch, block_seq, block_hash, confirmations),
        )
        return True
    except sqlite3.IntegrityError:
        return False


def _fixture(path: Path, monkeypatch, *, payment_amount=5000):
    api._init_schema(path)
    monkeypatch.setattr(config, "BURN_API_KEY_PEPPER", "transactional-test-key-pepper-material-32-bytes")
    now = api._now()
    created = api._iso(now - timedelta(minutes=1))
    expires = api._iso(now + timedelta(minutes=14))
    conn = _connection(path)
    conn.executescript(
        """
        CREATE TABLE payment_intents (
            intent_id TEXT PRIMARY KEY, product TEXT NOT NULL, plan TEXT NOT NULL,
            amount_nch INTEGER NOT NULL, pay_address TEXT NOT NULL,
            status TEXT NOT NULL, tx_hash TEXT, created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL, verified_at TEXT
        );
        CREATE TABLE used_transactions (
            tx_hash TEXT PRIMARY KEY, product TEXT NOT NULL, intent_id TEXT NOT NULL,
            amount_nch INTEGER NOT NULL, block_seq INTEGER NOT NULL,
            block_hash TEXT NOT NULL, confirmations INTEGER NOT NULL
        );
        """
    )
    conn.execute(
        "INSERT INTO burn_api_licenses(license_id,secret_hash,status,created_at) VALUES(?,?,'pending',?)",
        (LICENSE_ID, api._digest("license", LICENSE_SECRET), created),
    )
    conn.execute(
        "INSERT INTO payment_intents(intent_id,product,plan,amount_nch,pay_address,status,created_at,expires_at) VALUES(?,?,?,?,?,'pending',?,?)",
        ("intent_transactional_0001", api.API_PRODUCT, api.API_PLAN, 5000, "nch-receive-address", created, expires),
    )
    conn.execute(
        "INSERT INTO burn_api_payments(intent_id,license_id,amount_nch,status,created_at) VALUES(?,?,?,'pending',?)",
        ("intent_transactional_0001", LICENSE_ID, payment_amount, created),
    )
    conn.commit()
    snapshot = conn.execute(
        "SELECT * FROM payment_intents WHERE intent_id=?", ("intent_transactional_0001",)
    ).fetchone()
    conn.close()
    return snapshot


def _activate(path: Path, snapshot, *, tx_hash=TX_HASH):
    db = _connection(path)
    try:
        return api._commit_api_payment_activation(
            db,
            license_id=LICENSE_ID,
            license_secret=LICENSE_SECRET,
            intent_id="intent_transactional_0001",
            tx_hash=tx_hash,
            verified_intent=snapshot,
            chain={"block_seq": 123, "block_hash": "b" * 64, "confirmations": 8,
                   "hours_received": int(snapshot["amount_nch"])},
            subscription_days=30,
            claim_transaction=_claim,
        )
    finally:
        db.close()


def test_activation_commits_payment_license_key_and_replay_claim_atomically(tmp_path, monkeypatch):
    path = tmp_path / "atomic-activation.sqlite3"
    snapshot = _fixture(path, monkeypatch)
    activated, error = _activate(path, snapshot)
    assert error is None
    assert activated["api_key"].startswith("nburn_live_")

    db = _connection(path)
    try:
        payment = db.execute("SELECT status,tx_hash FROM burn_api_payments WHERE intent_id='intent_transactional_0001'").fetchone()
        intent = db.execute("SELECT status,tx_hash FROM payment_intents WHERE intent_id='intent_transactional_0001'").fetchone()
        license_row = db.execute("SELECT status,expires_at FROM burn_api_licenses WHERE license_id=?", (LICENSE_ID,)).fetchone()
        assert payment["status"] == intent["status"] == "paid"
        assert payment["tx_hash"] == intent["tx_hash"] == TX_HASH
        assert license_row["status"] == "active"
        assert db.execute("SELECT COUNT(*) FROM used_transactions WHERE tx_hash=?", (TX_HASH,)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM burn_api_keys WHERE license_id=? AND revoked_at IS NULL", (LICENSE_ID,)).fetchone()[0] == 1
    finally:
        db.close()


def test_concurrent_same_payment_can_activate_exactly_once(tmp_path, monkeypatch):
    path = tmp_path / "concurrent-activation.sqlite3"
    snapshot = _fixture(path, monkeypatch)
    barrier = Barrier(2)

    def worker(_index):
        barrier.wait(timeout=5)
        return _activate(path, snapshot)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(worker, range(2)))

    successes = [result for result in results if result[0] is not None]
    failures = [result for result in results if result[1] is not None]
    assert len(successes) == 1
    assert failures == [(None, ("payment_state_changed", 409))]

    db = _connection(path)
    try:
        assert db.execute("SELECT COUNT(*) FROM used_transactions WHERE tx_hash=?", (TX_HASH,)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM burn_api_keys WHERE license_id=? AND revoked_at IS NULL", (LICENSE_ID,)).fetchone()[0] == 1
        assert db.execute("SELECT status FROM burn_api_payments WHERE intent_id='intent_transactional_0001'").fetchone()[0] == "paid"
    finally:
        db.close()


def test_amount_mismatch_is_rejected_before_claim_or_entitlement(tmp_path, monkeypatch):
    path = tmp_path / "amount-drift.sqlite3"
    snapshot = _fixture(path, monkeypatch, payment_amount=4999)
    activated, error = _activate(path, snapshot)
    assert activated is None
    assert error == ("payment_amount_mismatch", 409)

    db = _connection(path)
    try:
        assert db.execute("SELECT status FROM burn_api_payments WHERE intent_id='intent_transactional_0001'").fetchone()[0] == "pending"
        assert db.execute("SELECT status FROM burn_api_licenses WHERE license_id=?", (LICENSE_ID,)).fetchone()[0] == "pending"
        assert db.execute("SELECT COUNT(*) FROM used_transactions").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM burn_api_keys").fetchone()[0] == 0
    finally:
        db.close()


@pytest.mark.parametrize("field", ["pay_address", "created_at", "expires_at"])
def test_payment_snapshot_drift_after_chain_check_is_rejected(tmp_path, monkeypatch, field):
    path = tmp_path / f"intent-snapshot-drift-{field}.sqlite3"
    snapshot = _fixture(path, monkeypatch)
    if field == "pay_address":
        new_value = "attacker-address"
    elif field == "created_at":
        new_value = api._iso(api._now() - timedelta(minutes=2))
    else:
        new_value = api._iso(api._now() + timedelta(minutes=13))
    db = _connection(path)
    db.execute(f"UPDATE payment_intents SET {field}=? WHERE intent_id='intent_transactional_0001'", (new_value,))
    db.commit()
    db.close()

    activated, error = _activate(path, snapshot)
    assert activated is None
    assert error == ("payment_intent_changed", 409)

    db = _connection(path)
    try:
        assert db.execute("SELECT COUNT(*) FROM used_transactions").fetchone()[0] == 0
        assert db.execute("SELECT status FROM burn_api_licenses WHERE license_id=?", (LICENSE_ID,)).fetchone()[0] == "pending"
    finally:
        db.close()


def test_outbox_failure_rolls_back_payment_claim_and_license_activation(tmp_path, monkeypatch):
    path = tmp_path / "outbox-rollback.sqlite3"
    snapshot = _fixture(path, monkeypatch)
    db = _connection(path)
    now = api._iso()
    db.execute(
        "INSERT INTO burn_api_webhooks(endpoint_id,license_id,url,secret_ciphertext,events_json,enabled,created_at,updated_at) VALUES(?,?,?,?,?,1,?,?)",
        ("endpoint_transactional_01", LICENSE_ID, "https://hooks.example.test/events", "encrypted", '["license.renewed"]', now, now),
    )
    db.execute(
        "CREATE TRIGGER reject_burn_outbox BEFORE INSERT ON burn_api_webhook_outbox BEGIN SELECT RAISE(ABORT,'simulated_outbox_failure'); END"
    )
    db.commit()
    db.close()

    try:
        _activate(path, snapshot)
        raise AssertionError("activation should fail when the transactional outbox insert fails")
    except sqlite3.IntegrityError as exc:
        assert "simulated_outbox_failure" in str(exc)

    db = _connection(path)
    try:
        assert db.execute("SELECT status FROM burn_api_payments WHERE intent_id='intent_transactional_0001'").fetchone()[0] == "pending"
        assert db.execute("SELECT status FROM payment_intents WHERE intent_id='intent_transactional_0001'").fetchone()[0] == "pending"
        assert db.execute("SELECT status FROM burn_api_licenses WHERE license_id=?", (LICENSE_ID,)).fetchone()[0] == "pending"
        assert db.execute("SELECT COUNT(*) FROM used_transactions").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM burn_api_keys").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM burn_api_webhook_outbox").fetchone()[0] == 0
    finally:
        db.close()


def test_fractional_nch_amount_is_rejected_instead_of_truncated(tmp_path, monkeypatch):
    path = tmp_path / "fractional-nch-amount.sqlite3"
    _fixture(path, monkeypatch)
    db = _connection(path)
    db.execute("UPDATE payment_intents SET amount_nch=5000.5 WHERE intent_id='intent_transactional_0001'")
    db.commit()
    snapshot = db.execute("SELECT * FROM payment_intents WHERE intent_id='intent_transactional_0001'").fetchone()
    db.close()

    activated, error = _activate(path, snapshot)
    assert activated is None
    assert error == ("payment_amount_mismatch", 409)

    db = _connection(path)
    try:
        assert db.execute("SELECT COUNT(*) FROM used_transactions").fetchone()[0] == 0
        assert db.execute("SELECT status FROM burn_api_licenses WHERE license_id=?", (LICENSE_ID,)).fetchone()[0] == "pending"
    finally:
        db.close()
