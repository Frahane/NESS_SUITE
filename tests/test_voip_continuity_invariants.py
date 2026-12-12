"""Database migration and accounting invariants for NESS Voice continuity."""
import sqlite3

import pytest

import voip


def _identity(conn, wallet_id, now="2026-11-23T00:00:00+00:00"):
    conn.execute(
        "INSERT INTO voip_identities(wallet_id,public_jwk,fingerprint,created_at,last_seen,status) VALUES (?,?,?,?,?,'active')",
        (wallet_id, '{}', 'fp-' + wallet_id[-8:], now, now),
    )
    conn.execute(
        "INSERT INTO voip_wallets(wallet_id,balance_seconds,reserved_seconds,fractional_millis,created_at,updated_at) VALUES (?,60,0,0,?,?)",
        (wallet_id, now, now),
    )


def test_legacy_call_table_migrates_columns_and_installs_safety_triggers():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    # Representative schema from before request idempotency/device binding/audit fields.
    conn.execute("""CREATE TABLE voip_calls (
        call_id TEXT PRIMARY KEY,
        caller_id TEXT NOT NULL,
        callee_id TEXT NOT NULL,
        state TEXT NOT NULL,
        created_at TEXT NOT NULL,
        ringing_until TEXT NOT NULL,
        accepted_at TEXT,
        connected_at TEXT,
        ended_at TEXT,
        ended_by TEXT,
        end_reason TEXT,
        caller_heartbeat REAL,
        callee_heartbeat REAL,
        caller_media_state TEXT DEFAULT 'new',
        callee_media_state TEXT DEFAULT 'new',
        last_billed_at REAL,
        billable_millis INTEGER NOT NULL DEFAULT 0,
        billed_seconds INTEGER NOT NULL DEFAULT 0,
        reserved_seconds INTEGER NOT NULL DEFAULT 0,
        caller_seq INTEGER NOT NULL DEFAULT -1,
        callee_seq INTEGER NOT NULL DEFAULT -1
    )""")
    voip._schema(conn)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(voip_calls)")}
    assert {
        "caller_disconnected_since", "callee_disconnected_since", "request_key",
        "caller_device_id", "callee_device_id", "caller_tab_id", "callee_tab_id",
        "version", "last_transition_at",
    } <= columns
    indexes = {row[1] for row in conn.execute("PRAGMA index_list(voip_calls)")}
    assert "idx_voip_call_request_key" in indexes
    triggers = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
    assert {"voip_one_active_call_insert", "voip_one_active_call_update"} <= triggers
    conn.close()


def test_reserve_consume_and_release_preserve_exact_wallet_call_invariant():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    voip._schema(conn)
    caller = "caller_identity_00000000000000000000001"
    callee = "callee_identity_00000000000000000000001"
    now = "2026-11-23T00:00:00+00:00"
    _identity(conn, caller, now)
    _identity(conn, callee, now)
    conn.execute(
        "INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until,reserved_seconds) VALUES ('call_invariant_00000001',?,?,'connected',?, ?,0)",
        (caller, callee, now, now),
    )
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    call = conn.execute("SELECT * FROM voip_calls WHERE call_id='call_invariant_00000001'").fetchone()
    assert voip._reserve_up_to(conn, call, 30) == 30
    call = conn.execute("SELECT * FROM voip_calls WHERE call_id='call_invariant_00000001'").fetchone()
    assert voip._charge_seconds(conn, call, 12) == 12
    call = conn.execute("SELECT * FROM voip_calls WHERE call_id='call_invariant_00000001'").fetchone()
    voip._release_reserve(conn, call, "test_settlement")
    conn.commit()

    wallet = conn.execute("SELECT balance_seconds,reserved_seconds FROM voip_wallets WHERE wallet_id=?", (caller,)).fetchone()
    call = conn.execute("SELECT reserved_seconds,billed_seconds FROM voip_calls WHERE call_id='call_invariant_00000001'").fetchone()
    assert tuple(wallet) == (48, 0)
    assert tuple(call) == (0, 12)
    movements = conn.execute(
        "SELECT SUM(delta_available),SUM(delta_reserved) FROM voip_ledger WHERE call_id='call_invariant_00000001'"
    ).fetchone()
    # 30 seconds reserved, 12 consumed, 18 released: available is -30 + 18.
    assert tuple(movements) == (-12, 0)
    conn.close()


