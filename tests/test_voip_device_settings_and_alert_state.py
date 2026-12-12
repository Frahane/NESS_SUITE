from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_device_settings_modal_keeps_close_header_visible_and_scrolls_content_only():
    runtime = (ROOT / "static/js/ness-suite-runtime.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/ness-suite-runtime.css").read_text(encoding="utf-8")
    assert 'class="ness-suite-dialog-head"' in runtime
    assert 'id="ness-suite-close"' in runtime
    assert 'class="ness-suite-dialog-body"' in runtime
    assert ".ness-suite-dialog {" in css and "overflow: hidden" in css
    body_rule = css[css.index(".ness-suite-dialog-body {"):css.index("}", css.index(".ness-suite-dialog-body {"))]
    assert "overflow: auto" in body_rule
    assert "min-height: 0" in body_rule
    assert "-webkit-overflow-scrolling: touch" in body_rule
    close_rule = css[css.index(".ness-suite-dialog-close {"):css.index("}", css.index(".ness-suite-dialog-close {"))]
    assert "width: 44px" in close_rule and "height: 44px" in close_rule


def test_device_data_protection_is_plain_language_and_button_reflects_each_result():
    runtime = (ROOT / "static/js/ness-suite-runtime.js").read_text(encoding="utf-8")
    for phrase in (
        "Keep NESS SUITE information on this device",
        "Your saved information belongs to this device and app profile",
        "Keep my NESS SUITE data",
        "Enabled",
        "Saving preference…",
        "Not offered here",
        "Try again",
        "Asking your device to keep NESS SUITE information when storage space is low…",
    ):
        assert phrase in runtime
    # Internal storage diagnostics must not leak into the user-facing panel.
    panel_builder = runtime[runtime.index("function createPanel()"):runtime.index("function createPanel()") + 10000]
    assert "Device ID:" not in panel_builder
    assert "Local vault:" not in panel_builder
    assert "Origin:" not in panel_builder
    assert "function setStorageProtectionButton(state)" in runtime
    assert "Protect this device’s data" not in runtime
    assert "Protection enabled" not in runtime
    assert "APNs" not in runtime and "FCM" not in runtime
    assert "await navigator.storage.persist()" in runtime
    assert "setStorageProtectionButton('requesting')" in runtime
    assert "button.textContent = 'Saving preference…'" in runtime


def test_background_delivery_result_is_restored_from_server_after_reload():
    js = (ROOT / "static/js/voip.js").read_text(encoding="utf-8")
    assert 'async function restoreLatestBackgroundTest(endpoint)' in js
    assert 'postSigned("/api/voip/push/test/latest", { endpoint }' in js
    assert 'await restoreLatestBackgroundTest(subscription.endpoint)' in js
    assert "backgroundDeliveryHistoryEndpoint === endpoint" in js
    assert 'result.state === "received"' in js
    assert 'result.state === "display_failed"' in js
    assert 'result.state === "no_receipt"' in js
    assert "NESS SUITE could not retrieve the previous alert check." in js
    assert 'backgroundDeliveryHistoryState = result && result.found === true' in js
    assert 'Date.now() - backgroundDeliveryHistoryLoadedAt < 4000' in js


def test_incoming_call_ui_only_says_alert_ringing_after_a_real_alert_or_audio_start():
    js = (ROOT / "static/js/voip.js").read_text(encoding="utf-8")
    assert 'function markIncomingAlertRinging(source)' in js
    assert '"ALERT RINGING"' in js
    # A historical OS notification receipt is not proof that the ringtone is
    # currently audible. Keep background alert history distinct from in-app audio.
    assert 'inAppRingtoneActive' in js
    assert 'backgroundAlertPreviouslyPresented' in js
    assert 'BACKGROUND ALERT RECEIVED' in js
    assert 'Ringing in NESS Voice' in js
    assert 'markIncomingAlertRinging("audio")' in js
    mark_fn = js[js.index('function markIncomingAlertRinging(source)'):js.index('function openIncomingInviteUI(call)')]
    assert 'if (source === "system")' in mark_fn
    assert 'BACKGROUND ALERT RECEIVED' in mark_fn
    assert 'ALERT RINGING' not in mark_fn[mark_fn.index('if (source === "system")'):mark_fn.index('const detail =')]
    assert 'ALERT RINGING' in mark_fn[mark_fn.index('const detail ='):]
    assert 'pendingIncomingCall.pushAlertPostedAt > 0 && !activeIncomingRing' in js
    # Foreground takeover must acquire and renew a server-side presentation lease.
    assert 'startIncomingForegroundPresence(pendingIncomingCall)' in js
    assert 'NESS_VOICE_PUSH_WAKE_QUERY' in js


def test_voip_incoming_api_exposes_only_notification_service_post_receipt_for_alert_ringing():
    source = (ROOT / "voip.py").read_text(encoding="utf-8")
    start = source.index('@app.route("/api/voip/incoming", methods=["POST"])')
    end = source.index('@app.route("/api/voip/calls/<call_id>/accept"', start)
    route = source[start:end]
    assert "push_alert_posted_at" in route
    assert "r.stage='notification_posted'" in route
    assert "r.stage='handoff_notification_posted'" in route
    assert "notification_failed" not in route
