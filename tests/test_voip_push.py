import json
import sqlite3
import tempfile
import unittest
import os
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
            self.assertTrue({"voip_push_subscriptions", "voip_push_outbox", "voip_push_attempts"}.issubset(tables))
            cols = {r[1] for r in db.execute("PRAGMA table_info(voip_push_outbox)")}
            self.assertTrue({"event_id", "call_id", "recipient_id", "expires_at", "state", "attempts", "next_attempt_at"}.issubset(cols))
            db.close()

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
        call_insert = create_call_route.index("INSERT INTO voip_calls(call_id,caller_id,callee_id,state,created_at,ringing_until,request_key,caller_device_id,caller_tab_id)")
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

    def test_incoming_call_push_requests_platform_default_sound_and_vibration(self):
        sw = (ROOT / "static/service-worker.js").read_text()
        incoming = sw[sw.index("if (data.type === 'incoming_call')"):sw.index("if (data.type !== 'suite_event'")]
        self.assertIn("silent: false", incoming)
        self.assertIn("vibrate: [450, 160, 450, 900, 450, 160, 450]", incoming)
        self.assertIn("requireInteraction: true", incoming)
        self.assertIn("renotify: false", incoming)

    def test_voice_ringtone_requires_user_gesture_after_profile_reload(self):
        js = (ROOT / "static/js/voip.js").read_text()
        setup = js[js.index("function setupCallAudioControls()"):js.index("async function startIncomingRingtone")]
        self.assertIn('document.addEventListener("pointerdown"', setup)
        self.assertIn("resumeCallRingtoneContext().catch(() => {})", setup)
        self.assertNotIn("!callRingtoneContext", setup)
        self.assertIn('context.state !== "running"', js[js.index("async function startIncomingRingtone"):js.index("async function stopIncomingRingtone")])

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
