import os
import sqlite3
from pathlib import Path

import pytest

from scripts import backup_database
from scripts.backup_database import BackupError, create_backup, prune_backups, restore_backup, verify_backup


KEY = b"B" * 32


def _db(path):
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute("INSERT INTO sample(value) VALUES ('durable')")
    conn.commit()
    conn.close()
    os.chmod(path, 0o600)


def test_encrypted_backup_verify_and_restore_is_atomic_and_private(tmp_path, monkeypatch):
    db_dir = tmp_path / "db"
    backup_dir = tmp_path / "backup-volume"
    restore_dir = tmp_path / "restore"
    for directory in (db_dir, backup_dir, restore_dir):
        directory.mkdir(mode=0o700)
        os.chmod(directory, 0o700)
    database = db_dir / "ness.sqlite3"
    _db(database)
    monkeypatch.setattr(backup_database, "_on_separate_storage_device", lambda *_: True)

    backup = create_backup(database, backup_dir, KEY)
    assert backup.exists()
    assert backup.stat().st_mode & 0o777 == 0o600
    metadata = verify_backup(backup, KEY)
    assert metadata["sqlite_integrity"] == "ok"
    assert metadata["database_sha256"]
    assert (backup_dir / "latest.json").stat().st_mode & 0o777 == 0o600

    restored, restored_meta = restore_backup(backup, restore_dir / "restored.sqlite3", KEY)
    assert restored.exists()
    assert restored.stat().st_mode & 0o777 == 0o600
    assert restored_meta == metadata
    conn = sqlite3.connect(restored)
    assert conn.execute("SELECT value FROM sample").fetchone()[0] == "durable"
    conn.close()

    with pytest.raises(BackupError, match="never replaced|new path"):
        restore_backup(backup, restored, KEY)


