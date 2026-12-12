from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


def test_payment_qr_frame_is_not_destroyed_by_modal_open():
    app = read("static/js/app.js")
    assert '$("#pay-qr-frame").empty()' in app
    assert '$("#pay-qr-wrap").empty();' not in app
    assert "function renderPayQr(address)" in app
    assert "renderPayQr(data.pay_address);" in app
    assert 'errorCorrectionLevel: "H"' in app


def test_voice_identity_qr_has_small_branded_centre_and_high_correction():
    js = read("static/js/voip.js")
    assert 'errorCorrectionLevel: "Q"' in js
    assert 'ness-suite-mark-96.png' in js
    assert 'const plate = 40;' in js
    assert "ctx.drawImage(mark" in js


def test_native_call_wake_path_is_bounded_and_display_is_authorized():
    manifest = read("native/android/app/src/main/AndroidManifest.xml")
    service = read("native/android/app/src/main/java/network/privateness/nesssuite/NativeCallAlertService.java")
    activity = read("native/android/app/src/main/java/network/privateness/nesssuite/MainActivity.java")
    assert "android.permission.WAKE_LOCK" in manifest
    assert "PARTIAL_WAKE_LOCK" in service
    assert "Math.min(90_000L" in service
    assert "FLAG_ONE_SHOT" in service
    assert "consumeFullScreenWakeIntent(this, intent)" in activity
    assert "setShowWhenLocked(validIncoming)" in activity
    assert "setTurnScreenOn(validIncoming)" in activity


def test_native_push_prerequisites_are_explicit_and_actionable():
    native_readme = read("native/README.md")
    preflight = read("native/scripts/preflight.mjs")
    assert "google-services.json" in native_readme
    assert "NESS_FCM_PROJECT_ID" in native_readme
    assert "GOOGLE_APPLICATION_CREDENTIALS" in native_readme
    assert "--require-android-push" in preflight
    assert "Android native push disabled" in preflight


def test_native_diagnostics_normalize_android_flat_payload():
    bridge = read("static/js/ness-platform-bridge.js")
    assert "isObject(raw.diagnostics) ? raw.diagnostics : raw" in bridge
    assert "input.pushRegistrationState" in bridge
    assert 'input.notificationPermission === "boolean"' in bridge
    assert "batteryOptimizationExempt" in bridge


def test_invoice_payment_qr_has_local_generation_error_and_race_handling():
    js = read("static/js/invoice.js")
    html = read("templates/invoice.html")
    assert "function renderInvoicePaymentQr(address)" in js
    assert "QRCode.toDataURL(normalizedAddress" in js
    assert "var invoiceQrRequestSequence = 0;" in js
    assert "image.onerror = function ()" in js
    assert 'id="pay-qr-status"' in html
    assert '/static/vendor/qrcode-1.5.3.min.js' in html


def test_android_ringer_mode_diagnostic_matches_bridge_contract():
    activity = read("native/android/app/src/main/java/network/privateness/nesssuite/MainActivity.java")
    bridge = read("static/js/ness-platform-bridge.js")
    assert 'result.put("ringerMode"' in activity
    assert 'result.put("ringMode"' not in activity
    assert 'const rawRinger = input.ringerMode;' in bridge
    assert 'notificationChannelSoundEnabled' in activity
    assert 'notificationChannelVibrationEnabled' in activity


def test_call_push_is_sent_high_priority_for_doze_wakeup():
    delivery = read("native_push_delivery.py")
    receiver = read("native/android/app/src/main/java/network/privateness/nesssuite/IncomingCallMessagingService.java")
    service = read("native/android/app/src/main/java/network/privateness/nesssuite/NativeCallAlertService.java")
    assert '"priority": "HIGH"' in delivery
    assert 'RemoteMessage.PRIORITY_HIGH' in receiver
    assert 'startForegroundService(intent)' in service
    assert 'PARTIAL_WAKE_LOCK' in service
    assert 'setFullScreenIntent(fullScreenIntent' in service


def test_native_call_notification_uses_private_ness_brand_assets():
    service = read("native/android/app/src/main/java/network/privateness/nesssuite/NativeCallAlertService.java")
    small = ROOT / "native/android/app/src/main/res/drawable-nodpi/ness_voice_notification_small.png"
    large = ROOT / "native/android/app/src/main/res/drawable-nodpi/ness_voice_notification_large.png"
    assert small.is_file() and large.is_file()
    assert ".setSmallIcon(R.drawable.ness_voice_notification_small)" in service
    assert ".setLargeIcon(BitmapFactory.decodeResource" in service


def test_android_shell_version_is_bumped_for_required_reinstall():
    gradle = read("native/android/app/build.gradle")
    assert "versionCode 2" in gradle
    assert "versionName '0.2.1'" in gradle


def test_native_full_screen_nonce_is_not_allocated_when_policy_denies_it():
    service = read("native/android/app/src/main/java/network/privateness/nesssuite/NativeCallAlertService.java")
    assert "Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q && canUseFullScreenIntent(context)" in service
    assert "setFullScreenIntent(fullScreenIntent(context, callId, eventId, expiresMs), true)" in service


def test_browser_webpush_and_native_android_fcm_are_documented_as_separate_transports():
    env = read(".env.example")
    docs = read("native/README.md")
    assert "distinct from the native Android APK call-wake path" in env
    assert "does not contain `IncomingCallMessagingService`" in docs
    assert "NESS_VOIP_NATIVE_PUSH_STORAGE_KEY" in docs
    assert "GOOGLE_APPLICATION_CREDENTIALS" in docs


def test_push_capable_debug_build_has_fail_closed_firebase_preflight():
    package = read("native/package.json")
    assert '"build:android:debug:push"' in package
    assert "--require-android-push" in package


def test_payment_qr_uses_inline_svg_with_canvas_fallback_and_cache_bust():
    app = read("static/js/app.js")
    html = read("templates/index.html")
    css = read("static/css/app.css")
    assert "_parseGeneratedPaymentQrSvg" in app
    assert 'QRCode.toString(' in app
    assert 'QRCode.toCanvas(canvas, addr, options)' in app
    assert 'button.addEventListener("click"' in app
    assert 'app.js?v=17' in html
    assert 'app.css?v=6' in html
    assert '.pay-qr-frame svg' in css
    assert 'data:image/svg+xml' not in app


def test_payment_hash_is_validated_as_a_complete_fiber_txid_before_network_request():
    app = read("static/js/app.js")
    html = read("templates/index.html")
    assert '/^[0-9a-f]{64}$/i.test(tx)' in app
    assert 'complete 64-character transaction hash' in app
    assert 'maxlength="64"' in html
    assert 'aria-describedby="tx-hash-help"' in html
    assert 'app.js?v=17' in html
