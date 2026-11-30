> **Architecture superseded by M2 (2026-11-26):** the Capacitor candidate described in this initial checkpoint was not adopted. The production concern around a remote development `server.url` led to a direct Android WebView + iOS WKWebView shell with exact-origin message boundaries. The delivered M2 implementation and its verification limits are recorded in `NESS_SUITE_NATIVE_SHELL_M2_2026-11-26.md`.

# NESS SUITE Platform Bridge — implementation checkpoint

Date: 2026-11-26  
Base archive: `NESS_SUITE_Voice_Audible_Alert_Hardening_2026-11-25.zip`  
Scope: first implementation milestone; preserve the existing web/PWA and NESS Voice identity engine.

## Architectural decision

NESS SUITE remains one product and one NESS Voice identity system. The browser/PWA continues to run across Android, iOS/iPadOS, Windows, macOS and Linux. Native code, when added, is compiled into the same NESS SUITE application distribution; it is not a separately required NESS Voice companion.

The Platform Bridge is a capability-negotiation boundary, not an operating-system detector and not a new identity owner. The browser path is the default. A native host must provide a versioned handshake and the complete native alert contract before the bridge advertises native incoming-call alert capability.

## Delivered in this checkpoint

1. Added `static/js/ness-platform-bridge.js`.
   - Detects browser APIs without requesting permissions.
   - Reports Web Audio, Web Push API, WebRTC, media-device and standalone-mode availability.
   - Treats a user-agent-derived OS as a hint only.
   - Accepts a native host only through `window.NessSuiteNativeBridge.getRuntimeInfo()` with `productId`, protocol version, platform, app ID, app version and capability metadata.
   - Requires the full native method set before reporting native incoming-call alert capability.
   - Uses a bounded handshake timeout and fail-closed fallback to the web runtime.
   - Exposes explicit permission, transport registration, start, stop and diagnostics calls, but never invokes permission or alert methods during boot.
   - Validates opaque call/event IDs, short expiry and an opaque alert token before forwarding a start request.
   - Bounds native operation waits and strips arbitrary native response fields; diagnostics are allow-listed so tokens/key material cannot be reflected into page JavaScript.
2. Added `platform/bridge/CONTRACT_V1.md` with the native host contract and security invariants.
3. Added a Voice settings status line showing the real runtime/capability decision. It does not change existing Push registration, audio leasing or call state behavior.

## Deliberately not claimed as delivered

- No Android/iOS native project or native plugin implementation is present yet.
- No native FCM/APNs enrollment or push credentials are present.
- No Android Keystore / Apple Keychain pairing flow or signed native receipt endpoint exists yet.
- No native ringtone service, CallKit integration or device-level background call alert has been tested.

This is intentional. Marking a JavaScript bridge as native without platform code would be a false capability. The existing PWA alert behavior remains the only implemented alert path in this checkpoint.

## Native packaging decision — superseded by M2

The initial checkpoint listed Capacitor as a candidate. It was not adopted for production. A remote `server.url` is documented by Capacitor as a live-reload/development mechanism rather than a production deployment model. NESS SUITE now uses direct Android WebView and Apple WKWebView application shells with exact-origin message boundaries and no hybrid-runtime dependency. The implementation, trust model, build requirements and honest capability limits are documented in `NESS_SUITE_NATIVE_SHELL_M2_2026-11-26.md`.

The core constraints from this checkpoint remain in force: one NESS SUITE product, one Voice identity system, no user-side SDK installation, and no native capability claim before platform implementation and qualification.

## Required next milestones

### M2 — Integrated native shell

- Add one NESS SUITE Android application target, with one package ID and one launcher identity.
- Add the corresponding iOS target under the same product identity.
- Pin production runtime/plugin versions and use reproducible builds.
- Lock WebView navigation to the approved application origin; no arbitrary external page may inherit privileged bridge access.
- Implement a native plugin adapter matching Contract v1, initially reporting only capabilities that are actually implemented.

### M3 — Pairing and push control plane

- Native per-install P-256 key generation in Android Keystore / Apple secure key storage.
- Browser-identity-authorized pairing challenge; never export browser private material.
- Separate native push registration table and lifecycle from Web Push subscriptions.
- FCM/APNs configuration, token rotation, revoke and server-issued short-lived alert capabilities.
- Device-signed, replay-protected alert receipts and strict server validation.

### M4 — Alert lifecycle and qualification

- Android call notification channel, native ringtone, FCM and expiry/stop reconciliation.
- Apple PushKit + CallKit only for genuine VoIP invitations, with prompt CallKit reporting.
- Physical test matrix: Android 10/API 29 baseline, current Android releases, iOS supported releases, Doze, force-stop, reboot, permission denial, DND, mute, zero volume, Bluetooth/headset routing, process death, duplicate/delayed/cancelled pushes and multi-device races.
- Do not claim a sound guarantee; report only evidence the OS actually exposes.

## Verification status

The bridge module is exercised by Node runtime tests covering web fallback, false native detection, incomplete handshakes, successful protocol negotiation, permission non-interference and bounded alert payload validation. Existing NESS Voice audio/Push/call paths are intentionally not rewritten in this milestone.
