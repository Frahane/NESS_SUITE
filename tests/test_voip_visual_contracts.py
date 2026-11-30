from html.parser import HTMLParser
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
HTML_PATH = ROOT / "templates" / "voip.html"
JS_PATH = ROOT / "static" / "js" / "voip.js"
CSS_PATH = ROOT / "static" / "css" / "voip.css"


class SvgInventoryParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.symbols = set()
        self.references = set()
        self.ids = set()
        self.button_labels = {}
        self._button = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id"):
            self.ids.add(attrs["id"])
        if tag == "symbol" and attrs.get("id"):
            self.symbols.add(attrs["id"])
        if tag == "use":
            href = attrs.get("href") or attrs.get("xlink:href") or ""
            if href.startswith("#"):
                self.references.add(href[1:])
        if tag == "button":
            self._button = attrs

    def handle_endtag(self, tag):
        if tag == "button":
            self._button = None


class VoiceVisualContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = HTML_PATH.read_text(encoding="utf-8")
        cls.js = JS_PATH.read_text(encoding="utf-8")
        cls.css = CSS_PATH.read_text(encoding="utf-8")
        cls.parser = SvgInventoryParser()
        cls.parser.feed(cls.html)

    def test_call_direction_svg_symbols_are_embedded_and_referenced(self):
        for symbol in ("voice-icon-call-incoming", "voice-icon-call-outgoing", "voice-icon-phone-end", "voice-icon-mic", "voice-icon-mic-off", "voice-icon-volume", "voice-icon-volume-muted", "voice-icon-lock", "voice-icon-ban", "voice-icon-phone"):
            with self.subTest(symbol=symbol):
                self.assertIn(symbol, self.parser.symbols)
        self.assertTrue(self.parser.references.issubset(self.parser.symbols))

    def test_call_direction_is_derived_from_actual_call_role(self):
        self.assertIn('currentCall && currentCall.role === "callee" ? "incoming" : "outgoing"', self.js)
        self.assertIn('panel.dataset.direction = direction;', self.js)
        self.assertIn('setVoiceIcon("call-direction-icon", isIncoming ? "call-incoming" : "call-outgoing")', self.js)

    def test_incoming_cards_are_created_with_dom_apis_and_have_safe_identity_text(self):
        self.assertIn('row.className = `incoming-card ${known ? "is-trusted" : "is-untrusted"}`;', self.js)
        self.assertIn('setIconLabel(decline, "phone-end", "Decline")', self.js)
        self.assertIn('setIconLabel(accept, "phone", "Accept")', self.js)
        self.assertIn('fp.textContent = known ? `Identity · ${shortVoiceId(call.caller_id)}` : shortVoiceId(call.caller_id);', self.js)
        self.assertNotIn('row.innerHTML', self.js)

    def test_active_call_and_controls_are_accessible(self):
        for marker in ('id="call-direction-pill"', 'id="call-direction-icon"', 'id="call-direction-label"', 'id="active-call-eyebrow"'):
            self.assertIn(marker, self.html)
        for marker in ('id="mute-call" type="button" aria-pressed="false" aria-label="Mute microphone"', 'id="end-call" type="button" aria-label="End call"', 'id="speaker-toggle" type="button" aria-pressed="false" aria-label="Mute call audio"', 'id="call-playback-volume" type="range"'):
            self.assertIn(marker, self.html)
        self.assertIn('setVoiceIcon("mute-icon-use", audioMuted ? "mic-off" : "mic")', self.js)
        self.assertIn('$("remote-audio").volume = value / 100', self.js)
        self.assertIn('setVoiceIcon("speaker-icon-use", muted ? "volume-muted" : "volume")', self.js)

    def test_call_direction_styles_support_both_themes_and_mobile(self):
        for marker in ('.call-direction-incoming', '.call-direction-outgoing', '.incoming-card.is-trusted', '.incoming-card.is-untrusted', '.active-call-panel[data-direction="incoming"]', '.active-call-panel[data-direction="outgoing"]'):
            self.assertIn(marker, self.css)
        self.assertIn('@media (max-width: 680px)', self.css)
        self.assertIn('@media (max-width: 430px)', self.css)
        self.assertIn(':root[data-theme="light"]', self.css)

    def test_inline_svg_sprite_has_no_external_icon_dependency(self):
        self.assertIn('class="voice-icon-library"', self.html)
        self.assertNotRegex(self.html, r'<use[^>]+href=["\']https?://')
        self.assertNotIn("fontawesome", self.html.lower())
        self.assertNotIn("lucide", self.html.lower())


