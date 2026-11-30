# NESS SUITE Platform Bridge — Contract v1

**Current status (2026-11-30):** the web adapter, Android/iOS host transports and M3 device-identity enrollment are implemented in source. M5.3.1.4A adds a separate Android FCM registration, server storage/outbox and ordinary Suite-service delivery path. That path is source-implemented but still requires a signed Android build and physical-device qualification. Ordinary iOS APNs service notifications remain disabled pending their dedicated implementation. Native WebRTC media remains disabled in production.

## Product boundary

The bridge belongs to the single NESS SUITE product. The Android/iOS shells are integrated NESS SUITE distributions, not separately branded or separately required NESS Voice companions. They preserve the same server-side NESS Voice identity and the same web application/core. The native layer is a narrowly privileged platform adapter only.

Browser/PWA access remains supported on Android, iOS/iPadOS, Windows, macOS and Linux. Browser capability is feature-detected. OS names derived from a user-agent are display hints only and never prove a native runtime or a native capability.

## JavaScript host interface

A native host may expose `window.NessSuiteNativeBridge` before `static/js/ness-platform-bridge.js` is evaluated. The object must implement:

- `getRuntimeInfo()`
- `requestCallAlertPermissions()`
- `registerCallAlertTransport()`
- `startIncomingCallAlert(payload)`
- `stopIncomingCallAlert(payload)`
- `getCallAlertDiagnostics()`

`getRuntimeInfo()` returns:

```json
{
  "productId": "ness-suite",
  "protocolVersion": 1,
  "nativeShell": true,
  "platform": "android",
  "appId": "com.example.nesssuite",
  "appVersion": "1.0.0",
  "capabilities": {
    "incomingCallAlerts": true,
    "nativePushRegistration": true,
    "callAlertDiagnostics": true
  }
}
```

Supported platform values for v1: `android`, `ios`. The app ID above is illustrative; release identifiers must be fixed and signed as part of the actual NESS SUITE distribution. A valid handshake alone is not cryptographic attestation and must never authorize a call, identity operation or payment.

The adapter is considered `ready` only when all required methods exist and the runtime info advertises `incomingCallAlerts: true`. An incomplete, unknown, timed-out or malformed bridge is treated as unavailable; the web path remains active.

## Native method contracts

### `requestCallAlertPermissions()`

Must only be called after a direct user action. Must return a structured result and must not bypass operating-system permission or user settings.

### `registerCallAlertTransport()`

Registers/refreshes the native push transport for the current NESS SUITE installation. The native installation is paired separately with a per-install platform-protected P-256 signing key; Secure Enclave-backed non-exportable storage is preferred where available, with explicitly weaker software fallback semantics on Apple devices without Secure Enclave. Transport tokens are routing metadata, never identity proof. A token rotation must not rotate or transfer the NESS Voice identity.

### `startIncomingCallAlert(payload)`

Payload:

```json
{
  "callId": "opaque-server-call-id",
  "eventId": "opaque-idempotent-event-id",
  "expiresAt": 1795700000000,
  "opaqueAlertToken": "short-lived-server-issued-capability"
}
```

No caller display name, wallet ID, wallet balance, private key, reusable bearer token, SDP, ICE candidate, media payload or payment data may be sent to the native alert subsystem. The server-issued token must be short-lived, event-bound, audience-bound to the paired installation and insufficient to accept a call or spend NCH.

### `stopIncomingCallAlert(payload)`

Payload contains `callId`, optional `eventId`, and a bounded reason (`answered`, `rejected`, `cancelled`, `expired`, `ended`, `revoked`, `user_dismissed`, `superseded`, `unknown`). Stop must be idempotent and locally authoritative: it must stop the current player even when server connectivity has failed.

### `getCallAlertDiagnostics()`

Returns observable system state only. The JavaScript facade applies a strict allow-list before exposing diagnostics to page code: notification permission, channel importance, ringer mode, push-registration state, player-active boolean, keystore security level and whether the key is hardware-backed. Unknown enum values are normalized to `unknown`; arbitrary plugin fields are discarded. Never return cryptographic key material, raw push credentials, caller identity or payment data.

## Security invariants

1. The browser NESS Voice private key is never copied into the native runtime.
2. Native identity binding uses an independent per-install P-256 key. Android stores it in Android Keystore. Apple prefers a Secure Enclave key; where unavailable, it uses a software key stored as device-only Keychain-protected data and loaded in the app process for signing. The actual key security level is reported, not assumed.
3. FCM/APNs tokens are not authenticators. Native receipts must be signed by the paired installation key and validated server-side against a one-use, expiring challenge and a server-created invitation addressed to the same Voice identity. The current implementation uses challenge consumption and append-only receipt records for replay resistance; it does not yet implement a device-wide monotonic sequence or make call-state transitions.
4. Native alert receipts cannot authorize answer, reject, identity replacement or payment.
5. Every push is treated as a hint to alert, not a source of call truth. The PWA remains the authority for call identity, authenticated acceptance, WebRTC signaling and NCH policy in the first native milestone.
6. `RINGING · PWA`, `NATIVE_ALERT_POSTED`, `NATIVE_RINGTONE_ACTIVE` and acoustic/human-hearing claims remain distinct. No platform API provides a proof that a human heard sound.
7. Every alert has bounded expiry, deduplicated event identity and idempotent stop paths for answer, reject, remote cancellation, expiry, logout, revocation and process recovery.

## Fallback policy

