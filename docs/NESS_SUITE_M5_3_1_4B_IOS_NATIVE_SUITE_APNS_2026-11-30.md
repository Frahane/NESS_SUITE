# NESS SUITE — M5.3.1.4B

## iOS Native Suite Notification Integration — ordinary APNs

**Date:** 2026-11-30  
**Status:** Source integration delivered; Apple build, provider and physical-device qualification remain release gates.

---

## 1. Scope and architectural boundary

M5.3.1.4B adds the iOS counterpart to the native NESS SUITE service-notification transport introduced for Android in M5.3.1.4A.

This milestone uses ordinary Apple Push Notification service (APNs) alert tokens and `apns-push-type: alert`. It does not repurpose PushKit. `NativePushRegistrar`, `NESSCallCoordinator` and the existing Voice call lifecycle remain separate; PushKit (`apns_voip`) remains exclusively reserved for genuine NESS Voice calls.

The six independently consented services have the following allowlisted event mappings:

| Service | Event | Fixed landing route |
|---|---|---|
| NESS TempMail | `new_message` | `/` |
| NESS Burn | `drop_accessed` | `/burn` |
| NESS Pay | `payment_received` | `/invoice` |
| SSH Access | `key_activated` | `/ssh-access` |
| SSH Access | `license_activated` | `/ssh-access` |
| NESS Storage | `object_created` | `/storage` |
| NESS Wormhole | `license_activated` | `/wormhole` |

No product is preselected. NESS Voice call-alert consent and delivery remain independent.

## 2. iOS enrolment and lifecycle

New native source files:

```text
native/ios/NESS_SUITE/NativeSuiteNotificationRegistrar.swift
native/ios/NESS_SUITE/NativeSuiteNotificationContract.swift
```

`NativeSuiteNotificationRegistrar` owns the ordinary APNs product-alert lifecycle:

1. Verify that the installation is paired and that the existing per-install P-256 identity key is available.
2. Persist the user's explicit six-service selection with a stable sorted representation.
3. Request iOS notification authorization only after a non-empty user selection.
4. Register with APNs using `UIApplication.registerForRemoteNotifications()`.
5. Store the ordinary APNs token in a dedicated Keychain item, separate from the PushKit token.
6. Sign the challenge, registration and revocation protocol using the existing device identity key and the Suite-specific domain strings.
7. Report `registered` only after the server confirms the signed registration and token binding.
8. Revoke the server registration before completing opt-out/unpair cleanup; retain a durable local pending-revocation state when the network is unavailable.

The token is stored under a dedicated Keychain service suffix `.native-suite-push`, account `apns-suite-token-v1`, with `kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly`. It is not written to `UserDefaults`. The raw token is submitted only to the registration endpoint over the trusted HTTPS origin; the server stores it using its dedicated AES-256-GCM Native Suite storage key.

A late APNs registration callback cannot repopulate the token after local opt-out. A notification received while the app is active or tapped for navigation must still pass local consent and the strict event contract. Revoking a product selection removes already delivered matching notifications from Notification Center where the OS API permits it.

## 3. Signed server protocol

The iOS registrar uses the existing Native Suite endpoints:

```http
POST /api/notifications/native/challenge
POST /api/notifications/native/register
POST /api/notifications/native/revoke
```

Provider is exactly `apns`. Signatures use domain separation:

```text
NESS-SUITE-NATIVE-PUSH-CHALLENGE-v1
NESS-SUITE-NATIVE-PUSH-REGISTER-v1
NESS-SUITE-NATIVE-PUSH-REVOKE-v1
```

The server checks the active paired device, platform/provider agreement, app bundle ID, token hash, canonical service hash, consent version, nonce and timestamp, one-use expiring challenge, signature, token format, and duplicate active-token ownership. The optional `NESS_APNS_ALERT_TOPIC` must exactly equal the paired app ID; no wildcard or prefix matching is accepted.

The dispatcher treats an operator-configured APNs topic mismatch as a recoverable configuration fault and retries with bounded backoff. It does not misclassify a valid device as revoked or permanently suppress its outbox event solely because an operator changed the topic setting.

## 4. Payload privacy, routing and delivery semantics

The APNs request uses:

```text
apns-push-type: alert
apns-priority: 10
apns-topic: <exact paired bundle identifier>
apns-collapse-id: <validated stable event ID>
```

The displayed title and body are server-authored generic copy. Payload metadata contains only the allowlisted service, event type, opaque event ID and expiry. It contains no message subject/body, invoice amount, file name, private key, access token, contact identity or other business content.

`NativeSuiteNotificationContract` rejects unknown service/event pairs, malformed IDs and expired/out-of-window events. Navigation never uses a payload-supplied URL: the native shell maps the accepted service/event pair to a fixed first-party route and constructs the URL from the compiled trusted origin.

The stable APNs collapse identifier reduces duplicate presentation when the same outbox event is retried. It does not create exactly-once delivery. The server's terminal state remains `provider_accepted`: Apple's HTTP 2xx acceptance does not prove that the operating system presented the alert or that a person saw it. Device receipt/presentation acknowledgements remain future work.

## 5. Shared Device Settings bridge

The shared Device Settings panel now selects its transport from the actual native host platform:

- Android: FCM and `native_android_service_notifications`.
- iOS: ordinary APNs and `native_ios_service_notifications`.

