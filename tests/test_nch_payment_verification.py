"""Adversarial tests for strict Skycoin/Fiber transaction verification and replay binding."""
from __future__ import annotations

import sqlite3
import time

import pytest

import app as payment_app

TXID = "a" * 64
BLOCK_HASH = "b" * 64
HEAD_HASH = "c" * 64
DESTINATION = "gtFKZHX4Wq8ekFfG85PsmqsDcMXkLmgEsT"


def _payload(*, txid=TXID, confirmed=True, unconfirmed=False, unknown=False,
             reported_confirmations=6, block_seq=100, outputs=None):
    return {
        "status": {
            "confirmed": confirmed,
            "unconfirmed": unconfirmed,
            "height": reported_confirmations,
            "block_seq": block_seq,
            "unknown": unknown,
        },
        "time": int(time.time()),
        "txn": {
            "txid": txid,
            "timestamp": int(time.time()),
            "outputs": outputs if outputs is not None else [
                {"dst": DESTINATION, "coins": "1.000000", "hours": 100},
            ],
        },
    }


def _install_chain(monkeypatch, payload=None, *, head_seq=105, block_seq=100,
                   block_txids=None, block_hash=BLOCK_HASH, block_timestamp=None):
    payload = payload or _payload(block_seq=block_seq, reported_confirmations=head_seq - block_seq + 1)
    if block_timestamp is None:
        block_timestamp = int(time.time())
    block = {
        "header": {"seq": block_seq, "block_hash": block_hash, "timestamp": block_timestamp},
        "body": {"txns": [{"txid": x} for x in (block_txids if block_txids is not None else [TXID])]},
    }
    monkeypatch.setattr(payment_app, "verify_nch_chain_identity", lambda base, expected=None: {
        "genesis_hash": "f" * 64, "coin_name": "privateness", "ticker": "NESS",
        "hours_ticker": "NCH", "node_url": base,
    })
    monkeypatch.setattr(payment_app, "fetch_transaction", lambda txid: (payload, "https://explorer.test"))
    monkeypatch.setattr(payment_app, "fetch_block", lambda seq, explorer_base=None: (block, "https://explorer.test"))
    monkeypatch.setattr(payment_app, "fetch_chain_head", lambda explorer_base=None: {
        "seq": head_seq, "block_hash": HEAD_HASH, "explorer": "https://explorer.test"
    })
    monkeypatch.setattr(payment_app, "PAYMENT_MIN_CONFIRMATIONS", 6)
    monkeypatch.setattr(payment_app, "PAYMENT_TX_MAX_AGE_SEC", 3600)


def test_valid_payment_requires_canonical_inclusion_and_computed_depth(monkeypatch):
    _install_chain(monkeypatch)
    result = payment_app.verify_nch_payment_on_chain(TXID, DESTINATION, 80)
    assert result["ok"] is True
    assert result["confirmations"] == 6
    assert result["block_seq"] == 100
    assert result["block_hash"] == BLOCK_HASH
    assert result["head_seq"] == 105
    assert result["hours_received"] == 100
    assert result["chain_genesis_hash"] == "f" * 64
    assert result["chain_hours_ticker"] == "NCH"


def test_one_canonical_confirmation_is_accepted_under_fast_fiber_policy(monkeypatch):
    payload = _payload(reported_confirmations=1, block_seq=100)
    _install_chain(monkeypatch, payload, head_seq=100, block_seq=100)
    monkeypatch.setattr(payment_app, "PAYMENT_MIN_CONFIRMATIONS", 1)

    result = payment_app.verify_nch_payment_on_chain(TXID, DESTINATION, 80)

    assert result["ok"] is True
    assert result["confirmations"] == 1
    assert result["hours_received"] == 100


def test_wrong_explorer_txid_is_rejected(monkeypatch):
    _install_chain(monkeypatch, _payload(txid="d" * 64))
    with pytest.raises(payment_app.PaymentVerificationError, match="does not match") as exc:
        payment_app.verify_nch_payment_on_chain(TXID, DESTINATION, 80)
    assert exc.value.http_status == 503


