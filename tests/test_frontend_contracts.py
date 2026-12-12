from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "templates"


class FrontendThemeContracts(unittest.TestCase):
    def test_every_suite_page_loads_shared_theme_before_styles(self):
        for template in sorted(TEMPLATES.glob("*.html")):
            with self.subTest(template=template.name):
                html = template.read_text(encoding="utf-8")
                self.assertIn('/static/js/theme.js?v=3', html)
                self.assertIn('/static/css/suite-nav.css?v=8', html)
                self.assertIn('/static/css/ness-suite-runtime.css?v=3', html)
                self.assertIn('/static/js/suite-nav.js?v=9', html)
                self.assertLess(html.index('/static/js/theme.js?v=3'), html.index('</head>'))
                self.assertLess(html.index('/static/js/theme.js?v=3'), html.index('/static/css/'))

    def test_every_suite_page_has_one_theme_control(self):
        for template in sorted(TEMPLATES.glob("*.html")):
            with self.subTest(template=template.name):
                html = template.read_text(encoding="utf-8")
                self.assertEqual(html.count('id="theme-toggle"'), 1)

    def test_theme_preference_is_owned_by_shared_controller(self):
        for script in sorted((ROOT / "static/js").glob("*.js")):
            if script.name == "theme.js":
                continue
            with self.subTest(script=script.name):
                self.assertNotIn('localStorage.setItem("ness_theme"', script.read_text(encoding="utf-8"))


    def test_shared_drawer_exposes_osi_console_from_every_product(self):
        nav = (ROOT / "static/js/suite-nav.js").read_text(encoding="utf-8")
        self.assertIn('data-suite="console" href="/console"', nav)
        self.assertIn('path === "/console"', nav)
        # SSH and Console both load the same shared drawer; this is navigation,
        # not an SSH terminal embedded in the SSH product page.
        ssh = (TEMPLATES / "ssh.html").read_text(encoding="utf-8")
        console = (TEMPLATES / "console.html").read_text(encoding="utf-8")
        self.assertIn('/static/js/suite-nav.js?v=9', ssh)
        self.assertIn('/static/js/suite-nav.js?v=9', console)

    def test_packager_excludes_local_open_graph_assets_from_release_and_cards_are_social_dimensions(self):
        import importlib.util
        import struct
        spec = importlib.util.spec_from_file_location("ness_packager", ROOT / "scripts/package.py")
        packager = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(packager)
        self.assertTrue(packager.skipped(Path("static/og/og-home.png")))
        self.assertTrue(packager.skipped(Path("static/og/og-tempmail.png")))
        self.assertTrue(packager.skipped(Path("google-services.json")))
        self.assertTrue(packager.skipped(Path("native/firebase-service-account.json")))
        self.assertTrue(packager.skipped(Path("native/AuthKey_ABC123.p8")))
        self.assertTrue(packager.skipped(Path("native/release-signing.keystore")))
        self.assertFalse(packager.skipped(Path("static/js/console.js")))
        self.assertFalse(packager.skipped(Path("templates/og/example.html")))
        cards = sorted((ROOT / "static/og").glob("og-*.png"))
        if not cards:
            self.skipTest("local Open Graph source images are intentionally excluded from this project archive")
        self.assertGreaterEqual(len(cards), 10)
        for card in cards:
            raw = card.read_bytes()
            self.assertEqual(raw[:8], b"\x89PNG\r\n\x1a\n")
            self.assertEqual(struct.unpack(">II", raw[16:24]), (1200, 630), card.name)

    def test_app_pages_define_own_open_graph_metadata_and_payment_qr_is_local(self):
        app_source = (ROOT / "app.py").read_text(encoding="utf-8")
        suite = (TEMPLATES / "suite.html").read_text(encoding="utf-8")
        tempmail = (TEMPLATES / "index.html").read_text(encoding="utf-8")
        invoice = (TEMPLATES / "invoice.html").read_text(encoding="utf-8")
        voip = (TEMPLATES / "voip.html").read_text(encoding="utf-8")
        invoice_js = (ROOT / "static/js/invoice.js").read_text(encoding="utf-8")
        app_js = (ROOT / "static/js/app.js").read_text(encoding="utf-8")
        self.assertIn('"home": {', app_source)
        self.assertIn('if p.rstrip("/") == "/suite":', app_source)
        self.assertIn("og_image | default('/static/og/og-home.png')", suite)
        self.assertIn("og_image | default('/static/og/og-tempmail.png')", tempmail)
        self.assertIn("og_image | default('/static/og/og-invoice.png')", invoice)
        self.assertIn("og_image | default('/static/og/og-suite.png')", voip)
        self.assertIn('/static/vendor/qrcode-1.5.3.min.js', tempmail)
        self.assertIn('/static/vendor/qrcode-1.5.3.min.js', invoice)
        self.assertNotIn('api.qrserver.com', invoice_js)
        self.assertNotIn('api.qrserver.com', app_js)

    def test_drawer_uses_separate_native_scrollport_for_android_paint_stability(self):
        css = (ROOT / "static/css/suite-nav.css").read_text(encoding="utf-8")
        nav = (ROOT / "static/js/suite-nav.js").read_text(encoding="utf-8")
        runtime = (ROOT / "static/js/ness-suite-runtime.js").read_text(encoding="utf-8")
        self.assertIn('class="suite-drawer-scroll" id="suite-drawer-scroll"', nav)
        self.assertIn("overflow: hidden", css[css.index(".suite-drawer {"):css.index(".suite-drawer.open")])
        scroll = css[css.index(".suite-drawer-scroll {"):css.index(".suite-drawer-head {")]
        self.assertIn("overflow-y: auto", scroll)
        self.assertIn("-webkit-overflow-scrolling: touch", scroll)
        self.assertIn("backdrop-filter: none;", css)
        drawer_block = css[css.index(".suite-drawer {"):css.index(".suite-drawer.open")]
        self.assertNotIn("backdrop-filter: blur", drawer_block)
        self.assertNotIn("overflow-y: auto", drawer_block)
        self.assertNotIn("transform:", scroll)
        self.assertNotIn(".suite-drawer::before", css)
        # Runtime-added controls remain descendants of the scrolling content
        # even though the fixed/animated shell no longer owns the scrollport.
        self.assertIn("foot.parentNode.insertBefore(controls, foot)", runtime)
        self.assertIn("drawer.querySelector('.ness-suite-tools')", runtime)

    def test_shared_drawer_is_hidden_until_open_and_accessible(self):
        css = (ROOT / "static/css/suite-nav.css").read_text(encoding="utf-8")
        js = (ROOT / "static/js/suite-nav.js").read_text(encoding="utf-8")
        self.assertIn("visibility: hidden", css)
        self.assertIn(".suite-drawer.open", css)
        self.assertIn("visibility 0s linear .22s", css)
        self.assertIn('aria-controls="suite-drawer"', js)
        self.assertIn('burger.setAttribute("aria-label", "Close suite menu")', js)
        self.assertIn('burger.setAttribute("aria-label", "Open suite menu")', js)
        self.assertIn('e.key === "Tab"', js)
        self.assertIn('e.key !== "Escape"', js)


    def test_voice_bootstrap_opens_indexeddb_before_identity_creation(self):
        js = (ROOT / "static/js/voip.js").read_text(encoding="utf-8")
        bootstrap = js[js.index("async function bootstrap()") :]
        self.assertIn("idb = await openDb();", bootstrap)
        self.assertLess(bootstrap.index("idb = await openDb();"), bootstrap.index("await initializeIdentity();"))
        self.assertIn("store.add(rec)", js)  # concurrent first visits cannot overwrite primary identity
        self.assertIn("tx.oncomplete", js)  # writes are acknowledged only after transaction completion

    def test_voice_identity_explains_no_signup_and_separates_blockchain_wallet(self):
        html = (TEMPLATES / "voip.html").read_text(encoding="utf-8")
        self.assertIn("No account or sign-up, phone number, SIM, email address or identity-provider permission is required.", html)
        self.assertIn("No phone number · No account", html)
        self.assertIn("Your NESS Voice identity is separate from your NESS/NCH blockchain wallet.", html)
        self.assertIn('id="copy-identity-code"', html)
        self.assertIn('id="storage-protection-status"', html)
        self.assertIn('id="protect-storage"', html)

    def test_voice_page_has_no_phone_or_email_input(self):
        html = (TEMPLATES / "voip.html").read_text(encoding="utf-8").lower()
        self.assertNotIn('type="tel"', html)
        self.assertNotIn('type="email"', html)
        self.assertNotIn('name="phone"', html)

    def test_suite_home_uses_icon_home_navigation_and_compact_header_controls(self):
        html = (TEMPLATES / "suite.html").read_text(encoding="utf-8")
        self.assertIn('<h1 class="suite-home-title">', html)
        self.assertRegex(html, r'<h1 class="suite-home-title">Home</h1>')
        self.assertIn('id="theme-toggle"', html)
        self.assertIn('class="icon-moon"', html)
        self.assertIn('class="icon-sun"', html)
        self.assertIn('id="ness-suite-settings-open"', html)
        self.assertIn('class="suite-action-icon" viewBox="0 0 24 24"', html)
        self.assertIn('preserveAspectRatio="xMidYMid meet"', html)
        self.assertIn('/static/css/suite-home.css?v=9', html)
        self.assertIn('/static/js/ness-suite-runtime.js?v=22', html)
        self.assertIn('id="ness-suite-install"', html)
        nav = (ROOT / "static/js/suite-nav.js").read_text(encoding="utf-8")
        self.assertIn('data-suite="suite" href="/suite"><svg class="suite-nav-icon"', nav)
        self.assertIn('className = "suite-icon-tile"', nav)
        self.assertIn('<span>Home</span>', nav)
        self.assertNotIn('NESS SUITE Home', nav)
        self.assertIn('data-ness-theme-toggle', nav)
        nav_css = (ROOT / "static/css/suite-nav.css").read_text(encoding="utf-8")
        self.assertIn('--text-hi: #f5fbf7', nav_css)
        self.assertIn('--text-hi: #16271e', nav_css)
        self.assertIn('#theme-toggle {', nav_css)

    def test_device_settings_panel_has_theme_aware_industrial_controls(self):
        runtime = (ROOT / "static/js/ness-suite-runtime.js").read_text(encoding="utf-8")
        self.assertNotIn('function injectStyles()', runtime)
        runtime_css = (ROOT / 'static/css/ness-suite-runtime.css').read_text(encoding='utf-8')
        self.assertIn('.ness-suite-dialog', runtime_css)
        self.assertIn('.ness-suite-check.is-selected', runtime_css)
        self.assertIn('.ness-suite-checks { display: grid; grid-template-columns: repeat(2', runtime_css)
        self.assertIn('Enable selected alerts', runtime)
        self.assertIn('id=\"ness-suite-push-update\" hidden', runtime)
        self.assertIn('enable.hidden = pushState.active', runtime)
        self.assertIn('disable.hidden = !pushState.active', runtime)
        self.assertIn('Keep NESS SUITE information on this device', runtime)
        self.assertIn("event.key === 'Escape'", runtime)


    def test_shared_runtime_loads_native_host_adapter_before_device_settings_on_every_page(self):
        for template in sorted(TEMPLATES.glob("*.html")):
            html = template.read_text(encoding="utf-8")
            if '/static/js/ness-suite-runtime.js' not in html:
                continue
            with self.subTest(template=template.name):
                adapter = '/static/js/ness-native-host-adapter.js?v=8'
                runtime = '/static/js/ness-suite-runtime.js?v=22'
                self.assertEqual(html.count(adapter), 1)
                self.assertLess(html.index(adapter), html.index(runtime))
                self.assertIn('getNativeSuiteNotificationPreferences', (ROOT / 'static/js/ness-native-host-adapter.js').read_text(encoding='utf-8'))

    def test_native_device_settings_controls_are_unlocked_only_after_supported_host_preflight(self):
        runtime = (ROOT / "static/js/ness-suite-runtime.js").read_text(encoding="utf-8")
        self.assertIn('function isNativeSuiteMode()', runtime)
        self.assertIn('return pushState.nativeShell && pushState.nativeSuiteSupported;', runtime)
        self.assertIn('if (isNativeSuiteMode()) return false;', runtime)
        self.assertIn('nativeBridge.getNativeSuiteNotificationPreferences()', runtime)
        self.assertIn('bridge.setNativeSuiteNotificationPreferences({ services: sortedServices(services) })', runtime)
        self.assertIn('pushState.nativeSuiteSupported = true;', runtime)
        self.assertIn('pushState.nativeSuiteSupported = false;', runtime)
        self.assertIn("var configFlag = isIOS ? 'native_ios_service_notifications' : 'native_android_service_notifications';", runtime)
        self.assertIn("nativePlatform !== 'android' && nativePlatform !== 'ios'", runtime)
        self.assertIn("reason === 'native_transport_unavailable'", runtime)
        self.assertIn('Service alerts are not available for this installation yet.', runtime)
        adapter = (ROOT / "static/js/ness-native-host-adapter.js").read_text(encoding="utf-8")
        self.assertIn('platform: isAndroidTransport ? "android" : "ios"', adapter)

    def test_burn_notes_keep_newsreader_serif_for_author_and_public_content(self):
        css = (ROOT / "static/css/burn.css").read_text(encoding="utf-8")
        js = (ROOT / "static/js/burn.js").read_text(encoding="utf-8")
        html = (TEMPLATES / "burn.html").read_text(encoding="utf-8")
        self.assertIn('family=Newsreader:', html)
        self.assertIn('/static/css/burn.css?v=7', html)
        self.assertIn('/static/js/burn.js?v=11', html)
        canonical = css[css.index('/* Canonical editorial typography:'):css.index('#opt-password-wrap[hidden]')]
        self.assertIn('.note-editor *', canonical)
        self.assertIn('.note-view *', canonical)
        self.assertIn('font-family: "Newsreader"', canonical)
        self.assertIn('!important', canonical)
        sanitizer = js[js.index('function sanitizeNoteHtml(html)'):js.index('\nasync function appendInlineBlock', js.index('function sanitizeNoteHtml(html)'))]
        for unsafe in ('script, style, iframe', 'n === "face"', 'removeProperty("font-family")', 'removeProperty("font")'):
            self.assertIn(unsafe, sanitizer)
        self.assertIn('noteHtml: noteEl ? sanitizeNoteHtml(noteEl.innerHTML) : ""', js)
        self.assertIn('wrap.innerHTML = sanitizeNoteHtml(noteHtml)', js)

    def test_runtime_styles_are_external_for_strict_voice_csp(self):
        app = (ROOT / "app.py").read_text(encoding="utf-8")
        runtime = (ROOT / "static/js/ness-suite-runtime.js").read_text(encoding="utf-8")
        runtime_css = (ROOT / "static/css/ness-suite-runtime.css").read_text(encoding="utf-8")
        voice_csp = app[app.index('if request.path == "/voip":'):app.index('else:', app.index('if request.path == "/voip":'))]
        self.assertIn("style-src 'self';", voice_csp)
        self.assertIn("font-src 'self';", voice_csp)
        self.assertNotIn("fonts.googleapis.com", voice_csp)
        self.assertNotIn("fonts.gstatic.com", voice_csp)
        self.assertNotIn("createElement('style')", runtime)
        self.assertIn(".ness-suite-storage-warning", runtime_css)
        self.assertIn("[data-ness-install-control][hidden]", runtime_css)

    def test_home_header_is_centered_as_a_single_hero_stack_without_wrap(self):
        css = (ROOT / "static/css/suite-home.css").read_text(encoding="utf-8")
        header = css[css.index(".suite-home-header {"):css.index("}", css.index(".suite-home-header {"))]
        self.assertIn("display: grid", header)
        self.assertIn("grid-template-columns: minmax(0, 1fr)", header)
        self.assertIn("justify-items: center", header)
        self.assertIn("align-items: center", header)
        brand = css[css.index(".suite-home-brand {"):css.index("}", css.index(".suite-home-brand {"))]
        self.assertIn("justify-items: center", brand)
        self.assertIn("text-align: center", brand)
        network = css[css.index(".suite-network-lockup {"):css.index("}", css.index(".suite-network-lockup {"))]
        self.assertIn("position: static", network)
        self.assertIn("justify-content: center", network)
        self.assertIn("white-space: nowrap", network)
        actions = css[css.index(".suite-home-actions {"):css.index("}", css.index(".suite-home-actions {"))]
        self.assertIn("justify-content: center", actions)
        self.assertIn("flex-wrap: nowrap", actions)

    def test_home_kicker_has_its_own_centered_full_width_row(self):
        home = (ROOT / "templates/suite.html").read_text(encoding="utf-8")
        page = home[home.index('<div class="suite-home-page">'):home.index('</div>\n        </div>', home.index('<div class="suite-home-page">')) + len('</div>')]
        kicker = page.index('class="suite-kicker"')
        home_lockup = page.index('class="suite-home-lockup"')
        title = page.index('class="suite-home-title"')
        self.assertLess(kicker, home_lockup)
        self.assertLess(home_lockup, title)
        css = (ROOT / "static/css/suite-home.css").read_text(encoding="utf-8")
        page_css = css[css.index(".suite-home-page {"):css.index("}", css.index(".suite-home-page {"))]
        kicker_css = css[css.index(".suite-kicker {"):css.index("}", css.index(".suite-kicker {"))]
        self.assertIn("width: 100%", page_css)
        self.assertIn("justify-items: center", page_css)
        self.assertIn("text-align: center", kicker_css)
        self.assertIn("white-space: nowrap", kicker_css)

    def test_home_brand_and_page_titles_are_prominent_and_centered_on_mobile(self):
        css = (ROOT / "static/css/suite-home.css").read_text(encoding="utf-8")
        name = css[css.index(".suite-network-name {"):css.index("}", css.index(".suite-network-name {"))]
        self.assertIn("font-size: 1.5rem", name)
        self.assertIn("font-weight: 790", name)
        self.assertIn("text-align: center", name)
        self.assertIn(".suite-network-name { font-size: clamp(1.2rem, 6.2vw, 1.5rem)", css)
        self.assertIn(".suite-home-title { font-size: clamp(2.3rem, 9.4vw, 2.65rem)", css)
        self.assertIn(".suite-kicker { font-size: clamp(.66rem, 3.1vw, .78rem)", css)
        self.assertIn(".suite-home-page {", css)
        self.assertIn("justify-items: center", css)
        self.assertIn(".suite-network-name { font-size: 1.28rem", css)
        self.assertIn(".suite-kicker { font-size: .7rem", css)
        self.assertIn(".suite-home-title { font-size: 2.35rem", css)
        self.assertIn("white-space: nowrap", css)

    def test_install_control_hides_only_in_confirmed_installed_context(self):
        runtime = (ROOT / "static/js/ness-suite-runtime.js").read_text(encoding="utf-8")
        self.assertIn("function isInstalledAppContext()", runtime)
        self.assertIn("navigator.standalone === true", runtime)
        self.assertIn("display-mode: ' + mode", runtime)
        self.assertIn("button.hidden = installed", runtime)
        self.assertIn("window.addEventListener('appinstalled'", runtime)

    def test_deferred_runtime_waits_for_domcontentloaded_before_wiring_drawer(self):
        runtime = (ROOT / "static/js/ness-suite-runtime.js").read_text(encoding="utf-8")
        self.assertIn("document.addEventListener('DOMContentLoaded', bootSuiteRuntimeOnce", runtime)
        self.assertIn("document.readyState === 'complete'", runtime)
        self.assertIn("if (runtimeBooted) return", runtime)

    def test_suite_brand_is_used_for_home_and_install_identity_without_rebranding_voice_calls(self):
        import json
        home = (TEMPLATES / "suite.html").read_text(encoding="utf-8")
        self.assertIn('/static/icons/ness-suite-network-mark-128.png?v=1', home)
        self.assertIn('class="suite-network-name">PrivateNess Network</span>', home)
        self.assertIn('class="suite-kicker">PrivateNess Network · NESS SUITE</div>', home)
        self.assertIn('<h1 class="suite-home-title">', home)
        self.assertIn('<svg viewBox="0 0 24 24" focusable="false">', home)
        self.assertIn('/static/icons/ness-suite-180.png?v=1', home)
        manifest = json.loads((ROOT / "static/manifest.webmanifest").read_text(encoding="utf-8"))
        icon_paths = [icon["src"] for icon in manifest["icons"]]
        self.assertIn('/static/icons/ness-suite-192.png?v=1', icon_paths)
        self.assertIn('/static/icons/ness-suite-512.png?v=1', icon_paths)
        self.assertIn('/static/icons/ness-suite-maskable-512.png?v=1', icon_paths)
        self.assertEqual(manifest["start_url"], "/suite")
        sw = (ROOT / "static/service-worker.js").read_text(encoding="utf-8")
        self.assertIn("icon: '/static/icons/ness-suite-network-mark-128.png'", sw)
        self.assertIn("icon: '/static/icons/ness-suite-192.png'", sw)
        for template in sorted(TEMPLATES.glob("*.html")):
            self.assertIn('/static/icons/ness-suite-180.png?v=1', template.read_text(encoding="utf-8"), template.name)

    def test_home_brand_and_home_glyph_have_separate_centered_marks(self):
        import struct
        home = (TEMPLATES / "suite.html").read_text(encoding="utf-8")
        asset = ROOT / "static/icons/ness-suite-network-mark-128.png"
        self.assertTrue(asset.is_file())
        png = asset.read_bytes()
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(struct.unpack(">II", png[16:24]), (128, 128))
        self.assertIn('class="suite-network-lockup"', home)
        self.assertIn('width="32" height="36"', home)
        self.assertIn('class="suite-home-lockup"', home)
        self.assertIn('class="suite-network-name">PrivateNess Network</span>', home)
        self.assertIn('class="suite-kicker">PrivateNess Network · NESS SUITE</div>', home)
        css = (ROOT / "static/css/suite-home.css").read_text(encoding="utf-8")
        for selector in (".suite-network-mark {", ".suite-home-brand-mark {", ".suite-card .suite-card-icon {"):
            block = css[css.index(selector):css.index("}", css.index(selector))]
            self.assertIn("display: grid", block)
            self.assertIn("place-items: center", block)
        network_mark = css[css.index(".suite-network-mark {"):css.index("}", css.index(".suite-network-mark {"))]
        home_mark = css[css.index(".suite-home-brand-mark {"):css.index("}", css.index(".suite-home-brand-mark {"))]
        self.assertIn("width: 52px", network_mark)
        self.assertIn("width: 56px", home_mark)
        self.assertIn(".suite-network-mark { width: 54px; height: 54px; flex-basis: 54px", css)
        self.assertIn(".suite-home-brand-mark { width: 58px; height: 58px; flex-basis: 58px", css)

    def test_home_card_glyphs_are_baseline_normalized(self):
        css = (ROOT / "static/css/suite-home.css").read_text(encoding="utf-8")
        tile = css[css.index('.suite-card .suite-card-icon {'):css.index('}', css.index('.suite-card .suite-card-icon {'))]
        glyph = css[css.index('.suite-card .suite-card-icon > svg {'):css.index('}', css.index('.suite-card .suite-card-icon > svg {'))]
        for marker in ('width: 40px', 'height: 40px', 'display: grid', 'place-items: center', 'margin: 0', 'padding: 0'):
            self.assertIn(marker, tile)
        for marker in ('width: 21px', 'height: 21px', 'justify-self: center', 'align-self: center', 'margin: 0'):
            self.assertIn(marker, glyph)
        self.assertGreater(tile.index('display: grid'), -1)
        self.assertIn('Higher specificity is intentional', css)


