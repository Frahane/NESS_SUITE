# NESS SUITE M5.3.1.34 — NESS Voice Background/Foreground Alert Coordination

## Scope

This release closes two call-presentation gaps in the PWA Web Push path:

1. The caller did not receive the callee's Service Worker notification-post receipt in the call-status response, even though the receipt was already persisted by the server.
2. Background Push reminders could continue competing with a visible NESS Voice incoming-call screen because the server had no short-lived foreground-presentation ownership lease for that invitation.

The release remains PWA-first. It does not add a native APK requirement, Firebase dependency, APNs dependency, Screen Wake Lock, or silent-audio keepalive. Termux and VPS use the same SQLite-backed server paths.

## Caller-side alert acknowledgement

`POST /api/voip/calls/<call_id>/status` now exposes caller-only presentation observations:

- `recipient_push_alerted`
- `recipient_push_alerted_at`
- `recipient_push_alert_seq`
- `recipient_foreground_active`
- `recipient_ring_audio_active`
- `recipient_alert_state`

`recipient_alert_state` distinguishes `pending`, `background_alerted`, `foreground_active`, `presented`, and `ringing` (actual in-page audio lease). Callee responses do not expose the caller-facing alert diagnostics.

The latest posted receipt is selected as one row ordered by receipt time and ID. Its timestamp and sequence are therefore consistent even when reminders arrive out of order; separate `MAX()` values are not combined.

The caller UI reports:

- `CALLING` while there is no recipient-side presentation evidence;
- `DEVICE ALERTED` after the Service Worker reports that the notification manager accepted `showNotification()`;
- `RECIPIENT IN NESS VOICE` while a visible Voice page owns the invitation;
- `RINGING · NESS VOICE` only while the recipient's foreground audio lease is active.

These signals do not prove that a person heard the sound or felt vibration.

## Foreground presentation lease

A new `voip_call_foreground_sessions` table records a call-, device- and tab-bound foreground lease. The lease lifetime is nine seconds and the visible page renews it every three seconds. This is deliberately short and server-expiring: if the page freezes, crashes, loses connectivity or is terminated, the lease naturally expires and background Web Push can resume.

The lease is separate from the Web Audio lease. A visible incoming-call UI can own presentation even when the user has not enabled in-page audio. This avoids treating a historical notification receipt as active audio output.

The callee-only endpoint is:

`POST /api/voip/calls/<call_id>/foreground-presence`

Actions are `start`, `heartbeat`, and idempotent `stop`. The endpoint requires the authenticated NESS Voice identity plus the registered device and tab context. It accepts only the callee for a call that remains `ringing`.

While a valid foreground lease exists:

- pending initial Push dispatch is deferred;
- due reminder claims are deferred without consuming a reminder sequence;
- the next eligible background alert is scheduled after the normal reminder interval once foreground ownership ends or expires.

The dispatcher checks the lease both when selecting rows and immediately after claiming them. This covers the common claim/lease race. A Push already in network transit cannot be recalled, so the client-side rendezvous below is the final deduplication layer.

## Service Worker rendezvous

Before showing an incoming-call OS notification, the Service Worker asks a visible same-origin `/voip` window whether it is already presenting the matching event. It uses a one-shot `MessageChannel` request bounded by a timeout.

The page suppresses the OS notification only after all of these checks pass:

- the event ID matches the currently pending invitation;
- the incoming-call modal is visible;
- the page is visible and owns the active tab leadership;
- no other active call owns the media/call UI;
- the server accepts the foreground lease.

On confirmation, the Service Worker closes any already-posted notification for that event and records `foreground_suppressed`. If the page is absent, does not answer, has a different invitation, or cannot acquire the lease, the Service Worker keeps the OS notification fallback. This is fail-safe: uncertainty does not silently suppress the background alert.

When the page becomes hidden or is frozen, it hands off the invitation to the Service Worker, releases its lease and stops in-page audio. The lease also expires automatically if explicit release cannot run.

## Foreground and background presentation states

The incoming screen distinguishes historical background notification evidence from current foreground audio. A previously posted OS notification is labelled `BACKGROUND ALERT RECEIVED`, not `ALERT RINGING`. `ALERT RINGING` is reserved for an active in-page ringtone/audio presentation.

The foreground page does not generate a second OS notification merely because Web Audio cannot start while the page is visible. It keeps the incoming modal visible, reports the audio limitation, and pauses background reminders while the page owns the invitation. When the page is hidden, Web Push handoff resumes.

## Data migration and compatibility

The schema creates the foreground lease table idempotently. The push receipt schema adds the `foreground_suppressed` stage while preserving existing receipts and the 0..14 reminder sequence. SQLite migration is savepoint-safe and compatible with existing Termux/VPS databases.

No existing VAPID pair, subscription storage key, identity record, call history or local Open Graph asset needs to be regenerated or removed.

## Validation

Development-environment validation for this release:

- Python: 606 passed, 10 skipped, 79 subtests passed (with `tests/test_burn_download_quota.py` excluded because `werkzeug.test` is unavailable in this environment).
- Node.js: 44 passed.
- `node --check` for the modified Voice runtime and Service Worker: passed.
- Python compilation of the modified application modules: passed.
- Focused tests cover caller alert receipts, latest receipt ordering, caller-visible foreground lease state, authenticated callee-only lease actions, initial Push suppression, reminder suppression/resumption, Service Worker foreground handoff, fallback notification and closure of an already-posted notification.

Automated tests do not replace a physical end-to-end test. On-device validation is still required for Android Doze, browser Push-provider arrival timing, sound/vibration and a real two-identity call. A Service Worker receipt confirms that the browser accepted the notification presentation request; it does not prove audible output or human awareness.

## Service Worker presentation race hardening

Notification `showNotification()` and event-scoped close operations are serialized through one bounded Service Worker promise queue. This closes a race where a foreground takeover could close the current notification before an already-running `showNotification()` completed, allowing that notification to appear after the foreground UI had taken over.

The Service Worker maintains a short-lived foreground-owned event marker aligned to the same nine-second server lease. Foreground heartbeats renew the marker every three seconds. The marker expires automatically if the page freezes or is terminated, so it cannot suppress background alerts for the full call lifetime. An explicit page-to-system handoff removes the marker inside the same serialized queue before posting the OS notification. This also prevents a stale foreground marker from swallowing a later background handoff.
