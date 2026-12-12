import json
import sqlite3
import tempfile
import unittest
import os
import time
import base64
from pathlib import Path

import voip

ROOT = Path(__file__).resolve().parents[1]

class VoicePushContracts(unittest.TestCase):
    def test_push_endpoint_policy_rejects_local_and_unknown_hosts(self):
        for endpoint in (
            "http://fcm.googleapis.com/send/x",
            "https://127.0.0.1/send/x",
            "https://localhost/send/x",
            "https://metadata.google.internal/latest",
            "https://attacker.example/send/x",
            "https://fcm.googleapis.com:8443/send/x",
        ):
            self.assertFalse(voip._push_endpoint_is_allowed(endpoint), endpoint)

    def test_push_endpoint_policy_accepts_browser_push_hosts(self):
        for endpoint in (
            "https://fcm.googleapis.com/fcm/send/token",
            "https://updates.push.services.mozilla.com/wpush/v2/token",
            "https://web.push.apple.com/Qx-token",
        ):
            self.assertTrue(voip._push_endpoint_is_allowed(endpoint), endpoint)

    def test_push_schema_has_unique_subscriptions_and_transactional_outbox(self):
        with tempfile.NamedTemporaryFile(suffix=".sqlite") as tmp:
            voip.init_voip_schema(tmp.name)
            db = sqlite3.connect(tmp.name)
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertTrue({"voip_push_subscriptions", "voip_push_outbox", "voip_push_attempts", "voip_push_test_events"}.issubset(tables))
            cols = {r[1] for r in db.execute("PRAGMA table_info(voip_push_outbox)")}
            self.assertTrue({"event_id", "call_id", "recipient_id", "expires_at", "state", "attempts", "next_attempt_at", "reminder_count", "reminder_next_at"}.issubset(cols))
            db.close()

    def test_legacy_push_outbox_schema_is_upgraded_additively(self):
        with tempfile.NamedTemporaryFile(suffix=".sqlite") as tmp:
            db = sqlite3.connect(tmp.name)
            db.execute("""CREATE TABLE voip_push_outbox (
                event_id TEXT PRIMARY KEY, call_id TEXT NOT NULL, recipient_id TEXT NOT NULL,
                payload_json TEXT NOT NULL, expires_at REAL NOT NULL,
                state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at REAL NOT NULL, created_at REAL NOT NULL, last_error TEXT
            )""")
            db.execute(
                "INSERT INTO voip_push_outbox(event_id,call_id,recipient_id,payload_json,expires_at,state,attempts,next_attempt_at,created_at) "
                "VALUES('legacy-event','legacy-call','legacy-recipient','{}',9999999999,'sent',1,1,1)"
            )
            db.commit()
            db.close()
            voip.init_voip_schema(tmp.name)
            db = sqlite3.connect(tmp.name)
            cols = {row[1] for row in db.execute("PRAGMA table_info(voip_push_outbox)")}
            row = db.execute(
                "SELECT state,reminder_count,reminder_next_at FROM voip_push_outbox WHERE event_id='legacy-event'"
            ).fetchone()
            db.close()
            self.assertTrue({"reminder_count", "reminder_next_at"}.issubset(cols))
            self.assertEqual(row, ("sent", 0, None))

    
    def test_legacy_push_receipt_sequence_constraint_migrates_from_four_to_fourteen(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("""CREATE TABLE voip_push_client_receipts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT NOT NULL REFERENCES voip_push_outbox(event_id) ON DELETE CASCADE,
            alert_seq INTEGER NOT NULL CHECK(alert_seq BETWEEN 0 AND 4),
            source TEXT NOT NULL CHECK(source IN ('push','page_handoff')),
            stage TEXT NOT NULL CHECK(stage IN ('push_received','notification_posted','notification_failed','duplicate_suppressed','handoff_received','handoff_notification_posted','handoff_notification_failed')),
            created_at REAL NOT NULL,
            UNIQUE(event_id,alert_seq,source,stage)
        )""")
        conn.execute(
            "INSERT INTO voip_push_client_receipts(event_id,alert_seq,source,stage,created_at) "
            "VALUES('legacy-event-id',4,'push','notification_posted',123.0)"
        )
        voip._schema(conn)
        sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='voip_push_client_receipts'"
        ).fetchone()[0]
        assert "BETWEEN 0 AND 14" in sql
        assert conn.execute(
            "SELECT event_id,alert_seq,source,stage,created_at FROM voip_push_client_receipts"
        ).fetchone() == ("legacy-event-id", 4, "push", "notification_posted", 123.0)
        conn.execute(
            "INSERT INTO voip_push_client_receipts(event_id,alert_seq,source,stage,created_at) "
            "VALUES('new-event-id',14,'push','notification_posted',456.0)"
        )
        conn.execute(
            "INSERT INTO voip_push_client_receipts(event_id,alert_seq,source,stage,created_at) "
            "VALUES('foreground-event-id',0,'push','foreground_suppressed',789.0)"
        )
        conn.commit()
        assert conn.execute(
            "SELECT alert_seq FROM voip_push_client_receipts WHERE event_id='new-event-id'"
        ).fetchone()[0] == 14
        assert conn.execute(
            "SELECT stage FROM voip_push_client_receipts WHERE event_id='foreground-event-id'"
        ).fetchone()[0] == "foreground_suppressed"
        conn.close()

    def test_service_worker_never_accepts_or_discloses_caller_identity(self):
        sw = (ROOT / "static/service-worker.js").read_text()
        self.assertIn("incoming_call", sw)
        self.assertIn("Open NESS Voice", sw)
        self.assertNotIn("/accept", sw)
        self.assertNotIn("caller_name", sw)
        self.assertNotIn("wallet_id", sw)

    def test_call_creation_persists_push_outbox_in_same_transaction(self):
        source = (ROOT / "voip.py").read_text()
        route_start = source.index('@app.route("/api/voip/calls", methods=["POST"])')
        route_end = source.index('@app.route("/api/voip/incoming", methods=["POST"])', route_start)
        create_call_route = source[route_start:route_end]
        call_insert = create_call_route.index("INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until,request_key,caller_device_id,caller_tab_id,")
        outbox_insert = create_call_route.index("INSERT INTO voip_push_outbox(event_id,call_id,recipient_id,payload_json,expires_at,state,attempts,next_attempt_at,created_at)")
        commit = create_call_route.index("db.commit()", outbox_insert)
        self.assertLess(call_insert, outbox_insert)
        self.assertLess(outbox_insert, commit)
        self.assertIn("Push is a wake-up hint only", create_call_route)

    def test_subscription_auth_secret_is_encrypted_at_rest(self):
        key = base64.urlsafe_b64encode(b"K" * 32).decode().rstrip("=")
        old = os.environ.get("NESS_VOIP_PUSH_STORAGE_KEY")
        os.environ["NESS_VOIP_PUSH_STORAGE_KEY"] = key
        try:
            plaintext = "a" * 24
            encrypted = voip._encrypt_push_secret(plaintext)
            self.assertNotEqual(encrypted, plaintext)
            self.assertEqual(voip._decrypt_push_secret(encrypted), plaintext)
        finally:
            if old is None:
                os.environ.pop("NESS_VOIP_PUSH_STORAGE_KEY", None)
            else:
                os.environ["NESS_VOIP_PUSH_STORAGE_KEY"] = old

    def test_pwa_manifest_and_root_worker_scope_are_present(self):
        manifest = json.loads((ROOT / "static/manifest.webmanifest").read_text())
        self.assertEqual(manifest["scope"], "/")
        self.assertEqual(manifest["start_url"], "/suite")
        self.assertTrue((ROOT / "static/service-worker.js").is_file())
        self.assertTrue((ROOT / "static/icons/ness-voice-192.png").is_file())

    def test_incoming_call_push_reissues_new_os_notification_per_bounded_reminder(self):
        sw = (ROOT / "static/service-worker.js").read_text()
        incoming = sw[sw.index("async function showVoiceCallNotification"):sw.index("self.addEventListener('push'")]
        self.assertIn("silent: false", incoming)
        self.assertIn("vibrate: [300, 110, 300, 110, 480]", incoming)
        self.assertIn("getNotifications()", incoming)
        self.assertIn("alert_seq) >= alertSeq", incoming)
        self.assertIn("notification.close()", incoming)
        self.assertIn("${eventId}-${alertSeq}", incoming)
        self.assertIn("renotify: false", incoming)
        self.assertIn("requireInteraction: true", incoming)
        self.assertIn("alertSeq > 0", incoming)
        self.assertIn("notification channel", incoming)

    def test_voice_ringtone_requires_user_gesture_after_profile_reload(self):
        js = (ROOT / "static/js/voip.js").read_text()
        setup = js[js.index("function setupCallAudioControls()"):js.index("async function startIncomingRingtone")]
        self.assertIn('document.addEventListener("pointerdown"', setup)
        self.assertIn('resumeCallRingtoneContext().then(context => {', setup)
        self.assertIn('setOutgoingRingback(currentCall.ringbackPhase, context)', setup)
        self.assertIn('document.addEventListener("visibilitychange"', setup)
        self.assertNotIn("!callRingtoneContext", setup)
        self.assertIn('context.state !== "running"', js[js.index("async function startIncomingRingtone"):js.index("async function stopIncomingRingtone")])

    def test_caller_ringback_has_distinct_calling_alerted_and_ringing_phases(self):
        js = (ROOT / "static/js/voip.js").read_text()
        self.assertIn("function buildOutgoingRingbackBuffer(context, phase)", js)
        self.assertIn('setOutgoingRingback("calling", context)', js)
        self.assertIn('setOutgoingRingback("alerted")', js)
        self.assertIn('setOutgoingRingback("ringing")', js)
        self.assertIn('if (activeOutgoingRingback) stopOutgoingRingback()', js)
        self.assertNotIn("callRingtoneBuffer = null", js)
        self.assertIn('if (!callRingtoneContext || callRingtoneContext.state === "running") return;', js)
        self.assertIn('titles[normalized]', js)
        self.assertIn('connected: "On call"', js)

    def test_foreground_ringtone_requires_output_pipeline_probe_and_serial_heartbeats(self):
        js = (ROOT / "static/js/voip.js").read_text()
        start = js[js.index("async function confirmCallAudioRenderer"):js.index("async function enableCallRingtone")]
        self.assertIn("context.getOutputTimestamp", start)
        self.assertIn('return "output_timestamp"', start)
        self.assertIn('return "audio_context_clock"', start)
        ring = js[js.index("async function startIncomingRingtone"):js.index("async function stopIncomingRingtone")]
        self.assertIn("active.signalInFlight", ring)
        self.assertIn("active.nextStartAttemptAt", ring)
        self.assertIn("audio alert session is no longer active", ring.lower())
        self.assertIn("output_evidence: outputEvidence", js)
        self.assertIn("The caller remains at ALERTED/CALLING, not RINGING · PWA.", ring)
        self.assertIn("not an acoustic speaker receipt", ring)

    def test_server_records_renderer_probe_without_claiming_speaker_receipt(self):
        source = (ROOT / "voip.py").read_text()
        self.assertIn('renderer_probe not in ("output_timestamp", "audio_context_clock", "unspecified")', source)
        self.assertIn('"renderer_probe": renderer_probe', source)
        self.assertIn("cannot prove speaker output or human hearing", source)