The server's aggregate `native_service_notifications` value reflects whether at least one native service transport is configured. A configured transport is not the same as a paired installation, user consent, provider acceptance or device presentation.

The iOS WebKit bridge is limited to the exact trusted HTTPS origin, the main frame and an explicit route allowlist. Only `getNativeSuiteNotificationPreferences` and `setNativeSuiteNotificationPreferences` are available on trusted first-party product routes. The remaining privileged Voice/device/media methods remain restricted to `/voip`. The Android bridge's existing method-scoped constraints are preserved.

## 6. APNs deployment configuration

The deployment must configure the existing APNs auth key material and a dedicated Native Suite token-storage key:

```dotenv
NESS_NATIVE_SUITE_PUSH_STORAGE_KEY=<32-byte-url-safe-base64-key>
NESS_APNS_AUTH_KEY_PATH=/secure/path/AuthKey_XXXXXXXXXX.p8
NESS_APNS_KEY_ID=XXXXXXXXXX
NESS_APNS_TEAM_ID=XXXXXXXXXX
NESS_APNS_USE_SANDBOX=1
NESS_APNS_ALERT_TOPIC=<exact-ios-bundle-id>
```

`NESS_APNS_ALERT_TOPIC` is optional when the paired app ID itself is the correct APNs topic. When explicitly configured, it must exactly match the paired bundle identifier. Use `NESS_APNS_USE_SANDBOX=1` for sandbox registration/testing and `0` for production. APNs credentials may be shared with the Voice provider account, but the token namespace, provider identifier, push type and routing remain separate.

The server reports iOS Native Suite readiness only when the dedicated 32-byte storage key, an absolute readable P-256 private-key file, valid 10-character Apple Key ID and Team ID, a valid sandbox selector, and HTTP/2 support (`httpx` + `h2`) are present. Readiness checks parse the actual private-key type and construct an HTTP/2 client without sending an external request.

Restart the application process after changing deployment environment variables. Keep every real `.env`, Apple key, Firebase credential, provisioning profile, keystore and generated native configuration outside source control.

## 7. Repository hygiene — `.gitignore`

The root `.gitignore` and `native/.gitignore` now cover:

- deployment `.env` files, generated Android/iOS build configuration and private signing material;
- Firebase/Google service account credentials and local cloud/OAuth credential files;
- SQLite/database sidecars, local user uploads, Burn/Storage private runtime data and Flask session state;
- Python bytecode, virtual environments, pytest/type/lint caches and coverage outputs;
- Node dependencies/caches, Android Gradle/C++/APK/AAB output, Xcode/Swift/DerivedData/user state, iOS archives and symbols;
- generated builds, release archives, logs, temporary files, IDE/OS metadata and local backups.

Intentional source and reproducibility inputs remain trackable: `.env.example`, `native/.env.example`, `Native.xcconfig.example`, `package-lock.json`, `requirements.txt`, source, tests, docs and reports are not excluded. The ZIP rule is for generated release archives; an intentional compressed test fixture added in the future should be explicitly re-included under its fixture path.

The ignore rules were tested in a disposable temporary Git repository with 44 sample paths: 34 secret/build/runtime artefacts were ignored and 10 source/example/lock files remained trackable. No `.git` directory was created in the delivered project; this milestone prepares repository hygiene without silently initializing or rewriting repository history.

## 8. Verification

| Check | Result |
|---|---:|
| Native Node suite | **75 passed, 0 failed** |
| Python suite excluding unavailable Burn quota module | **309 passed, 2 skipped, 79 subtests passed** |
| Focused notification Python module | **36 passed** |
| Python syntax compilation | Passed |
| Shared runtime / host adapter JavaScript syntax | Passed |
| Swift frontend syntax parse for all five iOS source files | Passed |
| Xcode project / Info.plist / entitlements `plutil -lint` | Passed |
| Info.plist / entitlements / LaunchScreen XML parse | Passed |
| Git ignore sample validation | **44/44 passed** |

The full Python test collection is blocked by the environment's missing `werkzeug.test`, which is required by `tests/test_burn_download_quota.py`. Running the remaining collection separately yields the 309 passing and 2 skipped tests above.

The environment has Swift command-line parsing support but no `xcodebuild`, Apple iOS SDK, Gradle or Android SDK. Swift syntax parsing is not an iOS type-check or Xcode build. No Apple signing, provisioning-profile validation, live APNs sandbox/production request, physical iPhone/iPad presentation test, notification settings lifecycle test, or Android 10 hardware requalification is claimed.

## 9. Unchanged release boundaries

- PushKit remains Voice-only.
- WebView remains the production NESS Voice media owner.
- `nativeWebRTCMedia = false` remains authoritative.
- Native `engine=native` remains rejected by the server's existing HTTP 403 gate.
- NCH xPub, payment-intent and payment-security modules are not modified by this milestone.
- No file is deleted from the M5.3.1.4A-R1 starting archive.

## 10. Release decision

M5.3.1.4B is delivered as an integrated source milestone, not a production-qualified Apple release. The next gate is a real Xcode build with the exact app bundle ID and APS entitlement, followed by APNs sandbox enrolment, a generic test alert, per-service consent/revocation, relaunch/token rotation and physical presentation testing. Production APNs activation must follow successful sandbox qualification.
