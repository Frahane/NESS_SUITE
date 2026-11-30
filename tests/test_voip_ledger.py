"""Invariant tests for the NESS Voice wallet and billing ledger."""
import base64
import json
import sqlite3
import time
from datetime import datetime, timezone

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

import voip


def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def keypair_and_jwk():
    private = ec.generate_private_key(ec.SECP256R1())
    numbers = private.public_key().public_numbers()
    jwk = {
        "kty": "EC", "crv": "P-256",
        "x": b64u(numbers.x.to_bytes(32, "big")),
        "y": b64u(numbers.y.to_bytes(32, "big")),
    }
    return private, jwk


def sign_payload(private, payload):
    der = private.sign(voip._json(payload).encode(), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    return b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))


@pytest.fixture(autouse=True)
def clear_request_binding(monkeypatch):
    # Ledger tests exercise the explicitly paid mode; free calling is the product default.
    monkeypatch.setenv("NESS_VOIP_PREPAID_REQUIRED", "1")
    # Keep direct unit tests independent from a previous route test's request context.
    monkeypatch.setitem(voip._deps, "request", None)


@pytest.fixture

def db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    voip._schema(conn)
    yield conn
    conn.close()


def add_identity(conn, private=None, balance=100):
    private = private or ec.generate_private_key(ec.SECP256R1())
    nums = private.public_key().public_numbers()
    jwk = {"kty": "EC", "crv": "P-256", "x": b64u(nums.x.to_bytes(32, "big")), "y": b64u(nums.y.to_bytes(32, "big"))}
    wallet_id = voip.wallet_id_for_jwk(jwk)
    now = datetime.now(timezone.utc).isoformat()
    conn.execute("INSERT INTO voip_identities(wallet_id,public_jwk,fingerprint,created_at,last_seen) VALUES(?,?,?,?,?)",
                 (wallet_id, voip._json(jwk), voip.fingerprint_for_jwk(jwk), now, now))
    conn.execute("INSERT INTO voip_wallets(wallet_id,balance_seconds,created_at,updated_at) VALUES(?,?,?,?)",
                 (wallet_id, balance, now, now))
    if balance:
        conn.execute("INSERT INTO voip_ledger(wallet_id,event_type,seconds,delta_available,idempotency_key,created_at) "
                     "VALUES (?,'PURCHASE',?,?,?,?)",
                     (wallet_id, balance, balance, f"test-purchase:{wallet_id}", now))
    conn.commit()
    return wallet_id, private, jwk


def test_wallet_id_is_public_key_derived_and_fingerprint_stable():
    _, jwk = keypair_and_jwk()
    wallet_id = voip.wallet_id_for_jwk(jwk)
    assert wallet_id.startswith("nv_")
    assert len(wallet_id) == 30
    assert wallet_id == voip.wallet_id_for_jwk(dict(reversed(list(jwk.items()))))
    assert len(voip.fingerprint_for_jwk(jwk).replace(" ", "")) == 64


def test_auth_signature_is_one_time_and_wallet_bound(db):
    wallet_id, private, _ = add_identity(db)
    payload = {"wallet_id": wallet_id, "timestamp": int(time.time()), "nonce": b64u(b"n" * 18), "package_id": "5m"}
    request = dict(payload, signature=sign_payload(private, payload))
    assert voip._auth(db, request) == wallet_id
    assert voip._auth(db, request) is None


def test_auth_rejects_tampered_payload(db):
    wallet_id, private, _ = add_identity(db)
    payload = {"wallet_id": wallet_id, "timestamp": int(time.time()), "nonce": b64u(b"m" * 18), "package_id": "5m"}
    request = dict(payload, signature=sign_payload(private, payload))
    request["package_id"] = "300m"
    assert voip._auth(db, request) is None