- Native host and native alert adapter ready: native alert transport may be used, subject to server pairing and permission state.
- Native host present but alert adapter incomplete: keep the normal web path; do not claim native alert support.
- Browser Push API supported and server VAPID configured: use the existing Web Push path, still best-effort.
- Browser Push unavailable: foreground Web Audio/in-app presentation only where browser APIs and page lifecycle permit.
- Never disable the web path merely because a native adapter is absent or broken.

## Non-goals

- No second NESS Voice app or second identity.
- No user-side Android SDK, Xcode, Gradle or build tool installation. Those are developer/CI build dependencies only; end users install a prebuilt, signed NESS SUITE distribution when one is released.
- No silent permission prompts, DND bypass, channel-setting reset or fake hardware-audio confirmation.
- No native alert capability claim until platform code, server enrollment/receipt validation, physical-device tests and release signing are complete.


## M2 native host implementation status (2026-11-26)

Android and iOS source shells implement the protocol-v1 transport boundary. Android uses an origin-scoped AndroidX WebKit message listener; iOS uses a main-frame- and security-origin-checked WKScriptMessageHandler. On Android, Voice/media and identity methods remain restricted to `/voip`; only `getNativeSuiteNotificationPreferences` and `setNativeSuiteNotificationPreferences` are additionally exposed on an exact allowlist of first-party Suite routes (`/`, `/suite`, product roots, and bounded Burn/Invoice/Storage detail routes). This is a two-method route exception, not a general relaxation of native authority. The iOS host remains `/voip`-only until its separate native Suite notification implementation is delivered. The JavaScript adapter is `static/js/ness-native-host-adapter.js` and is loaded before the shared Device settings runtime on Suite pages. It exposes an immutable transport `platform` value (`android` or `ios`) so the shared runtime cannot mistake an iOS WebKit message handler for an implemented Android FCM registration path; iOS service controls remain disabled until APNs registration/receiver support ships.

## M5.3.1.4A Android Suite service notification status (2026-11-30)

Android ordinary Suite-service alerts use a registration path separate from NESS Voice call-alert preferences. The bridge exposes only `getNativeSuiteNotificationPreferences()` and `setNativeSuiteNotificationPreferences({ services })` on the exact first-party Suite product-route allowlist. Voice/media/identity native methods remain `/voip`-restricted. The adapter exposes a read-only `platform` discriminator; the shared runtime rejects iOS for this feature until APNs support exists.

The Android registration flow requires an already paired device identity, Firebase configuration, server feature enablement, explicit opt-in per product and Android notification permission. The six allowed services are `tempmail`, `burn`, `pay`, `ssh`, `storage` and `wormhole`; no service is preselected. Tokens are registered through device-signed challenge and registration requests. The server stores encrypted provider tokens and sends from an independent native Suite outbox. `provider_accepted` means the provider accepted the request; it is **not** evidence that Android displayed the notification.

Changing a product selection revokes a previous grant before registering the replacement. Unpairing also preserves the device identity needed for a signed revoke; a saved consent or service selection is treated as potentially active even before the client has persisted an FCM acknowledgement. The Android APK must include the current MainActivity route policy as well as the current web assets. This source milestone is not physically qualified until a real Android build, FCM registration/delivery and device presentation are tested.

The server does not advertise native iOS Suite-service notifications yet. Ordinary APNs registration/receiver work remains separate from PushKit, which stays reserved for genuine NESS Voice calls.

## M3 device identity and enrollment status (2026-11-26)

The hosts now expose only three additional, narrowly-scoped identity methods:

- `getDeviceIdentity()` — read-only; does not create a key.
- `createDeviceIdentity()` — creates or retrieves the per-install key after the user explicitly chooses to secure this installation.
- `signPairingChallenge(payload)` — signs only the fixed `NESS-VOICE-NATIVE-PAIR-v1` canonical message. There is no arbitrary-message signing API.

Android uses a P-256 key in Android Keystore. Apple uses a Secure Enclave P-256 key when available, with a device-only Keychain fallback. The private key is never sent to JavaScript, IndexedDB or the server. On Apple devices without Secure Enclave support, the software P-256 key is stored as device-only Keychain-protected data and loaded into the app process for signing; this fallback is not a non-exportable Secure Enclave key. The reported key-storage class is a local diagnostic claim, **not remote hardware attestation**.

Server pairing requires both the existing NESS Voice identity-authenticated request and a one-time proof signed by the native key. The operator must configure exact IDs through `NESS_NATIVE_ANDROID_APP_IDS` and `NESS_NATIVE_IOS_APP_IDS`; empty allowlists disable pairing. Application IDs are an allowlist policy, not proof that a signed binary is genuine. A later production release should evaluate Android Play Integrity and Apple App Attest before native push delivery is enabled.

The server exposes authenticated device inventory/revocation, push-token proof-challenge/registration/revocation, and device-signed activity-receipt endpoints. A proof challenge can be requested by the Voice identity or by the paired device using a fixed-schema P-256 signature, a 24-byte nonce and a bounded timestamp; request nonces are persisted to reject replay. FCM/APNs tokens are never returned by inventory, are bound to a one-use device signature, and are encrypted with an independent versioned native-token keyring. Receipts are bound to a real server-created invitation for the same identity and only report transport/notification/alert activity; they cannot assert answer/rejection or prove sound was heard.

The native application still does **not** acquire FCM/APNs tokens or dispatch native push. The hosts continue to report `incomingCallAlerts: false`, `nativePushRegistration: false` and `callAlertDiagnostics: false`; native alert playback remains unavailable. Provider SDK integration, provider delivery workers, Android call notifications/ringtone, PushKit/CallKit, binary attestation, native builds and physical-device qualification are release gates. See `docs/NESS_SUITE_NATIVE_IDENTITY_PUSH_CONTROL_PLANE_M3_2026-11-26.md`.