if __name__ == "__main__":
    unittest.main()


class NchOnlyPricingUiContracts(unittest.TestCase):
    def test_customer_pages_do_not_expose_usdt_or_checkout_placeholder_copy(self):
        for path in sorted((ROOT / "templates").glob("*.html")) + sorted((ROOT / "static/js").glob("*.js")):
            content = path.read_text(encoding="utf-8").lower()
            with self.subTest(path=path.relative_to(ROOT)):
                self.assertNotIn("nch at checkout", content)
                self.assertNotIn("at checkout", content)
                self.assertNotIn("price_usdt", content)
                self.assertNotIn("catalog_price_usdt", content)

    def test_each_customer_checkout_surface_has_exact_amount_copy_control(self):
        pages = {
            "index.html": "data-copy-nch-from=\"pay-amount\"",
            "burn.html": "data-copy-nch-from=\"pay-amount\"",
            "storage.html": "data-copy-nch-from=\"pay-amount\"",
            "ssh.html": "data-copy-nch-from=\"ssh-pay-amount\"",
            "wormhole.html": "data-copy-nch-from=\"wh-pay-amount\"",
            "wormhole_dpo.html": "data-copy-nch-from=\"wh-pay-amount\"",
            "wormhole_offline.html": "data-copy-nch-from=\"wh-pay-amount\"",
            "voip.html": "data-copy-nch-from=\"payment-amount\"",
            "invoice.html": "data-copy-nch-from=\"pay-amount\"",
        }
        for filename, marker in pages.items():
            with self.subTest(page=filename):
                self.assertIn(marker, (ROOT / "templates" / filename).read_text(encoding="utf-8"))
        burn = (ROOT / "templates/burn.html").read_text(encoding="utf-8")
        voice = (ROOT / "templates/voip.html").read_text(encoding="utf-8")
        self.assertIn('data-copy-nch-from="burn-api-amount"', burn)
        self.assertIn('data-copy-nch-from="conference-subscription-amount"', voice)

    def test_exact_copy_uses_unformatted_integer_and_catalog_uses_k_m(self):
        checkout = (ROOT / "static/js/payment-checkout.js").read_text(encoding="utf-8")
        self.assertIn('await root.navigator.clipboard.writeText(amount)', checkout)
        self.assertIn('return scaled(thousand, 1, "K")', checkout)
        self.assertIn('return scaled(million, 2, "M")', checkout)
        self.assertIn('function setGroupAmount(value)', (ROOT / "static/js/voip-conferences.js").read_text(encoding="utf-8"))
    def test_invoice_amount_formatter_preserves_large_integer_precision(self):
        invoice = (ROOT / "static/js/invoice.js").read_text(encoding="utf-8")
        self.assertIn("window.NessPaymentCheckout.formatNchExact(raw)", invoice)
        self.assertNotIn("Number(n).toLocaleString", invoice)