def test_tx_must_be_present_in_canonical_block(monkeypatch):
    _install_chain(monkeypatch, block_txids=["d" * 64])
    with pytest.raises(payment_app.PaymentVerificationError, match="not present") as exc:
        payment_app.verify_nch_payment_on_chain(TXID, DESTINATION, 80)
    assert exc.value.http_status == 402
    assert exc.value.code == "transaction_inclusion_pending"


def test_reported_confirmation_depth_cannot_exceed_computed_canonical_depth(monkeypatch):
    _install_chain(monkeypatch, _payload(reported_confirmations=999))
    with pytest.raises(payment_app.PaymentVerificationError, match="internally inconsistent") as exc:
        payment_app.verify_nch_payment_on_chain(TXID, DESTINATION, 80)
    assert exc.value.http_status == 503


def test_append_during_verification_is_accepted_when_inclusion_block_is_stable(monkeypatch):
    payload = _payload(reported_confirmations=6)
    _install_chain(monkeypatch, payload, head_seq=106)
    heads = iter([
        {"seq": 105, "block_hash": "c" * 64, "explorer": "https://explorer.test"},
        {"seq": 106, "block_hash": "d" * 64, "explorer": "https://explorer.test"},
        {"seq": 106, "block_hash": "d" * 64, "explorer": "https://explorer.test"},
    ])
    monkeypatch.setattr(payment_app, "fetch_chain_head", lambda explorer_base=None: next(heads))
    result = payment_app.verify_nch_payment_on_chain(TXID, DESTINATION, 80)
    assert result["confirmations"] == 7


def test_inclusion_block_change_during_verification_is_rejected(monkeypatch):
    _install_chain(monkeypatch)
    timestamp = int(time.time())
    blocks = iter([
        ({"header": {"seq": 100, "block_hash": BLOCK_HASH, "timestamp": timestamp}, "body": {"txns": [{"txid": TXID}]}}, "https://explorer.test"),
        ({"header": {"seq": 100, "block_hash": "e" * 64, "timestamp": timestamp}, "body": {"txns": [{"txid": TXID}]}}, "https://explorer.test"),
    ])
    monkeypatch.setattr(payment_app, "fetch_block", lambda seq, explorer_base=None: next(blocks))
    with pytest.raises(payment_app.PaymentVerificationError, match="possible reorganization") as exc:
        payment_app.verify_nch_payment_on_chain(TXID, DESTINATION, 80)
    assert exc.value.http_status == 503


def test_insufficient_computed_depth_is_rejected_even_when_status_says_confirmed(monkeypatch):
    _install_chain(monkeypatch, _payload(reported_confirmations=5), head_seq=104)
    with pytest.raises(payment_app.PaymentVerificationError, match="Need at least 6") as exc:
        payment_app.verify_nch_payment_on_chain(TXID, DESTINATION, 80)
    assert exc.value.http_status == 402
    assert exc.value.code == "confirmations_pending"
    assert exc.value.details == {"current_confirmations": 5, "required_confirmations": 6}


def test_unconfirmed_and_unknown_transactions_are_rejected(monkeypatch):
    _install_chain(monkeypatch, _payload(confirmed=False, unconfirmed=True))
    with pytest.raises(payment_app.PaymentVerificationError, match="not confirmed") as exc:
        payment_app.verify_nch_payment_on_chain(TXID, DESTINATION, 80)
    assert exc.value.code == "transaction_unconfirmed"
    _install_chain(monkeypatch, _payload(confirmed=False, unconfirmed=False, unknown=True))
    with pytest.raises(payment_app.PaymentVerificationError, match="cannot determine") as unknown_exc:
        payment_app.verify_nch_payment_on_chain(TXID, DESTINATION, 80)
    assert unknown_exc.value.http_status == 402
    assert unknown_exc.value.code == "transaction_status_unavailable"


