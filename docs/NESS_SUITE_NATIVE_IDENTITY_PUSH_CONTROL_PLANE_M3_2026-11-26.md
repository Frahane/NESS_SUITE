# NESS SUITE — Native Identity & Push Control Plane (M3)

**Date:** 26 November 2026  
**Project:** NESS SUITE / NESS Voice / Platform Bridge  
**Status:** Source implementation and automated server/adapter tests completed; native provider SDK integration and platform build qualification remain open.

## 1. M3 objective

M3 adds an independent, per-installation native device identity without copying, replacing or deriving the existing NESS Voice identity. The existing Voice P-256 identity continues to authorize the account-level pairing request. A second P-256 key, owned by the Android/iOS installation, proves possession of that installation's private key.

The private device key is never sent to JavaScript, IndexedDB or the server. Android stores the signing key in Android Keystore. Apple prefers a non-exportable Secure Enclave key; on devices without Secure Enclave support, the fallback is a software CryptoKit P-256 key stored as device-only Keychain-protected data and loaded into the app process for signing. That fallback is not equivalent to a Secure Enclave key and is not described as non-exportable hardware storage. JavaScript receives only the public JWK, stable device identifier, diagnostic fingerprint and narrowly-scoped signatures over fixed protocol messages.

## 2. Implemented native identity

### Android

`native/android/app/src/main/java/network/privateness/nesssuite/NativeDeviceIdentity.java`

- Generates a P-256 signing key in Android Keystore.
- Uses SHA-256 with ECDSA.
- Exposes the public key as a canonical P-256 JWK.
- Converts Android's DER ECDSA output to the protocol's fixed-width 64-byte `r || s` signature representation.
- Detects whether the key is inside secure hardware where Android exposes that diagnostic.
- Fails closed if the Keystore security-level query cannot be completed or the Keystore entry is inconsistent.
- Separates read-only lookup from explicit key creation.

The returned `android_keystore_hardware` / `android_keystore_software` value is a client-reported diagnostic property, not server-verifiable attestation. This implementation does not claim StrongBox, TEE provenance or Play Integrity.

### Apple

`native/ios/NESS_SUITE/NativeDeviceIdentity.swift`

- Uses CryptoKit P-256 signing.
- Prefers `SecureEnclave.P256.Signing.PrivateKey` when available.
- Uses a software CryptoKit P-256 key stored as device-only Keychain data if Secure Enclave support is unavailable.
- Stores the non-exportable Secure Enclave key representation or the fallback software key material under `AfterFirstUnlockThisDeviceOnly` protection. The fallback is protected at rest by Keychain, but the app process can load its raw key material to sign; it is not a Secure Enclave guarantee.
- Exposes only the public JWK and fixed-format signature.
- Does not silently downgrade a previously stored Secure Enclave key to software if the existing representation is invalid.
- Fails closed on an ambiguous Keychain duplicate-key race rather than returning a key that differs from the persistent key.

No App Attest assertion or remote hardware attestation is generated. Secure Enclave availability is not represented as proof of app integrity.

## 3. Pairing protocol

The server-side implementation is in `voip.py`; the client-side native method surface is in `static/js/ness-native-host-adapter.js`, Android `MainActivity.java` and iOS `NESSMainViewController.swift`.

1. The PWA/native WebView sends a normal NESS Voice identity-authenticated `POST /api/voip/native/pair/begin` request containing platform, exact app ID, app version, public JWK and a diagnostic key-storage claim.
2. The server validates the operator's exact platform allowlist, canonical P-256 public key and device-key binding. It derives a deterministic `nd_...` identifier and stores only a hash of a random 256-bit, 120-second challenge.
3. The native host signs the fixed ASCII message:

   `NESS-VOICE-NATIVE-PAIR-v1
<wallet_id>
<device_id>
<challenge_id>
<challenge>
<expires_at>`

4. The WebView submits that signature in `POST /api/voip/native/pair/complete`, again authenticated by the existing Voice identity.
5. The server verifies both proofs, consumes the challenge inside an immediate transaction and associates the installation with one Voice identity.

