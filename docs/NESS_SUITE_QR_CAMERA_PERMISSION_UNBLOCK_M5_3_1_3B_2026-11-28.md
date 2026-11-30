# NESS SUITE — QR Camera Permission Unblock

**Milestone:** M5.3.1.3B  
**Date:** 2026-11-28  
**Baseline:** `NESS_SUITE_VoIP_QR_Scanner_Android_Permission_Hardening_M5_3_1_3A_2026-11-28.zip`  
**Scope:** Restore the legitimate camera permission prompt for the NESS Voice QR scanner, preserve the Android WebView permission request during the OS dialog, and make the image fallback unambiguously file-based.

## 1. Confirmed root cause

The failure was not a user error and was not caused by the QR decoder itself.

`app.py`'s global `after_request` security header emitted:

```http
Permissions-Policy: camera=(), microphone=(self), geolocation=()
```

`camera=()` explicitly disabled camera access for every page, including `/voip`. The browser therefore rejected `getUserMedia({ video: ... })` at the Permissions Policy boundary before it could request user permission. That is why the scanner reported a denial without showing the expected browser/Android permission prompt.

This was a security-policy contradiction: the product intentionally exposes an explicit, user-initiated camera scanner on NESS Voice, while the global response header forbade the camera API completely.

## 2. Route-scoped policy correction

The global deny-by-default posture remains intact. The response header is now computed as:

- `/voip` and `/voip/`: `camera=(self)`;
- every other route: `camera=()`;
- all routes retain `microphone=(self)` for the existing voice-note and call flows;
- all routes retain `geolocation=()`.

The camera is not enabled globally. Its use remains limited by the browser's permission system and, in the Android native shell, by the host's `WebChromeClient` checks requiring the trusted NESS origin and the `/voip` main-frame route.

## 3. Android WebView permission lifecycle

The Android host already had the correct two-layer permission contract:

1. Web content requests `RESOURCE_VIDEO_CAPTURE` through `WebChromeClient.onPermissionRequest`.
2. The host requests Android's `Manifest.permission.CAMERA` runtime permission.
3. Only after Android grants the runtime permission does the host grant `RESOURCE_VIDEO_CAPTURE` to the trusted WebView request.

A lifecycle hazard was also corrected. `MainActivity.onPause()` previously paused WebView unconditionally whenever there was no active native media session. The Android runtime permission sheet can temporarily pause the Activity while the `getUserMedia` permission request is pending. Pausing WebView at that moment can cancel the very request that must be granted when the OS callback returns.

WebView is now kept active while either the Android camera or microphone runtime permission prompt is in flight. Normal pause behavior remains unchanged outside those narrowly scoped permission windows.

## 4. QR scanner and image-picker UX

The scanner now:

- explains that the device/browser will ask for camera permission;
- calls `getUserMedia` directly from the explicit Scan/Retry user action, before awaiting capability queries;
- checks the exposed Permissions Policy and reports a blocked server policy distinctly from a user denial;
- distinguishes Android native-shell permission guidance from Chrome site-permission guidance;
- offers an explicit **Request camera access** retry action after a permission denial;
- keeps identity-code entry available as a fallback;
- retains local-only frame processing and immediate camera-track teardown on close, success, cancellation, backgrounding and page teardown.

The old file input used `capture="environment"`. On Android, that capture hint could open a camera-capture intent when the user selected **Choose QR image**, which made the image picker look like the QR scanner. The capture attribute has been removed. **Choose saved QR image** now asks for an existing image file; it is not the live scanner and does not request camera access. Supported file types are PNG, JPEG, WebP and GIF.

The live QR scanner remains the separate **Scan their QR** action. It uses `getUserMedia` and the local `BarcodeDetector` implementation already in the project. If the browser has no QR decoder, the UI does not pretend that selecting an image will work; it disables that path and directs the user to enter the public identity code.

The dark camera-preview placeholder also received a contrast correction so its title and explanatory copy remain readable in both application themes. The Voice stylesheet and runtime URLs were cache-busted to `voip.css?v=27` and `voip.js?v=44`, ensuring clients do not keep using the pre-fix scanner bundle.

## 5. Security invariants preserved

- Camera permission is permitted only on the NESS Voice route at the HTTP policy layer.
- Android grants `RESOURCE_VIDEO_CAPTURE` only for the exact trusted origin and trusted Voice main-frame path.
- Microphone and camera permissions remain independent.
- Camera frames and selected QR images are decoded locally; they are not uploaded to NESS servers.
- A decoded QR only prefills the public identity review flow. It does not save a contact, approve a fingerprint, create trust or start a call.
- The NCH ledger, xPub integration, payment flows, signed call signaling and server media ownership were not modified.
- `nativeWebRTCMedia` remains `false`; native media ownership remains server-denied with HTTP 403 until its separate release qualification is complete.

## 6. Validation

| Check | Result |
|---|---:|
| Native-shell Node test suite | **58 passed, 0 failed** |
| Python unit tests (Werkzeug-dependent module excluded) | **123 passed, 0 failed** |
| JavaScript syntax check (`node --check static/js/voip.js`) | Passed |
| Python syntax compilation (`compileall`) | Passed |
| Route-scoped Permissions-Policy source contract | Passed |
| Scanner permission and file-picker contracts | Passed |
| Android permission-prompt lifecycle contract | Passed |

The full Python discovery command cannot collect `tests/test_burn_download_quota.py` because `werkzeug.test` is not installed. The remaining 123 Python tests were executed separately and passed.

## 7. Explicitly unverified

This is a source-level fix, not a physical-device certification.

- Flask is unavailable in this execution environment (`HAS_FLASK=False`), so an actual Flask test-client response-header assertion could not be run.
- The Chromium automation smoke attempt was blocked by the execution sandbox (`ERR_BLOCKED_BY_ADMINISTRATOR`) before it could load its local test origin.
- Android SDK, Gradle and ADB are unavailable; no APK/AAB was built.
- No Android 10 physical device was attached; the Android runtime permission sheet and QR scan were not physically observed after the change.
- No new full Red Team scan was completed.

The next device acceptance test must verify the actual response header on `/voip`, confirm that Android displays the camera permission sheet on first scan, grant it, decode a second device's NESS QR, deny permission and retry, and confirm that the camera stops when the dialog closes or the app backgrounds.

## 8. Source preservation

The archive was built from M5.3.1.3A. All 270 baseline files are retained. No source file was deleted. Thirteen existing files were modified, two release files were added (this report and its machine-readable result), and the final archive contains 272 files. Changed files are limited to the route policy, Android permission lifecycle, QR scanner UI/logic/styles, related contract tests, cache-busting references and Voice documentation.

**Verdict:** the blocker was found and corrected at the actual policy boundary. After deployment of this release, the camera API is no longer denied before the browser/native permission flow can run. Physical confirmation on the target Android device remains mandatory.
