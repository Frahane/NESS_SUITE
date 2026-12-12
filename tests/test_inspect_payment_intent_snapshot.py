import sqlite3
from scripts.inspect_payment_intent_snapshot import inspect_snapshot


def test_snapshot_inspector_reads_original_intent_details_without_mutating(tmp_path):
    db_path = tmp_path / "snapshot.db"
    conn = sqlite3.connect(db_path)
    conn.executescript("""
        CREATE TABLE payment_intents (
            intent_id TEXT PRIMARY KEY, product TEXT, plan TEXT, amount_nch REAL,
            pay_address TEXT, status TEXT, tx_hash TEXT, created_at TEXT, expires_at TEXT
        );
        CREATE TABLE nch_address_allocator (
            intent_id TEXT PRIMARY KEY, address TEXT, wallet_id TEXT,
            branch INTEGER, derivation_index INTEGER, created_at TEXT
        );
        INSERT INTO payment_intents VALUES(
            'A3Q3r1esYu5GczfjcmvmSbN6','mail','day',900,
            'gipSjSMW5RKbLzMVJd7N3JnWQNyp8fHTnZ','expired',NULL,
            '2026-12-05T14:11:33+00:00','2026-12-05T14:26:33+00:00'
        );
        INSERT INTO nch_address_allocator VALUES(
            'A3Q3r1esYu5GczfjcmvmSbN6','gipSjSMW5RKbLzMVJd7N3JnWQNyp8fHTnZ',
            'privateness-treasury',0,7,'2026-12-05T14:11:33+00:00'
        );
    """)
    conn.commit()
    conn.close()

    result = inspect_snapshot(db_path, ["A3Q3r1esYu5GczfjcmvmSbN6"])
    intent = result["intents"][0]
    assert intent["payment_intents"]["record"]["plan"] == "day"
    assert intent["payment_intents"]["record"]["amount_nch"] == 900
    assert intent["nch_address_allocator"]["record"]["derivation_index"] == 7

    check = sqlite3.connect(db_path)
    assert check.execute("SELECT COUNT(*) FROM payment_intents").fetchone()[0] == 1
    check.close()