A device key already bound to a different wallet cannot be rebound. There is a hard maximum of eight active native installations per Voice identity. Replaying an expired or consumed challenge is rejected.

There is no generic native signing oracle. The host permits only the exact pairing method and exact payload shape.

## 4. Device inventory and revocation

- `POST /api/voip/native/devices` returns a bounded inventory of this identity's installations. It never returns the raw push token or ciphertext.
- `POST /api/voip/native/devices/<device_id>/revoke` revokes an installation, clears provider/token material, consumes outstanding proof challenges and deletes outstanding pairing challenges.
- `POST /api/voip/native/device/push-token/revoke` removes only the push association while retaining the paired device.

The UI surfaces this inventory only in the integrated native shell. Pairing is an explicit action; boot-time identity inspection is read-only.

## 5. Native push-token control plane

The server endpoints support a future FCM/APNs client without pretending that the provider SDK is already integrated:

- `POST /api/voip/native/device/proof-challenge` issues a one-use challenge for a platform-matched provider token hash or a bounded receipt context. The interactive path may be authorized by the existing Voice identity. A background-native path may instead be authorized by the paired device key using a fixed-schema request signature, a 24-byte random nonce and a timestamp within 120 seconds. Request nonces are persisted and unique per device to reject replay.
- `POST /api/voip/native/device/push-token` requires a signature from the paired device key over the Voice wallet binding, device, one-use challenge, expiry, provider and SHA-256 token digest. The final submission does not require the Voice private key or a live WebView; after pairing, a native process can request a fresh registration challenge itself.
- Only `fcm` is accepted for Android and only `apns` for iOS.
- Cleartext tokens are never returned. The device inventory exposes only provider and update time.
- Duplicate active provider tokens are rejected by a database uniqueness constraint.

The device-authorized challenge-request signature uses the canonical message domain `NESS-VOICE-NATIVE-PROOF-CHALLENGE-REQUEST-v1`. It binds the device ID, purpose, provider/token digest or receipt type/event ID, random nonce and timestamp. The nonce is 24 random bytes, stored only as a SHA-256 digest, unique per device and retained for a bounded replay window. The native signing helper is internal to the platform code; no arbitrary signing operation is exposed to page JavaScript. The server rechecks that the installation remains active within the transaction that issues the challenge.

Native tokens use a dedicated AES-256-GCM key, separate from the Web Push/VAPID subscription encryption key. The stored envelope is versioned as `v1.<key-id>.<nonce+ciphertext>`. `NESS_VOIP_NATIVE_PUSH_STORAGE_KEY_ID` and `NESS_VOIP_NATIVE_PUSH_STORAGE_KEY` define the current key; `NESS_VOIP_NATIVE_PUSH_STORAGE_KEYRING_JSON` can retain up to eight historical key IDs during controlled decryption-key rotation. A deployment must back up and protect this keyring independently from source code. No token is registered until a correctly configured native key exists.

This is a backend and native signing-primitives contract only in M3. The Android/iOS identity modules contain internal, fixed-schema signing helpers for background challenge requests; these helpers are not exposed through the JavaScript bridge and are not arbitrary signing APIs. Native FCM/APNs SDKs, provider token acquisition callbacks, actual token-refresh lifecycle wiring, provider credentials and delivery workers are not part of this delivery. `nativePushRegistration` remains `false`.

## 6. Native receipts

Receipt challenges are one-use, time-limited and bound to a specific server-created `voip_push_outbox.event_id` addressed to the same Voice identity. They can be issued interactively by the identity-authenticated Voice client or by the paired device using the fixed-schema, nonce-protected challenge-request signature. The device key then signs the receipt's fixed canonical message. This allows a future native process to submit event-bound receipts while the WebView is idle, without reusing the Voice private key.

Allowed receipt types are limited to:

- `push_received`
- `notification_presented`
- `alert_started`
- `alert_stopped`

Call answer/rejection/cancellation/expiry are deliberately excluded from the native receipt vocabulary. Call state remains controlled by the existing authenticated Voice signaling path and server state machine. Receipts are append-only, replay-protected and semantically limited: they prove only that a paired installation signed a bounded activity statement. They do not prove audible output, that a person heard the alert, or authorize accepting a call or spending NCH.

