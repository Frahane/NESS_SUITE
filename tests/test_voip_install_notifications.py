import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_install_control_and_identity_continuity_gate_are_present():
    html = (ROOT / "templates" / "voip.html").read_text(encoding="utf-8")
    js = (ROOT / "static" / "js" / "voip.js").read_text(encoding="utf-8")
    assert 'id="install-app"' in html
    assert 'id="installed-identity-gate"' in html
    assert 'id="installed-restore-file"' in html
    assert 'id="installed-create-identity"' in html
    assert "if (!saved && isStandaloneDisplayMode())" in js
    assert "await waitForStandaloneIdentityChoice()" in js
    assert "completeStandaloneIdentityGate()" in js


def test_permission_is_requested_only_from_the_explicit_enable_click():
    js = (ROOT / "static" / "js" / "voip.js").read_text(encoding="utf-8")
    assert 'enable.addEventListener("click", () =>' in js
    assert "Notification.requestPermission()" in js
    assert 'Notification.permission === "denied"' in js
    assert 'permission === "default"' in js
    assert "No notification permission decision was recorded" in js
    assert "Notification.permission" not in js[js.index("async function bootstrap()"):]


def test_ios_home_screen_requirement_is_explicit():
    html = (ROOT / "templates" / "voip.html").read_text(encoding="utf-8")
    js = (ROOT / "static" / "js" / "voip.js").read_text(encoding="utf-8")
    assert 'rel="apple-touch-icon"' in html
    assert "navigator.standalone === true" in js
    assert "Web Push requires a Home Screen web app on iOS/iPadOS 16.4 or later." in js
    assert "If your current browser does not provide this action, open the page in Safari" in js
    assert "Add NESS SUITE to your Home Screen before enabling notifications" in js


def test_manifest_identity_is_stable_and_launches_suite_home():
    manifest = json.loads((ROOT / "static" / "manifest.webmanifest").read_text(encoding="utf-8"))
    assert manifest["id"] == "/voip"
    assert manifest["start_url"] == "/suite"
    assert manifest["scope"] == "/"
    assert manifest["display"] == "standalone"


def test_installed_suite_launches_home_while_voice_push_keeps_voice_deep_link():
    manifest = json.loads((ROOT / "static" / "manifest.webmanifest").read_text(encoding="utf-8"))
    home = (ROOT / "templates" / "suite.html").read_text(encoding="utf-8")
    sw = (ROOT / "static" / "service-worker.js").read_text(encoding="utf-8")
    assert manifest["start_url"] == "/suite"
    assert manifest["start_url"].startswith(manifest["scope"])
    assert '<h1 class="suite-home-title">' in home
    assert '<h1 class="suite-home-title">Home</h1>' in home
    assert '<span class="suite-home-brand-mark" aria-hidden="true">' in home
    # Voice call notifications must still deep-link to Voice, not the Home page.
    assert "const APP_URL = '/voip'" in sw
    assert "self.clients.openWindow(APP_URL)" in sw


def test_manifest_endpoint_forces_revalidation_after_launch_target_change():
    backend = (ROOT / "voip.py").read_text(encoding="utf-8")
    route = backend[backend.index('    @app.route("/manifest.webmanifest"'):backend.index('    @app.route("/api/voip/config"')]
    assert 'response.headers["Cache-Control"] = "no-cache, must-revalidate"' in route
    assert 'response.headers["X-Content-Type-Options"] = "nosniff"' in route


def test_voice_toasts_are_positioned_at_top_with_safe_area_support():
    css = (ROOT / "static" / "css" / "voip.css").read_text(encoding="utf-8")
    block = css[css.index(".toast-region {"):css.index(".toast {", css.index(".toast-region {"))]
    assert "top: max(" in block
    assert "bottom: auto" in block
    assert "env(safe-area-inset-top)" in block
    assert "bottom: max(" not in block


def test_push_status_can_reconcile_exact_local_endpoint():
    backend = (ROOT / "voip.py").read_text(encoding="utf-8")
    js = (ROOT / "static" / "js" / "voip.js").read_text(encoding="utf-8")
    assert "endpoint_registered" in backend
    assert 'postSigned("/api/voip/push/status", { endpoint: subscription.endpoint })' in js
    assert "Complete notification setup" in js


