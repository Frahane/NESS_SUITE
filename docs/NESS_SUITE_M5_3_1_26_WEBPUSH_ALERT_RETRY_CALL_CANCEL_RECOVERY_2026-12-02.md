# NESS SUITE M5.3.1.26 — Web Push alert and call-cancel recovery

**Baseline:** M5.3.1.25  
**Date:** 2026-12-02  
**Target:** PWA/Web Push on Termux and VPS; no native build requirement  
**Status:** source changes and automated regression tests passed; physical-device acoustic qualification remains open.

## 1. Incoming-call alert behavior

- Default reminder spacing is reduced from 8 to 6 seconds.
- The initial alert plus up to four reminders remain bounded by the existing 45-second ringing lease and `NESS_VOIP_PUSH_REMINDER_MAX` (0..4).
- Each reminder is now a distinct notification arrival: the Service Worker enumerates existing call notifications, ignores duplicate or stale sequence numbers, closes the previous notification card for the same event, and creates a new notification tag containing the monotonically increasing alert sequence.
- `getNotifications()` failure degrades safely to normal notification display; it does not suppress the incoming alert.
- The tray does not accumulate one card per reminder: the previous card is closed before the new one is presented.
- A temporary provider failure no longer consumes a reminder slot. The same sequence is retried after a bounded four-second delay. The Service Worker suppresses a duplicate sequence while its notification remains present.
- Reminder attempts continue to be recorded per subscription and stale/expired subscriptions continue to be revoked by the existing delivery path.

## 2. Cancel-call recovery

### Client

- `postSigned()` accepts an optional client-side timeout using AbortController where available and a Promise-race deadline as a fallback.
- The outgoing pending-call cancellation request uses a 6.5-second deadline; authoritative status reconciliation uses a 5-second deadline.
- Caller status polling is single-flight per call, bounded by a 4.5-second deadline, and discards stale responses after the active call ID changes. A delayed status response from a prior call cannot tear down a newer call.
- If the first cancellation response is lost, the client reads authoritative server state. It accepts terminal state as completion and retries cancellation exactly once while the call remains `ringing` or `accepted`.
- If the call reached `connected` while the request was in flight, the client attempts the existing device/tab-bound end operation instead of misreporting a successful pre-connect cancellation.
- The cancel control always clears `disabled` and `aria-busy` in `finally`, even when another status poll closes `currentCall` first. Call teardown and call UI initialization also reset the button and label so a new call cannot inherit a stale disabled state.

### Server

- A cryptographically authenticated caller identity may cancel its own `ringing` or `accepted` call from a replacement tab/device. The original caller device/tab binding is no longer required for this account-level cancellation action.
- The original identity signature, call membership and caller-side authorization remain mandatory.
- Media signaling, heartbeat ownership and connected-call termination remain bound to the exact device/tab that owns the call.
- Repeating a cancellation after a prior successful cancellation returns the authoritative terminal state as an idempotent success. This covers the case where the database commit succeeded but the HTTP response was lost.

## 3. Environment compatibility

No new Firebase, APNs, Android SDK, Gradle or Apple Developer configuration is introduced. The code continues to use the existing VAPID Web Push setup and the same Python/SQLite implementation on Termux and VPS. Existing keys and database files must be preserved.

The recommended explicit settings are:

```dotenv
NESS_VOIP_PUSH_POLL_INTERVAL_SECONDS=2.5
NESS_VOIP_PUSH_REMINDER_INTERVAL_SECONDS=6
NESS_VOIP_PUSH_REMINDER_MAX=4
```

Existing values are not silently rewritten during deployment. To adopt the six-second default on an installation with an explicit old value, update that one `.env` setting and restart the service.

## 4. Platform limits

Web Push can deliver repeated visible notifications and request the operating system's normal sound/vibration on each new notification arrival. The Web Notifications API does not provide a portable custom audio asset or a continuously running audio session while a Service Worker is suspended. Therefore this release improves repeated system alert opportunities; it does not claim a guaranteed custom `beep-beep`, persistent ringing, full-screen wake, or hardware sound receipt.

Android notification channels are controlled by the user and can mute or downgrade sound/vibration. Recent Android versions can also apply cooldown to rapidly repeated notifications. Silent mode, Do Not Disturb, volume and vendor battery policy remain authoritative. Foreground Web Audio ringtone remains available when the page is visible and audio playback has been unlocked.

## 5. Automated qualification

- Targeted Python route, push and UI contracts: **53 passed** after the final focused change set.
- Full collectable Python suite: **576 passed, 9 skipped, 1 deselected**, plus 79 subtests.
  - `tests/test_burn_download_quota.py` remains excluded because `werkzeug.test` is absent in the audit environment.
  - The Open Graph packaging assertion is deselected because local `static/og/` assets were intentionally excluded from the supplied baseline archive, per project release policy.
- Node regression suite: **35 passed** after adding a direct Service Worker harness test.
- Added Service Worker simulation verifies: initial sequence, reminder replaces prior card with a fresh tag, duplicate sequence is ignored, stale sequence is ignored, and only one event card remains active.
- Added server route test verifies cross-device caller cancellation and idempotent retry after cancellation.
- Added delivery test verifies a temporary provider failure does not consume the reminder budget.
- Python compile checks and JavaScript syntax checks are required before packaging.

## 6. Release gate still open

The following still require the user's actual browser/phone and are not claimed as passed by source tests:

1. Chrome on the Infinix receives the initial push and all reminder sequences while locked in Doze.
2. The Android notification channel actually emits a sound for each fresh reminder (with sound, volume and DND settings enabled).
3. The Service Worker replaces the previous visible card without stacking cards.
4. Cancellation succeeds from the original tab and from a replacement tab/device.
5. Termux process-lifetime behavior and VPS service operation are both observed in their real deployments.

A notification provider HTTP 201 is evidence only that the push provider accepted the message; it is not proof that Android displayed or sounded it.
