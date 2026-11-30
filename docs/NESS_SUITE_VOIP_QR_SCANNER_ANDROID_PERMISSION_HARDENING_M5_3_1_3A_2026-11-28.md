# NESS SUITE — M5.3.1.3a
## NESS Voice QR Scanner & Android WebView Permission Hardening

**Baseline:** `NESS_SUITE_VoIP_Contact_Launch_QR_UX_Refinement_2026-11-28.zip`  
**Scope:** Fix the non-functional “Scan their QR” contact action and make the Android WebView camera permission path explicit, without changing the WebRTC media ownership model.

## 1. Root cause

The previous Contacts design rendered “Scan their QR” as a descriptive `<div class="contacts-add-method">`. It had no `button` semantics, no click handler, no camera dialog, no `getUserMedia()` call and no QR decoder. The user was not tapping the wrong place: the advertised action did not exist.

## 2. User-facing implementation

The descriptive card is now a real button (`#contact-scan-qr`) and opens a dedicated modal scanner.

The scanner:

- Requests the rear camera only after the user explicitly chooses **Scan their QR**.
- Uses the browser `BarcodeDetector` API for `qr_code` detection.
- Uses a local `ImageBitmap` path to read a QR image selected from the device when supported.
- Stops every camera track on successful scan, dialog close, cancellation, page teardown and immediately when the page is backgrounded.
- Does not upload frames, images or camera data to NESS servers.
- Never navigates to an arbitrary QR destination.
- Accepts only a `NESSVOICE1:` public identity code or a same-origin `/voip` invitation containing exactly one `ness_voice_identity` fragment parameter.
- Rejects external origins, non-Voice routes, query-bearing links, duplicate identity parameters, active URL schemes and oversized content.
- Places the decoded public identity code into the existing contact review flow. It does not save a contact, mark a fingerprint trusted, or initiate a call.

The existing identity parser and fingerprint-verification process remain authoritative. A scanned QR is only an input transport, not proof of identity or trust.

## 3. Browser compatibility boundary

`BarcodeDetector` is a secure-context API and remains experimental / not Baseline across all major browsers. MDN advises feature detection and checking supported formats. Chrome for Android has support from version 83. Android System WebView is a separate compatibility target and is not treated as supported merely because Chrome Android supports the API; it must be verified on the exact WebView runtime installed on the device.

The implementation therefore feature-detects the API and QR format. When unavailable, it explains why the camera path cannot decode and presents a direct **Enter identity code instead** action that closes the scanner and focuses the existing public identity-code field. No external JavaScript decoder or third-party QR endpoint is loaded.

## 4. Android WebView permission path

The Android app manifest now declares `CAMERA` permission and an optional camera hardware feature (`required=false`). The WebView host grants `RESOURCE_VIDEO_CAPTURE` only when all of the following are true:

- The origin equals the build-pinned NESS origin.
- The active main document is the trusted `/voip` route.
- Android has granted the runtime `CAMERA` permission.
- The WebView request contains exactly the video-capture resource.

Audio and video capture permissions are handled independently. The camera permission does not grant microphone capture, and the microphone permission does not grant camera capture.

### Critical source correction found during audit

`MainActivity.java` contained two declarations of `onRequestPermissionsResult(...)`: one handled notifications and a second handled microphone permission. A Java class cannot contain both methods with identical signatures. They have been consolidated into one dispatcher for notification, microphone and camera permission results. A regression assertion now requires exactly one override.

This was a source-level compile blocker discovered during this integration. It is fixed in source; Android compilation is still not claimed because Gradle and Android SDK are absent in this environment.

## 5. WebRTC preservation

The actual native WebRTC engine files and their locked dependency contract were not modified:

- `NativeWebRtcEngine.java`
- `NativeWebRtcCallSession.java`
- `NativeWebRtcProtocolValidator.java`
- `WEBRTC_DEPENDENCY_LOCK.json`
- `qualify-android-native-webrtc.mjs`
- `NativeWebRtcRuntimeQualificationTest.java`

The media engine gates remain unchanged:

```javascript
nativeWebRTCMedia = false;
```

The server continues to reject `engine=native` claims. The WebView remains the production media owner. QR camera capture is not used as, and cannot become, a WebRTC media engine.

## 6. Verification

Executed in this environment:

| Check | Result |
|---|---:|
| Python tests (excluding collection-blocked Werkzeug test) | **279 passed** |
| Python skipped tests | 2 |
| Python subtests | 68 passed |
| Native Node.js test suite | **58 passed, 0 failed** |
| QR payload parser tests | Passed |
| JavaScript syntax checks | Passed |
| Android manifest XML parse | Passed |
| Native permission-dispatch contract | Passed |
| ZIP integrity | Passed |

The following remains unverified:

- `tests/test_burn_download_quota.py` could not be collected because `werkzeug.test` is not installed.
- Gradle is unavailable.
- Android SDK / Build Tools / ADB are unavailable.
- No APK was built.
- No physical Android 10 camera permission or QR scan was exercised.
- No physical camera, camera switching, gallery-provider, low-light, or focus test was performed.
- `BarcodeDetector` runtime support must still be confirmed on the exact Chrome / Android System WebView version installed on the target phone. Chrome for Android and Android System WebView are not interchangeable compatibility claims.
- No Android WebRTC AAR compilation, audio capture or RTP/ICE runtime qualification is claimed.

## 7. Next NESS Native WebRTC gate

Continue M5.3.1.4 only after a real Android build environment is available:

1. Resolve the exact `io.github.webrtc-sdk:android:150.7871.09` AAR.
2. Establish independently verified SHA-256 dependency metadata.
3. Compile the native source set with `-PnessNativeWebRtcSdk=true`.
4. Execute instrumented runtime tests on Android 10.
5. Qualify actual microphone capture, local/remote audio, interruptions, route changes, TURN and sustained calls.

No native engine ownership or production activation is authorized by this delivery.