def test_install_cta_is_in_the_primary_header_not_hidden_in_a_disclosure():
    html = (ROOT / "templates" / "voip.html").read_text(encoding="utf-8")
    header = html[html.index('<header class="voice-header">'):html.index("</header>")]
    push = html[html.index('id="push-settings-disclosure"'):html.index("</details>", html.index('id="push-settings-disclosure"'))]
    assert 'id="install-app"' in header
    assert 'id="install-app"' not in push
    assert 'id="install-device-status"' in html
    assert 'id="install-app-guidance"' in html


def test_installed_pwa_hides_install_recovery_copy_and_stays_in_app_context():
    html = (ROOT / "templates" / "voip.html").read_text(encoding="utf-8")
    js = (ROOT / "static" / "js" / "voip.js").read_text(encoding="utf-8")
    assert 'id="pwa-install-explanation" hidden' in html
    refresh = js[js.index("function refreshInstallControls()"):js.index("function setupInstallControls()")]
    assert 'const installExplanation = $("pwa-install-explanation")' in refresh
    assert "if (installExplanation) installExplanation.hidden = true" in refresh
    assert "you do not need to open it in a browser" in refresh


def test_device_alert_guidance_is_adaptive_and_uses_neutral_controls():
    html = (ROOT / "templates" / "voip.html").read_text(encoding="utf-8")
    js = (ROOT / "static" / "js" / "voip.js").read_text(encoding="utf-8")
    assert 'id="device-notification-guidance"' in html
    assert 'id="device-alert-detected"' in html
    assert 'id="test-device-alert"' in html
    assert 'id="test-android-alert"' not in html
    assert "function getDeviceNotificationContext()" in js
    for platform in ("Android", "iOS / iPadOS", "macOS", "Windows", "ChromeOS", "Linux"):
        assert f'platform === "{platform}"' in js
    assert "Choose a recognizable alert tone" in html
    assert "distinctive longer tone" in js
    assert "vibration" in html.lower()


def test_installed_android_pwa_explains_browser_and_app_notification_owners():
    html = (ROOT / "templates" / "voip.html").read_text(encoding="utf-8")
    js = (ROOT / "static" / "js" / "voip.js").read_text(encoding="utf-8")
    assert 'id="chrome-webapp-notice-guidance"' not in html
    guidance = js[js.index("function notificationPermissionRecoveryGuidance"):js.index("function isStandaloneDisplayMode")]
    assert "Site settings → Notifications" in guidance
    assert "check the sender shown by Android" in guidance
    assert "if it says NESS SUITE" in guidance
    assert "if it says " in guidance and "with the website address" in guidance
    assert "These are separate controls" in guidance
    assert "Settings → Apps → NESS SUITE → Notifications" in guidance
    assert "Do not assume the NESS SUITE app switch controls an alert sent by " in guidance
    assert "site settings" in guidance
    assert "sender that Android actually shows" in guidance
    assert "NESS SUITE is installed, but this alert may still be delivered by " in js
    assert "NESS SUITE or " not in js[js.index("function refreshDeviceNotificationGuidance"):js.index("function isStandaloneDisplayMode")]


def test_background_alert_test_is_not_tied_to_android_branding():
    html = (ROOT / "templates" / "voip.html").read_text(encoding="utf-8")
    js = (ROOT / "static" / "js" / "voip.js").read_text(encoding="utf-8")
    assert "Preview alert on this device" in html
    assert "async function testDeviceNotificationAlert()" in js
    assert "<strong>Preview alert on this device</strong> checks notification presentation without contacting the server." in html
    assert "testAndroidNotificationAlert" not in js
    assert "Android notification alert" not in js


def test_pwa_runtime_status_does_not_expose_missing_native_bridge_as_a_user_failure():
    js = (ROOT / "static" / "js" / "voip.js").read_text(encoding="utf-8")
    assert "Native call-alert integration is not present in this runtime." not in js
    assert "Installed web app. Background calls use permission for the NESS SUITE website, managed by " in js
    assert "browser-labelled alerts use the browser’s site settings" in js
    assert "Browser session. Background calls use the NESS SUITE website permission and push connection" in js
    assert "this app’s notification channel" not in js
    html = (ROOT / "templates" / "voip.html").read_text(encoding="utf-8")
    assert "The sender shown above a test alert identifies which settings control it." in html