if __name__ == "__main__":
    unittest.main()


def test_voip_dispatcher_does_not_start_without_ready_transport(monkeypatch):
    started = []
    class FakeThread:
        def __init__(self, **kwargs): started.append(kwargs)
        def start(self): started.append("started")
    monkeypatch.setattr(voip, "_PUSH_WORKER_STARTED", False)
    monkeypatch.setattr(voip, "_push_transport_configured", lambda: False)
    monkeypatch.setattr(voip, "_native_voip_transport_configured", lambda: False)
    monkeypatch.setattr(voip.threading, "Thread", FakeThread)
    assert voip._start_push_dispatcher() is False
    assert started == []
    assert voip._PUSH_WORKER_STARTED is False


def test_voip_dispatcher_starts_once_only_when_transport_ready(monkeypatch):
    started = []
    class FakeThread:
        def __init__(self, **kwargs): started.append(kwargs)
        def start(self): started.append("started")
    monkeypatch.setattr(voip, "_PUSH_WORKER_STARTED", False)
    monkeypatch.setattr(voip, "_push_transport_configured", lambda: True)
    monkeypatch.setattr(voip, "_native_voip_transport_configured", lambda: False)
    monkeypatch.setattr(voip.threading, "Thread", FakeThread)
    assert voip._start_push_dispatcher() is True
    assert voip._start_push_dispatcher() is True
    assert started.count("started") == 1
    assert started[0]["name"] == "ness-voice-push"


