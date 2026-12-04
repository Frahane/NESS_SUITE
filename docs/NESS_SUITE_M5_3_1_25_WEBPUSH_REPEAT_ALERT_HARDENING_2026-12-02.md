# NESS SUITE M5.3.1.25

## Web Push repeated call alerts and Termux/VPS parity

**Baseline:** M5.3.1.24  
**Date:** 2026-12-02  
**Status:** source implementation and local contract tests; live provider/device sound qualification remains required.

## 1. Objective

A one-shot background call notification is not sufficient for NESS Voice. The receiver needs repeated, visible attention while a call invitation remains valid, without requiring a native APK, Firebase project, or a permanently open browser tab. The implementation remains PWA/Web Push-first and uses the same Python/SQLite code on Termux and VPS/Linux.

## 2. Server-side delivery changes

- Initial incoming-call Web Push is retained as a metadata-minimal wake-up hint. It does not contain caller identity, call authority, SDP or WebRTC media.
- After a successful initial send, the existing `voip_push_outbox` row schedules reminders. Defaults: one initial notification plus four reminders, eight seconds apart.
- `NESS_VOIP_PUSH_REMINDER_INTERVAL_SECONDS` is clamped to 6..15 seconds. `NESS_VOIP_PUSH_REMINDER_MAX` is clamped to 0..4. A zero reminder count disables repeats.
- `reminder_count` and `reminder_next_at` are added through an additive SQLite migration. Existing databases and call records are preserved.
- Reminder rows are claimed inside `BEGIN IMMEDIATE` transactions and given a short lease. This prevents the same due reminder from being claimed concurrently by multiple app workers sharing the SQLite database.
- Every reminder re-checks the authoritative call state and ring expiry. Reminders stop when the call is accepted, declined, canceled, expires or otherwise leaves `ringing`. End-call cleanup also clears scheduled reminders.
- Push attempts remain separately recorded per subscription. Expired 404/410 endpoints are revoked; the sender never treats provider acceptance as proof that the OS displayed or sounded the alert.
- The maximum eight active subscriptions are sent concurrently with a hard worker cap of eight. Network threads never touch SQLite; the dispatcher records outcomes on its owning DB thread after provider calls finish. This keeps the worst-case fan-out within the existing outbox lease under normal timeout behavior.
- Provider calls retain HTTPS endpoint allow-listing, HIGH urgency, bounded TTL and a five-second per-request timeout.

## 3. Browser / Service Worker changes

- The Service Worker accepts the initial `alert_seq=0` event and bounded reminder sequence values only.
- All notifications for one invitation share one stable tag, preventing a notification stack. Reminder updates set `renotify=true`, asking supporting platforms to alert again when the existing notification is replaced.
- The notification remains visible/interactive where `requireInteraction` is supported. A best-effort vibration pattern is supplied; vibration support is not uniform and is not treated as proof of audible alert.
- If a browser rejects optional notification fields, the Service Worker retries the visible notification without vibration/renotify rather than losing the alert.
- Service Worker registration query versions were bumped so installed clients request the new code.

## 4. Audible alert contract — important limitation

The Web Notifications API does not define a cross-browser `sound` file or custom beep field. `silent:false` means the notification is not explicitly muted; it does not override the browser's notification channel, Android/iOS settings, device volume, silent mode, Do Not Disturb, vendor battery controls or user permission. `renotify` requests an alert on notification replacement, but the browser/OS may decline or coalesce that alert.

A Service Worker is event-driven and may be suspended between push events. It cannot reliably keep a Web Audio oscillator or HTML audio element running while the PWA is fully backgrounded. Thus this release requests repeated **system-default notification sounds** through repeated visible notifications; it cannot promise a custom `beep-beep` waveform or guaranteed continuous ringing while the PWA is suspended.

When NESS Voice is visible and its audio has been unlocked by a user gesture, the existing in-page Web Audio ringtone continues to provide the custom repeating ringtone. When the app is backgrounded, the default browser/OS notification sound and supported haptics are the only standards-based PWA alert path.

## 5. Termux and VPS operations

No platform-specific code path was added. Both deployments use the same `.env` contract and the same dispatcher. Existing VAPID public/private material, `NESS_VOIP_PUSH_STORAGE_KEY`, private env file and database must be preserved during a Termux-to-VPS migration. The VPS service must run a process that imports/registers the VoIP module so its dispatcher loop runs; restart the service after upgrading.

Default configuration in `.env.example` (one initial alert plus four reminders):

```dotenv
NESS_VOIP_PUSH_POLL_INTERVAL_SECONDS=2.5
NESS_VOIP_PUSH_REMINDER_INTERVAL_SECONDS=8
NESS_VOIP_PUSH_REMINDER_MAX=4
```

The values above do not replace the existing Web Push/VAPID setup wizard. Firebase/FCM is not required for this PWA route.

## 6. Validation

- Python compilation: `voip.py`, `tests/test_voip_push.py` — PASS.
- Service Worker syntax: `node --check static/service-worker.js` — PASS.
- Full Python regression suite: 574 passed, 9 skipped, 1 intentionally deselected (the packaging assertion requiring local Open Graph assets that are excluded from this release); 79 subtests passed. `tests/test_burn_download_quota.py` was excluded because `werkzeug.test` is unavailable in this build environment.
- Native/JavaScript regression suite: 98 passed, 0 failed.
- `python -m compileall` for changed Python modules and `node --check` for the Service Worker and changed JavaScript bundles: PASS.
- Targeted tests cover a due reminder, same event ID, incremented `alert_seq`, high urgency, no caller/call identifiers, persisted reminder counter, accepted-call cancellation, bounded configuration and concurrent eight-device fan-out without cross-thread SQLite use.
- Targeted configuration test verifies hard bounds and invalid-value defaults.
- No real push-provider delivery, Chrome/Android notification sound, iOS Home Screen PWA notification, Termux Doze or VPS production test was possible in this build environment. These are explicitly not counted as passed.

## 7. Key files changed

- `voip.py`
- `static/service-worker.js`
- `static/js/ness-suite-runtime.js`
- `static/js/voip.js` (Service Worker registration version)
- `templates/voip.html`
- `.env.example`
- `README.md`
- `tests/test_voip_push.py`
