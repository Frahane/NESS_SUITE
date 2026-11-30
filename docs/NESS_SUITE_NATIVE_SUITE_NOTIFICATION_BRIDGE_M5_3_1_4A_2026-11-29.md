# NESS SUITE — M5.3.1.4A
## Native Suite Service Notification Bridge — Android FCM Registration & Server Dispatch

**Release date:** 2026-11-29  
**Baseline:** `NESS_SUITE_Native_Suite_Notification_Receiver_Foundation_M5_3_1_4_2026-11-29.zip`  
**Scope:** audit of M5.3.1.4 and completion of the Android ordinary-service-notification registration and dispatch path.

## 1. Executive audit

M5.3.1.4 supplied the Android-side receiver/presenter foundation. It did not, by itself, provide a complete native notification delivery path: the signed registration API, separate encrypted provider-token storage, native-specific outbox, provider dispatcher and synchronized device-revocation handling were missing from the receiver-only baseline.

The audit also identified implementation risks in the receiver/presenter contract:

- replay-guard eviction depended on `SharedPreferences.getAll()` iteration order, which is unspecified;
- event-derived notification IDs relied on `String.hashCode()`, which has collision risk;
- the receiver could persist a replay marker even when the operating system declined to present the notification;
- one generic channel prevented independent service-level notification controls;
- an ordinary native Suite token registration would otherwise survive a VoIP device revocation and continue occupying the active-token uniqueness constraint.

M5.3.1.4A addresses these source-level defects and completes the Android registration-to-provider-dispatch path. It does **not** claim live FCM delivery or iOS native alert parity.

## 2. Android registration and consent

The Android application now has a separate `NativeSuiteNotificationRegistrar`; it does not reuse the Voice call-alert registration as consent for product alerts.

The sequence is:

1. A native installation must already be paired to a NESS Voice identity.
2. The client checks the same-origin `/api/notifications/config` endpoint asynchronously, without blocking the UI thread.
3. The service-alert consent dialog appears only when the operator has configured the native Android transport and the local Firebase client is configured.
4. Every service checkbox starts unchecked. The user selects one or more of TempMail, Burn, Pay, SSH, Storage and Wormhole.
5. Product-specific Android notification channels are created for the selected services before registration, so their channel controls exist before the first event arrives.
6. Android 13+ notification permission is requested only after the service opt-in. Android 10 does not require the Android 13 runtime permission prompt.
7. The client obtains the current FCM token, hashes it locally, signs a challenge request with the already-paired Android Keystore identity, then signs the registration response.
8. The raw FCM token is transmitted only over the configured HTTPS origin. It is not stored in Android preferences or logged by this code.

“Not now” and an empty selection defer the prompt for seven days rather than permanently locking the user out of the consent flow. The consent is independent from NESS Voice incoming-call alerts.

## 3. Signed server protocol

The following endpoints are mounted by `notifications.py`:

- `POST /api/notifications/native/challenge`
- `POST /api/notifications/native/register`
- `POST /api/notifications/native/revoke`

All request schemas use exact-key validation. The paired device must be active and its platform must match the provider (`android → fcm`, `ios → apns`). Proofs are domain-separated and signed by the existing paired P-256 device identity. Challenge lifetime is 120 seconds; timestamps are bounded to ±120 seconds; nonces are unique per device and pruned after the replay window.

The signed protocol binds:

- paired wallet and device identity;
- provider and token SHA-256;
- canonical sorted service-preference SHA-256;
- consent version `suite-alerts-v1`;
- one-use challenge or revocation nonce.

The service-preference hash now canonicalizes the service list before hashing. The same preference set therefore has the same cryptographic representation regardless of input ordering.

## 4. Token storage

Native provider tokens are encrypted with AES-256-GCM using the dedicated operator secret:

`NESS_NATIVE_SUITE_PUSH_STORAGE_KEY`

The key must be 32 random bytes encoded as unpadded URL-safe Base64. Associated data binds the envelope to its provider and native device ID:

`NESS-SUITE-NATIVE-PUSH-v1:{provider}:{device_id}`

This key is deliberately separate from the existing Web Push auth-secret key and from all wallet/NCH secrets. Losing it makes stored native provider tokens undecryptable; rotating it requires a controlled token re-enrolment/migration plan.

The active provider-token hash has a partial unique index. A provider token cannot be silently rebound to a different active installation.

## 5. Event outbox and dispatch semantics

`enqueue_notification()` now evaluates Web Push and native Suite registrations independently. Lack of VAPID configuration no longer prevents a native device from receiving a queued service event, and native provider failures do not affect the underlying business transaction.

The native outbox is written in the same database transaction as the business event. It supports deduplication by `(device_id, dedupe_key)`, leases, expiration, bounded retries and an attempt ledger.

The dispatcher re-reads the active registration and current service preferences immediately before sending. If consent no longer includes the event's service, the event is suppressed. Provider tokens are decrypted only for the send operation.