def test_reserve_consume_release_preserves_wallet_conservation(db):
    wallet_id, _, _ = add_identity(db)
    now = datetime.now(timezone.utc).isoformat()
    other_id, _, _ = add_identity(db)
    db.execute("INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until) VALUES('call-x',?,?, 'connected',?,?)",
               (wallet_id, other_id, now, now))
    call = db.execute("SELECT * FROM voip_calls WHERE call_id='call-x'").fetchone()

    assert voip._reserve_up_to(db, call, 60) == 60
    call = db.execute("SELECT * FROM voip_calls WHERE call_id='call-x'").fetchone()
    assert voip._charge_seconds(db, call, 11) == 11
    call = db.execute("SELECT * FROM voip_calls WHERE call_id='call-x'").fetchone()
    voip._release_reserve(db, call, "test_finish")

    wallet = db.execute("SELECT balance_seconds,reserved_seconds FROM voip_wallets WHERE wallet_id=?", (wallet_id,)).fetchone()
    assert wallet["balance_seconds"] == 89
    assert wallet["reserved_seconds"] == 0
    assert db.execute("SELECT SUM(seconds) FROM voip_ledger WHERE wallet_id=? AND event_type='CONSUMPTION'", (wallet_id,)).fetchone()[0] == 11
    assert db.execute("SELECT SUM(delta_available) FROM voip_ledger WHERE wallet_id=?", (wallet_id,)).fetchone()[0] == 89

    # A duplicate release is a no-op, not a second credit.
    voip._release_reserve(db, call, "duplicate")
    wallet2 = db.execute("SELECT balance_seconds,reserved_seconds FROM voip_wallets WHERE wallet_id=?", (wallet_id,)).fetchone()
    assert tuple(wallet2) == (89, 0)


def test_billing_requires_both_recent_connected_heartbeats(db):
    wallet_id, _, _ = add_identity(db)
    callee_id, _, _ = add_identity(db)
    now = time.time()
    stamp = datetime.now(timezone.utc).isoformat()
    db.execute("""INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until,
        caller_heartbeat,callee_heartbeat,caller_media_state,callee_media_state,last_billed_at)
        VALUES('call-bill',?,?,'connected',?,?,?,?,'connected','connected',?)""",
        (wallet_id, callee_id, stamp, stamp, now, now, now - 2.5))
    call = db.execute("SELECT * FROM voip_calls WHERE call_id='call-bill'").fetchone()
    assert voip._reserve_up_to(db, call, 60) == 60
    call = db.execute("SELECT * FROM voip_calls WHERE call_id='call-bill'").fetchone()
    voip._tick_billing(db, call, now)
    updated = db.execute("SELECT billable_millis,billed_seconds,reserved_seconds FROM voip_calls WHERE call_id='call-bill'").fetchone()
    assert updated["billable_millis"] == 2000
    assert updated["billed_seconds"] == 2
    assert updated["reserved_seconds"] == 58

    # Stale remote heartbeat pauses billing and clears the billing anchor.
    db.execute("UPDATE voip_calls SET callee_heartbeat=?,last_billed_at=? WHERE call_id='call-bill'", (now - 30, now))
    stale_call = db.execute("SELECT * FROM voip_calls WHERE call_id='call-bill'").fetchone()
    voip._tick_billing(db, stale_call, now)
    assert db.execute("SELECT last_billed_at FROM voip_calls WHERE call_id='call-bill'").fetchone()[0] is None


def _insert_connected_call(db, call_id, caller_id, callee_id, now):
    stamp = datetime.fromtimestamp(now, timezone.utc).isoformat()
    db.execute("""INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until,
        caller_heartbeat,callee_heartbeat,caller_media_state,callee_media_state,last_billed_at)
        VALUES (?,?,?,'connected',?,?,?,?,?,?,?)""",
        (call_id, caller_id, callee_id, stamp, stamp, now, now, 'connected', 'connected', now))
    return db.execute("SELECT * FROM voip_calls WHERE call_id=?", (call_id,)).fetchone()


