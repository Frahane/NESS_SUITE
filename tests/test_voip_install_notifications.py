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
    assert "The browser did not record a permission choice" in js
    assert "Notification.permission" not in js[js.index("async function bootstrap()"):]


def test_ios_home_screen_requirement_is_explicit():
    html = (ROOT / "templates" / "voip.html").read_text(encoding="utf-8")
    js = (ROOT / "static" / "js" / "voip.js").read_text(encoding="utf-8")
    assert 'rel="apple-touch-icon"' in html
    assert "navigator.standalone === true" in js
    assert "Web Push requires a Home Screen web app on iOS/iPadOS 16.4 or later." in js
    assert "If your current browser does not provide this action, open the page in Safari" in js
    assert "Install NESS Voice on your Home Screen before enabling new notifications" in js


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


def test_permission_block_explains_server_gate_and_uses_user_gesture():
    js = (ROOT / "static" / "js" / "voip.js").read_text(encoding="utf-8")
    click_start = js.index('enable.addEventListener("click", () => {', js.index("async function setupPushControls"))
    click_end = js.index('    disable.addEventListener("click"', click_start)
    click_body = js[click_start:click_end]
    assert click_body.index("Notification.requestPermission()") < click_body.index("finishPushEnable(permissionRequest)")
    assert "No browser permission has been requested" in click_body
    assert "VAPID key pair" in click_body
    assert "Notifications are blocked by this browser or device" in click_body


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
