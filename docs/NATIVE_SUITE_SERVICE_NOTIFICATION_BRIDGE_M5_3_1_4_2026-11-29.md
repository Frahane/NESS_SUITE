# NESS SUITE — Native Suite Service Notification Bridge (M5.3.1.4)

## Scope of this increment
This increment adds the Android-side, allowlisted receiver/presenter foundation for ordinary NESS SUITE service notifications. It reuses the existing FCM `FirebaseMessagingService` entrypoint but keeps service alerts separate from incoming-call messages and PushKit/VoIP.

## Android changes
- New `SuiteNotificationContract`: allowlist of product/event pairs and locally authored title/body/route strings. No remote title/body or arbitrary route is accepted.
- New `SuiteNotificationPresenter`: dedicated Android notification channel, stable event-based notification ID, and exact-route pending intent.
- `IncomingCallMessagingService`: routes only payloads typed `ness_suite_notification` to the suite handler; existing VoIP branch remains separate. Validates event ID and bounded expiration, requires notification permission on Android 13+, and performs best-effort event-ID deduplication.
- `MainActivity`: notification destinations are accepted only from a fixed route allowlist and loaded relative to the build-time pinned HTTPS origin.
- Explicit AndroidX Core dependency for NotificationCompat.

## Important delivery limitation — NOT END-TO-END
Backend native Suite alert token registration, proof challenge/registration endpoint, service-event native outbox, fan-out to paired wallet devices, and provider dispatch have **not** been implemented in this increment. Existing native push token registration currently serves NESS Voice call alerts. Reusing that token is not proof that the native service-notification channel is consented, registered, or operational. Therefore this source increment is a receiver/presenter groundwork only; it does not claim TempMail/Burn/Pay/SSH/Storage/Wormhole native alerts are deliverable yet.

## Payload contract expected by the receiver (not yet emitted by backend)
`type=ness_suite_notification`, `service`, `event_type`, `event_id`, `expires_at`.
Payload excludes private content. Service and event must match the exact allowlist. `expires_at` must be in the future and no more than seven days ahead. User-facing text and route are chosen locally.

## Security posture
- FCM payload is a hint only, never authorization or proof of a business event.
- Unknown services/events are ignored.
- Payload cannot provide notification text, a URL, or an arbitrary route.
- Route is constrained to `/`, `/burn`, `/invoice`, `/ssh-access`, `/storage`, `/wormhole` and resolved against the build-time trusted HTTPS origin.
- Notifications are not displayed when Android 13+ notification permission is absent; background code does not prompt for permission.
- The existing Voice FCM call branch and APNs PushKit implementation are unchanged in purpose and behavior.

## Qualification status
- Source-level Node contract tests added.
- Android Gradle compilation and instrumented/device tests were not run in this environment (Android SDK/Gradle/device unavailable).
- Backend fan-out and token lifecycle gates remain blocking before end-to-end enablement.

## Next mandatory slice
M5.3.1.4A: implement a separate native Suite notification registration/proof lifecycle, consent and preferences, backend event outbox/fanout and provider dispatch, revocation, replay/dedupe and device delivery receipts. Do not activate broad native service alerting until that server contract is complete.

## Preservation report

Baseline files: 274; unchanged: 271; modified: 3; added: 5; deleted: 0; final total after report files: 280.

No baseline file was deleted. The native source receiver is **not end-to-end active** because server registration, native service notification outbox/fanout and APNs ordinary notification delivery are not yet implemented.