def test_backup_authentication_rejects_tampering_and_wrong_key(tmp_path, monkeypatch):
    db_dir = tmp_path / "db"
    backup_dir = tmp_path / "backup"
    db_dir.mkdir(mode=0o700)
    backup_dir.mkdir(mode=0o700)
    os.chmod(db_dir, 0o700)
    os.chmod(backup_dir, 0o700)
    database = db_dir / "db.sqlite3"
    _db(database)
    monkeypatch.setattr(backup_database, "_on_separate_storage_device", lambda *_: True)
    backup = create_backup(database, backup_dir, KEY)

    with pytest.raises(Exception):
        verify_backup(backup, b"W" * 32)

    raw = bytearray(backup.read_bytes())
    raw[len(raw) // 2] ^= 0x01
    backup.write_bytes(raw)
    os.chmod(backup, 0o600)
    with pytest.raises(Exception):
        verify_backup(backup, KEY)


def test_backup_refuses_public_database_and_symlink_directory(tmp_path, monkeypatch):
    db_dir = tmp_path / "db"
    db_dir.mkdir(mode=0o700)
    os.chmod(db_dir, 0o700)
    database = db_dir / "db.sqlite3"
    _db(database)
    backup_real = tmp_path / "real"
    backup_real.mkdir(mode=0o700)
    os.chmod(backup_real, 0o700)
    link = tmp_path / "link"
    link.symlink_to(backup_real, target_is_directory=True)
    monkeypatch.setattr(backup_database, "_on_separate_storage_device", lambda *_: True)
    with pytest.raises(BackupError):
        create_backup(database, link, KEY)
    os.chmod(database, 0o644)
    with pytest.raises(BackupError, match="mode 0600"):
        create_backup(database, backup_real, KEY)


def test_prune_removes_only_old_named_backups_and_keeps_newest(tmp_path):
    directory = tmp_path / "backups"
    directory.mkdir(mode=0o700)
    os.chmod(directory, 0o700)
    old = directory / "ness-suite-20200101T000000Z-aaaaaaaa.nessbak"
    newest = directory / "ness-suite-20200102T000000Z-bbbbbbbb.nessbak"
    unrelated = directory / "do-not-delete.txt"
    for item in (old, newest, unrelated):
        item.write_bytes(b"x" * 100)
        os.chmod(item, 0o600)
    os.utime(old, (1, 1))
    os.utime(newest, (2, 2))
    assert prune_backups(directory, 7) == 1
    assert not old.exists()
    assert newest.exists()
    assert unrelated.exists()


def _burn_ledger_db(path):
    db = sqlite3.connect(path)
    db.executescript(
        """
        CREATE TABLE payment_intents (
            intent_id TEXT PRIMARY KEY, product TEXT NOT NULL, plan TEXT NOT NULL,
            amount_nch REAL NOT NULL, status TEXT NOT NULL, tx_hash TEXT
        );
        CREATE TABLE used_transactions (
            tx_hash TEXT PRIMARY KEY, product TEXT NOT NULL, intent_id TEXT NOT NULL
        );
        CREATE TABLE burn_api_licenses (
            license_id TEXT PRIMARY KEY, status TEXT NOT NULL
        );
        CREATE TABLE burn_api_payments (
            intent_id TEXT PRIMARY KEY, license_id TEXT NOT NULL, amount_nch INTEGER NOT NULL,
            status TEXT NOT NULL, tx_hash TEXT
        );
        CREATE TABLE burn_api_keys (
            key_id TEXT PRIMARY KEY, license_id TEXT NOT NULL, revoked_at TEXT
        );
        CREATE TABLE burn_api_webhooks (
            endpoint_id TEXT PRIMARY KEY, license_id TEXT NOT NULL, enabled INTEGER NOT NULL
        );
        CREATE TABLE burn_api_webhook_outbox (
            delivery_id TEXT PRIMARY KEY, endpoint_id TEXT NOT NULL, license_id TEXT NOT NULL,
            status TEXT NOT NULL, lease_token TEXT, lease_until TEXT, delivered_at TEXT
        );
        """
    )
    db.commit()
    db.close()
    os.chmod(path, 0o600)


def test_backup_integrity_rejects_burn_payment_amount_drift(tmp_path):
    path = tmp_path / "burn-amount-drift.sqlite3"
    _burn_ledger_db(path)
    db = sqlite3.connect(path)
    db.execute("INSERT INTO burn_api_licenses VALUES('license-1','pending')")
    db.execute("INSERT INTO payment_intents VALUES('intent-1','burn_api','month',5000,'pending',NULL)")
    db.execute("INSERT INTO burn_api_payments VALUES('intent-1','license-1',4900,'pending',NULL)")
    db.commit()
    db.close()
    with pytest.raises(BackupError, match="payment intent/amount consistency"):
        backup_database._database_integrity(path)


def test_backup_integrity_rejects_paid_payment_missing_global_tx_claim(tmp_path):
    path = tmp_path / "burn-unclaimed-payment.sqlite3"
    _burn_ledger_db(path)
    db = sqlite3.connect(path)
    db.execute("INSERT INTO burn_api_licenses VALUES('license-1','active')")
    db.execute("INSERT INTO payment_intents VALUES('intent-1','burn_api','month',5000,'paid','a'*64)")
    db.execute("INSERT INTO burn_api_payments VALUES('intent-1','license-1',5000,'paid','a'*64)")
    db.commit()
    db.close()
    with pytest.raises(BackupError, match="missing from the global replay ledger"):
        backup_database._database_integrity(path)


def test_backup_integrity_rejects_active_key_on_revoked_license(tmp_path):
    path = tmp_path / "burn-revoked-key.sqlite3"
    _burn_ledger_db(path)
    db = sqlite3.connect(path)
    db.execute("INSERT INTO burn_api_licenses VALUES('license-1','revoked')")
    db.execute("INSERT INTO burn_api_keys VALUES('key-1','license-1',NULL)")
    db.commit()
    db.close()
    with pytest.raises(BackupError, match="revoked license still has active API keys"):
        backup_database._database_integrity(path)


def test_backup_integrity_rejects_invalid_webhook_lease_state(tmp_path):
    path = tmp_path / "burn-invalid-webhook-lease.sqlite3"
    _burn_ledger_db(path)
    db = sqlite3.connect(path)
    db.execute("INSERT INTO burn_api_licenses VALUES('license-1','active')")
    db.execute("INSERT INTO burn_api_webhooks VALUES('endpoint-1','license-1',1)")
    db.execute("INSERT INTO burn_api_webhook_outbox VALUES('delivery-1','endpoint-1','license-1','sending',NULL,NULL,NULL)")
    db.commit()
    db.close()
    with pytest.raises(BackupError, match="webhook outbox lease/state consistency"):
        backup_database._database_integrity(path)


def test_backup_integrity_accepts_consistent_paid_burn_ledger(tmp_path):
    path = tmp_path / "burn-consistent-ledger.sqlite3"
    _burn_ledger_db(path)
    db = sqlite3.connect(path)
    db.execute("INSERT INTO burn_api_licenses VALUES('license-1','active')")
    db.execute("INSERT INTO payment_intents VALUES('intent-1','burn_api','month',5000,'paid','a'*64)")
    db.execute("INSERT INTO burn_api_payments VALUES('intent-1','license-1',5000,'paid','a'*64)")
    db.execute("INSERT INTO used_transactions VALUES('a'*64,'burn_api','intent-1')")
    db.commit()
    db.close()
    backup_database._database_integrity(path)


def test_backup_integrity_rejects_foreign_key_orphans(tmp_path):
    path = tmp_path / "foreign-key-orphan.sqlite3"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE parent(id INTEGER PRIMARY KEY)")
    db.execute("CREATE TABLE child(parent_id INTEGER NOT NULL REFERENCES parent(id))")
    db.execute("PRAGMA foreign_keys=OFF")
    db.execute("INSERT INTO child(parent_id) VALUES(404)")
    db.commit()
    db.close()
    os.chmod(path, 0o600)
    with pytest.raises(BackupError, match="foreign_key_check"):
        backup_database._database_integrity(path)


def test_backup_integrity_rejects_fractional_nch_payment_amount(tmp_path):
    path = tmp_path / "burn-fractional-amount.sqlite3"
    _burn_ledger_db(path)
    db = sqlite3.connect(path)
    db.execute("INSERT INTO burn_api_licenses VALUES('license-1','pending')")
    db.execute("INSERT INTO payment_intents VALUES('intent-1','burn_api','month',5000.5,'pending',NULL)")
    db.execute("INSERT INTO burn_api_payments VALUES('intent-1','license-1',5000.5,'pending',NULL)")
    db.commit()
    db.close()
    with pytest.raises(BackupError, match="payment intent/amount consistency"):
        backup_database._database_integrity(path)


def test_backup_integrity_rejects_non_numeric_nch_text(tmp_path):
    path = tmp_path / "burn-nonnumeric-amount.sqlite3"
    _burn_ledger_db(path)
    db = sqlite3.connect(path)
    db.execute("INSERT INTO burn_api_licenses VALUES('license-1','pending')")
    db.execute("INSERT INTO payment_intents VALUES('intent-1','burn_api','month','5000wrong','pending',NULL)")
    db.execute("INSERT INTO burn_api_payments VALUES('intent-1','license-1','5000wrong','pending',NULL)")
    db.commit()
    db.close()
    with pytest.raises(BackupError, match="payment intent/amount consistency"):
        backup_database._database_integrity(path)


def test_backup_integrity_accepts_consistent_payment_chain_pin(tmp_path):
    path = tmp_path / "payment-chain-pin.sqlite3"
    db = sqlite3.connect(path)
    db.execute("""CREATE TABLE nch_chain_identity (
        singleton_id INTEGER PRIMARY KEY CHECK(singleton_id=1),
        genesis_hash TEXT NOT NULL, coin_name TEXT NOT NULL DEFAULT '',
        ticker TEXT NOT NULL DEFAULT '', hours_ticker TEXT NOT NULL DEFAULT '',
        source_mode TEXT NOT NULL DEFAULT '', source_url TEXT NOT NULL DEFAULT '',
        verified_at TEXT NOT NULL)""")
    db.execute("CREATE TABLE payment_intents (intent_id TEXT, chain_genesis_hash TEXT)")
    db.execute("CREATE TABLE invoices (id INTEGER, chain_genesis_hash TEXT)")
    db.execute("INSERT INTO nch_chain_identity VALUES(1,?,'privateness','NESS','NCH','public-explorer','https://explorer.test','2026-12-01T00:00:00Z')", ("a" * 64,))
    db.execute("INSERT INTO payment_intents VALUES('i-1',?)", ("a" * 64,))
    db.execute("INSERT INTO invoices VALUES(1,?)", ("a" * 64,))
    db.commit()
    db.close()
    os.chmod(path, 0o600)
    backup_database._database_integrity(path)


def test_backup_integrity_rejects_intent_from_different_chain_pin(tmp_path, monkeypatch):
    import config
    monkeypatch.setattr(config, "NCH_PAYMENT_CHAIN_IDENTITY_MODE", "strict-genesis")
    path = tmp_path / "payment-chain-conflict.sqlite3"
    db = sqlite3.connect(path)
    db.execute("""CREATE TABLE nch_chain_identity (
        singleton_id INTEGER PRIMARY KEY CHECK(singleton_id=1),
        genesis_hash TEXT NOT NULL, coin_name TEXT NOT NULL DEFAULT '',
        ticker TEXT NOT NULL DEFAULT '', hours_ticker TEXT NOT NULL DEFAULT '',
        source_mode TEXT NOT NULL DEFAULT '', source_url TEXT NOT NULL DEFAULT '',
        verified_at TEXT NOT NULL)""")
    db.execute("CREATE TABLE payment_intents (intent_id TEXT, chain_genesis_hash TEXT)")
    db.execute("INSERT INTO nch_chain_identity VALUES(1,?,'privateness','NESS','NCH','public-explorer','https://explorer.test','2026-12-01T00:00:00Z')", ("a" * 64,))
    db.execute("INSERT INTO payment_intents VALUES('i-1',?)", ("b" * 64,))
    db.commit()
    db.close()
    os.chmod(path, 0o600)
    with pytest.raises(BackupError, match="different PrivateNess genesis"):
        backup_database._database_integrity(path)


def test_backup_integrity_rejects_malformed_chain_identity_table(tmp_path):
    path = tmp_path / "payment-chain-malformed.sqlite3"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE nch_chain_identity (singleton_id INTEGER, genesis_hash TEXT)")
    db.execute("INSERT INTO nch_chain_identity VALUES(1,'wrong')")
    db.commit()
    db.close()
    os.chmod(path, 0o600)
    with pytest.raises(BackupError, match="schema is incomplete"):
        backup_database._database_integrity(path)


def test_backup_integrity_accepts_consistent_permanent_payment_intent_ledger(tmp_path):
    path = tmp_path / "intent-ledger.sqlite3"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE payment_intents(
          intent_id TEXT PRIMARY KEY, product TEXT, plan TEXT, amount_nch REAL,
          pay_address TEXT, status TEXT
        );
        CREATE TABLE payment_intent_ledger(
          intent_id TEXT PRIMARY KEY, product TEXT, plan TEXT, amount_nch REAL,
          pay_address TEXT, status TEXT, ledger_state TEXT, wallet_id TEXT,
          derivation_branch INTEGER, derivation_index INTEGER
        );
        CREATE TABLE nch_address_allocator(
          wallet_id TEXT, branch INTEGER, derivation_index INTEGER,
          address TEXT, intent_id TEXT
        );
        INSERT INTO payment_intents VALUES('i1','mail','day',900,'addr1','expired');
        INSERT INTO payment_intent_ledger VALUES('i1','mail','day',900,'addr1','expired','complete','w',0,7);
        INSERT INTO nch_address_allocator VALUES('w',0,7,'addr1','i1');
    """)
    conn.commit()
    conn.close()
    backup_database._database_integrity(path)


def test_backup_integrity_rejects_xpub_allocation_missing_from_permanent_ledger(tmp_path):
    path = tmp_path / "intent-ledger-missing.sqlite3"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE payment_intents(
          intent_id TEXT PRIMARY KEY, product TEXT, plan TEXT, amount_nch REAL,
          pay_address TEXT, status TEXT
        );
        CREATE TABLE payment_intent_ledger(
          intent_id TEXT PRIMARY KEY, product TEXT, plan TEXT, amount_nch REAL,
          pay_address TEXT, status TEXT, ledger_state TEXT, wallet_id TEXT,
          derivation_branch INTEGER, derivation_index INTEGER
        );
        CREATE TABLE nch_address_allocator(
          wallet_id TEXT, branch INTEGER, derivation_index INTEGER,
          address TEXT, intent_id TEXT
        );
        INSERT INTO nch_address_allocator VALUES('w',0,7,'addr1','i1');
    """)
    conn.commit()
    conn.close()
    with pytest.raises(BackupError, match="xPub address allocation is missing"):
        backup_database._database_integrity(path)