def test_reserve_mismatch_aborts_instead_of_silently_creating_credit():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    voip._schema(conn)
    caller = "caller_identity_00000000000000000000002"
    callee = "callee_identity_00000000000000000000002"
    now = "2026-11-23T00:00:00+00:00"
    _identity(conn, caller, now)
    _identity(conn, callee, now)
    conn.execute(
        "INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until,reserved_seconds) VALUES ('call_invariant_00000002',?,?,'connected',?, ?,0)",
        (caller, callee, now, now),
    )
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    call = conn.execute("SELECT * FROM voip_calls WHERE call_id='call_invariant_00000002'").fetchone()
    assert voip._reserve_up_to(conn, call, 20) == 20
    conn.execute("UPDATE voip_wallets SET reserved_seconds=0 WHERE wallet_id=?", (caller,))
    call = conn.execute("SELECT * FROM voip_calls WHERE call_id='call_invariant_00000002'").fetchone()
    with pytest.raises(sqlite3.IntegrityError, match="wallet reservation does not match call reserve"):
        voip._release_reserve(conn, call, "invariant_failure")
    conn.rollback()
    wallet = conn.execute("SELECT balance_seconds,reserved_seconds FROM voip_wallets WHERE wallet_id=?", (caller,)).fetchone()
    call = conn.execute("SELECT reserved_seconds FROM voip_calls WHERE call_id='call_invariant_00000002'").fetchone()
    assert tuple(wallet) == (60, 0)
    assert tuple(call) == (0,)
    assert conn.execute("SELECT COUNT(*) FROM voip_ledger WHERE call_id='call_invariant_00000002' AND event_type IN ('RESERVATION','RELEASE')").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM voip_ledger WHERE call_id='call_invariant_00000002' AND event_type='RELEASE'").fetchone()[0] == 0
    conn.close()


def test_concurrent_database_inserts_cannot_create_two_calls_for_one_identity(tmp_path):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    path = tmp_path / "continuity-race.sqlite"
    setup = sqlite3.connect(path)
    setup.row_factory = sqlite3.Row
    setup.execute("PRAGMA foreign_keys=ON")
    voip._schema(setup)
    caller = "caller_identity_00000000000000000000003"
    peer_a = "callee_identity_00000000000000000000003"
    peer_b = "callee_identity_00000000000000000000003b"
    now = "2026-11-23T00:00:00+00:00"
    _identity(setup, caller, now)
    _identity(setup, peer_a, now)
    _identity(setup, peer_b, now)
    setup.commit()
    setup.close()

    gate = threading.Barrier(2)

    def create_call(peer, call_id):
        conn = sqlite3.connect(path, timeout=10)
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=10000")
        try:
            gate.wait(timeout=5)
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until) VALUES (?,?,?,'ringing',?,?)",
                (call_id, caller, peer, now, now),
            )
            conn.commit()
            return "created"
        except sqlite3.IntegrityError:
            conn.rollback()
            return "blocked"
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda item: create_call(*item), [
            (peer_a, "call_race_0000000000000001"),
            (peer_b, "call_race_0000000000000002"),
        ]))

    check = sqlite3.connect(path)
    active = check.execute("SELECT COUNT(*) FROM voip_calls WHERE caller_id=? AND state IN ('ringing','accepted','connected')", (caller,)).fetchone()[0]
    check.close()
    assert sorted(results) == ["blocked", "created"]
    assert active == 1


def test_foreground_voice_page_owns_alert_and_prevents_background_notification_competition():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    client = (root / "static/js/voip.js").read_text()
    worker = (root / "static/service-worker.js").read_text()
    server = (root / "voip.py").read_text()

    assert 'postSigned(`/api/voip/calls/${encodeURIComponent(id)}/foreground-presence`' in client
    assert 'queueIncomingForegroundPresence(id, "start")' in client
    assert 'queueIncomingForegroundPresence(id, "heartbeat")' in client
    assert 'queueIncomingForegroundPresence(id, "stop")' in client
    assert 'message.type === "NESS_VOICE_PUSH_WAKE_QUERY"' in client
    assert 'reply(leaseActive && isThisInvitationPresented())' in client
    assert 'recipient_foreground_active' in client
    assert 'recipient_push_alerted' in client
    assert 'call.recipient_foreground_active' in client
    assert 'call.recipient_push_alerted' in client

    assert "NESS_VOICE_PUSH_WAKE_QUERY" in worker
    assert "foreground_suppressed" in worker
    assert "NESS_VOICE_FOREGROUND_ACTIVE" in worker
    assert "closeVoiceCallNotifications(data.event_id, {" in worker
    assert "withVoiceCallNotificationLock" in worker
    assert "foregroundOwnedCallEvents" in worker
    assert "FOREGROUND_VOICE_LEASE_MS = 9000" in worker
    assert "foregroundOwnedCallEvents.delete(eventId)" in worker

    assert '"foreground_suppressed"' in server
    assert "voip_call_foreground_sessions" in server
    assert "_has_live_call_foreground_session" in server
