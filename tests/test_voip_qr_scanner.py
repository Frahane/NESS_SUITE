from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "templates/voip.html").read_text(encoding="utf-8")
JS = (ROOT / "static/js/voip.js").read_text(encoding="utf-8")
QR_JS = (ROOT / "static/js/ness-voice-qr.js").read_text(encoding="utf-8")
ANDROID = (ROOT / "native/android/app/src/main/java/network/privateness/nesssuite/MainActivity.java").read_text(encoding="utf-8")
MANIFEST = (ROOT / "native/android/app/src/main/AndroidManifest.xml").read_text(encoding="utf-8")


class VoipQrScannerContracts(unittest.TestCase):
    def test_scan_action_is_a_real_button_with_a_live_camera_dialog(self):
        self.assertIn('id="contact-scan-qr" type="button"', HTML)
        self.assertIn('id="contact-qr-scanner-dialog"', HTML)
        self.assertIn('id="contact-qr-video"', HTML)
        self.assertIn('id="contact-qr-scanner-status"', HTML)
        self.assertIn('id="use-contact-code-instead"', HTML)
        self.assertIn('use-contact-code-instead").addEventListener("click"', JS)
        self.assertIn('id="contact-qr-image" type="file" accept="image/png,image/jpeg,image/webp,image/gif"', HTML)
        self.assertNotIn('id="contact-qr-image" type="file" accept="image/*" capture=', HTML)
        self.assertIn('id="retry-contact-qr-camera"', HTML)
        self.assertIn('"contact-scan-qr").addEventListener("click"', JS)
        self.assertIn('navigator.mediaDevices.getUserMedia', JS)
        self.assertIn('function cameraPolicyAllowsAccess()', JS)
        self.assertIn('Android will ask whether NESS SUITE may use the camera', JS)
        self.assertIn('getUserMedia immediately from the explicit Scan/Retry tap', JS)
        self.assertIn('new window.BarcodeDetector({ formats: ["qr_code"] })', JS)

    def test_camera_stream_is_stopped_on_success_close_background_and_page_teardown(self):
        self.assertIn('function stopContactQrCamera()', JS)
        self.assertIn('track.stop()', JS)
        self.assertIn('addEventListener("close"', JS)
        self.assertIn('addEventListener("pagehide", stopContactQrCamera)', JS)
        self.assertIn('closeContactQrScanner();', JS)
        self.assertIn('document.addEventListener("visibilitychange"', JS)
        self.assertIn('Camera capture is a foreground-only interaction', JS)

    def test_scanner_does_not_auto_navigate_or_save_unreviewed_contacts(self):
        self.assertIn('parser.extractIdentityCode(rawValue, window.location.href)', JS)
        self.assertIn('scheduleContactCodeCheck()', JS)
        self.assertNotIn('window.location.href = rawValue', JS)
        self.assertNotIn('importContactCode(result.identityCode)', JS)
        self.assertIn('Nothing is added until you review the identity', HTML)

    def test_qr_parser_accepts_portable_identity_envelopes_without_opening_external_origins(self):
        self.assertIn('const PREFIX = "NESSVOICE1:"', QR_JS)
        self.assertIn('!/^\\/voip\\/?$/.test(invitation.pathname)', QR_JS)
        self.assertIn('params.getAll("ness_voice_identity")', QR_JS)
        self.assertIn('invitation.search', QR_JS)
        self.assertIn('invitation.username || invitation.password', QR_JS)
        self.assertIn('Invitation URLs are parsed as data envelopes only', QR_JS)
        self.assertNotIn('window.location.href = rawValue', JS)
        self.assertNotIn('fetch(rawValue', JS)

    def test_native_webview_has_exactly_one_permission_dispatcher_with_camera_scoped_to_voice(self):
        self.assertEqual(ANDROID.count('public void onRequestPermissionsResult('), 1)
        self.assertIn('PermissionRequest.RESOURCE_VIDEO_CAPTURE', ANDROID)
        self.assertIn('isTrustedVoicePage(webView.getUrl())', ANDROID)
        self.assertIn('android.permission.CAMERA', MANIFEST)
        self.assertIn('mediaPermissionPromptInFlight = cameraPromptInFlight || microphonePromptInFlight', ANDROID)
        pause_handler = ANDROID[ANDROID.index('protected void onPause()'):ANDROID.index('protected void onResume()')]
        self.assertIn('!mediaPermissionPromptInFlight', pause_handler)
        self.assertIn('webView.onPause()', pause_handler)
        self.assertIn('android.hardware.camera" android:required="false"', MANIFEST)


if __name__ == "__main__":
    unittest.main()
