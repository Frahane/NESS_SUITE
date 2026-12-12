import json
import sqlite3

import pytest
from scripts.backup_database import BackupError, _payment_address_credit_integrity, _payment_fulfillment_integrity

TXID = '1' * 64
BLOCK = '2' * 64
ADDRESS = '266fakMUPjjxexckEvitGKV3EAotGFsxpv'
INTENT = 'intent-1234567890123456'


def _base_db(status='expired', tx_hash=None):
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript('''
      CREATE TABLE payment_address_credits (
        tx_hash TEXT, intent_id TEXT, product TEXT, plan TEXT, pay_address TEXT,
        address_source TEXT, wallet_id TEXT, derivation_branch INTEGER, derivation_index INTEGER,
        expected_amount_nch INTEGER, received_amount_nch INTEGER, asset_code TEXT,
        chain_genesis_hash TEXT, block_seq INTEGER, block_hash TEXT, confirmations INTEGER,
        block_timestamp INTEGER, outputs_json TEXT, credited_at TEXT
      );
      CREATE TABLE payment_intent_ledger (
        intent_id TEXT, product TEXT, plan TEXT, amount_nch INTEGER, pay_address TEXT,
        address_source TEXT, wallet_id TEXT, derivation_branch INTEGER, derivation_index INTEGER,
        status TEXT, tx_hash TEXT, ledger_state TEXT
      );
      CREATE TABLE payment_intents (
        intent_id TEXT, product TEXT, plan TEXT, amount_nch INTEGER, pay_address TEXT,
        address_source TEXT, wallet_id TEXT, derivation_branch INTEGER, derivation_index INTEGER,
        status TEXT, tx_hash TEXT
      );
      CREATE TABLE nch_address_allocator (
        intent_id TEXT, wallet_id TEXT, branch INTEGER, derivation_index INTEGER, address TEXT
      );
      CREATE TABLE nch_wallet_registry (wallet_id TEXT, derivation_profile TEXT);
      CREATE TABLE used_transactions (
        tx_hash TEXT, product TEXT, intent_id TEXT, state TEXT
      );
    ''')
    outputs = json.dumps([{'dst': ADDRESS, 'amount_atomic': 81}])
    db.execute('''INSERT INTO payment_address_credits VALUES (
      ?, ?, 'mail', 'flash', ?, 'xpub', 'privateness-treasury', 0, 12,
      80, 81, 'FIBER_COIN_HOURS', '', 2562, ?, 1, 1790000000, ?,
      '2026-12-07T19:02:23+00:00'
    )''', (TXID, INTENT, ADDRESS, BLOCK, outputs))
    parent_tx = tx_hash if tx_hash is not None else None
    db.execute(
        "INSERT INTO payment_intent_ledger VALUES (?, 'mail', 'flash', 80, ?, 'xpub', 'privateness-treasury', 0, 12, ?, ?, 'complete')",
        (INTENT, ADDRESS, status, parent_tx),
    )
    db.execute(
        "INSERT INTO payment_intents VALUES (?, 'mail', 'flash', 80, ?, 'xpub', 'privateness-treasury', 0, 12, ?, ?)",
        (INTENT, ADDRESS, status, parent_tx),
    )
    db.execute('INSERT INTO nch_address_allocator VALUES (?, ?, 0, 12, ?)', (INTENT, 'privateness-treasury', ADDRESS))
    db.execute("INSERT INTO nch_wallet_registry VALUES ('privateness-treasury', 'bip44-skycoin-coin8000-account0-external')")
    return db


def test_backup_accepts_exact_pre_provision_xpub_receipt():
    db = _base_db()
    _payment_address_credit_integrity(db)


def test_backup_accepts_settled_xpub_receipt_with_exact_claim():
    db = _base_db(status='paid', tx_hash=TXID)
    db.execute('INSERT INTO used_transactions VALUES (?, \'mail\', ?, \'consumed\')', (TXID, INTENT))
    _payment_address_credit_integrity(db)


def test_backup_rejects_output_total_drift():
    db = _base_db()
    db.execute('UPDATE payment_address_credits SET outputs_json=?',
               (json.dumps([{'dst': ADDRESS, 'amount_atomic': 80}]),))
    with pytest.raises(BackupError, match='outputs'):
        _payment_address_credit_integrity(db)


def test_backup_rejects_xpub_allocator_conflict():
    db = _base_db()
    db.execute('UPDATE nch_address_allocator SET derivation_index=13')
    with pytest.raises(BackupError, match='allocation'):
        _payment_address_credit_integrity(db)


