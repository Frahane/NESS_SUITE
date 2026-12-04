# NESS SUITE M5.3.1.28 — Three-second Web Push ring alerts

**Baseline:** M5.3.1.27  
**Scope:** PWA Web Push alert cadence and vibration request hardening. No mandatory native build, FCM or APNs configuration added.

## 1. Requested behavior

The recipient must not be asked to keep the display awake. The existing Web Push background path is retained and strengthened:

- one initial incoming-call notification;
- up to fourteen reminder Push messages, scheduled every three seconds;
- one fresh notification identity per alert sequence;
- the previous card for the same call is closed before the newer card is posted, so the notification drawer does not accumulate fifteen copies;
- every alert requests the same vibration pattern `[300, 110, 300, 110, 480]` and `silent: false`;
- the next alert is scheduled only while the authoritative call state remains `ringing` and before the original 45-second invitation expiry;
- acceptance, rejection, cancellation, expiry, or a stale call state clears the reminder schedule.

Maximum per call: one initial alert plus fourteen reminders (fifteen alert attempts total) over the existing 45-second ringing lease. This is a bounded call alert sequence, not an indefinite background loop.

## 2. Server scheduling and delivery

`NESS_VOIP_PUSH_REMINDER_INTERVAL_SECONDS` defaults to `3` and is clamped to 3..15 seconds. `NESS_VOIP_PUSH_REMINDER_MAX` defaults to `14` and is clamped to 0..14. The durable dispatcher poll is clamped to 0.5..1 seconds so a legacy 2.5-second environment setting does not stretch the requested cadence. Termux and VPS use the same SQLite outbox and dispatcher code.

The server still:

- claims reminders inside `BEGIN IMMEDIATE` / conditional updates;
- never holds a SQLite write transaction across network I/O;
- sends to the bounded per-identity device set concurrently;
- retries transient delivery failures without consuming the reminder sequence;
- skips delivery when the call is no longer ringing or the event has expired;
- uses high Web Push urgency and a TTL bounded by the invitation expiry;
- leaves call authorization and WebRTC signaling outside the Push payload.

The three-second interval is a server-side scheduling target. Push-provider latency, network availability, device Doze policy, and browser execution can delay or batch actual device receipt; no Web Push sender can promise acoustic delivery at an exact wall-clock interval.

## 3. Service Worker presentation and haptics

Every accepted sequence uses a distinct tag containing the event ID and sequence number. The Service Worker retrieves active notifications for the same event, rejects a duplicate/stale sequence when a newer/equal card is still present, closes the previous card, and posts the next notification. All sequences use `silent: false` and the same vibration pattern.

If the first `showNotification()` call fails due to optional decoration, the fallback removes only `actions` and `badge`. It deliberately preserves the vibration request; the older fallback silently discarded haptics and defeated the requested call-alert behavior.

The Notification API exposes a vibration pattern as a request to the browser/OS. It does not expose a hardware vibration receipt, a custom system ringtone URI, Android notification channel controls, or a switch to bypass OS attention policies. A fulfilled `showNotification()` promise is not proof that sound or vibration physically occurred.

## 4. Android and browser limits

Android 15 and later may apply notification cooldown to repeated notifications, lowering their appearance, sound volume and vibration intensity for up to two minutes. Android documents an exemption for critical notifications with audio/haptic requirements, but a pure PWA cannot assign the native Android call-style category or mark a browser notification as that native critical-call class. This release therefore requests vibration on every Web Push and does not claim to override Android cooldown, notification channel configuration, volume, mute, Do Not Disturb, or OEM power policy.

Chrome has also documented user-engagement-based Push API rate limiting for sites that send many notifications without meaningful engagement. NESS bounds the alert train to a single active call, a maximum 45-second lease, and the existing call-attempt rate controls. These safeguards avoid an unbounded push loop; they do not override browser policy.

## 5. SQLite migration

`voip_push_client_receipts.alert_seq` previously had a `CHECK` constraint limiting sequences to 0..4. The migration widens it to 0..14 by rebuilding only the append-only diagnostics table inside a savepoint, copying existing rows, preserving IDs and uniqueness, and recreating the event index. Existing call, identity, subscription, token and ledger tables are untouched. The migration is idempotent and does not rotate VAPID or storage keys.

## 6. Environment

Recommended defaults in `.env.example`:

```dotenv
NESS_VOIP_PUSH_POLL_INTERVAL_SECONDS=1
NESS_VOIP_PUSH_REMINDER_INTERVAL_SECONDS=3
NESS_VOIP_PUSH_REMINDER_MAX=14
```

If an existing `.env` explicitly contains the previous values `2.5`, `6`, or `4`, update these three lines to the values above. No Firebase, APNs, APK, screen wake lock, or silent-audio keepalive is required for this PWA path.

## 7. Cache invalidation

- Service Worker registration query: `20261203-three-second-voice-alerts-v1`.
- `ness-suite-runtime.js`: `v=16`.
- `voip.js`: `v=53`.

The shared runtime version is bumped in the templates so existing clients fetch the updated Service Worker registration code.

## 8. Qualification

Automated checks cover:

- new 3-second/14-reminder configuration bounds;
- one-second maximum dispatcher polling;
- legacy SQLite receipt constraint migration and existing-row preservation;
- receipt API acceptance of alert sequence 14;
- final reminder sequence 14 clearing the next schedule;
- active notification card replacement and deduplication;
- vibration requested on the initial alert and every reminder;
- fallback notification retaining the vibration option;
- page handoff and Push while a Voice page is open.

Physical qualification remains mandatory on the target Infinix: record actual vibration and sound at the initial notification and subsequent reminders while the display is off and Doze is active. Android 10 on the supplied device context does not include Android 15's platform notification cooldown, but device-specific channel and power behavior still needs a real test. A test harness cannot prove physical vibration or audible output.