def test_invalid_destination_and_insufficient_hours_are_rejected(monkeypatch):
    _install_chain(monkeypatch)
    with pytest.raises(payment_app.PaymentVerificationError, match="No output pays"):
        payment_app.verify_nch_payment_on_chain(TXID, "another-address", 80)
    with pytest.raises(payment_app.PaymentVerificationError, match="Insufficient NCH"):
        payment_app.verify_nch_payment_on_chain(TXID, DESTINATION, 101)


def test_malformed_hours_are_not_silently_truncated_or_zero_filled(monkeypatch):
    _install_chain(monkeypatch, _payload(outputs=[{"dst": DESTINATION, "hours": "100.9"}]))
    with pytest.raises(payment_app.PaymentVerificationError, match="output 0 hours") as exc:
        payment_app.verify_nch_payment_on_chain(TXID, DESTINATION, 80)
    assert exc.value.http_status == 503


def test_exact_amount_rejects_overpayment(monkeypatch):
    _install_chain(monkeypatch)
    with pytest.raises(payment_app.PaymentVerificationError, match="exactly 99"):
        payment_app.verify_nch_payment_on_chain(TXID, DESTINATION, 99, exact_amount=True)


def test_txid_must_be_exactly_32_bytes_hex(monkeypatch):
    with pytest.raises(payment_app.PaymentVerificationError, match="Invalid transaction hash"):
        payment_app.verify_nch_payment_on_chain("a" * 63, DESTINATION, 1)
    assert payment_app._is_plausible_txid("a" * 64)
    assert not payment_app._is_plausible_txid("a" * 65)