def test_backup_rejects_paid_receipt_without_exact_replay_claim():
    db = _base_db(status='paid', tx_hash=TXID)
    with pytest.raises(BackupError, match='anti-replay'):
        _payment_address_credit_integrity(db)


def test_backup_validates_immutable_fulfillment_against_paid_parent():
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript('''
      CREATE TABLE payment_intents (intent_id TEXT, product TEXT, status TEXT, tx_hash TEXT);
      CREATE TABLE payment_intent_fulfillments (
        intent_id TEXT, product TEXT, owner_key TEXT, fulfillment_kind TEXT,
        resource_id TEXT, tx_hash TEXT, result_json TEXT, fulfilled_at TEXT
      );
    ''')
    db.execute('INSERT INTO payment_intents VALUES (?, ?, ?, ?)', (INTENT, 'storage', 'paid', TXID))
    db.execute('''INSERT INTO payment_intent_fulfillments VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
               (INTENT, 'storage', 'owner-1234567890', 'storage_object', 'resource-1', TXID,
                json.dumps({'token': 'abc'}), '2026-12-07T12:00:00+00:00'))
    _payment_fulfillment_integrity(db)


def test_backup_rejects_fulfillment_result_corruption():
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript('''
      CREATE TABLE payment_intents (intent_id TEXT, product TEXT, status TEXT, tx_hash TEXT);
      CREATE TABLE payment_intent_fulfillments (
        intent_id TEXT, product TEXT, owner_key TEXT, fulfillment_kind TEXT,
        resource_id TEXT, tx_hash TEXT, result_json TEXT, fulfilled_at TEXT
      );
    ''')
    db.execute('INSERT INTO payment_intents VALUES (?, ?, ?, ?)', (INTENT, 'storage', 'paid', TXID))
    db.execute('''INSERT INTO payment_intent_fulfillments VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
               (INTENT, 'storage', 'owner-1234567890', 'storage_object', 'resource-1', TXID,
                '{bad-json', '2026-12-07T12:00:00+00:00'))
    with pytest.raises(BackupError, match='JSON'):
        _payment_fulfillment_integrity(db)


def test_backup_accepts_exact_paid_merchant_invoice_receipt():
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript('''
      CREATE TABLE payment_address_credits (
        tx_hash TEXT, intent_id TEXT, product TEXT, plan TEXT, pay_address TEXT,
        address_source TEXT, wallet_id TEXT, derivation_branch INTEGER, derivation_index INTEGER,
        expected_amount_nch INTEGER, received_amount_nch INTEGER, asset_code TEXT,
        chain_genesis_hash TEXT, block_seq INTEGER, block_hash TEXT, confirmations INTEGER,
        block_timestamp INTEGER, outputs_json TEXT, credited_at TEXT
      );
      CREATE TABLE invoices (
        id INTEGER, status TEXT, tx_hash TEXT, amount_nch INTEGER, amount_received INTEGER,
        pay_to_address TEXT, purpose TEXT, chain_genesis_hash TEXT
      );
      CREATE TABLE used_transactions (tx_hash TEXT, product TEXT, intent_id TEXT, state TEXT);
    ''')
    txid = '3' * 64
    block = '4' * 64
    intent_id = 'invoice:9'
    db.execute('''INSERT INTO payment_address_credits VALUES (
      ?, ?, 'invoice', 'invoice', ?, 'merchant', NULL, NULL, NULL,
      50, 52, 'FIBER_COIN_HOURS', '', 2562, ?, 1, 1796500000, ?,
      '2026-12-07T19:02:23+00:00'
    )''', (txid, intent_id, ADDRESS, block,
          json.dumps([{'dst': ADDRESS, 'amount_atomic': 52}])))
    db.execute("INSERT INTO invoices VALUES (9,'paid',?,50,52,?,'invoice','')", (txid, ADDRESS))
    db.execute("INSERT INTO used_transactions VALUES (?,'invoice',?,'consumed')", (txid, intent_id))

    _payment_address_credit_integrity(db)


