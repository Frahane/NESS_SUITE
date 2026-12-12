from __future__ import annotations

import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "audit_payment_intent_binding.py"


def _database(path: Path, *, intent_genesis: str = "", ledger_genesis: str = "") -> None:
    db = sqlite3.connect(path)
    db.executescript("""
      CREATE TABLE payment_intents (
        intent_id TEXT PRIMARY KEY, product TEXT, plan TEXT, amount_nch INTEGER,
        pay_address TEXT, status TEXT, tx_hash TEXT, created_at TEXT, expires_at TEXT,
        wallet_id TEXT, derivation_branch INTEGER, derivation_index INTEGER,
        address_source TEXT, chain_genesis_hash TEXT
      );
      CREATE TABLE payment_intent_ledger (
        intent_id TEXT PRIMARY KEY, product TEXT, plan TEXT, amount_nch INTEGER,
        pay_address TEXT, status TEXT, tx_hash TEXT, created_at TEXT, expires_at TEXT,
        wallet_id TEXT, derivation_branch INTEGER, derivation_index INTEGER,
        address_source TEXT, chain_genesis_hash TEXT, ledger_state TEXT
      );
      CREATE TABLE nch_address_allocator (
        wallet_id TEXT, branch INTEGER, derivation_index INTEGER,
        address TEXT, intent_id TEXT, created_at TEXT
      );
      CREATE TABLE nch_wallet_registry(wallet_id TEXT, derivation_profile TEXT);
    """)
    now = datetime.now(timezone.utc)
    created = (now - timedelta(hours=2)).isoformat()
    expires = (now - timedelta(hours=1, minutes=45)).isoformat()
    address = "2ExampleNchAddressForUnitTestOnly"
    common = (
        "intent-audit-123", "mail", "flash", 80, address, "expired", None,
        created, expires, "privateness-treasury", 0, 12, "xpub",
    )
    db.execute("INSERT INTO payment_intents VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", common + (intent_genesis,))
    db.execute("INSERT INTO payment_intent_ledger VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", common + (ledger_genesis, "complete"))
    db.execute("INSERT INTO nch_address_allocator VALUES(?,?,?,?,?,?)", (
        "privateness-treasury", 0, 12, address, "intent-audit-123", created,
    ))
    db.execute("INSERT INTO nch_wallet_registry VALUES(?,?)", (
        "privateness-treasury", "bip44-skycoin-coin8000-account0-external",
    ))
    db.commit()
    db.close()


def _run(path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--intent-id", "intent-audit-123", "--database", str(path)],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )


def test_forensic_audit_accepts_empty_genesis_pair_in_source_bound_mode(tmp_path):
    db = tmp_path / "source-bound.sqlite3"
    _database(db)
    result = _run(db)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "mode=source-bound state=source-bound: no static genesis pin by design" in result.stdout
    assert "SUMMARY | ELIGIBLE | failed_checks=0" in result.stdout


def test_forensic_audit_rejects_one_sided_genesis_binding(tmp_path):
    db = tmp_path / "conflicting-genesis.sqlite3"
    _database(db, intent_genesis="", ledger_genesis="f" * 64)
    result = _run(db)
    assert result.returncode == 1
    assert "FAIL | intent:chain_identity_policy_binding" in result.stdout
    assert "SUMMARY | BLOCKED" in result.stdout
