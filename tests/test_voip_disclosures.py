from html.parser import HTMLParser
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
HTML_PATH = ROOT / "templates" / "voip.html"
JS_PATH = ROOT / "static" / "js" / "voip.js"
CSS_PATH = ROOT / "static" / "css" / "voip.css"
DOC_PATH = ROOT / "docs" / "NESS_VOICE.md"


class DetailsInventory(HTMLParser):
    def __init__(self):
        super().__init__()
        self.details = {}
        self.stack = []
        self.summaries = {}
        self.current_summary = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "details":
            identifier = attrs.get("id")
            if identifier:
                self.details[identifier] = {
                    "open_by_default": "open" in attrs,
                    "data_key": attrs.get("data-disclosure-key"),
                }
                self.stack.append(identifier)
            else:
                self.stack.append(None)
        elif tag == "summary" and self.stack:
            self.current_summary = self.stack[-1]
            if self.current_summary:
                self.summaries[self.current_summary] = ""

    def handle_data(self, data):
        if self.current_summary:
            self.summaries[self.current_summary] += data

    def handle_endtag(self, tag):
        if tag == "summary":
            self.current_summary = None
        elif tag == "details" and self.stack:
            self.stack.pop()


class VoiceDisclosureContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = HTML_PATH.read_text(encoding="utf-8")
        cls.js = JS_PATH.read_text(encoding="utf-8")
        cls.css = CSS_PATH.read_text(encoding="utf-8")
        cls.docs = DOC_PATH.read_text(encoding="utf-8")
        cls.parser = DetailsInventory()
        cls.parser.feed(cls.html)

    def test_secondary_sections_start_collapsed_and_have_stable_preference_keys(self):
        expected = {
            "identity-guidance-disclosure": "identity-guidance",
            "wallet-disclosure": "wallet",
            "packages-disclosure": "packages",
        }
        for identifier, key in expected.items():
            with self.subTest(section=identifier):
                self.assertIn(identifier, self.parser.details)
                self.assertFalse(self.parser.details[identifier]["open_by_default"])
                self.assertEqual(self.parser.details[identifier]["data_key"], key)
                self.assertTrue(self.parser.summaries.get(identifier, "").strip())

    def test_identity_storage_guidance_is_inside_its_disclosure(self):
        start = self.html.index('id="identity-guidance-disclosure"')
        end = self.html.index("</details>", start)
        block = self.html[start:end]
        self.assertIn("How your identity is created", block)
        self.assertIn("separate from your NESS/NCH blockchain wallet", block)
        self.assertIn('id="storage-protection-status"', block)
        self.assertIn('id="storage-protection-summary"', block)
        self.assertIn('id="protect-storage"', block)

    def test_wallet_summary_keeps_available_time_visible_while_details_are_closed(self):
        start = self.html.index('id="wallet-disclosure"')
        summary_end = self.html.index("</summary>", start)
        details_end = self.html.index("</details>", summary_end)
        summary = self.html[start:summary_end]
        content = self.html[summary_end:details_end]
        self.assertIn('id="balance-time"', summary)
        self.assertIn("AVAILABLE CALL TIME", summary)
        self.assertIn('id="wallet-balance-state"', summary)
        self.assertIn('id="purchased-time"', content)
        self.assertIn('id="consumed-time"', content)
        self.assertIn('id="refresh-wallet"', content)
        self.assertIn('id="reserved-time-stat"', content)

    def test_packages_summary_discloses_catalog_and_sales_state(self):
        start = self.html.index('id="packages-disclosure"')
        summary_end = self.html.index("</summary>", start)
        details_end = self.html.index("</details>", summary_end)
        summary = self.html[start:summary_end]
        content = self.html[summary_end:details_end]
        self.assertIn('id="packages-preview-meta"', summary)
        self.assertIn('id="packages-preview-status"', summary)
        self.assertIn('id="packages-list"', content)
        self.assertIn("Your purchased seconds remain available until used.", content)

    def test_contacts_are_always_visible_with_clear_add_and_saved_list_sections(self):
        self.assertIn('id="contacts-heading">Your contacts</h3>', self.html)
        self.assertIn('id="contacts-add-contact"', self.html)
        self.assertIn('id="contacts-share-identity"', self.html)
        self.assertIn('id="contact-count"', self.html)
        self.assertIn('id="contact-summary"', self.html)
        self.assertIn('id="contact-code"', self.html)
        self.assertIn('id="contacts-list" role="list"', self.html)
        self.assertIn('id="saved-contacts-heading">Contact list</h4>', self.html)
        self.assertIn('id="contacts-pagination"', self.html)
        self.assertIn('id="contacts-page-status"', self.html)
        self.assertIn('id="contact-search"', self.html)
        self.assertNotIn('id="contacts-disclosure"', self.html)

    def test_disclosure_preferences_are_boolean_only_and_fail_soft(self):
        self.assertIn('const DISCLOSURE_PREFS_KEY = "ness_voice_disclosures_v1";', self.js)
        self.assertIn("function readDisclosurePreferences()", self.js)
        self.assertIn("function persistDisclosurePreferences()", self.js)
        self.assertIn('typeof parsed[key] === "boolean"', self.js)
        self.assertIn('disclosure.open = Boolean(key && preferences[key] === true);', self.js)
        self.assertIn('try { localStorage.setItem(DISCLOSURE_PREFS_KEY, JSON.stringify(preferences)); } catch (_) {', self.js)
        self.assertIn("initializeDisclosurePreferences();", self.js)

    def test_successful_contact_addition_returns_to_the_visible_contact_view(self):
        self.assertIn('setVoiceView("contacts", { scroll: true });', self.js)
        self.assertNotIn('setDisclosureOpen("contacts-disclosure", true)', self.js)
        self.assertLess(self.js.index('setVoiceView("contacts", { scroll: true });'), self.js.index('newCard.scrollIntoView({ behavior: "smooth", block: "center" })'))

    def test_contact_list_uses_bounded_pages_instead_of_nested_scroll(self):
        self.assertIn('const CONTACTS_PAGE_SIZE = 12;', self.js)
        self.assertIn('pageIds = visibleIds.slice', self.js)
        self.assertNotIn('const scrollable = visibleIds.length > 2;', self.js)
        self.assertIn('id="contacts-page-prev"', self.html)
        self.assertIn('id="contacts-page-next"', self.html)
        self.assertIn('.contacts-list.is-scrollable { max-height: none; overflow: visible;', self.css)

    def test_wallet_preview_updates_from_server_wallet_values(self):
        self.assertIn("function updateWalletPreview(wallet)", self.js)
        self.assertIn('balance.textContent = fmt(balanceSeconds);', self.js)
        self.assertIn('typeof wallet[field] !== "number" || !Number.isSafeInteger(wallet[field]) || wallet[field] < 0', self.js)
        self.assertIn('state.dataset.state = balanceSeconds > 0 ? "ready" : reservedSeconds > 0 ? "active" : "empty";', self.js)
        self.assertIn("function markWalletPreviewUnavailable()", self.js)
        self.assertIn("hasWalletSnapshot ? \"stale\" : \"unavailable\"", self.js)
        self.assertIn('reservedSeconds > 0', self.js)
        self.assertIn('updateWalletPreview(wallet);', self.js)
        self.assertIn("Voice wallet is temporarily unavailable", self.js)
        self.assertIn('state.dataset.state = hasWalletSnapshot ? "stale" : "unavailable";', self.js)
        self.assertIn('await loadContacts();', self.js)
        self.assertIn('await refreshWallet();', self.js)
        self.assertIn("Never leave the previous identity", self.js)

    def test_package_preview_reflects_actual_catalog_and_locked_sales_state(self):
        self.assertIn("function updatePackagePreview(packages)", self.js)
        self.assertIn('config.sales_enabled !== true', self.js)
        self.assertIn('status.textContent = "Purchases unavailable";', self.js)
        self.assertIn("updatePackagePreview(packages);", self.js)

    def test_wallet_has_a_direct_path_to_package_details(self):
        self.assertIn('id="open-packages"', self.html)
        self.assertIn('setDisclosureOpen("packages-disclosure", true, { scroll: true, focusSummary: true })', self.js)


    def test_dynamic_previews_are_announced_accessibly(self):
        self.assertIn('id="storage-protection-summary" role="status" aria-live="polite"', self.html)
        self.assertIn('id="wallet-balance-state" data-state="loading" role="status" aria-live="polite"', self.html)
        self.assertIn('id="balance-time" aria-label="Available call time" aria-live="polite"', self.html)
        self.assertIn('id="packages-preview-status" data-state="loading" role="status" aria-live="polite"', self.html)

    def test_wallet_snapshot_failure_is_non_blocking_and_never_leaks_a_previous_identity_balance(self):
        mark = self.js[self.js.index('function markWalletPreviewUnavailable()'):self.js.index('async function refreshWallet()', self.js.index('function markWalletPreviewUnavailable()'))]
        for field in ('balance-time', 'purchased-time', 'consumed-time', 'reserved-time-stat'):
            self.assertIn(field, mark)
        bootstrap = self.js[self.js.index('async function bootstrap()'):]
        self.assertIn('startCrossTabSync();', bootstrap)
        self.assertIn('catch (walletError)', bootstrap)
        self.assertIn('await refreshWallet();', bootstrap)
        # The elected leader performs recovery before it opens the incoming poller.
        leadership = self.js[self.js.index('function setTabLeadership(isLeader)'):self.js.index('function scheduleLeadershipRetry()', self.js.index('function setTabLeadership(isLeader)'))]
        self.assertLess(leadership.index('reconcileAfterRestore()'), leadership.index('startIncomingPolling();'))
        self.assertIn('hasWalletSnapshot = false;', self.js)
        self.assertIn('Never leave the previous identity', self.js)

    def test_contact_pagination_controls_have_accessible_status(self):
        self.assertIn('id="contacts-page-status" role="status" aria-live="polite"', self.html)
        self.assertIn('aria-label="Contact pages"', self.html)
        self.assertIn('id="contacts-page-prev"', self.html)
        self.assertIn('id="contacts-page-next"', self.html)

    def test_disclosure_components_support_small_screens_and_reduced_motion(self):
        for marker in (".disclosure-summary", ".wallet-balance-preview", ".packages-availability", "@media (max-width: 360px)", "@media (prefers-reduced-motion: reduce)"):
            with self.subTest(marker=marker):
                self.assertIn(marker, self.css)

    def test_documentation_describes_collapsed_previews_and_contact_scrolling(self):
        self.assertIn("Secondary identity guidance, the contact manager, Voice Wallet details and minute-package details are native HTML disclosures and start collapsed", self.docs)
        self.assertIn("server-reported available call time visible", self.docs)
        self.assertIn("Contact lists are paginated at 12 entries per page", self.docs)


if __name__ == "__main__":
    unittest.main()
