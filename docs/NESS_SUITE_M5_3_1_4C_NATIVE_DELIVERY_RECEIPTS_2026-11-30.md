# NESS SUITE — M5.3.1.4C

## Native Service Notification Delivery Receipts & Lifecycle Hardening

**Date:** 2026-11-30  
**Baseline:** M5.3.1.4B — iOS Native Suite Notification Integration (APNs)  
**Scope:** Android FCM + iOS ordinary APNs; no PushKit changes; no Native WebRTC activation.

---

## 1. Purpose

M5.3.1.4B established ordinary APNs registration and routing alongside Android FCM. It still lacked a cryptographically authenticated, device-originated signal indicating that the native application callback had run or that a user had opened an alert.

M5.3.1.4C adds that telemetry without making a false claim about operating-system presentation.

The new acknowledgement vocabulary is deliberately narrow:

| Acknowledgement | Meaning | Does not prove |
|---|---|---|
| `received` | A supported native application callback executed for the event. | That Android/iOS rendered the alert, that a sound played, or that a human saw it. |
| `opened` | The user activated the notification and the trusted native tap callback ran. | That the destination loaded successfully or that the user read its content. |

`provider_accepted` remains the provider submission state. Device acknowledgements are stored separately and never rewrite the outbox state to a fabricated `delivered` or `presented` state.

### Platform-specific receipt boundaries

- **Android:** `FirebaseMessagingService.onMessageReceived` can emit `received` after the app callback validates a data-only FCM event and local service consent. This happens before the notification-permission/display checks, so it is specifically an application callback receipt, not OS presentation.
- **iOS:** `UNUserNotificationCenterDelegate.willPresent` emits `received` when the app is foregrounded and handles the alert. A background APNs alert can be displayed by iOS without the app callback running; in that case no `received` acknowledgement is claimed. A valid user tap emits `opened`.

This asymmetry is intentional and documented rather than concealed behind a misleading cross-platform status.

---

## 2. Server contract

### Endpoint

```http
POST /api/notifications/native/acknowledge
Content-Type: application/json
```

Exact request fields:

```json
{
  "device_id": "nd_…",
  "event_id": "…",
  "provider": "fcm",
  "ack_type": "received",
  "nonce": "…",
  "device_timestamp": 1796040000,
  "device_signature": "…"
}
```

`provider` must agree with the paired device platform (`fcm` for Android, `apns` for iOS). `ack_type` is restricted to `received` or `opened`; extra or missing fields are rejected.

### Signature domain

```text
NESS-SUITE-NATIVE-PUSH-ACK-v1
<wallet_id>
<device_id>
<event_id>
<provider>
<ack_type>
<nonce>
<timestamp>
```

The existing paired-device P-256 identity signs this domain-separated message. The server checks the active device identity, provider/platform binding, active Native Suite registration, current per-service consent, event ownership, event expiry, eligible outbox state, timestamp window, and one-time nonce.

The nonce is inserted in the same transaction as the receipt. Replays fail with HTTP 409. The endpoint is rate-limited independently.

### Persistence

New table:

```text
ness_native_suite_notification_receipts
```

Primary key:

```text
(event_id, device_id, provider)
```

It records `received_at`, `opened_at`, and `updated_at`. A direct `opened` acknowledgement also establishes `received_at`, while a later `opened` acknowledgement upgrades the existing receipt without losing the original receipt timestamp.

Receipts are retained for a bounded period and pruned by the existing native notification cleanup process. They do not modify `ness_native_suite_notification_outbox.state`.

### Eligibility

The event must belong to the device, remain unexpired, and be in `sending` or `provider_accepted`. `sending` is accepted because an app callback can race the provider worker's final database transition after the provider accepted the request. The transaction rechecks registration and service consent before persistence.

---

## 3. Android implementation

Files updated:

- `native/android/app/src/main/java/network/privateness/nesssuite/NativeDeviceIdentity.java`
- `native/android/app/src/main/java/network/privateness/nesssuite/NativeSuiteNotificationRegistrar.java`
- `native/android/app/src/main/java/network/privateness/nesssuite/IncomingCallMessagingService.java`
- `native/android/app/src/main/java/network/privateness/nesssuite/SuiteNotificationPresenter.java`
- `native/android/app/src/main/java/network/privateness/nesssuite/MainActivity.java`

The device identity signer validates the paired wallet/device IDs, provider, event ID, acknowledgement type, 24-byte nonce, and timestamp before signing. It uses the existing non-exportable Android Keystore identity; no signing operation is exposed to JavaScript.

