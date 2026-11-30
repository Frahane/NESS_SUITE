# NESS SUITE — Native Push Delivery Foundation (M4.1 / M4.2)

**Date:** 26 November 2026  
**Status at the M4.1/M4.2 checkpoint:** Server-side provider dispatch source implemented. The subsequent M4.3/M4.4 increment adds Android receive/alert and Apple PushKit/CallKit source; credentials, compiled release binaries and physical-device qualification remain open. See `NESS_SUITE_NATIVE_CALL_ALERT_ENGINE_M4_3_M4_4_2026-11-26.md` for the superseding platform state.

## Scope delivered

This milestone adds an independent per-device native delivery state machine in `native_push_delivery.py`. It is deliberately separate from Web Push's outbox state: a Web Push failure or exhausted Web Push retry budget does not suppress an eligible native target. Native targets are materialized idempotently from live call outbox events and active paired devices with an encrypted provider token.

The worker:

- Claims bounded batches transactionally.
- Reclaims stale `sending` claims after a bounded lease.
- Rechecks the authoritative call state and ringing deadline immediately before dispatch.
- Computes a TTL bounded by both outbox expiry and call ringing expiry (maximum 45 seconds).
- Retries transient provider failures with bounded exponential delay and a three-attempt ceiling.
- Stops dispatch to invalid tokens and clears their encrypted token association.
- Stores provider status and exception class only; it never logs raw tokens, payload credentials or provider response bodies.
- Never changes call state, accepts a call, or claims device delivery/audibility.

## FCM HTTP v1

`fcm` uses Google OAuth credentials through Application Default Credentials / workload identity and the FCM HTTP v1 endpoint. Messages are data-only, Android priority HIGH, with TTL bounded to the call's remaining lifetime. The required operator setting is `NESS_FCM_PROJECT_ID`; credentials should be supplied through workload identity or a protected service-account environment, never committed to the repository.

Provider HTTP acceptance is not evidence that Android received the message or displayed a notification. A native Firebase Messaging service, notification channel, runtime notification permission handling and signed device receipt are separate work and are not declared complete here.

## APNs PushKit VoIP

A regular APNs device token is not a PushKit VoIP token. M3's existing `apns` provider remains accepted for compatibility but is intentionally not dispatched by this call-alert worker. The worker dispatches only `apns_voip`, which must represent a PushKit VoIP token.

The APNs provider uses HTTP/2, ES256 provider JWT authentication, `apns-push-type: voip`, priority 10, a bounded expiration and the exact topic `<paired app_id>.voip`. A configured topic mismatch fails closed. Sandbox mode is explicit. The required operator settings are:

- `NESS_APNS_AUTH_KEY_PATH`
- `NESS_APNS_KEY_ID`
- `NESS_APNS_TEAM_ID`
- `NESS_APNS_VOIP_TOPIC` (must exactly equal the paired app ID plus `.voip`)
- `NESS_APNS_USE_SANDBOX`

No PushKit token acquisition or iOS PushKit callback is implemented in this milestone.

## Database

`voip_native_push_delivery` stores one row per `(event_id, device_id)` with `pending`, `sending`, `accepted`, `invalid`, `dead` or `expired` state. The composite primary key makes materialization idempotent. The row is operational delivery state, not a call-history record or an audibility assertion.

## Important limitations

- FCM/APNs provider credentials are not present and no live provider request was made.
- Android Firebase Messaging SDK/service, token refresh callback and notification presentation are not implemented.
- iOS PushKit registration/delegate and CallKit are not implemented.
- `apns` ordinary tokens are not used for VoIP; use `apns_voip` only after actual PushKit acquisition is implemented.
- App attestation (Play Integrity / App Attest), build signing, native SDK compilation and physical device tests remain mandatory before production dispatch.
- The existing native hosts must continue to advertise native push registration and call alerts as unavailable until the full platform presentation path exists.

## Verification

- Full available Python suite excluding `tests/test_burn_download_quota.py`: 254 passed, 2 skipped, 67 subtests passed.
- Native Node suite: 21/21 passed.
- Dedicated provider delivery tests: included in the Python total.
- No live FCM/APNs credentials or requests were used.
- No Android/iOS binary was built and no physical device test was performed.
