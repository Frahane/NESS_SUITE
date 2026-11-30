# NESS SUITE — M2 Integrated Native Shell

**Date:** 2026-11-26  
**Scope:** integrated Android and iOS/iPadOS shells, origin-bound host protocol and identity-continuity guard.  
**Status:** native source foundation implemented; platform compilation, signing and physical-device qualification remain outstanding.

## Executive decision

NESS SUITE now has first-party native Android and iOS application projects. They are two platform distributions of the same NESS SUITE product, not a second NESS Voice companion. The existing Flask-rendered application, Voice engine, browser identity system, WebRTC signaling, NCH accounting and PWA path remain the application core.

The native shells load the existing NESS SUITE deployment from a single build-time-approved HTTPS origin and open `/suite`. They do not embed a second copy of the web application and do not fork the Voice business logic.

### Why the native host is direct WebView/WKWebView

A remote `server.url` Capacitor wrapper was considered and rejected for production. Capacitor documents that remote `server.url` is a live-reload/development mechanism and is not intended for production. The current source therefore uses platform WebViews directly, with a deliberately minimal native transport boundary and no third-party hybrid runtime dependency.

- Android uses AndroidX WebKit `WebViewCompat.addWebMessageListener` with one exact HTTPS origin rule, main-frame validation and an additional `/voip` route check before dispatching native calls.
- Apple platforms use `WKWebView` and `WKScriptMessageHandler`, validating the WebKit security origin, main frame, current top-level URL and `/voip` route.
- No `addJavascriptInterface`, wildcard origin, arbitrary page privilege, cleartext transport or certificate-error bypass is present.
- External links are handed to the operating system only for explicit user-activated HTTPS, `tel:` or `mailto:` links.

## Delivered

### 1. Android application

Project: `native/android/`

- One launcher application, label `NESS SUITE`.
- Package/application ID supplied by build configuration; development default is `com.privateness.nesssuite.dev` and is not a production identity.
- Android `minSdk 24`, `targetSdk 36`, `compileSdk 36`.
- AndroidX WebKit pinned to `1.18.0` for the origin-scoped web message listener.
- HTTPS-only network security configuration; no trust-all certificate code.
- Backup disabled to prevent silent migration of the isolated WebView identity database.
- JavaScript, DOM storage and user-selected file upload are enabled for the existing NESS Suite app; file URL access and mixed content are disabled.
- Microphone access is granted only for the trusted NESS Voice page and only after Android's runtime permission flow; camera is not requested.
- WebView process death, TLS failure, file-picker cancellation and retry states have explicit handling.
- No notification permission, FCM registration or call-alert feature is declared as implemented in M2.

### 2. iOS/iPadOS application

Project: `native/ios/NESS_SUITE.xcodeproj`

- One `NESS_SUITE` application target backed by `WKWebView`.
- Minimum iOS deployment target `15.0`.
- Explicit UIKit/WebKit framework linkage, app icon asset, launch screen and microphone usage text.
- Exact HTTPS origin and `/voip` route are required before the message handler can dispatch.
- The media-capture delegate prompts for microphone permission only on the trusted main-frame Voice route; camera capture is denied.
- TLS errors are not bypassed. External destinations do not inherit native bridge privileges.
- Retry UI is present for initial navigation failures.

### 3. Shared JavaScript transport

`static/js/ness-native-host-adapter.js` normalizes the Android WebMessage and Apple script-message transports into the existing protocol-v1 `NessSuiteNativeBridge` interface.

- Browser/PWA remains inert; Android User-Agent strings do not create a bridge.
- Simultaneous Android and Apple transports are treated as an ambiguous host and fail closed.
- Request IDs use 24 bytes from Web Crypto; predictable fallback IDs are not generated.
- Payload method names and exact key sets are validated before crossing the native boundary.
- Pending requests are bounded to 64 and expire after nine seconds.
- Native responses are correlated by protocol version and request ID; Apple replies use UTF-8-safe Base64 to avoid injecting page-controlled values into JavaScript source.

The adapter is loaded before `ness-platform-bridge.js`, which remains before `voip.js`.

### 4. Identity continuity

A native WebView has an isolated storage container, even when it loads the same HTTPS origin as the browser PWA. The `NessNativeShellContext` local flag therefore activates the existing installed-context identity safety path before `initializeIdentity()` runs. The user must restore the encrypted NESS Voice identity backup or explicitly create a new identity; an empty native WebView vault must not silently mint a duplicate identity.

This flag is **not** attestation and must never authorize server requests, identity pairing, calls or NCH spending. M3 must use an independent per-install platform-protected key and server-verified pairing; hardware-backed non-exportable storage should be preferred where available, and any software fallback must be explicitly reported rather than overstated.

## Capability honesty

Both native handshakes currently report:

```json
{
  "incomingCallAlerts": false,
  "nativePushRegistration": false,
  "callAlertDiagnostics": false
}
```

The Platform Bridge consequently marks the native shell as present but incomplete and retains the existing PWA/Web Push/foreground Web Audio behavior. M2 does not include FCM, APNs, PushKit, CallKit, native call notifications, native ringtone playback, Android Keystore/Apple key pairing or server-side native receipts.

No claim of background native ringing, call delivery or human audibility is made.

## Trust and deployment model

The native bridge is privileged and must not be exposed to arbitrary tenants or origins. M2 binds each compiled application binary to one exact canonical HTTPS origin. That means separate independent server domains require separate approved app builds in this milestone. A future multi-domain product deployment needs a signed tenant-routing/bootstrap design; wildcard host access is not an acceptable shortcut.

Build configuration is generated from environment variables into ignored files:

- `native/android/app/build-config.properties`
- `native/ios/Config/Native.xcconfig`

The release preflight requires explicit origin approval plus platform-specific signing inputs. Secrets are not serialized into generated app configuration or printed by preflight.

## Build and verification status

Platform-neutral checks executed in this environment:

- Native contract tests: **17/17 passed** (adapter + host/preflight tests at the M2 checkpoint).
- Swift syntax parse: passed (`swiftc -frontend -parse`).
- Xcode project and Info.plist parsing: passed (`plutil -lint`).
- Android manifest, Android network-security XML, Android theme XML, iOS Info.plist and launch storyboard parsing: passed.
- Asset-catalog JSON parsing: passed.
- JavaScript syntax checks: passed.
- Python regression suite (excluding only `tests/test_burn_download_quota.py`, which cannot be collected because `werkzeug` is absent): **241 passed, 2 skipped, 67 subtests passed**. The two skips are browser checks blocked by the managed Chromium policy on local test pages.
- The complete unfiltered `pytest` collection is therefore not claimed as passing; the excluded module remains unverified in this environment.

Not executed because the current environment has no Android SDK/Gradle installation or Apple SDK/Xcode:

- Android Gradle compile, lint and APK/AAB generation.
- Swift type-check/link, simulator/device build and archive signing.
- Android 10 physical-device permission/audio/storage tests.
- iOS physical-device microphone, storage and lifecycle tests.
- Store submission or production signing.

A syntax parse is not a substitute for platform compilation. M2 source integration is delivered, but production qualification is not complete until those platform build and device gates pass.

## Next milestone

**M3 — Native identity and push control plane:** per-install P-256 key generation in Android Keystore / Apple secure key storage, explicit browser-identity-authorized pairing, server-issued challenges, push registration lifecycle, token rotation/revocation and device-signed replay-protected receipts. Native push will remain disabled until the server verifies the pairing and receipt contract end to end.