Acknowledgements are persisted in a bounded local queue (maximum 64 entries). An `opened` event upgrades a queued `received` event. A single-thread executor serializes network delivery. Failed transmissions remain queued for the next lifecycle/re-registration trigger. The queue is cleared during unpairing and entries for deselected services are removed.

The presenter places only an allowlisted service identifier and event ID in the immutable PendingIntent. `MainActivity` checks that service, route, and event ID agree before emitting `opened`; payload-supplied URLs are never accepted.

---

## 4. iOS implementation

Files updated:

- `native/ios/NESS_SUITE/NativeDeviceIdentity.swift`
- `native/ios/NESS_SUITE/NativeSuiteNotificationRegistrar.swift`
- `native/ios/NESS_SUITE/AppDelegate.swift`

The signer reuses the paired P-256 identity held in Keychain/Secure Enclave, with a separate `NESS-SUITE-NATIVE-PUSH-ACK-v1` message domain. No APNs token or private key is exposed to the web layer.

Pending acknowledgements are stored in a bounded `UserDefaults` queue (maximum 64 entries), including the server event expiry, processed on the registrar's serial worker queue, and retried during subsequent registrar processing/foreground lifecycle. Transient network/429/5xx errors are retained; expired receipts and permanent 4xx rejections are discarded. Revoking a service removes its queued receipts; unpairing clears the entire queue because pending proofs belong to the previous device identity.

`willPresent` is the only `received` callback. The default notification tap action emits `opened` and routes through the static service/event allowlist. PushKit remains untouched and remains exclusively for genuine NESS Voice call invitations.

---

## 5. Security and lifecycle properties

- Device proof is separated from challenge, register, and revoke proofs by a dedicated signature domain.
- Request schema is exact; all event, device, nonce, provider, and acknowledgement values are bounded.
- Acknowledgements are accepted only for an active, paired, platform-matched device and an active Native Suite registration.
- Current product-level consent is rechecked inside the write transaction.
- Event ownership and expiry are checked server-side.
- One-time nonces prevent replay.
- Pending client queues are bounded and are purged on consent revocation/unpairing.
- Receipt persistence is orthogonal to provider delivery state.
- No `device_presented`, `delivered`, or human-attention state has been introduced.
- Ordinary APNs remains `apns-push-type: alert`; PushKit is not used for service notifications.
- Native WebRTC remains locked (`nativeWebRTCMedia = false`; `engine=native` remains HTTP 403).

---

## 6. Repository hygiene

The hardened root `.gitignore` and `native/.gitignore` from M5.3.1.4B are preserved. The release was staged in a disposable temporary Git repository so the archive contains only paths Git would stage. Local credentials, Firebase configuration, signing material, databases, uploads, caches, IDE state, Gradle/Android outputs, Xcode/DerivedData outputs, APK/AAB/IPA files, and local environment files remain excluded. Example configuration templates and reproducible dependency manifests remain tracked.

No `.git` directory, local credentials, build products, or runtime databases are included in the release archive. The existing repository itself was not initialized or rewritten.

---

## 7. Qualification

Executed in the available Linux environment:

| Check | Result |
|---|---:|
| Python syntax (`notifications.py`, `native_suite_push_delivery.py`) | Passed |
| Focused signed acknowledgement + registration tests | 2 passed |
| Python suite, excluding unavailable Burn quota test module | 310 passed, 2 skipped, 79 subtests passed |
| Native Node.js test suite | 76 passed, 0 failed |
| Swift frontend parse | Passed |
| Git ignore / staging policy | Validated in a disposable Git repository |
| Release archive integrity | Verified |

The following are **not** qualified in this environment:

- `tests/test_burn_download_quota.py` collection: `werkzeug.test` is unavailable.
- Android Gradle build: Gradle and Android SDK are unavailable.
- iOS Xcode build/signing: `xcodebuild` and Apple SDK are unavailable. `swiftc -frontend -parse` checks parsing only; it is not an iOS typecheck or build.
- Physical Android 10, iPhone, FCM, and APNs tests: no devices/provider credentials were available.
- A signed end-to-end proof using the actual Android Keystore or iOS Keychain/Secure Enclave has not been executed here.

**Release status:** source implementation + automated server/static qualification. Not a physically qualified production release.

---

## 8. Next gate

M5.3.1.4D should be a platform qualification and operational diagnostics phase, not an assumption of success. It must build signed artifacts in the proper Android/Xcode toolchains, execute real FCM/APNs registration and signed acknowledgement round-trips, and verify foreground/background/tap behavior, network loss, token rotation, service deselection, unpairing, process restart, and retry queue bounds on physical devices.
