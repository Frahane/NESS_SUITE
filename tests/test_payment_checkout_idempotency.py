import hashlib
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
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


def _times(minutes=15):
    now = datetime.now(timezone.utc)
    return now.isoformat(), (now + timedelta(minutes=minutes)).isoformat()


def _configure(monkeypatch):
    monkeypatch.setattr(config, "NCH_PAYMENT_CHAIN_IDENTITY_MODE", "source-bound")
    monkeypatch.setattr(config, "NCH_XPUB_ENABLED", True)
    monkeypatch.setattr(config, "NCH_ACCOUNT_XPUB", "test-account-xpub")
    monkeypatch.setattr(config, "NCH_XPUB_WALLET_ID", "wallet-checkout")
    monkeypatch.setattr(config, "NCH_PAYMENT_ADDRESS", "legacy-address")
    count = {"value": 0}

    def allocate(conn, *, wallet_id, account_xpub, intent_id, created_at):
        count["value"] += 1
        index = count["value"] - 1
        conn.execute("""CREATE TABLE IF NOT EXISTS nch_address_allocator (
            wallet_id TEXT NOT NULL, branch INTEGER NOT NULL,
            derivation_index INTEGER NOT NULL, address TEXT NOT NULL UNIQUE,
            intent_id TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL,
            PRIMARY KEY(wallet_id, branch, derivation_index))""")
        address = f"derived-checkout-address-{index}"
        conn.execute("INSERT INTO nch_address_allocator VALUES (?,0,?,?,?,?)",
                     (wallet_id, index, address, intent_id, created_at))
        return index, address

    monkeypatch.setattr(payment_intents, "allocate_receiving_address", allocate)
    return count


def test_same_owner_same_checkout_key_returns_same_intent_and_address(monkeypatch):
    count = _configure(monkeypatch)
    db = _db()
    created, expires = _times()
    first = create_payment_intent(
        db, intent_id="first-random-intent", product="mail", plan="flash", amount_nch=80,
        created_at=created, expires_at=expires, checkout_key="a" * 64,
        checkout_owner="mail:device-owner-0001",
    )
    second = create_payment_intent(
        db, intent_id="different-random-intent", product="mail", plan="flash", amount_nch=80,
        created_at=created, expires_at=expires, checkout_key="a" * 64,
        checkout_owner="mail:device-owner-0001",
    )
    assert first["intent_id"] == second["intent_id"] == "first-random-intent"
    assert first["pay_address"] == second["pay_address"] == "derived-checkout-address-0"
    assert second["resumed"] is True
    assert second["status"] == "pending"
    assert count["value"] == 1
    assert db.execute("SELECT COUNT(*) FROM payment_intents").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM payment_checkout_keys").fetchone()[0] == 1
    stored_key = db.execute("SELECT checkout_key_hash FROM payment_checkout_keys").fetchone()[0]
    assert stored_key == hashlib.sha256(("a" * 64).encode("ascii")).hexdigest()
    assert stored_key != "a" * 64, "raw browser checkout key must never be persisted"


def test_existing_checkout_recovery_does_not_depend_on_treasury_or_explorer(monkeypatch):
    count = _configure(monkeypatch)
    db = _db()
    created, expires = _times()
    first = create_payment_intent(
        db, intent_id="intent-before-explorer-outage", product="mail", plan="flash", amount_nch=80,
        created_at=created, expires_at=expires, checkout_key="z" * 64,
        checkout_owner="mail:device-owner-outage",
    )

    def unavailable(*args, **kwargs):
        raise PaymentIntentError("explorer unavailable during recovery")

    monkeypatch.setattr(payment_intents, "validate_treasury_configuration", unavailable)
    monkeypatch.setattr(payment_intents, "resolve_chain_genesis_hash", unavailable)
    resumed = create_payment_intent(
        db, intent_id="must-not-be-used", product="mail", plan="flash", amount_nch=80,
        created_at=created, expires_at=expires, checkout_key="z" * 64,
        checkout_owner="mail:device-owner-outage",
    )
    assert resumed["intent_id"] == first["intent_id"]
    assert resumed["pay_address"] == first["pay_address"]
    assert resumed["resumed"] is True
    assert count["value"] == 1