if __name__ == "__main__":
    unittest.main()


def test_continuity_client_uses_tab_leadership_recovery_and_bounded_ice_retries():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    js = (root / "static/js/voip.js").read_text()
    assert "navigator.locks.request" in js
    assert "ness_voice_tab_leader_v1:" in js
    assert "reconcileAfterRestore()" in js
    assert "other_device_calls" in js and "other_tab_calls" in js
    assert "watchForeignCall()" in js
    assert "const delays = [800, 1800, 3200]" in js
    assert "iceRestartStartedAt >= 20000" in js
    assert "request_key: requestKey" in js
    assert "clearPendingCallRequestKey();" in js
    assert "The previous call request is already closed. Start a new call attempt." in js
    assert "This call is already active on another NESS Voice session." in js
    assert "callAcceptanceInFlight" in js


def test_continuity_server_enforces_global_active_call_and_append_only_transitions():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    source = (root / "voip.py").read_text()
    assert "voip_one_active_call_insert" in source
    assert "voip_one_active_call_update" in source
    assert "idx_voip_call_request_key" in source
    assert "voip_presence_devices" in source
    assert "voip_call_events_no_update" in source
    assert "client_context_restarted" in source
    assert "_require_call_device" in source
    assert "A valid idempotency key is required for every call attempt." in source


def test_call_manager_is_a_real_modal_and_controls_incoming_and_outgoing_states():
    html = HTML_PATH.read_text(encoding="utf-8")
    js = JS_PATH.read_text(encoding="utf-8")
    assert 'id="call-modal-backdrop" hidden aria-hidden="true"' in html
    assert 'id="active-call-panel" hidden role="dialog" aria-modal="true"' in html
    assert 'id="incoming-call-actions" hidden' in html
    assert 'id="accept-incoming-modal" type="button" disabled' in html
    assert 'id="decline-incoming-modal" type="button"' in html
    assert 'id="block-incoming-modal" type="button"' in html
    assert 'id="call-pending-actions" hidden' in html
    assert 'id="call-live-controls" hidden' in html
    assert 'function openIncomingInviteUI(call)' in js
    assert 'openIncomingInviteUI(incomingCalls[0])' in js
    assert 'function showCallModal(focusTarget)' in js
    assert 'function hideCallModal(restoreFocus)' in js
    assert 'const preferredVisible = preferred && preferred.isConnected && !preferred.disabled' in js
    assert 'document.body.classList.add("voice-call-modal-open")' in js
    assert 'acceptIncoming(pendingIncomingCall.callId, pendingIncomingCall.callerId)' in js
    assert 'await setBlocked(callerId, true)' in js
    assert '$("call-live-controls").hidden = false' in js


def test_free_mode_has_no_internal_monetization_explanation_in_user_copy():
    html = HTML_PATH.read_text(encoding="utf-8")
    js = JS_PATH.read_text(encoding="utf-8")
    assert 'justified paid model' not in js.lower()
    assert 'until the operator enables' not in js.lower()
    assert 'The prepaid NCH wallet remains disabled' not in js
    assert 'Private voice calls are available from this device.' in js
    assert 'Pay only for connected call time with NCH' not in html
    def test_call_modal_uses_an_opaque_high_contrast_surface(self):
        self.assertIn("background: var(--panel, #101b23);", self.css)
        self.assertIn("-webkit-backdrop-filter: none;", self.css)
        self.assertIn("backdrop-filter: none;", self.css)
        self.assertIn('id="call-live-state" role="status" aria-live="polite"', self.html)
        self.assertIn('id="call-state-text" role="status" aria-live="polite"', self.html)

    def test_call_activity_animations_have_explicit_state_and_reduced_motion_paths(self):
        for phase in ("calling", "ringing", "incoming-ringing", "connecting", "connected", "reconnecting"):
            self.assertIn(f'data-call-phase="{phase}"', self.css)
        self.assertIn("@keyframes ness-call-ripple", self.css)
        self.assertIn("@keyframes ness-call-connect-breathe", self.css)
        self.assertIn("@keyframes ness-call-status-pulse", self.css)
        self.assertIn("@media(prefers-reduced-motion:reduce)", self.css)

    def test_ringing_status_requires_authenticated_recipient_presentation(self):
        self.assertIn("async function acknowledgeIncomingPresentation(callId)", self.js)
        self.assertIn("/alert-presented", self.js)
        self.assertIn('call.state === "ringing" && call.recipient_alerted', self.js)
        self.assertIn('setCallPresentationPhase("ringing", "RINGING · PWA"', self.js)

