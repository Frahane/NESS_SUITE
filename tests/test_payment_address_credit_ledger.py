from datetime import datetime, timedelta, timezone
import sqlite3

import pytest

from payment_intents import (
    ensure_payment_address_credit_schema,
    record_payment_address_credit,
    payment_intent_late_xpub_recovery_allowed,
    PaymentIntentError,
)


def _intent_db(*, status="expired", source="xpub"):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
      CREATE TABLE payment_intents(
        intent_id TEXT PRIMARY KEY, product TEXT, plan TEXT, amount_nch INTEGER,
        pay_address TEXT, status TEXT, tx_hash TEXT, created_at TEXT, expires_at TEXT,
        wallet_id TEXT, derivation_branch INTEGER, derivation_index INTEGER,
        address_source TEXT, chain_genesis_hash TEXT
      );
      CREATE TABLE payment_intent_ledger(
        intent_id TEXT PRIMARY KEY, product TEXT, plan TEXT, amount_nch INTEGER,
        pay_address TEXT, status TEXT, tx_hash TEXT, created_at TEXT, expires_at TEXT,
        wallet_id TEXT, derivation_branch INTEGER, derivation_index INTEGER,
        address_source TEXT, chain_genesis_hash TEXT, ledger_state TEXT
      );
      CREATE TABLE nch_address_allocator(
        wallet_id TEXT, branch INTEGER, derivation_index INTEGER,
        address TEXT, intent_id TEXT, created_at TEXT
      );
      CREATE TABLE nch_wallet_registry(wallet_id TEXT, derivation_profile TEXT);
    """)
    created = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    expires = (datetime.now(timezone.utc) - timedelta(hours=1, minutes=45)).isoformat()
    genesis = "f" * 64
    address = "266fakMUPjjxexckEvitGKV3EAotGFsxpv"
    values = ("intent-123", "mail", "flash", 80, address, status, None,
              created, expires, "privateness-treasury", 0, 12, source, genesis)
    db.execute("INSERT INTO payment_intents VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", values)
    db.execute("INSERT INTO payment_intent_ledger VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               values + ("complete",))
    db.execute("INSERT INTO nch_address_allocator VALUES(?,?,?,?,?,?)",
               ("privateness-treasury", 0, 12, address, "intent-123", created))
    db.execute("INSERT INTO nch_wallet_registry VALUES(?,?)",
               ("privateness-treasury", "bip44-skycoin-coin8000-account0-external"))
    db.commit()
    return db


def _chain(confirmations=1, explorer="https://explorer-a.test"):
    return {
        "txid": "a" * 64,
        "asset_code": "FIBER_COIN_HOURS",
        "hours_received": 81,
        "outputs_matched": [{"dst": "266fakMUPjjxexckEvitGKV3EAotGFsxpv", "amount_atomic": 81}],
        "block_seq": 2562,
        "block_hash": "b" * 64,
        "confirmations": confirmations,
        "block_timestamp": int((datetime.now(timezone.utc) - timedelta(hours=1, minutes=55)).timestamp()),
        "explorer": explorer,
    }


def test_expired_complete_xpub_intent_requires_exact_registry_and_allocator_binding():
    db = _intent_db()
    intent = db.execute("SELECT * FROM payment_intents").fetchone()
    assert payment_intent_late_xpub_recovery_allowed(db, intent, product="mail") is True

    db.execute("UPDATE nch_address_allocator SET address='different-address'")
    assert payment_intent_late_xpub_recovery_allowed(db, intent, product="mail") is False


def test_source_bound_expired_xpub_intent_allows_matching_empty_genesis_snapshots(monkeypatch):
    import config
    monkeypatch.setattr(config, "NCH_PAYMENT_CHAIN_IDENTITY_MODE", "source-bound")
    db = _intent_db()
    db.execute("UPDATE payment_intents SET chain_genesis_hash='' WHERE intent_id='intent-123'")
    db.execute("UPDATE payment_intent_ledger SET chain_genesis_hash='' WHERE intent_id='intent-123'")
    intent = db.execute("SELECT * FROM payment_intents").fetchone()
    assert payment_intent_late_xpub_recovery_allowed(db, intent, product="mail") is True


def test_source_bound_expired_xpub_intent_rejects_one_sided_or_malformed_genesis(monkeypatch):
    import config
    monkeypatch.setattr(config, "NCH_PAYMENT_CHAIN_IDENTITY_MODE", "source-bound")
    db = _intent_db()
    db.execute("UPDATE payment_intents SET chain_genesis_hash='' WHERE intent_id='intent-123'")
    intent = db.execute("SELECT * FROM payment_intents").fetchone()
    assert payment_intent_late_xpub_recovery_allowed(db, intent, product="mail") is False

    db.execute("UPDATE payment_intent_ledger SET chain_genesis_hash='' WHERE intent_id='intent-123'")
    db.execute("UPDATE payment_intents SET chain_genesis_hash='not-a-genesis' WHERE intent_id='intent-123'")
    intent = db.execute("SELECT * FROM payment_intents").fetchone()
    assert payment_intent_late_xpub_recovery_allowed(db, intent, product="mail") is False


def test_empty_genesis_late_recovery_fails_closed_outside_source_bound_mode(monkeypatch):
    import config
    monkeypatch.setattr(config, "NCH_PAYMENT_CHAIN_IDENTITY_MODE", "strict-genesis")
    db = _intent_db()
    db.execute("UPDATE payment_intents SET chain_genesis_hash='' WHERE intent_id='intent-123'")
    db.execute("UPDATE payment_intent_ledger SET chain_genesis_hash='' WHERE intent_id='intent-123'")
    intent = db.execute("SELECT * FROM payment_intents").fetchone()
    assert payment_intent_late_xpub_recovery_allowed(db, intent, product="mail") is False


def test_static_address_never_qualifies_for_late_xpub_recovery():
    db = _intent_db(source="legacy")
    intent = db.execute("SELECT * FROM payment_intents").fetchone()
    assert payment_intent_late_xpub_recovery_allowed(db, intent, product="mail") is False


def test_receipt_ledger_records_actual_overpayment_and_allows_exact_replay():
    db = _intent_db()
    intent = db.execute("SELECT * FROM payment_intents").fetchone()
    db.execute("BEGIN IMMEDIATE")
    record_payment_address_credit(
        db, intent=intent, tx_hash="a" * 64, chain=_chain(),
        product="mail", fulfillment_reference="mailbox-token-1",
    )
    row = db.execute("SELECT * FROM payment_address_credits").fetchone()
    assert row["expected_amount_nch"] == 80
    assert row["received_amount_nch"] == 81
    assert row["address_source"] == "xpub"
    assert row["wallet_id"] == "privateness-treasury"
    assert row["derivation_index"] == 12
    import hashlib
    assert row["fulfillment_reference"] == hashlib.sha256(b"mailbox-token-1").hexdigest()
    assert row["fulfillment_reference"] != "mailbox-token-1"
    totals = db.execute("SELECT total_received_nch,verified_transfer_count FROM payment_address_credit_totals").fetchone()
    assert totals["total_received_nch"] == 81
    assert totals["verified_transfer_count"] == 1

    # A retry against another explorer and a newer confirmation observation
    # must be idempotent; the first accepted immutable receipt is retained.
    record_payment_address_credit(
        db, intent=intent, tx_hash="a" * 64,
        chain=_chain(confirmations=4, explorer="https://explorer-b.test"),
        product="mail", fulfillment_reference="mailbox-token-1",
    )
    assert db.execute("SELECT COUNT(*) FROM payment_address_credits").fetchone()[0] == 1
    assert db.execute("SELECT confirmations FROM payment_address_credits").fetchone()[0] == 1
    db.commit()


def test_receipt_ledger_records_source_bound_credit_without_genesis_pin():
    db = _intent_db()
    db.execute("UPDATE payment_intents SET chain_genesis_hash='' WHERE intent_id='intent-123'")
    db.execute("UPDATE payment_intent_ledger SET chain_genesis_hash='' WHERE intent_id='intent-123'")
    intent = db.execute("SELECT * FROM payment_intents").fetchone()
    chain = _chain()
    chain["chain_genesis_hash"] = ""
    db.commit()
    db.execute("BEGIN IMMEDIATE")
    record_payment_address_credit(
        db, intent=intent, tx_hash="c" * 64, chain=chain,
        product="mail", fulfillment_reference="mailbox-token-source-bound",
    )
    receipt = db.execute(
        "SELECT chain_genesis_hash,received_amount_nch FROM payment_address_credits WHERE tx_hash=?",
        ("c" * 64,),
    ).fetchone()
    assert receipt["chain_genesis_hash"] == ""
    assert receipt["received_amount_nch"] == 81
    db.commit()


def test_receipt_ledger_rejects_wrong_address_and_is_append_only():
    db = _intent_db()
    intent = db.execute("SELECT * FROM payment_intents").fetchone()
    wrong = _chain()
    wrong["outputs_matched"] = [{"dst": "wrong-address", "amount_atomic": 81}]
    db.execute("BEGIN IMMEDIATE")
    with pytest.raises(PaymentIntentError, match="does not match"):
        record_payment_address_credit(db, intent=intent, tx_hash="a" * 64,
                                      chain=wrong, product="mail")
    db.rollback()

    db.execute("BEGIN IMMEDIATE")
    record_payment_address_credit(db, intent=intent, tx_hash="a" * 64,
                                  chain=_chain(), product="mail")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute("UPDATE payment_address_credits SET received_amount_nch=999 WHERE tx_hash=?", ("a" * 64,))
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute("DELETE FROM payment_address_credits WHERE tx_hash=?", ("a" * 64,))
    db.rollback()


def test_verified_address_receipt_commits_before_service_fulfillment_and_survives_retry():
    import app as payment_app

    db = _intent_db()
    db.execute("""CREATE TABLE used_transactions(
        tx_hash TEXT PRIMARY KEY, product TEXT NOT NULL, intent_id TEXT,
        state TEXT NOT NULL DEFAULT 'consumed'
    )""")
    db.commit()
    intent = db.execute("SELECT * FROM payment_intents").fetchone()

    # This helper commits the financial receipt independently of later service
    # provisioning. A simulated fulfillment failure must not erase the receipt.
    payment_app._persist_verified_payment_address_credit(
        db, intent=intent, tx_hash="a" * 64, chain=_chain(),
        product="mail", plan="flash", fulfillment_reference="mailbox-token-1",
    )
    assert db.in_transaction is False
    receipt = db.execute("SELECT * FROM payment_address_credits").fetchone()
    assert receipt["received_amount_nch"] == 81
    assert receipt["intent_id"] == "intent-123"

    # Simulated second-phase entitlement failure rolls back only its own work.
    db.execute("CREATE TABLE service_entitlements(id INTEGER PRIMARY KEY)")
    db.commit()
    db.execute("BEGIN IMMEDIATE")
    db.execute("INSERT INTO service_entitlements DEFAULT VALUES")
    db.rollback()
    assert db.execute("SELECT COUNT(*) FROM service_entitlements").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM payment_address_credits").fetchone()[0] == 1

    # Exact retry reuses the permanent receipt; it never creates a second credit.
    payment_app._persist_verified_payment_address_credit(
        db, intent=intent, tx_hash="a" * 64, chain=_chain(confirmations=3),
        product="mail", plan="flash", fulfillment_reference="mailbox-token-2",
    )
    assert db.execute("SELECT COUNT(*) FROM payment_address_credits").fetchone()[0] == 1
    db.close()


def test_address_receipt_reserves_txid_and_intent_against_cross_binding():
    import app as payment_app

    db = _intent_db()
    db.execute("""CREATE TABLE used_transactions(
        tx_hash TEXT PRIMARY KEY, product TEXT NOT NULL, intent_id TEXT,
        state TEXT NOT NULL DEFAULT 'consumed'
    )""")
    db.commit()
    intent = db.execute("SELECT * FROM payment_intents").fetchone()
    payment_app._persist_verified_payment_address_credit(
        db, intent=intent, tx_hash="a" * 64, chain=_chain(),
        product="mail", plan="flash",
    )

    # Same transfer cannot be rebound to another service/intent.
    other = dict(intent)
    other.update({"intent_id": "intent-456", "product": "storage", "plan": "pro"})
    with pytest.raises(PaymentIntentError):
        payment_app._persist_verified_payment_address_credit(
            db, intent=other, tx_hash="a" * 64, chain=_chain(),
            product="storage", plan="pro",
        )
    assert db.execute("SELECT COUNT(*) FROM payment_address_credits").fetchone()[0] == 1
    db.close()


def test_live_static_address_is_credited_but_never_gets_late_xpub_exception():
    import app as payment_app

    db = _intent_db(status="pending", source="legacy")
    created = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
    expires = (datetime.now(timezone.utc) + timedelta(minutes=13)).isoformat()
    db.execute("UPDATE payment_intents SET created_at=?,expires_at=?", (created, expires))
    db.execute("UPDATE payment_intent_ledger SET created_at=?,expires_at=?", (created, expires))
    db.execute("""CREATE TABLE used_transactions(
        tx_hash TEXT PRIMARY KEY, product TEXT NOT NULL, intent_id TEXT,
        state TEXT NOT NULL DEFAULT 'consumed'
    )""")
    db.commit()
    intent = db.execute("SELECT * FROM payment_intents").fetchone()
    # Static/legacy address mode remains valid while the intent is live.
    chain = _chain()
    chain["block_timestamp"] = int((datetime.now(timezone.utc) - timedelta(minutes=1)).timestamp())
    payment_app._persist_verified_payment_address_credit(
        db, intent=intent, tx_hash="a" * 64, chain=chain,
        product="mail", plan="flash",
    )
    receipt = db.execute("SELECT address_source,wallet_id FROM payment_address_credits").fetchone()
    assert receipt["address_source"] == "legacy"
    assert receipt["wallet_id"] == "privateness-treasury"
    db.close()