def test_checkout_recovery_refuses_incomplete_permanent_history(monkeypatch):
    _configure(monkeypatch)
    db = _db()
    created, expires = _times()
    create_payment_intent(
        db, intent_id="intent-history-corrupt", product="storage", plan="spark", amount_nch=50,
        created_at=created, expires_at=expires, checkout_key="q" * 64,
        checkout_owner="storage:device-owner-history",
    )
    db.execute("DELETE FROM payment_intents WHERE intent_id='intent-history-corrupt'")
    db.execute("UPDATE payment_intent_ledger SET ledger_state='legacy_incomplete', amount_nch=NULL WHERE intent_id='intent-history-corrupt'")
    db.commit()
    with pytest.raises(PaymentIntentError) as exc:
        create_payment_intent(
            db, intent_id="must-not-be-created", product="storage", plan="spark", amount_nch=50,
            created_at=created, expires_at=expires, checkout_key="q" * 64,
            checkout_owner="storage:device-owner-history",
        )
    assert exc.value.code == "payment_checkout_record_missing"
    assert db.execute("SELECT COUNT(*) FROM payment_intents").fetchone()[0] == 0


def test_checkout_key_cannot_be_rebound_to_another_plan_or_amount(monkeypatch):
    count = _configure(monkeypatch)
    db = _db()
    created, expires = _times()
    create_payment_intent(
        db, intent_id="intent-one", product="mail", plan="flash", amount_nch=80,
        created_at=created, expires_at=expires, checkout_key="b" * 64,
        checkout_owner="mail:device-owner-0002",
    )
    with pytest.raises(PaymentIntentError) as exc:
        create_payment_intent(
            db, intent_id="intent-two", product="mail", plan="day", amount_nch=120,
            created_at=created, expires_at=expires, checkout_key="b" * 64,
            checkout_owner="mail:device-owner-0002",
        )
    assert exc.value.code == "checkout_binding_conflict"
    assert count["value"] == 1
    assert db.execute("SELECT COUNT(*) FROM payment_intents").fetchone()[0] == 1


def test_same_key_from_another_owner_is_a_distinct_checkout(monkeypatch):
    count = _configure(monkeypatch)
    db = _db()
    created, expires = _times()
    first = create_payment_intent(
        db, intent_id="intent-owner-a", product="mail", plan="flash", amount_nch=80,
        created_at=created, expires_at=expires, checkout_key="c" * 64,
        checkout_owner="mail:device-owner-0003",
    )
    second = create_payment_intent(
        db, intent_id="intent-owner-b", product="mail", plan="flash", amount_nch=80,
        created_at=created, expires_at=expires, checkout_key="c" * 64,
        checkout_owner="mail:device-owner-0004",
    )
    assert first["intent_id"] != second["intent_id"]
    assert first["pay_address"] != second["pay_address"]
    assert count["value"] == 2


def test_expired_checkout_is_returned_as_expired_not_silently_replaced(monkeypatch):
    count = _configure(monkeypatch)
    db = _db()
    created, expires = _times(minutes=-1)
    first = create_payment_intent(
        db, intent_id="intent-expired", product="storage", plan="spark", amount_nch=50,
        created_at=created, expires_at=expires, checkout_key="d" * 64,
        checkout_owner="storage:device-owner-0005",
    )
    retry = create_payment_intent(
        db, intent_id="intent-must-not-be-created", product="storage", plan="spark", amount_nch=50,
        created_at=created, expires_at=expires, checkout_key="d" * 64,
        checkout_owner="storage:device-owner-0005",
    )
    assert retry["intent_id"] == first["intent_id"]
    assert retry["pay_address"] == first["pay_address"]
    assert retry["status"] == "expired"
    assert retry["resumed"] is True
    assert count["value"] == 1