The terminal state is deliberately named `provider_accepted`, not `delivered` or `presented`. FCM/APNs accepting an HTTP request does **not** prove that the device received or displayed it. Device delivery/presentation receipts are not yet implemented.

Transient provider failures retry with bounded backoff. Invalid provider tokens invalidate the registration. Pending events for revoked devices are suppressed.

## 6. Device revocation consistency

The existing authenticated VoIP native-device revocation route now revokes the separate Suite service-alert registration in the same database transaction and suppresses that device's pending/sending Suite outbox entries. This closes the cross-module revocation gap identified during the audit and releases the active-token uniqueness constraint.

This does not repurpose the Voice provider token or the iOS PushKit channel. PushKit remains exclusively for genuine VoIP calls.

## 7. Provider transports

### Android / FCM

The provider transport sends **data-only**, normal-priority FCM v1 messages. The receiver allowlists the service/event pair and validates the event ID and expiration. Notification copy and deep-link destination are authored locally by the Android application; push payload fields cannot inject title, body, URL or arbitrary route content.

Each service has its own Android notification channel. The receiver's dedupe marker is persisted only after `NotificationManager.notify()` reports success. Event-derived notification IDs use a SHA-256 prefix rather than `String.hashCode()`. Replay-guard pruning is timestamp ordered, not map-iteration ordered.

### iOS / ordinary APNs

A generic ordinary-APNs sender is included in the transport module, using `apns-push-type: alert`; it never uses PushKit. However, the iOS ordinary APNs token enrollment, native receiver, notification category and tap routing are not implemented in this tranche. The public config therefore continues to report `native_ios_service_notifications: false`.

## 8. Configuration

The `.env.example` now documents:

- `NESS_NATIVE_SUITE_PUSH_STORAGE_KEY`
- `NESS_FCM_PROJECT_ID`
- Google Application Default Credentials / workload identity requirements for the Firebase Cloud Messaging API
- reserved APNs configuration variables for the future iOS tranche

The dispatcher is started only when at least one supported transport is configured. After changing provider credentials or the encryption key, restart the application workers.

## 9. Audit verdict and remaining gates

| Area | Status |
|---|---|
| M5.3.1.4 Android receive/present source | Audited and hardened |
| Explicit product-by-product consent | Implemented in Android source |
| Same-origin server transport preflight | Implemented |
| Device-bound signed challenge/register/revoke | Implemented in server + Android source |
| Dedicated encrypted FCM token storage | Implemented |
| Native transactional outbox | Implemented |
| FCM v1 provider sender | Implemented in source |
| Provider-accepted vs device-delivered distinction | Explicitly enforced |
| Device revocation invalidates Suite registration | Implemented transactionally |
| Android per-product notification channels | Implemented |
| iOS ordinary APNs enrollment/receiver | Not implemented; explicitly disabled |
| Actual FCM provider send | Not executed in this environment |
| Android Gradle build / APK | Not executed; Gradle/Android SDK unavailable |
| Physical Android 10 notification test | Not executed |
| Device delivery/presentation receipt | Not implemented |

The iOS channel must be completed before claiming native notification parity. Android must be built and exercised on a physical device with real Firebase credentials before production qualification.

## 10. Automated verification

- Python: `302 passed, 2 skipped, 68 subtests passed`, excluding `tests/test_burn_download_quota.py` because `werkzeug.test` is unavailable in this environment.
- Node: `66 passed, 0 failed`.
- Python bytecode compilation: passed for `notifications.py`, `voip.py`, `app.py`, `native_suite_push_delivery.py` and the notification tests.
- The registration/challenge/replay/revocation route flow was exercised with a controlled route/SQLite harness; the test verifier is stubbed and does not replace a physical KeyStore/ECDSA qualification.
- Dispatcher acceptance, retry and service-consent suppression were exercised with a mocked provider. No real FCM/Google API request was made.
- Native Android Gradle compilation, Android 10 hardware delivery and iOS build were not executed.

## 11. Invariants preserved

- `nativeWebRTCMedia = false` remains unchanged.
- Server `engine=native` remains denied (`403`).
- WebView continues to own production-call media.
- PushKit remains VoIP-only.
- NCH ledger, payment accounting and xPub implementation were not modified.
- No baseline file was deleted.


## 12. Baseline preservation

SHA-256 inventory comparison against the M5.3.1.4 source archive:

- Baseline files: **279**
- Modified files: **13**
- New files: **4** (Android registrar, provider transport, release report and report JSON)
- Deleted files: **0**
- Final files: **283**

The `NativeWebRtcEngine`, `NativeWebRtcCallSession`, M150 API validator, dependency lock and Android WebRTC qualification runner were hash-identical to the M5.3.1.4 baseline. `nch_xpub.py`, `payment_intents.py` and `payment_security.py` were also hash-identical.
