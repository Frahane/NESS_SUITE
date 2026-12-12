import json
import sqlite3

from voip import _voip_paid_settlement_consistent

TXID = 'b' * 64
INTENT_ID = 'voice-intent-123456789'
ADDRESS = '266fakMUPjjxexckEvitGKV3EAotGFsxpv'


def _fixture():
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript('''
      CREATE TABLE payment_address_credits (
        tx_hash TEXT, intent_id TEXT, product TEXT, plan TEXT, pay_address TEXT,
        address_source TEXT, wallet_id TEXT, derivation_branch INTEGER, derivation_index INTEGER,
        expected_amount_nch INTEGER, received_amount_nch INTEGER, asset_code TEXT,
        chain_genesis_hash TEXT, block_seq INTEGER, block_hash TEXT, confirmations INTEGER,
        block_timestamp INTEGER, outputs_json TEXT
      );
      CREATE TABLE voip_ledger (
        id INTEGER PRIMARY KEY, wallet_id TEXT, event_type TEXT, seconds INTEGER,
        delta_available INTEGER, delta_reserved INTEGER, intent_id TEXT, tx_hash TEXT,
        idempotency_key TEXT, metadata_json TEXT
      );
    ''')
    db.execute('''INSERT INTO payment_address_credits VALUES (
      ?, ?, 'voip', '5m', ?, 'xpub', 'nv-wallet-1234567890', 0, 2,
      10, 10, 'FIBER_COIN_HOURS', '', 2562, ?, 1, 1790000000, ?
    )''', (TXID, INTENT_ID, ADDRESS, 'c' * 64,
          json.dumps([{'dst': ADDRESS, 'amount_atomic': 10}])))
    db.execute('''INSERT INTO voip_ledger(
      wallet_id,event_type,seconds,delta_available,delta_reserved,intent_id,tx_hash,
      idempotency_key,metadata_json
    ) VALUES ('nv-wallet-1234567890','PURCHASE',300,300,0,?,?,?,?)''',
      (INTENT_ID, TXID, f'purchase:{TXID}', json.dumps({'package_id': '5m', 'amount_nch': 10})))
    intent = {
        'intent_id': INTENT_ID,
        'wallet_id': 'nv-wallet-1234567890',
        'package_id': '5m',
        'credited_seconds': 300,
        'amount_nch': 10,
        'status': 'paid',
        'tx_hash': TXID,
        'core_status': 'paid',
        'suite_tx_hash': TXID,
        'suite_product': 'voip',
        'suite_plan': '5m',
        'suite_amount_nch': 10,
        'suite_wallet_id': 'nv-wallet-1234567890',
        'suite_pay_address': ADDRESS,
        'suite_address_source': 'xpub',
        'suite_derivation_branch': 0,
        'suite_derivation_index': 2,
        'suite_chain_genesis_hash': '',
    }
    return db, intent


def test_voice_paid_replay_requires_receipt_and_wallet_purchase_ledger():
    db, intent = _fixture()
    assert _voip_paid_settlement_consistent(db, intent, TXID) is True


def test_voice_paid_replay_rejects_missing_receipt():
    db, intent = _fixture()
    db.execute('DELETE FROM payment_address_credits')
    assert _voip_paid_settlement_consistent(db, intent, TXID) is False


def test_voice_paid_replay_rejects_wrong_wallet_credit():
    db, intent = _fixture()
    db.execute("UPDATE voip_ledger SET delta_available=299")
    assert _voip_paid_settlement_consistent(db, intent, TXID) is False


def test_voice_paid_replay_rejects_different_txid():
    db, intent = _fixture()
    intent['suite_tx_hash'] = 'd' * 64
    assert _voip_paid_settlement_consistent(db, intent, TXID) is False