def _ledger_db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE used_transactions (
        tx_hash TEXT PRIMARY KEY, product TEXT NOT NULL, ref_id INTEGER,
        amount_nch INTEGER, used_at TEXT NOT NULL, intent_id TEXT,
        state TEXT NOT NULL DEFAULT 'consumed', block_seq INTEGER,
        block_hash TEXT, confirmations INTEGER
    )""")
    db.execute("CREATE UNIQUE INDEX idx_used_transactions_intent ON used_transactions(intent_id) WHERE intent_id IS NOT NULL AND intent_id <> ''")
    return db


def test_permanent_anti_replay_and_exact_same_intent_recovery():
    db = _ledger_db()
    assert payment_app._claim_tx(db, TXID, "storage", 80, intent_id="intent-1", block_seq=100,
                                 block_hash=BLOCK_HASH, confirmations=6)
    db.commit()
    assert payment_app._tx_already_used(db, TXID) is True
    assert payment_app._tx_already_used(db, TXID, product="storage", intent_id="intent-1") is True
    assert not payment_app._claim_tx(db, TXID, "burn", 80, intent_id="intent-2")

    db.execute("UPDATE used_transactions SET state='provisioning_failed' WHERE tx_hash=?", (TXID,))
    db.commit()
    assert payment_app._tx_already_used(db, TXID, product="storage", intent_id="intent-1") is False
    assert payment_app._claim_tx(db, TXID, "storage", 80, intent_id="intent-1", block_seq=100,
                                 block_hash=BLOCK_HASH, confirmations=7) is True
    state = db.execute("SELECT state FROM used_transactions WHERE tx_hash=?", (TXID,)).fetchone()[0]
    assert state == "provisioning"
    # A second worker cannot claim the same failed provisioning retry.
    assert not payment_app._claim_tx(db, TXID, "storage", 80, intent_id="intent-1", block_seq=100,
                                     block_hash=BLOCK_HASH, confirmations=7)
    assert not payment_app._claim_tx(db, "d" * 64, "storage", 80, intent_id="intent-1")
    db.rollback()
    state = db.execute("SELECT state FROM used_transactions WHERE tx_hash=?", (TXID,)).fetchone()[0]
    assert state == "provisioning_failed"


def test_claim_is_refused_when_ledger_schema_or_database_is_unavailable():
    db = sqlite3.connect(":memory:")
    assert payment_app._claim_tx(db, TXID, "mail", 10, intent_id="intent") is False


def test_claim_requires_intent_and_verified_chain_evidence():
    db = _ledger_db()
    assert not payment_app._claim_tx(
        db, TXID, "mail", 80, intent_id="intent",
        block_seq=None, block_hash=BLOCK_HASH, confirmations=6,
    )
    assert not payment_app._claim_tx(
        db, TXID, "mail", 80, intent_id=None,
        block_seq=100, block_hash=BLOCK_HASH, confirmations=6,
    )
    assert not payment_app._claim_tx(
        db, TXID, "mail", 80, intent_id="intent",
        block_seq=100, block_hash="not-a-block-hash", confirmations=6,
    )
    assert not payment_app._claim_tx(
        db, TXID, "unknown-product", 80, intent_id="intent",
        block_seq=100, block_hash=BLOCK_HASH, confirmations=6,
    )
    assert db.execute("SELECT COUNT(*) FROM used_transactions").fetchone()[0] == 0


def test_legacy_used_transaction_table_migrates_without_dropping_replay_rows(tmp_path, monkeypatch):
    db_path = tmp_path / "legacy.sqlite3"
    legacy = sqlite3.connect(db_path)
    legacy.execute("CREATE TABLE used_transactions (tx_hash TEXT PRIMARY KEY, product TEXT NOT NULL, ref_id INTEGER, amount_nch INTEGER, used_at TEXT NOT NULL)")
    legacy.execute("INSERT INTO used_transactions VALUES (?, 'mail', 1, 80, '2026-01-01T00:00:00+00:00')", (TXID,))
    legacy.commit()
    legacy.close()

    monkeypatch.setattr(payment_app, "DB_PATH", str(db_path))
    payment_app.init_db()

    migrated = sqlite3.connect(db_path)
    cols = {row[1] for row in migrated.execute("PRAGMA table_info(used_transactions)")}
    assert {"intent_id", "state", "block_seq", "block_hash", "confirmations"}.issubset(cols)
    row = migrated.execute("SELECT tx_hash, product, state FROM used_transactions WHERE tx_hash=?", (TXID,)).fetchone()
    assert row == (TXID, "mail", "consumed")
    indexes = {row[1] for row in migrated.execute("PRAGMA index_list(used_transactions)")}
    assert "idx_used_transactions_intent" in indexes
    migrated.close()


def test_payment_inclusion_must_postdate_its_payment_intent(monkeypatch):
    block_timestamp = int(time.time()) - 120
    _install_chain(monkeypatch, block_timestamp=block_timestamp)
    from datetime import datetime, timezone, timedelta
    intent_created = (datetime.fromtimestamp(block_timestamp + 1, tz=timezone.utc)).isoformat()
    with pytest.raises(payment_app.PaymentVerificationError, match="before this payment intent"):
        payment_app.verify_nch_payment_on_chain(TXID, DESTINATION, 80, not_before=intent_created)


def test_stale_inclusion_block_is_rejected_even_when_transaction_payload_time_is_fresh(monkeypatch):
    _install_chain(monkeypatch, block_timestamp=int(time.time()) - 7200)
    with pytest.raises(payment_app.PaymentVerificationError, match="too old"):
        payment_app.verify_nch_payment_on_chain(TXID, DESTINATION, 80)


def test_source_bound_payment_verification_does_not_require_genesis_or_health_identity(monkeypatch):
    payload = _payload()
    now = int(time.time())
    block = {
        "header": {"seq": 100, "block_hash": BLOCK_HASH, "timestamp": now},
        "body": {"txns": [{"txid": TXID}]},
    }
    monkeypatch.setattr(payment_app, "NCH_PAYMENT_CHAIN_IDENTITY_MODE", "source-bound")
    monkeypatch.setattr(payment_app, "NCH_CHAIN_GENESIS_HASH", "d" * 64)
    monkeypatch.setattr(payment_app, "NCH_CHAIN_EXPECTED_COIN_NAME", "privateness")
    monkeypatch.setattr(payment_app, "NCH_CHAIN_EXPECTED_TICKER", "NESS")
    monkeypatch.setattr(payment_app, "NCH_CHAIN_EXPECTED_HOURS_TICKER", "NCH")
    monkeypatch.setattr(payment_app, "fetch_transaction", lambda txid: (payload, "https://skycoin-fiber.example"))
    monkeypatch.setattr(payment_app, "_explorer_get", lambda *a, **k: pytest.fail("source-bound settlement must not request health/genesis metadata"))
    monkeypatch.setattr(payment_app, "fetch_block", lambda seq, explorer_base=None: (block, "https://skycoin-fiber.example"))
    heads = iter([
        {"seq": 105, "block_hash": HEAD_HASH, "explorer": "https://skycoin-fiber.example"},
        {"seq": 105, "block_hash": HEAD_HASH, "explorer": "https://skycoin-fiber.example"},
        {"seq": 105, "block_hash": HEAD_HASH, "explorer": "https://skycoin-fiber.example"},
    ])
    monkeypatch.setattr(payment_app, "fetch_chain_head", lambda explorer_base=None: next(heads))
    monkeypatch.setattr(payment_app, "PAYMENT_MIN_CONFIRMATIONS", 6)
    monkeypatch.setattr(payment_app, "PAYMENT_TX_MAX_AGE_SEC", 3600)
    result = payment_app.verify_nch_payment_on_chain(TXID, DESTINATION, 80, expected_chain_genesis_hash="e" * 64)
    assert result["ok"] is True
    assert result["hours_received"] == 100
    assert result["chain_genesis_hash"] == ""


def test_fiber_base_coin_asset_uses_coins_field_and_exact_atomic_units(monkeypatch):
    payload = _payload(outputs=[
        {"dst": DESTINATION, "coins": "0.750001", "hours": 42},
        {"dst": "other-address", "coins": "9.000000", "hours": 500},
    ])
    _install_chain(monkeypatch, payload)
    monkeypatch.setattr(payment_app, "NCH_PAYMENT_CHAIN_IDENTITY_MODE", "source-bound")
    result = payment_app.verify_fiber_asset_payment_on_chain(
        TXID, DESTINATION, 750001, "FIBER_BASE_COIN", exact_amount=True,
        expected_chain_genesis_hash="f" * 64,
    )
    assert result["asset_code"] == "FIBER_BASE_COIN"
    assert result["asset_amount_atomic"] == 750001
    assert result["coins_atomic_received"] == 750001
    assert result["coins_received"] == "0.750001"
    assert "hours_received" not in result


def test_fiber_asset_parser_never_uses_float_or_rounds_base_coin_values():
    from fiber_payment_assets import get_fiber_asset

    coin = get_fiber_asset("FIBER_BASE_COIN")
    assert coin.parse_output("1513.000000") == 1_513_000_000
    assert coin.parse_configured_amount("0.000001") == 1
    assert coin.format_atomic(1_513_000_000) == "1513.000000"
    with pytest.raises(ValueError):
        coin.parse_output(1.5)
    with pytest.raises(ValueError):
        coin.parse_output("0.0000001")
    with pytest.raises(ValueError):
        coin.parse_output("1e-6")


def test_fiber_coin_hours_and_base_coin_are_separate_asset_rails():
    from fiber_payment_assets import get_fiber_asset

    hours = get_fiber_asset("NCH")
    base = get_fiber_asset("FIBER_BASE_COIN")
    assert hours.output_field == "hours" and hours.decimals == 0
    assert base.output_field == "coins" and base.decimals == 6
    assert hours.parse_output("120") == 120
    assert base.parse_output("120.000000") == 120_000_000


def test_documented_verbose_transaction_status_without_unknown_is_supported(monkeypatch):
    # The published Fiber verbose response omits status.unknown. Confirmed and
    # unconfirmed remain explicit, so canonical inclusion is still provable.
    payload = _payload()
    payload["status"].pop("unknown")
    _install_chain(monkeypatch, payload)
    result = payment_app.verify_nch_payment_on_chain(TXID, DESTINATION, 80)
    assert result["ok"] is True
    assert result["confirmations"] == 6


def test_missing_unknown_with_ambiguous_false_flags_fails_closed(monkeypatch):
    payload = _payload(confirmed=False, unconfirmed=False)
    payload["status"].pop("unknown")
    _install_chain(monkeypatch, payload)
    with pytest.raises(payment_app.PaymentVerificationError, match="cannot determine") as exc:
        payment_app.verify_nch_payment_on_chain(TXID, DESTINATION, 80)
    assert exc.value.http_status == 402


def test_inconsistent_verbose_confirmation_flags_are_rejected(monkeypatch):
    payload = _payload()
    payload["status"].pop("unknown")
    payload["status"]["confirmed"] = True
    payload["status"]["unconfirmed"] = True
    _install_chain(monkeypatch, payload)
    with pytest.raises(payment_app.PaymentVerificationError, match="contradictory") as exc:
        payment_app.verify_nch_payment_on_chain(TXID, DESTINATION, 80)
    assert exc.value.http_status == 503


def test_old_transaction_requires_explicit_late_xpub_authorization(monkeypatch):
    old_timestamp = int(time.time()) - 7200
    payload = _payload(reported_confirmations=1, block_seq=100)
    payload["time"] = old_timestamp
    payload["txn"]["timestamp"] = old_timestamp
    _install_chain(monkeypatch, payload, head_seq=100, block_seq=100, block_timestamp=old_timestamp)
    monkeypatch.setattr(payment_app, "PAYMENT_TX_MAX_AGE_SEC", 1800)
    monkeypatch.setattr(payment_app, "PAYMENT_MIN_CONFIRMATIONS", 1)
    created = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(old_timestamp - 60))

    with pytest.raises(payment_app.PaymentVerificationError) as exc:
        payment_app.verify_nch_payment_on_chain(TXID, DESTINATION, 80, not_before=created)
    assert exc.value.code == "transaction_too_old"

    result = payment_app.verify_nch_payment_on_chain(
        TXID, DESTINATION, 80, not_before=created,
        allow_late_xpub_recovery=True,
    )
    assert result["late_xpub_recovery"] is True
    assert result["hours_received"] == 100


def test_late_authorization_still_requires_intent_creation_time_and_exact_address(monkeypatch):
    old_timestamp = int(time.time()) - 7200
    payload = _payload(reported_confirmations=1, block_seq=100)
    payload["time"] = old_timestamp
    payload["txn"]["timestamp"] = old_timestamp
    _install_chain(monkeypatch, payload, head_seq=100, block_seq=100, block_timestamp=old_timestamp)
    monkeypatch.setattr(payment_app, "PAYMENT_TX_MAX_AGE_SEC", 1800)
    monkeypatch.setattr(payment_app, "PAYMENT_MIN_CONFIRMATIONS", 1)

    with pytest.raises(payment_app.PaymentVerificationError) as exc:
        payment_app.verify_nch_payment_on_chain(
            TXID, DESTINATION, 80, allow_late_xpub_recovery=True,
        )
    assert exc.value.code == "late_recovery_binding_missing"

    with pytest.raises(payment_app.PaymentVerificationError) as address_exc:
        payment_app.verify_nch_payment_on_chain(
            TXID, "different-address", 80,
            not_before=time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(old_timestamp - 60)),
            allow_late_xpub_recovery=True,
        )
    assert address_exc.value.code == "payment_address_mismatch"
