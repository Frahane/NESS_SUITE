from html.parser import HTMLParser
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
HTML_PATH = ROOT / "templates" / "voip.html"
JS_PATH = ROOT / "static" / "js" / "voip.js"
PARSER_PATH = ROOT / "static" / "js" / "voice-identity.js"
CSS_PATH = ROOT / "static" / "css" / "voip.css"


class IconParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.symbols = set()
        self.references = set()
        self.ids = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id"):
            self.ids.append(attrs["id"])
        if tag == "symbol" and attrs.get("id"):
            self.symbols.add(attrs["id"])
        if tag == "use":
            href = attrs.get("href") or attrs.get("xlink:href") or ""
            if href.startswith("#"):
                self.references.add(href[1:])


class VoiceIdentityUiContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = HTML_PATH.read_text(encoding="utf-8")
        cls.js = JS_PATH.read_text(encoding="utf-8")
        cls.parser_js = PARSER_PATH.read_text(encoding="utf-8")
        cls.css = CSS_PATH.read_text(encoding="utf-8")
        cls.icons = IconParser()
        cls.icons.feed(cls.html)

    def test_identity_brand_and_contact_visuals_use_role_specific_svg_icons(self):
        required = {
            "voice-icon-voice-brand", "voice-icon-identity", "voice-icon-contact",
            "voice-icon-blocked-contact", "voice-icon-contact-card",
        }
        self.assertTrue(required.issubset(self.icons.symbols))
        self.assertTrue(self.icons.references.issubset(self.icons.symbols))

    def test_no_letter_placeholder_or_preview_identity_remains(self):
        self.assertNotIn('class="identity-avatar">N</div>', self.html)
        self.assertNotIn('id="call-avatar">N</div>', self.html)
        self.assertNotIn('id="preview-my-contact"', self.html)
        self.assertNotIn('id="self-contact-preview"', self.html)
        self.assertNotIn("showOwnContactPreview", self.js)

    def test_identity_parser_loads_before_voip_application(self):
        parser_src = self.html.index('/static/js/voice-identity.js?v=4')
        app_src = self.html.index('/static/js/voip.js?v=')
        self.assertLess(parser_src, app_src)

    def test_primary_share_actions_use_complete_public_code(self):
        self.assertIn('id="share-identity"', self.html)
        self.assertIn('id="copy-identity-code"', self.html)
        self.assertIn('id="toggle-identity-code"', self.html)
        self.assertIn("buildPublicIdentityCode()", self.js)
        self.assertIn("await copyText(code)", self.js)
        self.assertIn("navigator.clipboard.writeText(text)", self.js)
        self.assertNotIn('navigator.share(', self.js)
        self.assertIn('function buildIdentityInviteUrl()', self.js)
        self.assertIn('errorCorrectionLevel: "Q"', self.js)
        self.assertIn('width: 480', self.js)
        qr_render = self.js[self.js.find("async function renderIdentityQr"):self.js.find("async function copyIdentityInvite")]
        self.assertIn('ness-suite-mark-96.png', qr_render)
        self.assertIn('const plate = 40;', qr_render)
        self.assertIn('ctx.drawImage(mark', qr_render)
        self.assertNotIn("logo:", qr_render)
        self.assertIn('id="identity-share-dialog"', self.html)
        self.assertIn('document.execCommand("copy")', self.js)
        self.assertNotIn("Short Voice ID copied", self.js)

    def test_profile_identity_is_explained_without_phone_signup_or_demo_language(self):
        self.assertIn("Private browsing uses separate temporary storage", self.html)
        self.assertIn("Each browser profile has its own identity", self.html)
        self.assertIn("NO ACCOUNT OR SIGN-UP", self.html)
        self.assertNotIn("WITHOUT THE ACCOUNT", self.html)
        self.assertNotIn("YOU · PREVIEW", self.html)
        visible = self.html.lower()
        self.assertNotIn('type="tel"', visible)
        self.assertNotIn('type="email"', visible)
        self.assertNotIn('name="phone"', visible)

    def test_short_ids_are_never_accepted_as_contact_credentials(self):
        self.assertIn("incomplete-code", self.parser_js)
        self.assertIn("Copy identity code", self.parser_js)
        self.assertIn("WALLET_ID_PATTERN", self.js)
        self.assertIn("This is your own active identity", self.js)
        self.assertIn('label: "Copy my complete identity code"', self.js)

    def test_parser_rejects_private_material_and_checks_public_p256_shape(self):
        self.assertIn("MAX_INPUT_CHARS", self.parser_js)
        self.assertIn("MAX_PAYLOAD_BYTES", self.parser_js)
        self.assertIn('publicJwk.crv !== "P-256"', self.parser_js)
        self.assertIn('Object.prototype.hasOwnProperty.call(publicJwk, "d")', self.parser_js)
        self.assertIn("private_jwk", self.parser_js)

    def test_contact_import_has_actionable_self_duplicate_and_blocked_states(self):
        self.assertIn('id="contact-import-action"', self.html)
        self.assertIn('label: "Open saved contact"', self.js)
        self.assertIn('label: "Unblock this identity"', self.js)
        self.assertIn('label: "Copy my complete identity code"', self.js)
        self.assertIn('result.kind === "duplicate"', self.js)
        self.assertIn('result.kind === "blocked"', self.js)

    def test_contact_add_is_atomic_and_profile_scoped(self):
        self.assertIn('keyPath: ["ownerWalletId", "walletId"]', self.js)
        self.assertIn('store.index("by_owner").count(ownerWalletId)', self.js)
        self.assertIn("store.add(record)", self.js)
        self.assertIn("MAX_CONTACTS_PER_PROFILE = 500", self.js)

    def test_contact_data_is_validated_before_render_and_call(self):
        self.assertIn("await calcWalletId(publicJwk)", self.js)
        self.assertIn("await crypto.subtle.importKey(\"jwk\", publicJwk", self.js)
        self.assertIn("fingerprintConfirmedAt", self.js)
        self.assertIn("Compare and confirm this contact's full fingerprint before calling.", self.js)
        self.assertIn("Only saved contacts with a confirmed fingerprint can be accepted.", self.html)

    def test_contact_copy_fallback_never_overwrites_import_input(self):
        self.assertIn('id="contact-code-copy-fallback"', self.html)
        self.assertIn('id="contact-code-copy-value"', self.html)
        self.assertIn('const area = $("contact-code-copy-value")', self.js)
        self.assertNotIn('const area = $("contact-code")', self.js)

    def test_trust_dialog_is_fingerprint_first_and_accessible(self):
        self.assertIn('id="trust-contact-fingerprint"', self.html)
        self.assertIn('id="trust-fingerprint-confirm"', self.html)
        self.assertIn("Compare the full fingerprint", self.js)
        self.assertIn('if (mode === "verify") copyButton.focus();', self.js)
        self.assertIn('addEventListener("keydown", onKeydown)', self.js)

    def test_incoming_inbox_discloses_background_limit_and_has_live_status(self):
        self.assertIn('id="incoming-availability"', self.html)
        self.assertIn('id="incoming-live-indicator"', self.html)
        self.assertIn("The sender shown above a test alert identifies which settings control it.", self.html)
        self.assertIn("If it shows your browser and the NESS SUITE website", self.html)
        self.assertIn("notification sound and vibration selected in this device's system settings", self.html)
        self.assertIn("Your device remains in control of sound, vibration and quiet-mode rules", self.html)
        self.assertIn('id="enable-push"', self.html)
        self.assertIn("incomingPollInFlight", self.js)
        self.assertIn('stopIncomingPolling("Page is in the background.', self.js)
        self.assertIn("Push is a wake-up hint only", self.html)
        self.assertIn('setIncomingAvailability("reconnecting"', self.js)

    def test_backup_restore_validates_contact_limit_and_requires_review(self):
        self.assertIn("exceeds the ${MAX_CONTACTS_PER_PROFILE}-contact limit", self.js)
        self.assertIn('id="backup-restore-confirm"', self.html)
        self.assertIn("Confirm the recovery summary before applying this backup.", self.js)

    def test_identity_sharing_and_contacts_have_mobile_styles(self):
        for marker in (".identity-actions", ".share-area", ".share-note", ".contact-import-actions", ".contact-code-copy-fallback"):
            self.assertIn(marker, self.css)
        self.assertIn("@media (max-width: 680px)", self.css)
        self.assertIn("prefers-reduced-motion: reduce", self.css)


    def test_contact_manager_exposes_accessible_status_filters_and_live_counts(self):
        for filter_name in ("all", "ready", "review", "blocked"):
            with self.subTest(filter=filter_name):
                self.assertIn(f'data-contact-filter="{filter_name}"', self.html)
                self.assertIn(f'id="filter-count-{filter_name}"', self.html)
        self.assertIn('role="group" aria-label="Filter your contact list"', self.html)
        self.assertIn('id="contact-summary"', self.html)
        self.assertIn('role="status" aria-live="polite"', self.html)
        self.assertIn('0 contacts · Add your first contact below', self.html)
        self.assertIn('0 contacts · Add your first contact below', self.js)
        self.assertIn('button.setAttribute("aria-pressed", String(selected))', self.js)

    def test_contact_search_and_status_filter_are_composed_and_resettable(self):
        self.assertIn('function filteredContactIds()', self.js)
        self.assertIn('return (!query || haystack.includes(query)) && (contactsViewFilter === "all" || stateFor(id) === contactsViewFilter);', self.js)
        self.assertIn('(contactsViewFilter === "all" || stateFor(id) === contactsViewFilter)', self.js)
        self.assertIn('textContent = "Clear search and filters"', self.js)
        self.assertIn('contactsViewFilter = "all";', self.js)
        self.assertIn('contactsViewFilter = requested;', self.js)

    def test_successful_contact_import_surfaces_new_contact_in_ready_view(self):
        self.assertIn('contactsViewFilter = "ready";', self.js)
        self.assertIn('newCard.scrollIntoView({ behavior: "smooth", block: "center" })', self.js)
        self.assertIn('newCard.classList.add("contact-card-new")', self.js)

    def test_cross_tab_invalidation_never_broadcasts_contact_content(self):
        start = self.js.index('function publishCrossTabEvent(type, extra)')
        end = self.js.index('function handleCrossTabMessage(message)', start)
        event_builder = self.js[start:end]
        for allowed in ('version:', 'type,', 'walletId:', 'source:', 'nonce:', 'at:'):
            self.assertIn(allowed, event_builder)
        for private_field in ('fingerprint:', 'publicJwk:', 'name:', 'note:', 'identityCode:'):
            self.assertNotIn(private_field, event_builder)
        self.assertIn('["contacts_changed", "blocks_changed", "identity_changed", "call_active", "call_ended"]', event_builder)

    def test_contact_filter_styles_are_responsive_and_respect_reduced_motion(self):
        self.assertIn('.contact-filter-group', self.css)
        self.assertIn('.contact-filter[aria-pressed="true"]', self.css)
        self.assertIn('overflow-x: auto', self.css)
        self.assertIn('@media (max-width: 430px)', self.css)
        self.assertIn('@media (prefers-reduced-motion: reduce)', self.css)



    def test_voice_page_has_unique_dom_ids_and_resolvable_local_svg_symbols(self):
        from collections import Counter
        counts = Counter(self.icons.ids)
        duplicates = sorted(identifier for identifier, count in counts.items() if count > 1)
        self.assertEqual(duplicates, [])
        self.assertTrue(self.icons.references.issubset(self.icons.symbols))

    def test_filter_counts_cover_each_contact_state_without_remote_dependencies(self):
        self.assertIn('const stateFor = id => blockedIds.has(id)', self.js)
        self.assertIn('Number(contacts[id].fingerprintConfirmedAt) > 0 ? "ready" : "review"', self.js)
        self.assertIn('const filterCounts = { all: ids.length, ready: readyCount, review: reviewCount, blocked: blockedContactCount };', self.js)
        self.assertNotRegex(self.html, r'<script[^>]+src=["\']https?://')
        self.assertNotRegex(self.html, r'<link[^>]+href=["\']https?://[^"\']+\.css')


    def test_new_identity_input_invalidates_stale_async_validation_before_debounce(self):
        start = self.js.index('function scheduleContactCodeCheck()')
        end = self.js.index('function requestContactTrust(', start)
        block = self.js[start:end]
        self.assertIn('const sequence = ++contactValidationSequence;', block)
        self.assertLess(block.index('const sequence = ++contactValidationSequence;'), block.index('setTimeout(() =>'))
        self.assertIn('if (sequence === contactValidationSequence)', block)



    def test_empty_contact_book_explains_first_use_and_surfaces_primary_actions(self):
        # First-use guidance and the share action now live in the always-visible
        # Contacts workspace header, rather than being duplicated inside the list.
        self.assertIn('Your contact list is empty', self.js)
        self.assertIn('Use Add a contact above to scan a NESS QR invitation or review a public identity code', self.js)
        self.assertIn('id="contacts-add-contact"', self.html)
        self.assertIn('id="contacts-share-identity"', self.html)
        self.assertIn('Add a contact', self.html)
        self.assertIn('$("contact-filter-group").hidden = ids.length === 0;', self.js)
        self.assertIn('.contact-first-use', self.css)
        self.assertIn('async function copyIdentityCode()', self.js)



if __name__ == "__main__":
    unittest.main()