## 7. Server configuration

Pairing is fail-closed until exact app IDs are configured in the protected server environment:

```sh
NESS_NATIVE_ANDROID_APP_IDS='com.privateness.nesssuite'
NESS_NATIVE_IOS_APP_IDS='com.privateness.nesssuite'
```

For development with `NESS_APP_ID=com.privateness.nesssuite.dev`, the Android debug build adds `.debug` and therefore reports `com.privateness.nesssuite.dev.debug`; iOS reports `com.privateness.nesssuite.dev`. These must be configured as exact values in development. Wildcards and prefix matches are rejected.

The app ID and key-storage string are not app-integrity evidence. Before enabling native provider dispatch in production, implement and verify an app-attestation policy (Android Play Integrity and Apple App Attest or a separately reviewed alternative), lock down the release signing identities and audit the complete provider lifecycle.

## 8. Database additions

M3 adds the following tables and constraints through the existing `_schema()` initialization path:

- `voip_native_devices`
- `voip_native_pairing_challenges`
- `voip_native_proof_challenges`
- `voip_native_request_nonces`
- `voip_native_receipts`

Important constraints include active-token uniqueness, one-use challenge IDs, foreign-key ownership, bounded device inventory, and append-only receipt update/delete triggers. No pre-existing NESS Voice identity, call, WebRTC or NCH table is replaced.

## 9. Security and release boundaries

**Implemented:** P-256 device keys, fixed-message native signing, dual-proof pairing, exact app-ID allowlist, owner-bound device inventory, revocation, provider-matched token API, AEAD encryption/keyring, one-use device proofs, event-bound append-only activity receipts.

**Not implemented:** FCM/APNs SDK acquisition, token refresh callbacks, provider send workers, Android notification channels/ringtone, PushKit/CallKit, actual incoming-call alert playback, Play Integrity, App Attest, signed multi-tenant origin/bootstrap, native APK/AAB/IPA builds and physical-device testing.

Both native hosts must continue to advertise `incomingCallAlerts: false`, `nativePushRegistration: false` and `callAlertDiagnostics: false`. The PWA/Web Push/foreground Web Audio path remains the operational baseline. No NCH, identity, WebRTC, history or PWA behavior is replaced by M3.

## 10. Verification performed

- Python regression suite: **250 passed, 2 skipped, 67 subtests passed**. `tests/test_burn_download_quota.py` was excluded because Werkzeug is not installed in this build environment; no result is claimed for that module.
- Native JavaScript/source-contract suite: **21/21 passed**.
- Dedicated native-device adversarial tests: **9/9 passed** (included in the Python total).
- `py_compile`, JavaScript syntax checks, Swift frontend parse and Xcode project `plutil` validation passed.
- The M2 archive's 189 source entries were all retained; the existing `tempmail.db` was restored byte-for-byte after tests.

No Gradle/Android SDK or Xcode/iOS SDK was available. Android Java compilation, Android/iOS linking, APK/AAB/IPA generation, signing, emulator/simulator validation and physical-device testing were **not performed**. Swift frontend parsing is a syntax check, not iOS type-checking or a successful Xcode build.

## 11. Required qualification before production

1. Build and sign Android debug/release using the frozen app IDs; inspect the generated APK/AAB and signing certificate.
2. Build iOS simulator/device archives using Xcode and validate Keychain/Secure Enclave behavior on physical Apple hardware.
3. Cross-check Android and Apple `device_id`, JWK and signature vectors against server fixtures.
4. Verify pairing with the wrong Voice identity, wrong device key, wrong app ID, expired/replayed challenge, revoked device, storage-key absence and token collision.
5. Verify background proof-challenge requests with wrong signatures, reused nonces, stale timestamps, revoked devices, mismatched providers and foreign invitation IDs.
6. Verify native-token decryption and keyring rotation after process restart.
7. Implement app attestation and provider SDK acquisition before native push delivery is enabled.
8. Exercise the full flow on the supported Android 10 device and current supported Apple OS versions; do not infer hardware behavior from a host-side test.

M3 is a source-level control-plane milestone, not a claim that native call alerts are now operational.