def test_backup_rejects_merchant_invoice_destination_drift():
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript('''
      CREATE TABLE payment_address_credits (
        tx_hash TEXT, intent_id TEXT, product TEXT, plan TEXT, pay_address TEXT,
        address_source TEXT, wallet_id TEXT, derivation_branch INTEGER, derivation_index INTEGER,
        expected_amount_nch INTEGER, received_amount_nch INTEGER, asset_code TEXT,
        chain_genesis_hash TEXT, block_seq INTEGER, block_hash TEXT, confirmations INTEGER,
        block_timestamp INTEGER, outputs_json TEXT, credited_at TEXT
      );
      CREATE TABLE invoices (
        id INTEGER, status TEXT, tx_hash TEXT, amount_nch INTEGER, amount_received INTEGER,
        pay_to_address TEXT, purpose TEXT, chain_genesis_hash TEXT
      );
      CREATE TABLE used_transactions (tx_hash TEXT, product TEXT, intent_id TEXT, state TEXT);
    ''')
    txid = '5' * 64
    block = '6' * 64
    intent_id = 'invoice:9'
    db.execute('''INSERT INTO payment_address_credits VALUES (
      ?, ?, 'invoice', 'invoice', ?, 'merchant', NULL, NULL, NULL,
      50, 52, 'FIBER_COIN_HOURS', '', 2562, ?, 1, 1796500000, ?,
      '2026-12-07T19:02:23+00:00'
    )''', (txid, intent_id, ADDRESS, block,
          json.dumps([{'dst': ADDRESS, 'amount_atomic': 52}])))
    db.execute("INSERT INTO invoices VALUES (9,'paid',?,50,52,'DIFFERENT_ADDRESS','invoice','')", (txid,))
    db.execute("INSERT INTO used_transactions VALUES (?,'invoice',?,'consumed')", (txid, intent_id))

    with pytest.raises(BackupError, match='invoice'):
        _payment_address_credit_integrity(db)


def test_backup_rejects_invoice_receipt_when_parent_schema_lacks_chain_binding():
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript('''
      CREATE TABLE payment_address_credits (
        tx_hash TEXT, intent_id TEXT, product TEXT, plan TEXT, pay_address TEXT,
        address_source TEXT, wallet_id TEXT, derivation_branch INTEGER, derivation_index INTEGER,
        expected_amount_nch INTEGER, received_amount_nch INTEGER, asset_code TEXT,
        chain_genesis_hash TEXT, block_seq INTEGER, block_hash TEXT, confirmations INTEGER,
        block_timestamp INTEGER, outputs_json TEXT, credited_at TEXT
      );
      CREATE TABLE invoices (
        id INTEGER, status TEXT, tx_hash TEXT, amount_nch INTEGER, amount_received INTEGER,
        pay_to_address TEXT, purpose TEXT
      );
      CREATE TABLE used_transactions (tx_hash TEXT, product TEXT, intent_id TEXT, state TEXT);
    ''')
    txid = '7' * 64
    block = '8' * 64
    db.execute('''INSERT INTO payment_address_credits VALUES (
      ?, 'invoice:9', 'invoice', 'invoice', ?, 'merchant', NULL, NULL, NULL,
      50, 50, 'FIBER_COIN_HOURS', '', 2562, ?, 1, 1796500000, ?,
      '2026-12-07T19:02:23+00:00'
    )''', (txid, ADDRESS, block, json.dumps([{'dst': ADDRESS, 'amount_atomic': 50}])))
    db.execute("INSERT INTO invoices VALUES (9,'paid',?,50,50,?,'invoice')", (txid, ADDRESS))
    db.execute("INSERT INTO used_transactions VALUES (?,'invoice','invoice:9','consumed')", (txid,))
    with pytest.raises(BackupError, match='invoice parent schema'):
        _payment_address_credit_integrity(db)


def test_backup_rejects_service_receipt_when_ledger_schema_lacks_address_source():
    db = _base_db()
    db.execute("ALTER TABLE payment_intent_ledger RENAME TO old_ledger")
    db.execute('''CREATE TABLE payment_intent_ledger (
      intent_id TEXT, product TEXT, plan TEXT, amount_nch INTEGER, pay_address TEXT,
      wallet_id TEXT, derivation_branch INTEGER, derivation_index INTEGER,
      status TEXT, tx_hash TEXT, ledger_state TEXT
    )''')
    db.execute('''INSERT INTO payment_intent_ledger SELECT intent_id,product,plan,amount_nch,pay_address,
      wallet_id,derivation_branch,derivation_index,status,tx_hash,ledger_state FROM old_ledger''')
    with pytest.raises(BackupError, match='Permanent intent ledger schema'):
        _payment_address_credit_integrity(db)