def test_subsecond_time_carries_across_calls_without_rounding_up(db):
    caller, _, _ = add_identity(db, balance=1)
    callee, _, _ = add_identity(db, balance=0)
    now = time.time()

    call1 = _insert_connected_call(db, 'fraction-call-1', caller, callee, now)
    assert voip._reserve_up_to(db, call1, 1) == 1
    db.execute("UPDATE voip_calls SET last_billed_at=? WHERE call_id='fraction-call-1'", (now - 0.75,))
    call1 = db.execute("SELECT * FROM voip_calls WHERE call_id='fraction-call-1'").fetchone()
    voip._tick_billing(db, call1, now)
    assert db.execute("SELECT fractional_millis FROM voip_wallets WHERE wallet_id=?", (caller,)).fetchone()[0] == 750
    assert db.execute("SELECT SUM(seconds) FROM voip_ledger WHERE wallet_id=? AND event_type='CONSUMPTION'", (caller,)).fetchone()[0] is None
    voip._end_call(db, db.execute("SELECT * FROM voip_calls WHERE call_id='fraction-call-1'").fetchone(), 'ended', 'test')

    now2 = now + 1
    call2 = _insert_connected_call(db, 'fraction-call-2', caller, callee, now2)
    assert voip._reserve_up_to(db, call2, 1) == 1
    db.execute("UPDATE voip_calls SET last_billed_at=? WHERE call_id='fraction-call-2'", (now2 - 0.25,))
    call2 = db.execute("SELECT * FROM voip_calls WHERE call_id='fraction-call-2'").fetchone()
    voip._tick_billing(db, call2, now2)

    wallet = db.execute("SELECT balance_seconds,reserved_seconds,fractional_millis FROM voip_wallets WHERE wallet_id=?", (caller,)).fetchone()
    assert tuple(wallet) == (0, 0, 0)
    assert db.execute("SELECT SUM(elapsed_millis) FROM voip_ledger WHERE wallet_id=?", (caller,)).fetchone()[0] == 1000
    assert db.execute("SELECT SUM(seconds) FROM voip_ledger WHERE wallet_id=? AND event_type='CONSUMPTION'", (caller,)).fetchone()[0] == 1


def test_billing_never_accrues_more_than_prepaid_time(db):
    caller, _, _ = add_identity(db, balance=1)
    callee, _, _ = add_identity(db, balance=0)
    now = time.time()
    call = _insert_connected_call(db, 'funded-cap-call', caller, callee, now)
    assert voip._reserve_up_to(db, call, 1) == 1
    db.execute("UPDATE voip_calls SET last_billed_at=? WHERE call_id='funded-cap-call'", (now - 2.5,))
    call = db.execute("SELECT * FROM voip_calls WHERE call_id='funded-cap-call'").fetchone()
    voip._tick_billing(db, call, now)
    updated = db.execute("SELECT state,billable_millis,billed_seconds FROM voip_calls WHERE call_id='funded-cap-call'").fetchone()
    assert tuple(updated) == ('ended', 1000, 1)
    wallet = db.execute("SELECT balance_seconds,reserved_seconds,fractional_millis FROM voip_wallets WHERE wallet_id=?", (caller,)).fetchone()
    assert tuple(wallet) == (0, 0, 0)


def test_ledger_is_append_only(db):
    wallet_id, _, _ = add_identity(db)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute("UPDATE voip_ledger SET seconds=seconds+1 WHERE wallet_id=?", (wallet_id,))
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute("DELETE FROM voip_ledger WHERE wallet_id=?", (wallet_id,))


def test_schema_migrates_early_voip_wallet_and_ledger_tables():
    conn = sqlite3.connect(":memory:")
    conn.execute("""CREATE TABLE voip_wallets (
        wallet_id TEXT PRIMARY KEY, balance_seconds INTEGER NOT NULL DEFAULT 0,
        reserved_seconds INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE voip_ledger (
        id INTEGER PRIMARY KEY AUTOINCREMENT, wallet_id TEXT NOT NULL, event_type TEXT NOT NULL,
        seconds INTEGER NOT NULL, delta_available INTEGER NOT NULL DEFAULT 0,
        delta_reserved INTEGER NOT NULL DEFAULT 0, call_id TEXT, intent_id TEXT, tx_hash TEXT,
        idempotency_key TEXT NOT NULL UNIQUE, metadata_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)""")
    voip._schema(conn)
    wallet_cols = {row[1] for row in conn.execute("PRAGMA table_info(voip_wallets)")}
    ledger_cols = {row[1] for row in conn.execute("PRAGMA table_info(voip_ledger)")}
    assert "fractional_millis" in wallet_cols
    assert "elapsed_millis" in ledger_cols
    conn.close()
