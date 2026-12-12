from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "templates/voip.html").read_text(encoding="utf-8")
JS = (ROOT / "static/js/voip.js").read_text(encoding="utf-8")
CSS = (ROOT / "static/css/voip.css").read_text(encoding="utf-8")
CONFERENCE_JS = (ROOT / "static/js/voip-conferences.js").read_text(encoding="utf-8")


class VoipQrTabsPaginationContracts(unittest.TestCase):
    def test_five_views_are_real_accessible_tabs_and_groups_has_its_own_workspace(self):
        for view in ("voice", "contacts", "groups", "history", "settings"):
            self.assertIn(f'data-voice-tab="{view}"', HTML)
            self.assertIn(f'data-voice-view="{view}"', HTML)
            self.assertIn(f'aria-controls="voice-view-{view}"', HTML)
        self.assertIn('role="tablist"', HTML)
        self.assertIn('role="tabpanel"', HTML)
        group_view = HTML.index('id="voice-view-groups"')
        settings_view = HTML.index('id="voice-view-settings"')
        conference_panel = HTML.index('id="conference-governance-panel"')
        self.assertLess(group_view, conference_panel)
        self.assertLess(conference_panel, settings_view)
        self.assertIn("Group calls &amp; conferences", HTML)
        self.assertIn('id="conference-subscription-title">Group plan · 30 days', HTML)
        self.assertIn("const allowed = [\"voice\", \"contacts\", \"history\", \"groups\", \"settings\"]", JS)
        self.assertIn("function setVoiceView(viewName, options)", JS)
        self.assertIn('event.key === "ArrowRight"', JS)

    def test_groups_workspace_exposes_owner_subscription_and_never_offers_checkout_before_media_ready(self):
        self.assertIn('id="conference-subscription-panel"', HTML)
        self.assertIn('id="conference-subscription-title">Group plan · 30 days', HTML)
        self.assertIn('id="conference-availability-note"', HTML)
        self.assertIn('id="conference-create-grid" hidden', HTML)
        self.assertIn('id="conference-join-grid" hidden', HTML)
        self.assertIn('Only the room owner pays for the plan. Guests and moderators join free.', CONFERENCE_JS)
        self.assertIn('salesAvailable && hasDynamicNch && mediaReady', CONFERENCE_JS)
        self.assertIn('join.disabled = !controlPlaneReady', CONFERENCE_JS)
        self.assertIn('create.disabled = !controlPlaneReady', CONFERENCE_JS)
        self.assertIn('You can create rooms, invite people, manage admission and moderate participants now.', CONFERENCE_JS)
        self.assertIn('mediaConnect.disabled = archive || conf.media_available !== true', CONFERENCE_JS)
        self.assertIn('Your group room space is temporarily unavailable. Your private NESS Voice calls remain available.', CONFERENCE_JS)
        self.assertIn('waitForIdentityReady', CONFERENCE_JS)
        self.assertIn('This amount is fixed for this payment request and will not change.', CONFERENCE_JS)
        self.assertNotIn('media_release_reason', CONFERENCE_JS)
        self.assertNotIn('head_block_number', CONFERENCE_JS)
        self.assertNotIn('XBTSX.USDT', CONFERENCE_JS)
        self.assertIn('grid-template-columns: repeat(5, minmax(0, 1fr))', CSS)

    def test_group_identity_event_is_emitted_only_after_tab_session_is_ready(self):
        bootstrap = JS[JS.index('async function bootstrap()'):]
        identity_init = bootstrap.index('await initializeIdentity();')
        tab_session = bootstrap.index('ensureTabInstanceId();', identity_init)
        ready_event = bootstrap.index('window.dispatchEvent(new Event("ness-voice-identity-ready"));', identity_init)
        cross_tab_start = bootstrap.index('startCrossTabSync();', identity_init)
        self.assertLess(identity_init, tab_session)
        self.assertLess(tab_session, ready_event)
        self.assertLess(ready_event, cross_tab_start)
        self.assertIn('ready: () => Boolean(identity && deviceId && tabInstanceId)', JS)

    def test_group_workspace_hides_internal_infrastructure_details_from_end_users(self):
        start = HTML.index('id="voice-view-groups"')
        end = HTML.index('id="voice-view-settings"', start)
        workspace = HTML[start:end]
        for internal_term in ("server-side release checks", "self-hosted SFU", "participant-token revocation", "LiveKit SFU", "TURN alone", "server image", "SDK digest"):
            self.assertNotIn(internal_term, workspace)
        self.assertIn('Your microphone is off when you join.', workspace)

    def test_identity_share_uses_local_qr_and_no_os_share_sheet(self):
        self.assertIn('id="identity-share-dialog"', HTML)
        self.assertIn('id="identity-qr-code"', HTML)
        self.assertIn('/static/vendor/qrcode-1.5.3.min.js', HTML)
        self.assertIn('integrity="sha384-', HTML)
        self.assertIn('id="copy-identity-invite"', HTML)
        self.assertIn('id="download-identity-qr"', HTML)
        self.assertIn('function buildIdentityInviteUrl()', JS)
        self.assertIn('errorCorrectionLevel: "Q"', JS)
        self.assertIn('renderIdentityQr(buildPublicIdentityCode())', JS)
        self.assertIn('portable public identity code', JS)
        self.assertNotIn('loadIdentityQrLogo', JS)
        self.assertNotIn('visibleIdentityLogoBounds', JS)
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

    def test_identity_qr_has_small_branded_centre_with_q_correction(self):
        render = JS[JS.index('async function renderIdentityQr'):JS.index('async function copyIdentityInvite')]
        self.assertIn('const code = String(identityCode || "").trim()', JS)
        self.assertIn('await window.QRCode.toCanvas(canvas, code', JS)
        self.assertIn('errorCorrectionLevel: "Q"', render)
        self.assertIn('ness-suite-mark-96.png', render)
        self.assertIn('const plate = 40;', render)
        self.assertIn('ctx.drawImage(mark', render)
        self.assertNotIn('api.qrserver.com', JS)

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
