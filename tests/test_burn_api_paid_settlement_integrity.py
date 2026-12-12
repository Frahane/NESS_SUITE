import json
import sqlite3

from burn_public_api import _burn_api_paid_settlement_consistent

TXID = 'a' * 64
INTENT = 'burn-api-intent-123456789'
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
      CREATE TABLE used_transactions (tx_hash TEXT, product TEXT, intent_id TEXT, state TEXT);
    ''')
    receipt_outputs = json.dumps([{'dst': ADDRESS, 'amount_atomic': 101}])
    db.execute('''INSERT INTO payment_address_credits VALUES (
      ?, ?, 'burn_api', 'month', ?, 'xpub', 'privateness-treasury', 0, 24,
      100, 101, 'FIBER_COIN_HOURS', '', 3000, ?, 1, 1790000000, ?
    )''', (TXID, INTENT, ADDRESS, 'b' * 64, receipt_outputs))
    db.execute("INSERT INTO used_transactions VALUES (?, 'burn_api', ?, 'consumed')", (TXID, INTENT))
    payment = {'status': 'paid', 'tx_hash': TXID, 'amount_nch': 100}
    intent = {
        'intent_id': INTENT, 'status': 'paid', 'tx_hash': TXID,
        'product': 'burn_api', 'plan': 'month', 'amount_nch': 100,
        'pay_address': ADDRESS, 'address_source': 'xpub',
        'wallet_id': 'privateness-treasury', 'derivation_branch': 0,
        'derivation_index': 24, 'chain_genesis_hash': '',
    }
    return db, payment, intent


def test_burn_api_paid_replay_requires_exact_receipt_and_txid_claim():
    db, payment, intent = _fixture()
    assert _burn_api_paid_settlement_consistent(db, payment, intent, TXID) is True


def test_burn_api_paid_replay_rejects_missing_receipt():
    db, payment, intent = _fixture()
    db.execute('DELETE FROM payment_address_credits')
    assert _burn_api_paid_settlement_consistent(db, payment, intent, TXID) is False


def test_burn_api_paid_replay_rejects_wrong_used_transaction_binding():
    db, payment, intent = _fixture()
    db.execute("UPDATE used_transactions SET product='mail'")
    assert _burn_api_paid_settlement_consistent(db, payment, intent, TXID) is False


def test_burn_api_paid_replay_rejects_output_total_mismatch():
    db, payment, intent = _fixture()
    db.execute('UPDATE payment_address_credits SET outputs_json=?',
               (json.dumps([{'dst': ADDRESS, 'amount_atomic': 100}]),))
    assert _burn_api_paid_settlement_consistent(db, payment, intent, TXID) is False
