from pathlib import Path
import re
import unittest
from collections import Counter
from html.parser import HTMLParser

ROOT = Path(__file__).resolve().parents[1]


class _IdCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []

    def handle_starttag(self, tag, attrs):
        self.ids.extend(value for key, value in attrs if key == "id" and value)


class UiAuditFixes(unittest.TestCase):
    def test_public_voice_page_does_not_show_internal_pqc_warning(self):
        html = (ROOT / "templates/voip.html").read_text(encoding="utf-8")
        self.assertNotIn("Current build uses classical P-256", html)
        self.assertNotIn("Do not describe this release as quantum-resistant", html)

    def test_home_has_one_home_mark_and_theme_toggle_is_fixed_top_right(self):
        html = (ROOT / "templates/suite.html").read_text(encoding="utf-8")
        self.assertIn('<h1 class="suite-home-title">', html)
        title = re.search(r'<h1 class="suite-home-title">(.*?)</h1>', html, re.S)
        self.assertIsNotNone(title)
        self.assertEqual(title.group(1).strip(), "Home")
        self.assertIn('<span class="suite-home-brand-mark" aria-hidden="true">', html)
        self.assertIn('<span class="suite-network-mark" aria-hidden="true">', html)
        self.assertIn("/static/css/suite-home.css?v=9", html)
        home_css = (ROOT / "static/css/suite-home.css").read_text(encoding="utf-8")
        theme_rule = home_css[home_css.index("#theme-toggle.suite-theme-toggle {"):home_css.index("}", home_css.index("#theme-toggle.suite-theme-toggle {"))]
        self.assertIn("position: fixed", theme_rule)
        self.assertIn("right:14px", theme_rule)

    def test_drawer_theme_toggle_is_directly_bound_despite_propagation_guard(self):
        js = (ROOT / "static/js/suite-nav.js").read_text(encoding="utf-8")
        self.assertIn('drawer.querySelector("[data-ness-theme-toggle]")', js)
        self.assertIn('drawerThemeButton.addEventListener("click"', js)
        self.assertIn('window.NessTheme.toggle()', js)

    def test_nav_icons_use_centered_square_tiles(self):
        css = (ROOT / "static/css/suite-nav.css").read_text(encoding="utf-8")
        tile = css[css.index(".suite-icon-tile {"):css.index("}", css.index(".suite-icon-tile {"))]
        icon = css[css.index(".suite-nav-icon {"):css.index("}", css.index(".suite-nav-icon {"))]
        for marker in ("width: 36px", "height: 36px", "display: grid", "place-items: center", "border-radius: 11px"):
            self.assertIn(marker, tile)
        self.assertIn("width: 20px", icon)
        self.assertIn("height: 20px", icon)
        self.assertIn("padding: 0", icon)

    def test_device_controls_are_styled_before_opening_settings(self):
        css = (ROOT / "static/css/ness-suite-runtime.css").read_text(encoding="utf-8")
        runtime = (ROOT / "static/js/ness-suite-runtime.js").read_text(encoding="utf-8")
        self.assertIn(".suite-drawer .ness-suite-tools", css)
        self.assertIn(".suite-drawer .ness-suite-tools button", css)
        self.assertIn(".ness-suite-dialog", css)
        self.assertNotIn("createElement('style')", runtime)
        self.assertNotIn("function injectStyles()", runtime)
        self.assertIn("/static/css/ness-suite-runtime.css?v=3", (ROOT / "templates/voip.html").read_text(encoding="utf-8"))

    def test_notification_actions_are_mutually_exclusive_and_update_only_when_dirty(self):
        runtime = (ROOT / "static/js/ness-suite-runtime.js").read_text(encoding="utf-8")
        self.assertIn('id="ness-suite-push-enable" disabled>Enable selected alerts', runtime)
        self.assertIn('id="ness-suite-push-update" hidden>', runtime)
        self.assertIn('id="ness-suite-push-disable" hidden>', runtime)
        self.assertIn("enable.hidden = pushState.active", runtime)
        self.assertIn("disable.hidden = !pushState.active", runtime)
        self.assertIn("update.hidden = !pushState.active", runtime)
        self.assertIn("data.endpoint_registered === true && current.length > 0", runtime)

    def test_call_ui_has_mic_speaker_and_playback_level_controls(self):
        html = (ROOT / "templates/voip.html").read_text(encoding="utf-8")
        js = (ROOT / "static/js/voip.js").read_text(encoding="utf-8")
        css = (ROOT / "static/css/voip.css").read_text(encoding="utf-8")
        self.assertIn('id="mute-call"', html)
        self.assertIn('id="speaker-toggle"', html)
        self.assertIn('id="call-playback-volume" type="range"', html)
        self.assertIn('$("remote-audio").volume = value / 100', js)
        self.assertIn('audio.muted = !audio.muted', js)
        self.assertIn(".call-playback-volume", css)
        self.assertNotIn('id="speaker-help"', html)

    def test_call_history_is_independently_scrollable_and_has_identity_scoped_delete(self):
        html = (ROOT / "templates/voip.html").read_text(encoding="utf-8")
        js = (ROOT / "static/js/voip.js").read_text(encoding="utf-8")
        css = (ROOT / "static/css/voip.css").read_text(encoding="utf-8")
        backend = (ROOT / "voip.py").read_text(encoding="utf-8")
        self.assertIn('id="call-history-delete-dialog"', html)
        self.assertIn('id="confirm-history-delete"', html)
        self.assertIn('data-delete-call-id', js)
        self.assertIn('/api/voip/history/${encodeURIComponent(callId)}/delete', js)
        self.assertIn('overscroll-behavior-y: contain', css)
        self.assertIn('overflow-y: auto', css)
        self.assertIn('voip_call_history_hidden', backend)
        self.assertIn('AND NOT EXISTS (SELECT 1 FROM voip_call_history_hidden', backend)
        self.assertIn('call["state"] in ("ringing", "accepted")', backend)
        self.assertIn('function callHistoryOutcome(call)', js)
        self.assertIn('if (call.connected_at) return reason === "user_cancelled" ? "Ended" : "Completed";', js)
        self.assertIn('return reason === "user_cancelled" ? "Cancelled" : "Ended before connection";', js)

    def test_pending_cancel_uses_cancel_endpoint_not_generic_end(self):
        js = (ROOT / "static/js/voip.js").read_text(encoding="utf-8")
        self.assertIn('async function cancelPendingCall()', js)
        self.assertIn('/api/voip/calls/${encodeURIComponent(call.id)}/cancel', js)
        self.assertIn('$("call-cancel-pending").addEventListener("click", cancelPendingCall)', js)
        self.assertIn('timeoutMs: 6500', js)
        self.assertIn('callCancelInFlight.delete(String(call.id));', js)
        self.assertIn('statusPollInFlightCallId === callId', js)
        self.assertIn('newerCancelIsActive', js)
        self.assertIn('button.removeAttribute("aria-busy")', js)
        self.assertIn('cancelButton.disabled = false;', js)

    def test_template_ids_are_unique_and_wormhole_access_labels_both_update(self):
        for template in (ROOT / "templates").glob("*.html"):
            parser = _IdCollector()
            parser.feed(template.read_text(encoding="utf-8"))
            duplicates = [value for value, count in Counter(parser.ids).items() if count > 1]
            self.assertEqual(duplicates, [], template.name)
        for name in ("wormhole_dpo.html", "wormhole_offline.html"):
            html = (ROOT / "templates" / name).read_text(encoding="utf-8")
            self.assertIn('id="wh-access-status-label"', html)
            self.assertIn('id="wh-access-label"', html)
        js = (ROOT / "static/js/wormhole-pay.js").read_text(encoding="utf-8")
        self.assertIn('querySelectorAll("#wh-access-status-label, #wh-access-label")', js)

    def test_all_templates_reference_current_shared_assets(self):
        for template in (ROOT / "templates").glob("*.html"):
            text = template.read_text(encoding="utf-8")
            self.assertIn("/static/css/suite-nav.css?v=8", text, template.name)
            self.assertIn("/static/css/ness-suite-runtime.css?v=3", text, template.name)
            self.assertIn("/static/js/suite-nav.js?v=9", text, template.name)
            self.assertIn("/static/js/ness-suite-runtime.js?v=22", text, template.name)
        voip = (ROOT / "templates/voip.html").read_text(encoding="utf-8")
        self.assertIn("/static/css/voip.css?v=32", voip)
        self.assertIn("/static/js/voip.js?v=61", voip)
        for name in ("wormhole.html", "wormhole_dpo.html", "wormhole_offline.html"):
            html = (ROOT / "templates" / name).read_text(encoding="utf-8")
            self.assertIn("/static/js/wormhole-pay.js?v=2", html, name)


if __name__ == "__main__":
    unittest.main()
