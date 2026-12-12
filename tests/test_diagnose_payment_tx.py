import sqlite3
from pathlib import Path

import scripts.diagnose_payment_tx as diagnostic


INTENT_ID = "intent-fast-finality-test"
ADDRESS = "2ExampleNCHAddressForIntent"


def _ledger(tmp_path, monkeypatch):
    db_path = tmp_path / "diagnostic.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE payment_intent_ledger (
            intent_id TEXT PRIMARY KEY, product TEXT, plan TEXT, amount_nch REAL,
            status TEXT, ledger_state TEXT, wallet_id TEXT, derivation_branch INTEGER,
            derivation_index INTEGER, created_at TEXT, expires_at TEXT, pay_address TEXT,
            address_source TEXT, chain_genesis_hash TEXT, tx_hash TEXT
        );
        CREATE TABLE payment_intents (
            intent_id TEXT PRIMARY KEY, product TEXT, plan TEXT, amount_nch REAL,
            status TEXT, wallet_id TEXT, derivation_branch INTEGER,
            derivation_index INTEGER, created_at TEXT, expires_at TEXT, pay_address TEXT,
            address_source TEXT, chain_genesis_hash TEXT, tx_hash TEXT
        );
        CREATE TABLE nch_address_allocator (
            wallet_id TEXT, branch INTEGER, derivation_index INTEGER,
            address TEXT, intent_id TEXT, created_at TEXT
        );
        CREATE TABLE nch_wallet_registry (
            wallet_id TEXT PRIMARY KEY, derivation_profile TEXT
        );
        """
    )
    created = "2026-12-06T06:49:27+00:00"
    expires = "2026-12-06T07:04:27+00:00"
    genesis = "a" * 64
    conn.execute(
        """INSERT INTO payment_intent_ledger VALUES (
            ?, 'mail', 'flash', 80, 'expired', 'complete', 'privateness-treasury',
            0, 12, ?, ?, ?, 'xpub', ?, NULL
        )""",
        (INTENT_ID, created, expires, ADDRESS, genesis),
    )
    conn.execute(
        """INSERT INTO payment_intents VALUES (
            ?, 'mail', 'flash', 80, 'expired', 'privateness-treasury',
            0, 12, ?, ?, ?, 'xpub', ?, NULL
        )""",
        (INTENT_ID, created, expires, ADDRESS, genesis),
    )
    conn.execute(
        "INSERT INTO nch_address_allocator VALUES(?,?,?,?,?,?)",
        ("privateness-treasury", 0, 12, ADDRESS, INTENT_ID, created),
    )
    conn.execute(
        "INSERT INTO nch_wallet_registry VALUES(?,?)",
        ("privateness-treasury", "bip44-skycoin-coin8000-account0-external"),
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr(diagnostic.config, "DB_PATH", str(db_path))
    return db_path


def test_exact_intent_diagnostic_matches_intent_destination_and_amount(tmp_path, monkeypatch, capsys):
    _ledger(tmp_path, monkeypatch)
    outputs = [{"dst": ADDRESS, "amount_atomic": 81}]

    result = diagnostic._report_exact_intent_match(
        outputs, INTENT_ID, 1796539800, ADDRESS
    )

    assert result["record_found"] is True
    assert result["valid"] is True
    assert result["received_amount"] == 81
    report = capsys.readouterr().out
    assert "Exact target-intent destination: MATCH" in report
    assert "Target-intent amount check: PASS" in report
    assert ADDRESS not in report  # diagnostic does not disclose full receiving addresses


def test_exact_intent_diagnostic_flags_wrong_manual_address(tmp_path, monkeypatch, capsys):
    _ledger(tmp_path, monkeypatch)
    outputs = [{"dst": ADDRESS, "amount_atomic": 81}]

    result = diagnostic._report_exact_intent_match(
        outputs, INTENT_ID, 1796539800, "different-address"
    )

    assert result["destination_match"] is True
    assert result["amount_ok"] is True
    assert result["manual_address_match"] is False
    assert result["valid"] is False
    assert "Supplied comparison address equals target-intent address: NO MATCH" in capsys.readouterr().out


def test_exact_intent_diagnostic_is_read_only(tmp_path, monkeypatch):
    db_path = _ledger(tmp_path, monkeypatch)
    before = db_path.read_bytes()
    diagnostic._load_intent_ledger_record(INTENT_ID)
    after = db_path.read_bytes()
    assert before == after


def test_exact_intent_diagnostic_fails_closed_on_allocator_divergence(tmp_path, monkeypatch, capsys):
    db_path = _ledger(tmp_path, monkeypatch)
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE nch_address_allocator SET address='different-address'")
    conn.commit()
    conn.close()

    result = diagnostic._report_exact_intent_match(
        [{"dst": ADDRESS, "amount_atomic": 81}], INTENT_ID, 1796539800, ADDRESS
    )

    assert result["record_found"] is True
    assert result["intent_eligible"] is False
    assert result["valid"] is False
    assert "Strict database-backed intent verification policy: BLOCKED" in capsys.readouterr().out


def _mark_paid_with_receipt(db_path, txid, *, receipt_address=ADDRESS):
    import json

    block_timestamp = 1796539800
    block_hash = "b" * 64
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute(
        "UPDATE payment_intents SET status='paid',tx_hash=? WHERE intent_id=?",
        (txid, INTENT_ID),
    )
    conn.execute(
        "UPDATE payment_intent_ledger SET status='paid',tx_hash=? WHERE intent_id=?",
        (txid, INTENT_ID),
    )
    conn.execute(
        """CREATE TABLE payment_address_credits (
            tx_hash TEXT PRIMARY KEY, intent_id TEXT UNIQUE, product TEXT, plan TEXT,
            pay_address TEXT, address_source TEXT, wallet_id TEXT,
            derivation_branch INTEGER, derivation_index INTEGER,
            expected_amount_nch INTEGER, received_amount_nch INTEGER, asset_code TEXT,
            chain_genesis_hash TEXT, block_seq INTEGER, block_hash TEXT,
            confirmations INTEGER, block_timestamp INTEGER, outputs_json TEXT,
            credited_at TEXT
        )"""
    )
    conn.execute(
        """INSERT INTO payment_address_credits VALUES (
            ?, ?, 'mail', 'flash', ?, 'xpub', 'privateness-treasury',
            0, 12, 80, 81, 'FIBER_COIN_HOURS', ?, 2562, ?, 1, ?, ?,
            '2026-12-07T19:02:23.289000+00:00'
        )""",
        (
            txid, INTENT_ID, receipt_address, "a" * 64, block_hash,
            block_timestamp,
            json.dumps([{"dst": receipt_address, "amount_atomic": 81}], separators=(",", ":")),
        ),
    )
    conn.commit()
    conn.close()
    return {
        "block_seq": 2562,
        "block_hash": block_hash,
        "block_timestamp": block_timestamp,
        "confirmations": 1,
    }


def test_paid_intent_is_terminal_and_not_rechecked_for_late_recovery(tmp_path, monkeypatch, capsys):
    import app as payment_app

    db_path = _ledger(tmp_path, monkeypatch)
    txid = "d" * 64
    canonical = _mark_paid_with_receipt(db_path, txid)

    def must_not_check_recovery(*args, **kwargs):
        raise AssertionError("paid terminal intent must not run pending/expired recovery policy")

    monkeypatch.setattr(payment_app, "_payment_intent_verification_policy", must_not_check_recovery)
    result = diagnostic._report_exact_intent_match(
        [{"dst": ADDRESS, "amount_atomic": 81}],
        INTENT_ID,
        canonical["block_timestamp"],
        ADDRESS,
        txid=txid,
    )

    assert result["valid"] is True
    assert result["settled"] is True
    assert result["intent_status"] == "paid"
    report = capsys.readouterr().out
    assert "Strict database-backed intent verification policy: NOT APPLICABLE" in report
    assert "Settled TXID exact binding: PASS" in report
    assert "BLOCKED" not in report

    before = db_path.read_bytes()
    receipt_ok = diagnostic._report_address_credit_receipt(
        txid,
        INTENT_ID,
        intent_record=result["intent_record"],
        outputs=[{"dst": ADDRESS, "amount_atomic": 81}],
        canonical=canonical,
    )
    after = db_path.read_bytes()
    assert before == after  # receipt inspection must remain strictly read-only
    assert receipt_ok is True
    assert "Receipt-to-intent/block binding: PASS" in capsys.readouterr().out


def test_paid_intent_diagnostic_rejects_wrong_txid_even_with_receipt(tmp_path, monkeypatch, capsys):
    db_path = _ledger(tmp_path, monkeypatch)
    stored_txid = "d" * 64
    supplied_txid = "e" * 64
    canonical = _mark_paid_with_receipt(db_path, stored_txid)

    result = diagnostic._report_exact_intent_match(
        [{"dst": ADDRESS, "amount_atomic": 81}],
        INTENT_ID,
        canonical["block_timestamp"],
        ADDRESS,
        txid=supplied_txid,
    )

    assert result["settled"] is False
    assert result["valid"] is False
    assert "Settled TXID exact binding: FAIL" in capsys.readouterr().out


def test_paid_receipt_diagnostic_rejects_receipt_address_divergence(tmp_path, monkeypatch, capsys):
    db_path = _ledger(tmp_path, monkeypatch)
    txid = "d" * 64
    canonical = _mark_paid_with_receipt(db_path, txid, receipt_address="different-address")
    result = diagnostic._report_exact_intent_match(
        [{"dst": ADDRESS, "amount_atomic": 81}],
        INTENT_ID,
        canonical["block_timestamp"],
        ADDRESS,
        txid=txid,
    )

    receipt_ok = diagnostic._report_address_credit_receipt(
        txid,
        INTENT_ID,
        intent_record=result["intent_record"],
        outputs=[{"dst": ADDRESS, "amount_atomic": 81}],
        canonical=canonical,
    )
    assert result["valid"] is True  # chain/terminal state pass; receipt binding is a separate mandatory check
    assert receipt_ok is False
    assert "Receipt binding failures: address,output_records" in capsys.readouterr().out


def test_pending_or_expired_intent_still_uses_strict_recovery_policy(tmp_path, monkeypatch, capsys):
    import app as payment_app

    _ledger(tmp_path, monkeypatch)
    calls = []

    def allowed_policy(db, intent, *, product):
        calls.append((product, intent["status"]))
        return True, True

    monkeypatch.setattr(payment_app, "_payment_intent_verification_policy", allowed_policy)
    result = diagnostic._report_exact_intent_match(
        [{"dst": ADDRESS, "amount_atomic": 81}],
        INTENT_ID,
        1796539800,
        ADDRESS,
        txid="d" * 64,
    )

    assert calls == [("mail", "expired")]
    assert result["valid"] is True
    assert result["settled"] is False
    assert "Strict database-backed intent verification policy: ALLOWED" in capsys.readouterr().out


def test_full_diagnostic_reports_paid_exact_receipt_as_pass(tmp_path, monkeypatch, capsys):
    import app as payment_app

    db_path = _ledger(tmp_path, monkeypatch)
    txid = "d" * 64
    canonical = _mark_paid_with_receipt(db_path, txid)
    calls = {"canonical": 0}

    monkeypatch.setattr(payment_app, "fetch_transaction", lambda value: ({"txid": value}, "https://explorer.test"))
    monkeypatch.setattr(payment_app, "_verify_tx_identity", lambda payload, value: None)
    monkeypatch.setattr(payment_app, "_tx_status", lambda payload: (1, 2562))

    def verify_once(*args):
        calls["canonical"] += 1
        return canonical

    monkeypatch.setattr(payment_app, "_verify_canonical_inclusion", verify_once)
    monkeypatch.setattr(payment_app, "verify_nch_chain_identity", lambda source: None)
    monkeypatch.setattr(payment_app, "_extract_asset_outputs", lambda payload, asset: [{"dst": ADDRESS, "amount_atomic": 81}])
    monkeypatch.setattr(payment_app, "_report_allocation_matches", lambda outputs: True, raising=False)
    monkeypatch.setattr(diagnostic, "_report_allocation_matches", lambda outputs: True)
    monkeypatch.setattr(payment_app, "PAYMENT_MIN_CONFIRMATIONS", 1)

    exit_code = diagnostic.main(["--txid", txid, "--intent-id", INTENT_ID])

    output = capsys.readouterr().out
    assert exit_code == 0
    assert calls["canonical"] == 1
    assert "Strict database-backed intent verification policy: NOT APPLICABLE" in output
    assert "Settled TXID exact binding: PASS" in output
    assert "Address-credit receipt: FOUND — exact TXID/intent key" in output
    assert "Receipt-to-intent/block binding: PASS" in output
    assert "Result: PASS — canonical proof, paid intent and exact permanent address-credit receipt agree" in output


def test_full_diagnostic_fails_paid_intent_without_exact_receipt(tmp_path, monkeypatch, capsys):
    import app as payment_app

    db_path = _ledger(tmp_path, monkeypatch)
    txid = "d" * 64
    block_timestamp = 1796539800
    conn = sqlite3.connect(db_path)
    conn.execute(
        "UPDATE payment_intents SET status='paid',tx_hash=? WHERE intent_id=?",
        (txid, INTENT_ID),
    )
    conn.execute(
        "UPDATE payment_intent_ledger SET status='paid',tx_hash=? WHERE intent_id=?",
        (txid, INTENT_ID),
    )
    conn.commit()
    conn.close()
    canonical = {
        "block_seq": 2562, "block_hash": "b" * 64,
        "block_timestamp": block_timestamp, "confirmations": 1,
    }

    monkeypatch.setattr(payment_app, "fetch_transaction", lambda value: ({"txid": value}, "https://explorer.test"))
    monkeypatch.setattr(payment_app, "_verify_tx_identity", lambda payload, value: None)
    monkeypatch.setattr(payment_app, "_tx_status", lambda payload: (1, 2562))
    monkeypatch.setattr(payment_app, "_verify_canonical_inclusion", lambda *args: canonical)
    monkeypatch.setattr(payment_app, "verify_nch_chain_identity", lambda source: None)
    monkeypatch.setattr(payment_app, "_extract_asset_outputs", lambda payload, asset: [{"dst": ADDRESS, "amount_atomic": 81}])
    monkeypatch.setattr(diagnostic, "_report_allocation_matches", lambda outputs: True)
    monkeypatch.setattr(payment_app, "PAYMENT_MIN_CONFIRMATIONS", 1)

    exit_code = diagnostic.main(["--txid", txid, "--intent-id", INTENT_ID])

    output = capsys.readouterr().out
    assert exit_code == 1
    assert "Result: FAIL — intent is marked paid but its exact durable address-credit receipt is missing or inconsistent" in output
