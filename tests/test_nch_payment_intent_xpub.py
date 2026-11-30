import sqlite3
from datetime import datetime, timedelta, timezone

import config
import payment_intents
from payment_intents import PaymentIntentError, create_payment_intent


def _db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE payment_intents (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        intent_id TEXT UNIQUE NOT NULL,
        plan TEXT NOT NULL,
        amount_nch REAL NOT NULL,
        pay_address TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        tx_hash TEXT,
        mailbox_id INTEGER,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        verified_at TEXT,
        product TEXT NOT NULL DEFAULT 'mail'
    )""")
    return db


def _times():
    now = datetime.now(timezone.utc)
    return now.isoformat(), (now + timedelta(minutes=15)).isoformat()


def test_xpub_intent_and_allocator_share_same_atomic_transaction(monkeypatch):
    db = _db()
    created, expires = _times()
    monkeypatch.setattr(config, "NCH_XPUB_ENABLED", True)
    monkeypatch.setattr(config, "NCH_ACCOUNT_XPUB", "configured-public-xpub")
    monkeypatch.setattr(config, "NCH_XPUB_WALLET_ID", "wallet-a")
    monkeypatch.setattr(config, "NCH_PAYMENT_ADDRESS", "legacy-static-address")
    calls = []

    def allocate(conn, *, wallet_id, account_xpub, intent_id, created_at):
        assert conn.in_transaction
        calls.append((wallet_id, account_xpub, intent_id))
        conn.execute("""CREATE TABLE IF NOT EXISTS nch_address_allocator (
            wallet_id TEXT NOT NULL, branch INTEGER NOT NULL,
            derivation_index INTEGER NOT NULL, address TEXT NOT NULL UNIQUE,
            intent_id TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL,
            PRIMARY KEY(wallet_id, branch, derivation_index))""")
        conn.execute("INSERT INTO nch_address_allocator VALUES (?,0,0,?,?,?)",
                     (wallet_id, "derived-address-0", intent_id, created_at))
        return 0, "derived-address-0"

    monkeypatch.setattr(payment_intents, "allocate_receiving_address", allocate)
    result = create_payment_intent(
        db, intent_id="intent-1", product="mail", plan="flash", amount_nch=80,
        created_at=created, expires_at=expires,
    )
    row = db.execute("SELECT * FROM payment_intents WHERE intent_id='intent-1'").fetchone()
    assert result["pay_address"] == "derived-address-0"
    assert result["address_source"] == "xpub"
    assert result["derivation_index"] == 0
    assert row["pay_address"] == "derived-address-0"
    assert row["wallet_id"] == "wallet-a"
    assert row["derivation_branch"] == 0
    assert row["derivation_index"] == 0
    assert row["address_source"] == "xpub"
    assert not db.in_transaction
    assert len(calls) == 1


def test_xpub_enabled_without_account_key_fails_closed_no_legacy_fallback(monkeypatch):
    db = _db()
    created, expires = _times()
    monkeypatch.setattr(config, "NCH_XPUB_ENABLED", True)
    monkeypatch.setattr(config, "NCH_ACCOUNT_XPUB", "")
    monkeypatch.setattr(config, "NCH_PAYMENT_ADDRESS", "legacy-static-address")
    try:
        create_payment_intent(
            db, intent_id="intent-no-key", product="mail", plan="flash", amount_nch=80,
            created_at=created, expires_at=expires,
        )
    except PaymentIntentError as exc:
        assert "NCH_ACCOUNT_XPUB" in str(exc)
    else:
        raise AssertionError("xPub mode must fail closed when its account key is absent")
    assert db.execute("SELECT COUNT(*) FROM payment_intents").fetchone()[0] == 0
    assert not db.in_transaction


def test_legacy_mode_is_explicitly_marked_and_keeps_existing_address(monkeypatch):
    db = _db()
    created, expires = _times()
    monkeypatch.setattr(config, "NCH_XPUB_ENABLED", False)
    monkeypatch.setattr(config, "NCH_PAYMENT_ADDRESS", "legacy-static-address")
    result = create_payment_intent(
        db, intent_id="intent-legacy", product="mail", plan="flash", amount_nch=80,
        created_at=created, expires_at=expires,
    )
    row = db.execute("SELECT * FROM payment_intents WHERE intent_id='intent-legacy'").fetchone()
    assert result["pay_address"] == "legacy-static-address"
    assert row["address_source"] == "legacy"
    assert row["wallet_id"] is None
    assert row["derivation_index"] is None


def test_duplicate_xpub_path_is_rejected_by_database_unique_index(monkeypatch):
    db = _db()
    created, expires = _times()
    monkeypatch.setattr(config, "NCH_XPUB_ENABLED", True)
    monkeypatch.setattr(config, "NCH_ACCOUNT_XPUB", "configured-public-xpub")
    monkeypatch.setattr(config, "NCH_XPUB_WALLET_ID", "wallet-a")
    monkeypatch.setattr(payment_intents, "allocate_receiving_address",
                        lambda *a, **k: (0, "same-address"))
    first = create_payment_intent(
        db, intent_id="intent-a", product="mail", plan="flash", amount_nch=80,
        created_at=created, expires_at=expires,
    )
    assert first["derivation_index"] == 0
    # Simulate allocator corruption returning a path already reserved by another intent.
    try:
        create_payment_intent(
            db, intent_id="intent-b", product="burn", plan="basic", amount_nch=100,
            created_at=created, expires_at=expires,
        )
    except PaymentIntentError:
        pass
    else:
        raise AssertionError("duplicate derived address must be rejected")
    assert db.execute("SELECT COUNT(*) FROM payment_intents").fetchone()[0] == 1


def test_invalid_account_xpub_fails_closed_without_legacy_fallback(monkeypatch):
    db = _db()
    created, expires = _times()
    monkeypatch.setattr(config, "NCH_XPUB_ENABLED", True)
    monkeypatch.setattr(config, "NCH_ACCOUNT_XPUB", "not-a-valid-extended-public-key")
    monkeypatch.setattr(config, "NCH_XPUB_WALLET_ID", "wallet-a")
    monkeypatch.setattr(config, "NCH_PAYMENT_ADDRESS", "legacy-static-address")
    try:
        create_payment_intent(
            db, intent_id="intent-invalid-key", product="mail", plan="flash", amount_nch=80,
            created_at=created, expires_at=expires,
        )
    except PaymentIntentError as exc:
        assert "no shared-address fallback" in str(exc)
    else:
        raise AssertionError("invalid account xPub must block intent creation")
    assert db.execute("SELECT COUNT(*) FROM payment_intents").fetchone()[0] == 0
    assert not db.in_transaction


def test_concurrent_intents_are_serialized_by_immediate_transaction(monkeypatch, tmp_path):
    import threading
    import time

    path = tmp_path / "payments.sqlite"
    setup = sqlite3.connect(path)
    setup.execute("""CREATE TABLE payment_intents (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        intent_id TEXT UNIQUE NOT NULL,
        plan TEXT NOT NULL,
        amount_nch REAL NOT NULL,
        pay_address TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        tx_hash TEXT,
        mailbox_id INTEGER,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        verified_at TEXT,
        product TEXT NOT NULL DEFAULT 'mail'
    )""")
    setup.commit()
    setup.close()

    monkeypatch.setattr(config, "NCH_XPUB_ENABLED", True)
    monkeypatch.setattr(config, "NCH_ACCOUNT_XPUB", "configured-public-xpub")
    monkeypatch.setattr(config, "NCH_XPUB_WALLET_ID", "wallet-concurrent")
    sequence_lock = threading.Lock()

    def allocate(conn, *, wallet_id, account_xpub, intent_id, created_at):
        conn.execute("""CREATE TABLE IF NOT EXISTS nch_address_allocator (
            wallet_id TEXT NOT NULL, branch INTEGER NOT NULL,
            derivation_index INTEGER NOT NULL, address TEXT NOT NULL UNIQUE,
            intent_id TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL,
            PRIMARY KEY(wallet_id, branch, derivation_index))""")
        time.sleep(0.03)  # amplify any missing transaction serialization
        row = conn.execute(
            "SELECT COALESCE(MAX(derivation_index),-1)+1 FROM nch_address_allocator WHERE wallet_id=? AND branch=0",
            (wallet_id,),
        ).fetchone()
        index = int(row[0])
        address = f"derived-address-{index}"
        conn.execute("INSERT INTO nch_address_allocator VALUES (?,0,?,?,?,?)",
                     (wallet_id, index, address, intent_id, created_at))
        return index, address

    monkeypatch.setattr(payment_intents, "allocate_receiving_address", allocate)
    outcomes = []
    errors = []
    created, expires = _times()

    def worker(intent_id):
        conn = sqlite3.connect(path, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            outcomes.append(create_payment_intent(
                conn, intent_id=intent_id, product="mail", plan="flash", amount_nch=80,
                created_at=created, expires_at=expires,
            ))
        except Exception as exc:  # surfaced as an assertion below
            errors.append(exc)
        finally:
            conn.close()

    threads = [threading.Thread(target=worker, args=(f"intent-{i}",)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
    assert not errors, errors
    assert all(not thread.is_alive() for thread in threads)
    assert sorted(item["derivation_index"] for item in outcomes) == [0, 1]
    check = sqlite3.connect(path)
    try:
        rows = check.execute("SELECT derivation_index,address FROM nch_address_allocator ORDER BY derivation_index").fetchall()
        assert rows == [(0, "derived-address-0"), (1, "derived-address-1")]
        assert check.execute("SELECT COUNT(*) FROM payment_intents").fetchone()[0] == 2
    finally:
        check.close()


def test_unconfigured_application_defaults_to_fail_closed_xpub_mode():
    import os
    import subprocess
    import sys

    env = dict(os.environ)
    env.pop("NCH_XPUB_ENABLED", None)
    env.pop("NCH_PAYMENT_ADDRESS", None)
    env.pop("NCH_ACCOUNT_XPUB", None)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import config; print(int(config.NCH_XPUB_ENABLED)); print(repr(config.NCH_PAYMENT_ADDRESS))",
        ],
        cwd=payment_intents.config.BASE_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.splitlines() == ["1", "''"]


def test_explicit_legacy_mode_without_legacy_address_fails_closed(monkeypatch):
    db = _db()
    created, expires = _times()
    monkeypatch.setattr(config, "NCH_XPUB_ENABLED", False)
    monkeypatch.setattr(config, "NCH_PAYMENT_ADDRESS", "")
    try:
        create_payment_intent(
            db, intent_id="intent-legacy-no-address", product="mail", plan="flash", amount_nch=80,
            created_at=created, expires_at=expires,
        )
    except PaymentIntentError as exc:
        assert "No payment address is configured" in str(exc)
    else:
        raise AssertionError("legacy mode must require an explicitly configured destination")
    assert db.execute("SELECT COUNT(*) FROM payment_intents").fetchone()[0] == 0
    assert not db.in_transaction