def test_permission_block_hides_server_configuration_details_and_uses_user_gesture():
    js = (ROOT / "static" / "js" / "voip.js").read_text(encoding="utf-8")
    click_start = js.index('enable.addEventListener("click", () => {', js.index("async function setupPushControls"))
    click_end = js.index('    disable.addEventListener("click"', click_start)
    click_body = js[click_start:click_end]
    assert click_body.index("Notification.requestPermission()") < click_body.index("finishPushEnable(permissionRequest)")
    assert "No device permission has been requested" in click_body
    assert "VAPID key pair" not in click_body
    assert "Background call alerts are temporarily unavailable" in click_body
    assert "notificationPermissionRecoveryGuidance(getDeviceNotificationContext())" in click_body
    assert "Notifications are blocked for this NESS SUITE installation. Open device Settings" not in click_body


def test_pwa_install_does_not_silently_create_an_identity_in_standalone_context():
    js = (ROOT / "static" / "js" / "voip.js").read_text(encoding="utf-8")
    init_start = js.index("async function initializeIdentity()")
    init_end = js.index("function ", init_start + 20)
    init = js[init_start:init_end]
    assert "if (!saved && isStandaloneDisplayMode())" in init
    assert "await waitForStandaloneIdentityChoice()" in init
    assert 'const DB_NAME = "ness_voice_identity_v1"' in js
    assert 'const DB_NAME = "ness_voice_identity_v2"' not in js


def test_suite_toasts_are_top_anchored_and_respect_mobile_safe_area():
    css = (ROOT / "static" / "css" / "app.css").read_text(encoding="utf-8")
    block = css[css.index("#toasts {"):css.index("}", css.index("#toasts {"))]
    assert "top:" in block
    assert "bottom:" not in block
    assert "z-index: 10000" in block
    assert "env(safe-area-inset-top)" in css


def test_service_worker_only_focuses_the_voice_page_for_incoming_call_wakeup():
    sw = (ROOT / "static" / "service-worker.js").read_text(encoding="utf-8")
    assert "const APP_URL = '/voip'" in sw
    assert "const isVoicePage" in sw
    assert "clientUrl.pathname === voicePath" in sw
    assert "client.postMessage({ type: 'NESS_VOICE_WAKE', event_id: data.event_id })" in sw
    assert "self.clients.openWindow(APP_URL)" in sw
    assert "accept" not in sw.lower()


def test_suite_stylesheet_cache_buster_was_advanced_for_toast_safe_area_update():
    for page in (ROOT / "templates").glob("*.html"):
        text = page.read_text(encoding="utf-8")
        if "/static/css/app.css" in text:
            assert "/static/css/app.css?v=3" in text, page.name
            assert "/static/css/app.css?v=2" not in text, page.name


def test_android_notification_guidance_follows_the_actual_notification_sender():
    js = (ROOT / "static" / "js" / "voip.js").read_text(encoding="utf-8")
    start = js.index("function refreshDeviceNotificationGuidance()")
    end = js.index("function isStandaloneDisplayMode()", start)
    guidance = js[start:end]
    assert "This installed NESS SUITE window still uses " not in guidance
    assert "alert may still be delivered by " in guidance
    assert "check the sender shown by Android" in guidance
    assert "use device Settings → Apps → NESS SUITE → Notifications" in guidance
    assert "Do not assume the NESS SUITE app switch controls an alert sent by " in guidance
    assert "browser’s site settings" in guidance


def test_voice_has_separate_local_preview_and_real_background_delivery_test():
    html = (ROOT / "templates" / "voip.html").read_text(encoding="utf-8")
    js = (ROOT / "static" / "js" / "voip.js").read_text(encoding="utf-8")
    assert 'id="test-background-call-delivery"' in html
    assert 'id="test-device-alert"' in html
    assert "sends one real alert to this installation; it does not place a call" in html
    assert 'postSigned("/api/voip/push/test"' in js
    assert 'postSigned("/api/voip/push/test/status"' in js
    assert 'client_receipt === "posted"' in js
    assert "only you can verify that the alert appeared and that its sound and vibration worked" in html


def test_standalone_notification_guidance_does_not_claim_app_settings_own_web_push():
    runtime = (ROOT / "static" / "js" / "ness-suite-runtime.js").read_text(encoding="utf-8")
    guidance = runtime[runtime.index("function notificationPermissionGuidance()"):runtime.index("function ensureServiceWorker()")]
    assert "NESS SUITE website are blocked" in guidance
    assert "browser-labelled alerts use the browser’s settings" in guidance
    assert "alerts labelled NESS SUITE use that app’s device settings" in guidance
    assert "These controls are not interchangeable" in guidance
    assert "Notifications for the NESS SUITE website are blocked" in guidance
