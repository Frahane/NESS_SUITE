from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "templates/voip.html").read_text(encoding="utf-8")
JS = (ROOT / "static/js/voip.js").read_text(encoding="utf-8")
CSS = (ROOT / "static/css/voip.css").read_text(encoding="utf-8")


class VoipQrTabsPaginationContracts(unittest.TestCase):
    def test_four_views_are_real_accessible_tabs(self):
        for view in ("voice", "contacts", "history", "settings"):
            self.assertIn(f'data-voice-tab="{view}"', HTML)
            self.assertIn(f'data-voice-view="{view}"', HTML)
            self.assertIn(f'aria-controls="voice-view-{view}"', HTML)
        self.assertIn('role="tablist"', HTML)
        self.assertIn('role="tabpanel"', HTML)
        self.assertIn("function setVoiceView(viewName, options)", JS)
        self.assertIn('event.key === "ArrowRight"', JS)

    def test_identity_share_uses_local_qr_and_no_os_share_sheet(self):
        self.assertIn('id="identity-share-dialog"', HTML)
        self.assertIn('id="identity-qr-code"', HTML)
        self.assertIn('/static/vendor/qrcode-1.5.3.min.js', HTML)
        self.assertIn('integrity="sha384-', HTML)
        self.assertIn('id="copy-identity-invite"', HTML)
        self.assertIn('id="download-identity-qr"', HTML)
        self.assertIn('function buildIdentityInviteUrl()', JS)
        self.assertIn('errorCorrectionLevel: "H"', JS)
        self.assertIn('The NESS logo could not be loaded. The branded QR was not published', JS)
        self.assertIn('context.clearRect(0, 0, canvas.width, canvas.height)', JS)
        self.assertIn('let identityQrReady = false;', JS)
        self.assertIn('if (!identityQrReady || !canvas || !canvas.width)', JS)
        self.assertIn('$("download-identity-qr").disabled = !identityQrReady;', JS)
        self.assertNotIn('navigator.share(', JS)
        self.assertNotIn('api.qrserver.com', JS)

    def test_identity_invite_is_carried_in_fragment_not_query(self):
        self.assertIn('ness_voice_identity', JS)
        self.assertIn('url.hash = new URLSearchParams', JS)
        self.assertIn('history.replaceState(history.state', JS)
        self.assertIn('await validateContactCode();', JS)
        self.assertNotIn('window.location.search.*ness_voice_identity', JS)

    def test_message_transport_is_explicit_and_no_sms_claim_is_made(self):
        self.assertIn('NESS Voice does not send SMS or chat messages.', HTML)
        self.assertIn('copy the invitation link and send it yourself in the messaging app you choose', HTML)
        self.assertIn('compares the full fingerprint through a separate trusted channel', HTML)

    def test_contacts_use_bounded_pages_not_nested_scroll(self):
        self.assertIn('const CONTACTS_PAGE_SIZE = 12;', JS)
        self.assertIn('contactsPageStatus', JS) if 'contactsPageStatus' in JS else self.assertIn('contacts-page-status', JS)
        self.assertIn('pageIds = visibleIds.slice', JS)
        self.assertNotIn('const scrollable = visibleIds.length > 2;', JS)
        self.assertIn('id="contacts-page-prev"', HTML)
        self.assertIn('id="contacts-page-next"', HTML)
        self.assertIn('.contacts-list.is-scrollable { max-height: none; overflow: visible;', CSS)


    def test_contacts_are_immediately_understandable_without_opening_a_disclosure(self):
        self.assertIn('aria-labelledby="contacts-heading"', HTML)
        self.assertIn('id="contacts-heading">Your contacts</h3>', HTML)
        self.assertIn('id="contacts-add-contact"', HTML)
        self.assertIn('id="contacts-share-identity"', HTML)
        self.assertIn('id="contact-add-heading">Add a contact</h4>', HTML)
        self.assertIn('Their public identity code', HTML)
        self.assertIn('id="saved-contacts-heading">Contact list</h4>', HTML)
        self.assertIn('confirmed full fingerprint can be called', HTML)
        self.assertNotIn('id="contacts-disclosure"', HTML)
        self.assertIn('function focusContactCode()', JS)
        self.assertIn('$("contacts-add-contact").addEventListener("click", focusContactCode)', JS)
        self.assertIn('contactsToolbar.hidden = ids.length === 0', JS)
        self.assertIn("Use Add a contact above", JS)
        self.assertIn('Add someone by scanning their NESS QR invitation', HTML)
        self.assertIn('id="saved-contacts-heading">Contact list</h4>', HTML)
        self.assertIn('id="contacts-list" role="list" aria-label="Your contact list"', HTML)
        self.assertIn('contacts-add-methods', HTML)
        self.assertIn('Scan their QR', HTML)
        self.assertIn('id="contact-scan-qr" type="button"', HTML)
        self.assertIn('id="contact-qr-scanner-dialog"', HTML)
        self.assertIn('Enter their identity code', HTML)
        self.assertIn('Only identities with a confirmed full fingerprint can be called.', HTML)

    def test_qr_brand_mark_is_cropped_to_visible_alpha_and_preserves_intrinsic_ratio(self):
        self.assertIn('function visibleIdentityLogoBounds(logo)', JS)
        self.assertIn('logo.naturalWidth || logo.width', JS)
        self.assertIn('logo.naturalHeight || logo.height', JS)
        self.assertIn('const scale = logoMaxSize / Math.max(bounds.sw, bounds.sh)', JS)
        self.assertIn('bounds.sx, bounds.sy, bounds.sw, bounds.sh', JS)
        self.assertIn('x + paddingX, y + paddingY, logoWidth, logoHeight', JS)
        self.assertNotIn('drawImage(logo, x, y, logoSize, logoSize)', JS)
        self.assertIn('context.quadraticCurveTo', JS)
        self.assertIn('errorCorrectionLevel: "H"', JS)
        self.assertIn('ness-mark.png?v=2', JS)

    def test_contact_book_and_share_dialog_are_visually_scannable_on_mobile(self):
        self.assertIn('class="contacts-add-methods"', HTML)
        self.assertIn('class="identity-share-body"', HTML)
        self.assertIn('Copy invitation link', HTML)
        self.assertIn('NESS Voice does not send SMS or chat messages.', HTML)
        self.assertIn('.identity-share-dialog[open] {', CSS)
        self.assertIn('flex-direction: column', CSS)
        self.assertIn('.identity-share-body {', CSS)
        self.assertIn('overflow: auto', CSS)
        self.assertIn('.identity-share-actions {', CSS)

    def test_launch_branding_is_logo_only_on_native_shells_and_pwa_name_is_concise(self):
        import json
        import xml.etree.ElementTree as ET

        manifest = json.loads((ROOT / 'static/manifest.webmanifest').read_text(encoding='utf-8'))
        self.assertEqual(manifest['name'], 'NESS SUITE')
        self.assertEqual(manifest['short_name'], 'NESS SUITE')

        android_styles = ET.parse(ROOT / 'native/android/app/src/main/res/values/styles.xml').getroot()
        style_item = next(item for item in android_styles.iter('item') if item.attrib.get('name') == 'android:windowBackground')
        self.assertEqual(style_item.text, '@drawable/ness_launch_screen')
        android_launch = ET.parse(ROOT / 'native/android/app/src/main/res/drawable/ness_launch_screen.xml').getroot()
        self.assertTrue(any(node.tag.endswith('bitmap') and node.attrib.get('{http://schemas.android.com/apk/res/android}src') == '@drawable/ness_launch_mark' for node in android_launch.iter()))

        storyboard = (ROOT / 'native/ios/NESS_SUITE/Base.lproj/LaunchScreen.storyboard').read_text(encoding='utf-8')
        self.assertIn('image="NESSLaunchMark"', storyboard)
        self.assertNotIn('<label', storyboard)
        self.assertNotIn('NESS SUITE</label>', storyboard)
        asset = json.loads((ROOT / 'native/ios/NESS_SUITE/Assets.xcassets/NESSLaunchMark.imageset/Contents.json').read_text(encoding='utf-8'))
        self.assertEqual(asset['images'][0]['filename'], 'ness-launch-mark.png')
        self.assertTrue((ROOT / 'native/android/app/src/main/res/drawable-nodpi/ness_launch_mark.png').is_file())

    def test_call_history_uses_cursor_pagination(self):
        self.assertIn('const HISTORY_PAGE_SIZE = 12;', JS)
        self.assertIn('before_id: beforeId', JS)
        self.assertIn('function loadOlderCallHistory()', JS)
        self.assertIn('function loadNewerCallHistory()', JS)
        self.assertIn('id="history-page-older"', HTML)
        self.assertIn('id="history-page-newer"', HTML)

    def test_existing_native_media_gate_remains_disabled(self):
        platform_bridge = (ROOT / 'static/js/ness-platform-bridge.js').read_text(encoding='utf-8')
        android_host = (ROOT / 'native/android/app/src/main/java/network/privateness/nesssuite/MainActivity.java').read_text(encoding='utf-8')
        self.assertIn('nativeWebRTCMedia: false', platform_bridge)
        self.assertIn('capabilities.put("nativeWebRTCMedia", false)', android_host)
        voip_server = (ROOT / 'voip.py').read_text(encoding='utf-8')
        self.assertIn('if engine == "native":', voip_server)
        self.assertIn('Native WebRTC media ownership is not release-qualified', voip_server)
        self.assertIn('return jsonify({"success": False, "error": "Native WebRTC media ownership is not release-qualified"}), 403', voip_server)


if __name__ == "__main__":
    unittest.main()
