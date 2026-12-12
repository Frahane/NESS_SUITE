import json
import sqlite3

from invoice import _invoice_paid_receipt_consistent

TXID = 'e' * 64
ADDRESS = '266fakMUPjjxexckEvitGKV3EAotGFsxpv'


def _fixture():
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript('''
      CREATE TABLE payment_address_credits (
        tx_hash TEXT, intent_id TEXT, product TEXT, plan TEXT, pay_address TEXT,
        address_source TEXT, expected_amount_nch INTEGER, received_amount_nch INTEGER,
        asset_code TEXT, chain_genesis_hash TEXT, block_seq INTEGER, block_hash TEXT, confirmations INTEGER,
        block_timestamp INTEGER, outputs_json TEXT
      );
      CREATE TABLE used_transactions (
        tx_hash TEXT PRIMARY KEY, product TEXT, intent_id TEXT, state TEXT
      );
    ''')
    db.execute('''INSERT INTO payment_address_credits VALUES (
      ?, 'invoice:9', 'invoice', 'invoice', ?, 'merchant', 80, 81,
      'FIBER_COIN_HOURS', '', 2562, ?, 1, 1790000000, ?
    )''', (TXID, ADDRESS, 'f' * 64,
          json.dumps([{'dst': ADDRESS, 'amount_atomic': 81}])))
    db.execute("INSERT INTO used_transactions VALUES (?, 'invoice', 'invoice:9', 'consumed')", (TXID,))
    invoice = {
        'id': 9, 'status': 'paid', 'tx_hash': TXID, 'pay_to_address': ADDRESS,
        'purpose': 'invoice', 'amount_nch': 80, 'amount_received': 81, 'chain_genesis_hash': '',
    }
    return db, invoice


def test_paid_invoice_replay_requires_exact_merchant_receipt_and_claim():
    db, invoice = _fixture()
    assert _invoice_paid_receipt_consistent(db, invoice, TXID) is True


def test_paid_invoice_replay_rejects_missing_receipt():
    db, invoice = _fixture()
    db.execute('DELETE FROM payment_address_credits')
    assert _invoice_paid_receipt_consistent(db, invoice, TXID) is False


def test_paid_invoice_replay_rejects_wrong_replay_claim():
    db, invoice = _fixture()
    db.execute("UPDATE used_transactions SET product='mail'")
    assert _invoice_paid_receipt_consistent(db, invoice, TXID) is False


def test_paid_invoice_replay_rejects_output_amount_drift():
    db, invoice = _fixture()
    db.execute("UPDATE payment_address_credits SET outputs_json=?", (json.dumps([{'dst': ADDRESS, 'amount_atomic': 80}]),))
    assert _invoice_paid_receipt_consistent(db, invoice, TXID) is False