def _ledger_recovery_db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE payment_intents (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        intent_id TEXT UNIQUE NOT NULL, plan TEXT NOT NULL, amount_nch REAL NOT NULL,
        pay_address TEXT NOT NULL, status TEXT NOT NULL, tx_hash TEXT,
        created_at TEXT NOT NULL, expires_at TEXT NOT NULL, verified_at TEXT,
        product TEXT NOT NULL, wallet_id TEXT, derivation_branch INTEGER,
        derivation_index INTEGER, address_source TEXT NOT NULL, chain_genesis_hash TEXT
    )""")
    db.execute("""CREATE TABLE payment_intent_ledger (
        intent_id TEXT PRIMARY KEY, product TEXT NOT NULL, plan TEXT NOT NULL,
        amount_nch REAL, pay_address TEXT NOT NULL, status TEXT NOT NULL, tx_hash TEXT,
        created_at TEXT NOT NULL, expires_at TEXT, verified_at TEXT, wallet_id TEXT,
        derivation_branch INTEGER, derivation_index INTEGER, address_source TEXT NOT NULL,
        chain_genesis_hash TEXT, ledger_state TEXT NOT NULL
    )""")
    return db


def test_purged_expired_xpub_intent_is_rehydrated_from_permanent_ledger():
    from payment_intents import load_payment_intent_for_verification

    db = _ledger_recovery_db()
    now = datetime.now(timezone.utc)
    created = (now - timedelta(hours=2)).isoformat()
    expires = (now - timedelta(hours=1)).isoformat()
    db.execute("""INSERT INTO payment_intent_ledger
        (intent_id,product,plan,amount_nch,pay_address,status,created_at,expires_at,
         wallet_id,derivation_branch,derivation_index,address_source,chain_genesis_hash,ledger_state)
        VALUES ('late-xpub-intent','mail','flash',80,'derived-address-7','expired',?, ?,
                'treasury',0,7,'xpub','chain-genesis-abc','complete')""", (created, expires))

    row = load_payment_intent_for_verification(db, intent_id="late-xpub-intent", product="mail")

    assert row is not None
    assert row["status"] == "expired"
    assert row["address_source"] == "xpub"
    assert row["wallet_id"] == "treasury"
    assert row["derivation_index"] == 7
    assert row["pay_address"] == "derived-address-7"
    assert db.execute("SELECT COUNT(*) FROM payment_intents").fetchone()[0] == 1


def test_purged_legacy_or_incomplete_intent_is_never_rehydrated():
    from payment_intents import load_payment_intent_for_verification

    db = _ledger_recovery_db()
    now = datetime.now(timezone.utc)
    created = (now - timedelta(hours=2)).isoformat()
    expires = (now - timedelta(hours=1)).isoformat()
    db.execute("""INSERT INTO payment_intent_ledger
        (intent_id,product,plan,amount_nch,pay_address,status,created_at,expires_at,
         address_source,ledger_state)
        VALUES ('legacy-intent','mail','flash',80,'shared-address','expired',?, ?,
                'legacy','complete')""", (created, expires))
    db.execute("""INSERT INTO payment_intent_ledger
        (intent_id,product,plan,amount_nch,pay_address,status,created_at,
         wallet_id,derivation_branch,derivation_index,address_source,ledger_state)
        VALUES ('incomplete-intent','mail','unknown',NULL,'derived-address','legacy_metadata_missing',?,
                'treasury',0,8,'xpub','legacy_incomplete')""", (created,))

    assert load_payment_intent_for_verification(db, intent_id="legacy-intent", product="mail") is None
    assert load_payment_intent_for_verification(db, intent_id="incomplete-intent", product="mail") is None
    assert db.execute("SELECT COUNT(*) FROM payment_intents").fetchone()[0] == 0
