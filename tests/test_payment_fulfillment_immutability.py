import json
import sqlite3
import pytest

from payment_intents import (
    PaymentIntentError,
    record_payment_fulfillment,
)


def _db(with_receipt=True):
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE payment_intent_ledger (
        intent_id TEXT, product TEXT, plan TEXT, amount_nch INTEGER, pay_address TEXT,
        address_source TEXT, wallet_id TEXT, derivation_branch INTEGER, derivation_index INTEGER,
        ledger_state TEXT, status TEXT, tx_hash TEXT, chain_genesis_hash TEXT
    )""")
    db.execute("""CREATE TABLE payment_address_credits (
        tx_hash TEXT, intent_id TEXT, product TEXT, plan TEXT, pay_address TEXT,
        address_source TEXT, wallet_id TEXT, derivation_branch INTEGER, derivation_index INTEGER,
        expected_amount_nch INTEGER, received_amount_nch INTEGER, asset_code TEXT,
        block_seq INTEGER, block_hash TEXT, confirmations INTEGER, block_timestamp INTEGER,
        outputs_json TEXT, chain_genesis_hash TEXT
    )""")
    db.execute("""INSERT INTO payment_intent_ledger VALUES
        ('intent-1234567890','storage','plus',80,'address-1','xpub','wallet-1234567890',0,12,'complete','paid',?, '')""", ('a' * 64,))
    if with_receipt:
        db.execute("""INSERT INTO payment_address_credits VALUES
            ('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
             'intent-1234567890','storage','plus','address-1','xpub','wallet-1234567890',0,12,
             80,80,'FIBER_COIN_HOURS',2562,
             'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb',
             1,1796500000,?,'')""", (
                 json.dumps([{'dst': 'address-1', 'amount_atomic': 80}]),
             ))
    db.commit()
    return db


def _record(db, *, resource_id='resource-1', result=None):
    record_payment_fulfillment(
        db,
        intent_id='intent-1234567890',
        product='storage',
        owner_key='owner-1234567890',
        fulfillment_kind='storage_object',
        resource_id=resource_id,
        tx_hash='a' * 64,
        result=result or {'token': 'token-1234567890', 'status': 'active'},
        fulfilled_at='2026-12-07T12:00:00+00:00',
    )


def test_fulfillment_requires_caller_owned_transaction():
    db = _db()
    with pytest.raises(PaymentIntentError) as exc:
        _record(db)
    assert exc.value.code == 'fulfillment_transaction_required'
    assert db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='payment_intent_fulfillments'").fetchone() is None


def test_fulfillment_requires_permanent_address_credit_receipt():
    db = _db(with_receipt=False)
    db.execute('BEGIN IMMEDIATE')
    with pytest.raises(PaymentIntentError) as exc:
        _record(db)
    assert exc.value.code == 'fulfillment_address_credit_missing'
    db.rollback()


def test_exact_fulfillment_replay_is_idempotent():
    db = _db()
    db.execute('BEGIN IMMEDIATE')
    _record(db)
    db.commit()

    db.execute('BEGIN IMMEDIATE')
    _record(db)
    db.commit()

    rows = db.execute('SELECT * FROM payment_intent_fulfillments').fetchall()
    assert len(rows) == 1
    assert rows[0]['resource_id'] == 'resource-1'


@pytest.mark.parametrize('resource_id,result', [
    ('resource-2', {'token': 'token-1234567890', 'status': 'active'}),
    ('resource-1', {'token': 'other-token-123456', 'status': 'active'}),
])
def test_conflicting_fulfillment_replay_is_rejected(resource_id, result):
    db = _db()
    db.execute('BEGIN IMMEDIATE')
    _record(db)
    db.commit()

    db.execute('BEGIN IMMEDIATE')
    with pytest.raises(PaymentIntentError) as exc:
        _record(db, resource_id=resource_id, result=result)
    assert exc.value.code == 'fulfillment_binding_conflict'
    db.rollback()
    row = db.execute('SELECT resource_id,result_json FROM payment_intent_fulfillments').fetchone()
    assert row['resource_id'] == 'resource-1'
    assert 'token-1234567890' in row['result_json']


def _paid_replay_db():
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript('''
      CREATE TABLE payment_intent_ledger (
        intent_id TEXT, product TEXT, plan TEXT, amount_nch INTEGER, pay_address TEXT,
        address_source TEXT, wallet_id TEXT, derivation_branch INTEGER, derivation_index INTEGER,
        ledger_state TEXT, status TEXT, tx_hash TEXT, chain_genesis_hash TEXT
      );
      CREATE TABLE payment_address_credits (
        tx_hash TEXT, intent_id TEXT, product TEXT, plan TEXT, pay_address TEXT,
        address_source TEXT, wallet_id TEXT, derivation_branch INTEGER, derivation_index INTEGER,
        expected_amount_nch INTEGER, received_amount_nch INTEGER, asset_code TEXT,
        block_seq INTEGER, block_hash TEXT, confirmations INTEGER, block_timestamp INTEGER,
        outputs_json TEXT, chain_genesis_hash TEXT
      );
      CREATE TABLE payment_intents (intent_id TEXT, product TEXT, status TEXT, tx_hash TEXT);
      CREATE TABLE used_transactions (tx_hash TEXT, product TEXT, intent_id TEXT, state TEXT);
      CREATE TABLE nch_address_allocator (
        intent_id TEXT, wallet_id TEXT, branch INTEGER, derivation_index INTEGER, address TEXT
      );
      CREATE TABLE nch_wallet_registry (wallet_id TEXT, derivation_profile TEXT);
    ''')
    txid = 'a' * 64
    address = 'address-1'
    db.execute('''INSERT INTO payment_intent_ledger VALUES
      ('intent-1234567890','storage','plus',80,?,'xpub','wallet-1234567890',0,12,'complete','paid',?,'')''',
      (address, txid))
    db.execute('''INSERT INTO payment_address_credits VALUES
      (?, 'intent-1234567890','storage','plus',?,'xpub','wallet-1234567890',0,12,
       80,80,'FIBER_COIN_HOURS',2562,?,1,1796500000,?,'')''',
      (txid, address, 'b' * 64, json.dumps([{'dst': address, 'amount_atomic': 80}])))
    db.execute("INSERT INTO payment_intents VALUES ('intent-1234567890','storage','paid',?)", (txid,))
    db.execute("INSERT INTO used_transactions VALUES (?,'storage','intent-1234567890','consumed')", (txid,))
    db.execute("INSERT INTO nch_address_allocator VALUES ('intent-1234567890','wallet-1234567890',0,12,?)", (address,))
    db.execute("INSERT INTO nch_wallet_registry VALUES ('wallet-1234567890','bip44-skycoin-coin8000-account0-external')")
    db.commit()
    return db


def test_fulfillment_replay_revalidates_financial_receipt_and_xpub_claim():
    from payment_intents import load_payment_fulfillment
    db = _paid_replay_db()
    db.execute('BEGIN IMMEDIATE')
    _record(db)
    db.commit()
    replay = load_payment_fulfillment(
        db, intent_id='intent-1234567890', product='storage',
        owner_key='owner-1234567890', tx_hash='a' * 64,
    )
    assert replay and replay['already_fulfilled'] is True
    assert replay['address_credit_verified'] is True
    assert replay['anti_replay_verified'] is True


def test_fulfillment_replay_fails_closed_when_address_credit_is_missing():
    from payment_intents import load_payment_fulfillment
    db = _paid_replay_db()
    db.execute('BEGIN IMMEDIATE')
    _record(db)
    db.commit()
    db.execute('DELETE FROM payment_address_credits')
    assert load_payment_fulfillment(
        db, intent_id='intent-1234567890', product='storage',
        owner_key='owner-1234567890', tx_hash='a' * 64,
    ) is None


def test_fulfillment_replay_fails_closed_when_txid_claim_is_missing():
    from payment_intents import load_payment_fulfillment
    db = _paid_replay_db()
    db.execute('BEGIN IMMEDIATE')
    _record(db)
    db.commit()
    db.execute('DELETE FROM used_transactions')
    assert load_payment_fulfillment(
        db, intent_id='intent-1234567890', product='storage',
        owner_key='owner-1234567890', tx_hash='a' * 64,
    ) is None


def test_fulfillment_replay_fails_closed_on_receipt_output_drift():
    from payment_intents import load_payment_fulfillment
    db = _paid_replay_db()
    db.execute('BEGIN IMMEDIATE')
    _record(db)
    db.commit()
    db.execute("UPDATE payment_address_credits SET outputs_json=?", (
        json.dumps([{'dst': 'different-address', 'amount_atomic': 80}]),
    ))
    assert load_payment_fulfillment(
        db, intent_id='intent-1234567890', product='storage',
        owner_key='owner-1234567890', tx_hash='a' * 64,
    ) is None