def test_voip_push_poll_interval_is_tight_bounded_for_three_second_alerts(monkeypatch):
    monkeypatch.setenv("NESS_VOIP_PUSH_POLL_INTERVAL_SECONDS", "0.1")
    assert voip._voip_push_poll_interval() == 0.5
    monkeypatch.setenv("NESS_VOIP_PUSH_POLL_INTERVAL_SECONDS", "99")
    assert voip._voip_push_poll_interval() == 1.0
    monkeypatch.setenv("NESS_VOIP_PUSH_POLL_INTERVAL_SECONDS", "2.5")
    assert voip._voip_push_poll_interval() == 1.0
    monkeypatch.setenv("NESS_VOIP_PUSH_POLL_INTERVAL_SECONDS", "not-a-number")
    assert voip._voip_push_poll_interval() == 1.0


def test_voip_webpush_delivery_uses_bounded_timeout_and_metadata_minimal_payload(tmp_path, monkeypatch):
    import sys
    import types
    from datetime import timedelta

    db_path = str(tmp_path / "voip-push.sqlite")
    monkeypatch.setattr(voip, "DB_PATH", db_path)
    voip.init_voip_schema(db_path)
    conn = sqlite3.connect(db_path)
    now = voip._now()
    caller, recipient = "nv_caller", "nv_recipient"
    for wallet in (caller, recipient):
        conn.execute("INSERT INTO voip_identities(wallet_id,public_jwk,fingerprint,created_at,last_seen,status) VALUES(?,?,?,?,?,?)",
                     (wallet, "{}", wallet, now.isoformat(), now.isoformat(), "active"))
    call_id, event_id = "call-test", "event-test"
    conn.execute("INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until) VALUES(?,?,?,?,?,?)",
                 (call_id, caller, recipient, "ringing", now.isoformat(), (now + timedelta(seconds=30)).isoformat()))
    conn.execute("INSERT INTO voip_push_subscriptions(subscription_id,wallet_id,endpoint,p256dh,auth_secret,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                 ("sub-test", recipient, "https://updates.push.services.mozilla.com/wpush/v2/test", "p256dh-test", "encrypted-auth", now.timestamp(), now.timestamp()))
    conn.execute("INSERT INTO voip_push_outbox(event_id,call_id,recipient_id,payload_json,expires_at,state,attempts,next_attempt_at,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                 (event_id, call_id, recipient, '{"type":"incoming_call"}', now.timestamp()+30, "pending", 0, now.timestamp()-1, now.timestamp()))
    conn.commit(); conn.close()

    calls = []
    def fake_webpush(**kwargs):
        calls.append(kwargs)
        return types.SimpleNamespace(status_code=201)
    monkeypatch.setitem(sys.modules, "pywebpush", types.SimpleNamespace(webpush=fake_webpush, WebPushException=Exception))
    monkeypatch.setattr(voip, "_native_voip_transport_configured", lambda: False)
    monkeypatch.setattr(voip, "_push_transport_configured", lambda: True)
    monkeypatch.setattr(voip, "_decrypt_push_secret", lambda _value: "auth-secret")
    monkeypatch.setenv("NESS_VOIP_VAPID_PRIVATE_KEY", "/private/vapid.pem")
    monkeypatch.setenv("NESS_VOIP_VAPID_SUBJECT", "mailto:ops@example.org")

    voip._push_dispatch_once()
    assert len(calls) == 1
    assert calls[0]["timeout"] == 5
    assert calls[0]["ttl"] <= 30
    assert calls[0]["subscription_info"]["keys"]["auth"] == "auth-secret"
    assert "call_id" not in calls[0]["data"]
    db = sqlite3.connect(db_path)
    attempt = db.execute("SELECT outcome,http_status FROM voip_push_attempts WHERE event_id=?", (event_id,)).fetchone()
    state = db.execute("SELECT state FROM voip_push_outbox WHERE event_id=?", (event_id,)).fetchone()[0]
    db.close()
    assert attempt == ("sent", 201)
    assert state == "sent"


def test_voip_webpush_due_reminder_realerts_same_event_without_call_authority(tmp_path, monkeypatch):
    import json
    import sys
    import types
    from datetime import timedelta

    db_path = str(tmp_path / "voip-reminder.sqlite")
    monkeypatch.setattr(voip, "DB_PATH", db_path)
    voip.init_voip_schema(db_path)
    conn = sqlite3.connect(db_path)
    now = voip._now()
    caller, recipient = "nv_caller", "nv_recipient"
    for wallet in (caller, recipient):
        conn.execute(
            "INSERT INTO voip_identities(wallet_id,public_jwk,fingerprint,created_at,last_seen,status) VALUES(?,?,?,?,?,?)",
            (wallet, "{}", wallet, now.isoformat(), now.isoformat(), "active"),
        )
    call_id, event_id = "call-reminder", "event-reminder"
    conn.execute(
        "INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until) VALUES(?,?,?,?,?,?)",
        (call_id, caller, recipient, "ringing", now.isoformat(), (now + timedelta(seconds=30)).isoformat()),
    )
    conn.execute(
        "INSERT INTO voip_push_subscriptions(subscription_id,wallet_id,endpoint,p256dh,auth_secret,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
        ("sub-reminder", recipient, "https://updates.push.services.mozilla.com/wpush/v2/reminder", "p256dh", "encrypted-auth", now.timestamp(), now.timestamp()),
    )
    conn.execute(
        "INSERT INTO voip_push_outbox(event_id,call_id,recipient_id,payload_json,expires_at,state,attempts,next_attempt_at,created_at,reminder_count,reminder_next_at) "
        "VALUES(?,?,?,?,?,'sent',1,?,?,0,?)",
        (event_id, call_id, recipient, '{"type":"incoming_call"}', now.timestamp()+25, now.timestamp(), now.timestamp(), now.timestamp()-1),
    )
    conn.commit()
    conn.close()

    calls = []
    def fake_webpush(**kwargs):
        calls.append(kwargs)
        return types.SimpleNamespace(status_code=201)

    monkeypatch.setitem(sys.modules, "pywebpush", types.SimpleNamespace(webpush=fake_webpush))
    monkeypatch.setattr(voip, "_native_voip_transport_configured", lambda: False)
    monkeypatch.setattr(voip, "_push_transport_configured", lambda: True)
    monkeypatch.setattr(voip, "_decrypt_push_secret", lambda _value: "auth-secret")
    monkeypatch.setenv("NESS_VOIP_VAPID_PRIVATE_KEY", "/private/vapid.pem")
    monkeypatch.setenv("NESS_VOIP_VAPID_SUBJECT", "mailto:ops@example.org")
    monkeypatch.setenv("NESS_VOIP_PUSH_REMINDER_MAX", "14")
    monkeypatch.setenv("NESS_VOIP_PUSH_REMINDER_INTERVAL_SECONDS", "3")

    voip._push_dispatch_once()
    assert len(calls) == 1
    payload = json.loads(calls[0]["data"])
    assert payload == {
        "type": "incoming_call", "event_id": event_id,
        "expires_at": int(now.timestamp()+25), "alert_seq": 1, "reminder": True,
    }
    assert calls[0]["headers"] == {"Urgency": "high"}
    assert "call_id" not in payload and "caller_id" not in payload

    db = sqlite3.connect(db_path)
    reminder_count, next_at = db.execute(
        "SELECT reminder_count,reminder_next_at FROM voip_push_outbox WHERE event_id=?", (event_id,)
    ).fetchone()
    attempt_count = db.execute(
        "SELECT COUNT(*) FROM voip_push_attempts WHERE event_id=?", (event_id,)
    ).fetchone()[0]
    db.close()
    assert reminder_count == 1
    assert next_at is not None and 2.5 <= next_at - time.time() <= 3.2
    assert attempt_count == 1
    # Immediate second dispatch must not claim or emit the same reminder twice.
    voip._push_dispatch_once()
    assert len(calls) == 1


def test_voip_webpush_final_fourteenth_reminder_ends_the_sequence(tmp_path, monkeypatch):
    import json
    import sys
    import types
    from datetime import timedelta

    db_path = str(tmp_path / "voip-reminder-final.sqlite")
    monkeypatch.setattr(voip, "DB_PATH", db_path)
    voip.init_voip_schema(db_path)
    conn = sqlite3.connect(db_path)
    now = voip._now()
    caller, recipient = "nv_caller_final", "nv_recipient_final"
    for wallet in (caller, recipient):
        conn.execute(
            "INSERT INTO voip_identities(wallet_id,public_jwk,fingerprint,created_at,last_seen,status) VALUES(?,?,?,?,?,?)",
            (wallet, "{}", wallet, now.isoformat(), now.isoformat(), "active"),
        )
    call_id, event_id = "call-reminder-final", "event-reminder-final"
    conn.execute(
        "INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until) VALUES(?,?,?,?,?,?)",
        (call_id, caller, recipient, "ringing", now.isoformat(), (now + timedelta(seconds=40)).isoformat()),
    )
    conn.execute(
        "INSERT INTO voip_push_subscriptions(subscription_id,wallet_id,endpoint,p256dh,auth_secret,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
        ("sub-final", recipient, "https://updates.push.services.mozilla.com/wpush/v2/final", "p256dh", "encrypted-auth", now.timestamp(), now.timestamp()),
    )
    conn.execute(
        "INSERT INTO voip_push_outbox(event_id,call_id,recipient_id,payload_json,expires_at,state,attempts,next_attempt_at,created_at,reminder_count,reminder_next_at) "
        "VALUES(?,?,?,?,?,'sent',1,?,?,13,?)",
        (event_id, call_id, recipient, '{"type":"incoming_call"}', now.timestamp()+35, now.timestamp(), now.timestamp(), now.timestamp()-1),
    )
    conn.commit()
    conn.close()

    calls = []
    def fake_webpush(**kwargs):
        calls.append(kwargs)
        return types.SimpleNamespace(status_code=201)

    monkeypatch.setitem(sys.modules, "pywebpush", types.SimpleNamespace(webpush=fake_webpush))
    monkeypatch.setattr(voip, "_native_voip_transport_configured", lambda: False)
    monkeypatch.setattr(voip, "_push_transport_configured", lambda: True)
    monkeypatch.setattr(voip, "_decrypt_push_secret", lambda _value: "auth-secret")
    monkeypatch.setenv("NESS_VOIP_VAPID_PRIVATE_KEY", "/private/vapid.pem")
    monkeypatch.setenv("NESS_VOIP_VAPID_SUBJECT", "mailto:ops@example.org")
    monkeypatch.setenv("NESS_VOIP_PUSH_REMINDER_MAX", "14")
    monkeypatch.setenv("NESS_VOIP_PUSH_REMINDER_INTERVAL_SECONDS", "3")

    voip._push_dispatch_once()
    assert len(calls) == 1
    payload = json.loads(calls[0]["data"])
    assert payload["alert_seq"] == 14
    assert payload["reminder"] is True

    db = sqlite3.connect(db_path)
    reminder_count, next_at = db.execute(
        "SELECT reminder_count,reminder_next_at FROM voip_push_outbox WHERE event_id=?", (event_id,)
    ).fetchone()
    db.close()
    assert reminder_count == 14
    assert next_at is None


def test_voip_webpush_failed_reminder_retries_same_sequence_without_consuming_budget(tmp_path, monkeypatch):
    import sys
    import types
    from datetime import timedelta

    db_path = str(tmp_path / "voip-reminder-retry.sqlite")
    monkeypatch.setattr(voip, "DB_PATH", db_path)
    voip.init_voip_schema(db_path)
    conn = sqlite3.connect(db_path)
    now = voip._now()
    caller, recipient = "nv_caller_retry", "nv_recipient_retry"
    for wallet in (caller, recipient):
        conn.execute(
            "INSERT INTO voip_identities(wallet_id,public_jwk,fingerprint,created_at,last_seen,status) VALUES(?,?,?,?,?,?)",
            (wallet, "{}", wallet, now.isoformat(), now.isoformat(), "active"),
        )
    event_id, call_id = "event-reminder-retry", "call-reminder-retry"
    conn.execute(
        "INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until) VALUES(?,?,?,?,?,?)",
        (call_id, caller, recipient, "ringing", now.isoformat(), (now + timedelta(seconds=35)).isoformat()),
    )
    conn.execute(
        "INSERT INTO voip_push_subscriptions(subscription_id,wallet_id,endpoint,p256dh,auth_secret,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
        ("sub-retry", recipient, "https://updates.push.services.mozilla.com/wpush/v2/retry", "p256dh", "encrypted-auth", now.timestamp(), now.timestamp()),
    )
    conn.execute(
        "INSERT INTO voip_push_outbox(event_id,call_id,recipient_id,payload_json,expires_at,state,attempts,next_attempt_at,created_at,reminder_count,reminder_next_at) "
        "VALUES(?,?,?,?,?,'sent',1,?,?,0,?)",
        (event_id, call_id, recipient, '{"type":"incoming_call"}', now.timestamp()+30, now.timestamp(), now.timestamp(), now.timestamp()-1),
    )
    conn.commit()
    conn.close()

    calls = []
    def fail_webpush(**kwargs):
        calls.append(kwargs)
        raise RuntimeError("transient provider failure")

    monkeypatch.setitem(sys.modules, "pywebpush", types.SimpleNamespace(webpush=fail_webpush))
    monkeypatch.setattr(voip, "_native_voip_transport_configured", lambda: False)
    monkeypatch.setattr(voip, "_push_transport_configured", lambda: True)
    monkeypatch.setattr(voip, "_decrypt_push_secret", lambda _value: "auth-secret")
    monkeypatch.setenv("NESS_VOIP_VAPID_PRIVATE_KEY", "/private/vapid.pem")
    monkeypatch.setenv("NESS_VOIP_VAPID_SUBJECT", "mailto:ops@example.org")
    voip._push_dispatch_once()
    assert len(calls) == 1

    db = sqlite3.connect(db_path)
    count, next_at = db.execute(
        "SELECT reminder_count,reminder_next_at FROM voip_push_outbox WHERE event_id=?", (event_id,)
    ).fetchone()
    db.close()
    assert count == 0
    assert next_at is not None and 0 < next_at - time.time() <= 4.1


def test_voip_webpush_due_reminder_is_canceled_when_call_is_no_longer_ringing(tmp_path, monkeypatch):
    import sys
    import types
    from datetime import timedelta

    db_path = str(tmp_path / "voip-reminder-stop.sqlite")
    monkeypatch.setattr(voip, "DB_PATH", db_path)
    voip.init_voip_schema(db_path)
    conn = sqlite3.connect(db_path)
    now = voip._now()
    caller, recipient = "nv_caller", "nv_recipient"
    for wallet in (caller, recipient):
        conn.execute(
            "INSERT INTO voip_identities(wallet_id,public_jwk,fingerprint,created_at,last_seen,status) VALUES(?,?,?,?,?,?)",
            (wallet, "{}", wallet, now.isoformat(), now.isoformat(), "active"),
        )
    call_id, event_id = "call-reminder-stop", "event-reminder-stop"
    conn.execute(
        "INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until) VALUES(?,?,?,?,?,?)",
        (call_id, caller, recipient, "accepted", now.isoformat(), (now + timedelta(seconds=20)).isoformat()),
    )
    conn.execute(
        "INSERT INTO voip_push_outbox(event_id,call_id,recipient_id,payload_json,expires_at,state,attempts,next_attempt_at,created_at,reminder_count,reminder_next_at) "
        "VALUES(?,?,?,?,?,'sent',1,?,?,0,?)",
        (event_id, call_id, recipient, '{"type":"incoming_call"}', now.timestamp()+20, now.timestamp(), now.timestamp(), now.timestamp()-1),
    )
    conn.commit()
    conn.close()

    calls = []
    def fake_webpush(**kwargs):
        calls.append(kwargs)
        return types.SimpleNamespace(status_code=201)

    monkeypatch.setitem(sys.modules, "pywebpush", types.SimpleNamespace(webpush=fake_webpush))
    monkeypatch.setattr(voip, "_native_voip_transport_configured", lambda: False)
    monkeypatch.setattr(voip, "_push_transport_configured", lambda: True)
    monkeypatch.setenv("NESS_VOIP_VAPID_PRIVATE_KEY", "/private/vapid.pem")
    monkeypatch.setenv("NESS_VOIP_VAPID_SUBJECT", "mailto:ops@example.org")
    voip._push_dispatch_once()
    assert calls == []
    db = sqlite3.connect(db_path)
    next_at = db.execute(
        "SELECT reminder_next_at FROM voip_push_outbox WHERE event_id=?", (event_id,)
    ).fetchone()[0]
    db.close()
    assert next_at is None


def test_voip_webpush_three_second_reminder_configuration_is_hard_bounded(monkeypatch):
    monkeypatch.setenv("NESS_VOIP_PUSH_REMINDER_INTERVAL_SECONDS", "0.1")
    monkeypatch.setenv("NESS_VOIP_PUSH_REMINDER_MAX", "99")
    assert voip._voip_push_reminder_interval() == 3.0
    assert voip._voip_push_reminder_max() == 14
    monkeypatch.setenv("NESS_VOIP_PUSH_REMINDER_INTERVAL_SECONDS", "2.5")
    monkeypatch.setenv("NESS_VOIP_PUSH_REMINDER_MAX", "-1")
    assert voip._voip_push_reminder_interval() == 3.0
    assert voip._voip_push_reminder_max() == 0
    monkeypatch.setenv("NESS_VOIP_PUSH_REMINDER_INTERVAL_SECONDS", "invalid")
    monkeypatch.setenv("NESS_VOIP_PUSH_REMINDER_MAX", "invalid")
    assert voip._voip_push_reminder_interval() == 3.0
    assert voip._voip_push_reminder_max() == 14


def test_voip_webpush_delivery_fans_out_concurrently_within_device_cap(tmp_path, monkeypatch):
    import threading
    import types

    db_path = str(tmp_path / "voip-push-fanout.sqlite")
    monkeypatch.setattr(voip, "DB_PATH", db_path)
    voip.init_voip_schema(db_path)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    now = time.time()
    for index in range(8):
        conn.execute(
            "INSERT INTO voip_push_subscriptions(subscription_id,wallet_id,endpoint,p256dh,auth_secret,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (f"sub-{index}", "nv_fanout", f"https://updates.push.services.mozilla.com/wpush/v2/{index}",
             "p256dh", "encrypted-auth", now, now),
        )
    conn.commit()

    barrier = threading.Barrier(8)
    lock = threading.Lock()
    active = 0
    max_active = 0

    def fake_webpush(**_kwargs):
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
        try:
            barrier.wait(timeout=3)
            time.sleep(0.02)
            return types.SimpleNamespace(status_code=201)
        finally:
            with lock:
                active -= 1

    import sys
    monkeypatch.setitem(sys.modules, "pywebpush", types.SimpleNamespace(webpush=fake_webpush))
    monkeypatch.setattr(voip, "_decrypt_push_secret", lambda _value: "auth-secret")

    delivered, count = voip._deliver_voip_webpush_event(
        conn,
        {"recipient_id": "nv_fanout", "event_id": "event-fanout", "expires_at": now + 30},
        {"type": "incoming_call", "event_id": "event-fanout", "alert_seq": 0},
        "/private/vapid.pem",
        "mailto:ops@example.org",
        now,
    )

    assert (delivered, count) == (True, 8)
    assert max_active == 8
    assert not conn.in_transaction
    assert conn.execute(
        "SELECT COUNT(*) FROM voip_push_attempts WHERE event_id='event-fanout' AND outcome='sent'"
    ).fetchone()[0] == 8
    conn.close()


def test_service_worker_receipts_are_diagnostic_only_and_event_scoped(monkeypatch):
    from datetime import timedelta

    class Request:
        is_json = True
        method = "POST"
        path = "/api/voip/push/client-receipt"
        data = {}

        def get_json(self, silent=False):
            return self.data

    class App:
        def __init__(self):
            self.routes = {}

        def route(self, path, methods=None):
            def decorator(func):
                self.routes[path] = func
                return func
            return decorator

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    voip._schema(conn)
    now = voip._now()
    caller, recipient = "receipt_caller", "receipt_recipient"
    for wallet in (caller, recipient):
        conn.execute(
            "INSERT INTO voip_identities(wallet_id,public_jwk,fingerprint,created_at,last_seen,status) VALUES(?,?,?,?,?,?)",
            (wallet, "{}", wallet, now.isoformat(), now.isoformat(), "active"),
        )
    call_id = "receipt-call"
    event_id = "evt_0123456789abcdef0123456789"
    conn.execute(
        "INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until) VALUES(?,?,?,?,?,?)",
        (call_id, caller, recipient, "ringing", now.isoformat(), (now + timedelta(seconds=30)).isoformat()),
    )
    conn.execute(
        "INSERT INTO voip_push_outbox(event_id,call_id,recipient_id,payload_json,expires_at,state,attempts,next_attempt_at,created_at) "
        "VALUES(?,?,?,?,?,'sent',1,?,?)",
        (event_id, call_id, recipient, '{"type":"incoming_call"}', now.timestamp()+30,
         now.timestamp(), now.timestamp()),
    )
    conn.commit()

    request = Request()
    app = App()
    monkeypatch.setattr(voip, "init_voip_schema", lambda: None)
    monkeypatch.setattr(voip, "_start_push_dispatcher", lambda: True)
    voip.register(app, {
        "get_db": lambda: conn,
        "jsonify": lambda payload: payload,
        "request": request,
        "HAS_FLASK": False,
        "render_template": None,
        "_rate_global": lambda *args, **kwargs: True,
    })

    request.data = {"event_id": event_id, "alert_seq": 0, "source": "push", "stage": "push_received"}
    result = app.routes["/api/voip/push/client-receipt"]()
    assert result["success"] is True
    request.data = {"event_id": event_id, "alert_seq": 0, "source": "push", "stage": "notification_posted"}
    assert app.routes["/api/voip/push/client-receipt"]()["success"] is True
    request.data = {"event_id": event_id, "alert_seq": 14, "source": "push", "stage": "notification_posted"}
    assert app.routes["/api/voip/push/client-receipt"]()["success"] is True
    request.data = {"event_id": event_id, "alert_seq": 0, "source": "push", "stage": "call_accepted"}
    rejected = app.routes["/api/voip/push/client-receipt"]()
    assert rejected[1] == 400
    request.data = {"event_id": event_id, "alert_seq": True, "source": "push", "stage": "push_received"}
    rejected_boolean_sequence = app.routes["/api/voip/push/client-receipt"]()
    assert rejected_boolean_sequence[1] == 400

    rows = conn.execute(
        "SELECT source,stage,alert_seq FROM voip_push_client_receipts WHERE event_id=? ORDER BY stage",
        (event_id,),
    ).fetchall()
    assert [(row[0], row[1], row[2]) for row in rows] == [
        ("push", "notification_posted", 0),
        ("push", "notification_posted", 14),
        ("push", "push_received", 0),
    ]
    conn.close()


def test_incoming_inbox_returns_only_its_own_handoff_receipt_id(monkeypatch):
    from datetime import timedelta

    class Request:
        is_json = True
        method = "POST"
        path = "/api/voip/incoming"
        data = {}

        def get_json(self, silent=False):
            return self.data

    class App:
        def __init__(self):
            self.routes = {}

        def route(self, path, methods=None):
            def decorator(func):
                self.routes[path] = func
                return func
            return decorator

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    voip._schema(conn)
    now = voip._now()
    caller, recipient = "handoff_caller", "handoff_recipient"
    for wallet in (caller, recipient):
        conn.execute(
            "INSERT INTO voip_identities(wallet_id,public_jwk,fingerprint,created_at,last_seen,status) VALUES(?,?,?,?,?,?)",
            (wallet, "{}", wallet, now.isoformat(), now.isoformat(), "active"),
        )
    call_id, event_id = "handoff-call", "evt_abcdefghijklmnopqrstuvwxyz12"
    conn.execute(
        "INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until) VALUES(?,?,?,?,?,?)",
        (call_id, caller, recipient, "ringing", now.isoformat(), (now + timedelta(seconds=30)).isoformat()),
    )
    conn.execute(
        "INSERT INTO voip_push_outbox(event_id,call_id,recipient_id,payload_json,expires_at,state,attempts,next_attempt_at,created_at) "
        "VALUES(?,?,?,?,?,'sent',1,?,?)",
        (event_id, call_id, recipient, '{"type":"incoming_call"}', now.timestamp()+30, now.timestamp(), now.timestamp()),
    )
    conn.commit()

    request, app = Request(), App()
    monkeypatch.setattr(voip, "init_voip_schema", lambda: None)
    monkeypatch.setattr(voip, "_start_push_dispatcher", lambda: True)
    monkeypatch.setattr(voip, "_auth", lambda _db, _data: recipient)
    voip.register(app, {"get_db": lambda: conn, "jsonify": lambda value: value,
                        "request": request, "HAS_FLASK": False, "render_template": None})
    result = app.routes["/api/voip/incoming"]()
    assert result["success"] is True
    assert result["calls"][0]["push_event_id"] == event_id
    assert result["calls"][0]["push_expires_at"] == int(now.timestamp()+30)
    conn.close()


def test_voice_pwa_alert_controls_do_not_require_screen_wake_lock_and_bootstrap_isolation():
    js = (ROOT / "static/js/voip.js").read_text()
    html = (ROOT / "templates/voip.html").read_text()
    worker = (ROOT / "static/service-worker.js").read_text()

    # Screen-on readiness was explicitly rejected: no UI, state, or Wake Lock API remains.
    assert 'navigator.wakeLock' not in js
    assert 'CALL_READY_MODE_KEY' not in js
    assert 'callReadyModeEnabled' not in js
    assert 'toggle-call-readiness' not in html
    assert 'call-readiness-mode' not in html

    # Foreground-to-worker handoff remains available without holding a screen lock.
    assert 'handoffPendingCallToSystemNotification(pendingIncomingCall)' in js
    assert 'handoffPendingCallToSystemNotification(pending).catch(() => {})' in js
    assert 'document.addEventListener("freeze", handoffBeforePageSuspension)' in js
    assert 'window.addEventListener("pagehide", handoffBeforePageSuspension)' in js
    assert 'NESS_VOICE_HANDOFF_ALERT' in worker
    assert 'push_event_id' in js

    # Regression: install UI must not reference native-only variables or abort Push setup.
    install_start = js.index('  function setupInstallControls() {')
    install_end = js.index('  function showPushPermissionGuidance', install_start)
    install_block = js[install_start:install_end]
    assert 'callNotificationSettingsButton' not in install_block
    assert 'platformBridge.openCallNotificationSettings' not in install_block

    push_start = js.index('  async function setupPushControls() {')
    push_end = js.index('  if ("serviceWorker" in navigator)', push_start)
    push_block = js[push_start:push_end]
    assert 'enable.addEventListener("click"' in push_block
    assert 'navigator.serviceWorker.register(' in push_block

    native_start = js.index('  async function setupNativeDeviceControls() {')
    native_end = js.index('  function setupPlatformBridgeStatus()', native_start)
    native_block = js[native_start:native_end]
    assert 'nativeBridge.openCallNotificationSettings()' in native_block
    assert 'runtime.platform === "android"' in native_block


def test_voip_install_setup_does_not_reference_native_settings_scope():
    js = (ROOT / "static/js/voip.js").read_text()
    install_start = js.index("  function setupInstallControls() {")
    install_end = js.index("  function showPushPermissionGuidance", install_start)
    install_code = js[install_start:install_end]
    assert "callNotificationSettingsButton" not in install_code
    assert "readinessStatus" not in install_code
    assert "platformBridge" not in install_code
    assert "Installation affordances are optional" in js


def test_initial_webpush_waits_while_a_visible_voice_page_owns_the_invitation(tmp_path, monkeypatch):
    import sys
    import types
    from datetime import timedelta

    db_path = str(tmp_path / "voip-foreground-initial.sqlite")
    monkeypatch.setattr(voip, "DB_PATH", db_path)
    voip.init_voip_schema(db_path)
    conn = sqlite3.connect(db_path)
    now = voip._now()
    caller, recipient = "nv_foreground_initial_caller", "nv_foreground_initial_recipient"
    for wallet in (caller, recipient):
        conn.execute(
            "INSERT INTO voip_identities(wallet_id,public_jwk,fingerprint,created_at,last_seen,status) VALUES(?,?,?,?,?,?)",
            (wallet, "{}", wallet, now.isoformat(), now.isoformat(), "active"),
        )
    call_id, event_id = "call-foreground-initial", "event-foreground-initial"
    conn.execute(
        "INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until) VALUES(?,?,?,?,?,?)",
        (call_id, caller, recipient, "ringing", now.isoformat(), (now + timedelta(seconds=35)).isoformat()),
    )
    conn.execute(
        "INSERT INTO voip_push_subscriptions(subscription_id,wallet_id,endpoint,p256dh,auth_secret,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
        ("sub-foreground-initial", recipient, "https://updates.push.services.mozilla.com/wpush/v2/foreground-initial", "p256dh", "encrypted-auth", now.timestamp(), now.timestamp()),
    )
    conn.execute(
        "INSERT INTO voip_push_outbox(event_id,call_id,recipient_id,payload_json,expires_at,state,attempts,next_attempt_at,created_at) "
        "VALUES(?,?,?,?,?,'pending',0,?,?)",
        (event_id, call_id, recipient, '{"type":"incoming_call"}', now.timestamp()+35, now.timestamp()-1, now.timestamp()),
    )
    conn.execute(
        "INSERT INTO voip_call_foreground_sessions(call_id,device_id,tab_id,started_at,last_seen_at,stopped_at) VALUES(?,?,?,?,?,NULL)",
        (call_id, "device-visible", "tab-visible", now.timestamp(), now.timestamp()),
    )
    conn.commit(); conn.close()

    calls = []
    def fake_webpush(**kwargs):
        calls.append(kwargs)
        return types.SimpleNamespace(status_code=201)
    monkeypatch.setitem(sys.modules, "pywebpush", types.SimpleNamespace(webpush=fake_webpush))
    monkeypatch.setattr(voip, "_native_voip_transport_configured", lambda: False)
    monkeypatch.setattr(voip, "_push_transport_configured", lambda: True)
    monkeypatch.setattr(voip, "_decrypt_push_secret", lambda _value: "auth-secret")
    monkeypatch.setenv("NESS_VOIP_VAPID_PRIVATE_KEY", "/private/vapid.pem")
    monkeypatch.setenv("NESS_VOIP_VAPID_SUBJECT", "mailto:ops@example.org")
    monkeypatch.setenv("NESS_VOIP_PUSH_REMINDER_INTERVAL_SECONDS", "3")

    voip._push_dispatch_once()
    assert calls == [], "a foreground-owned invitation must not create a competing background alert"
    conn = sqlite3.connect(db_path)
    row = conn.execute("SELECT state,attempts FROM voip_push_outbox WHERE event_id=?", (event_id,)).fetchone()
    conn.execute("UPDATE voip_call_foreground_sessions SET stopped_at=? WHERE call_id=?", (time.time(), call_id))
    conn.commit(); conn.close()
    assert row == ("pending", 0)

    voip._push_dispatch_once()
    assert len(calls) == 1, "background delivery must resume once the foreground lease is released"


def test_due_webpush_reminder_waits_for_foreground_lease_then_resumes(tmp_path, monkeypatch):
    import sys
    import types
    from datetime import timedelta

    db_path = str(tmp_path / "voip-foreground-reminder.sqlite")
    monkeypatch.setattr(voip, "DB_PATH", db_path)
    voip.init_voip_schema(db_path)
    conn = sqlite3.connect(db_path)
    now = voip._now()
    caller, recipient = "nv_foreground_reminder_caller", "nv_foreground_reminder_recipient"
    for wallet in (caller, recipient):
        conn.execute(
            "INSERT INTO voip_identities(wallet_id,public_jwk,fingerprint,created_at,last_seen,status) VALUES(?,?,?,?,?,?)",
            (wallet, "{}", wallet, now.isoformat(), now.isoformat(), "active"),
        )
    call_id, event_id = "call-foreground-reminder", "event-foreground-reminder"
    conn.execute(
        "INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until) VALUES(?,?,?,?,?,?)",
        (call_id, caller, recipient, "ringing", now.isoformat(), (now + timedelta(seconds=35)).isoformat()),
    )
    conn.execute(
        "INSERT INTO voip_push_subscriptions(subscription_id,wallet_id,endpoint,p256dh,auth_secret,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
        ("sub-foreground-reminder", recipient, "https://updates.push.services.mozilla.com/wpush/v2/foreground-reminder", "p256dh", "encrypted-auth", now.timestamp(), now.timestamp()),
    )
    conn.execute(
        "INSERT INTO voip_push_outbox(event_id,call_id,recipient_id,payload_json,expires_at,state,attempts,next_attempt_at,created_at,reminder_count,reminder_next_at) "
        "VALUES(?,?,?,?,?,'sent',1,?,?,0,?)",
        (event_id, call_id, recipient, '{"type":"incoming_call"}', now.timestamp()+35, now.timestamp(), now.timestamp(), now.timestamp()-1),
    )
    conn.execute(
        "INSERT INTO voip_call_foreground_sessions(call_id,device_id,tab_id,started_at,last_seen_at,stopped_at) VALUES(?,?,?,?,?,NULL)",
        (call_id, "device-visible", "tab-visible", now.timestamp(), now.timestamp()),
    )
    conn.commit(); conn.close()

    calls = []
    def fake_webpush(**kwargs):
        calls.append(kwargs)
        return types.SimpleNamespace(status_code=201)
    monkeypatch.setitem(sys.modules, "pywebpush", types.SimpleNamespace(webpush=fake_webpush))
    monkeypatch.setattr(voip, "_native_voip_transport_configured", lambda: False)
    monkeypatch.setattr(voip, "_push_transport_configured", lambda: True)
    monkeypatch.setattr(voip, "_decrypt_push_secret", lambda _value: "auth-secret")
    monkeypatch.setenv("NESS_VOIP_VAPID_PRIVATE_KEY", "/private/vapid.pem")
    monkeypatch.setenv("NESS_VOIP_VAPID_SUBJECT", "mailto:ops@example.org")
    monkeypatch.setenv("NESS_VOIP_PUSH_REMINDER_MAX", "14")
    monkeypatch.setenv("NESS_VOIP_PUSH_REMINDER_INTERVAL_SECONDS", "3")

    voip._push_dispatch_once()
    assert calls == [], "a visible Voice page must pause due reminders"
    conn = sqlite3.connect(db_path)
    row = conn.execute("SELECT reminder_count FROM voip_push_outbox WHERE event_id=?", (event_id,)).fetchone()
    conn.execute("UPDATE voip_call_foreground_sessions SET stopped_at=? WHERE call_id=?", (time.time(), call_id))
    conn.commit(); conn.close()
    assert row == (0,), "suppression must not consume a reminder sequence"

    voip._push_dispatch_once()
    assert len(calls) == 1
    payload = json.loads(calls[0]["data"])
    assert payload["alert_seq"] == 1
    assert payload["reminder"] is True
