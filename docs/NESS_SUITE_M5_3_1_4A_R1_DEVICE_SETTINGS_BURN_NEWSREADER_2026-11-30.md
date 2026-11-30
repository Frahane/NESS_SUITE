# NESS SUITE — M5.3.1.4A-R1

## Device Settings Native Notification Controls & NESS Burn Editorial Typography

**Date:** 2026-11-30  
**Base:** M5.3.1.4A — Native Suite Service Notification Bridge  
**Release type:** corrective source release; not the iOS APNs milestone

---

## 1. Executive result

Two user-visible defects reported against M5.3.1.4A have been addressed in source:

1. The six product notification selectors in shared **Device settings** could remain permanently disabled in the integrated Android shell. The native settings bridge is now available on the exact first-party Suite routes that render this panel, while all privileged Voice/media/identity operations remain restricted to `/voip`.
2. NESS Burn note typography was inconsistent. The canonical editorial face is **Newsreader**, matching the original serif design. It is now applied consistently to the author editor, author preview, and published/public note content, including nested pasted markup.

This is a corrective release on top of M5.3.1.4A. It does not claim iOS service-notification parity and does not activate native WebRTC media.

## 2. Device Settings — root cause and correction

### Root cause

The defect was architectural, not a checkbox drawing issue:

- The shared runtime treated every native shell as outside the browser Web Push path and had no successfully completed native Suite-settings handshake with which to unlock the six selectors.
- The native host adapter was loaded only on the Voice page, although Device settings is shared by the other Suite products.
- Android's WebMessage route guard accepted privileged requests only from `/voip`; simply loading the adapter on Burn, Pay, Storage, or another product page would still have resulted in a rejected native request.

These three conditions made the checkboxes appear inert because the runtime correctly kept controls disabled when it could not prove a supported native settings path.

### Correction

- Load `ness-native-host-adapter.js` before the shared settings runtime on every first-party page that renders Device settings.
- Add only two native bridge methods to the first-party product-route exception:
  - `getNativeSuiteNotificationPreferences`
  - `setNativeSuiteNotificationPreferences`
- Keep all existing privileged Voice/media/identity calls restricted to the trusted Voice route. The exception is method-scoped, main-frame-only, origin-bound, exact-payload validated, and request-ID replay guarded.
- Allow only the six canonical product identifiers: `tempmail`, `burn`, `pay`, `ssh`, `storage`, and `wormhole`. Duplicates and unknown values are rejected before crossing the bridge.
- Expose an immutable native transport platform (`android` or `ios`). The shared runtime now explicitly refuses to treat an iOS WebKit bridge as an Android FCM implementation.
- Unlock checkboxes only after all Android preconditions pass: the operator transport flag is enabled, the Android host reports Firebase support, and the device is paired. No product is preselected.
- Persist consent changes synchronously and fail closed if persistence fails. When changing an existing selection, enqueue revocation of the prior server grant before replacement registration. This includes the empty selection used to disable notifications.
- Keep Suite notification permission independent from NESS Voice call-alert permission. Android app-level notification permission and product channels are checked without calling `NativeCallAlertService.notificationsEnabled()`.

The runtime now displays an explicit reason when the transport, app build, platform, pairing, or OS permission is unavailable instead of presenting a silent, dead control surface.

### Required deployment implication

`MainActivity.java` changed because the previous Android APK enforced the `/voip`-only route policy. Updating only the web server cannot remove that old native restriction. **A new Android APK/AAB built from this source is required** before the native Device settings selectors can work in the integrated Android app. The web source/server assets must also be deployed so the cache-busted runtime and adapter are served.

## 3. NESS Burn — Newsreader restoration

The original editorial typeface is **Newsreader**, not Inter. The original page already requested Newsreader from Google Fonts, but the editor and author-preview rules had inconsistent declarations, and pasted HTML could contain child-level `font-family`, `font` shorthand, or legacy `<font face>` declarations. A family set only on the parent does not defeat those child declarations.

Corrections:

- Make Newsreader the explicit editor and author-preview family.
- Apply a final canonical Newsreader rule with `!important` to the editor, public note wrapper, and every descendant so pasted inline font declarations cannot silently replace the design.
- Sanitize note HTML when saving drafts, restoring drafts, generating the standalone note file, rendering the author preview, and rendering the published/public note.
- Remove embedded style blocks and legacy face attributes; remove inline `font-family` and `font` shorthand while retaining other inline formatting.
- Retain the Newsreader Google Fonts request and add font-host preconnects.
- Bump Burn CSS and JavaScript asset versions so older cached assets cannot keep the inconsistent typography in place.

The result preserves the intended editorial contrast: Inter remains the interface typeface; Newsreader is reserved for the written note itself.

## 4. Security and regression boundaries

- No changes were made to `nch_xpub.py`, `payment_intents.py`, or `payment_security.py`.
- No files were deleted from the M5.3.1.4A baseline.
- Native WebRTC remains opt-in and disabled in production. The browser/WebView remains the media owner for production calls; no hidden native fallback was introduced.
- The M150 dependency pin and existing native media authority tests remain in force.
- The Android route exception does not authorize general Voice methods on product pages.
- Native iOS Suite service notifications remain disabled until APNs registration and the iOS receiver are implemented.

## 5. Qualification

### Automated checks completed

| Check | Result |
|---|---:|
| Native Node test suite (`npm test`) | **69 passed, 0 failed** |
| Python unit tests available in this environment | **126 passed, 0 failed** |
| Focused frontend/UI/platform contracts | **35 passed, 0 failed** |
| JavaScript syntax checks (`burn.js`, shared runtime, native host adapter) | Passed |
| Python bytecode compilation of application modules | Passed |
| JSON files parsed (including this release report) | 14 valid |
| XML files parsed | 5 valid |
| Native WebRTC/M150 and authority regression contracts | Passed as part of the Node suite |
| Deleted baseline files | **0** |

### Environment limitations — not represented as successful tests

- The complete Python discovery run cannot import `tests/test_burn_download_quota.py` because `werkzeug.test` (and Flask/Werkzeug dependencies) are not installed in this execution environment. The other 126 Python tests were executed separately and passed.
- No Gradle executable, Gradle wrapper, or Android SDK is available here. The Android APK/AAB was therefore **not compiled**.
- No physical Android 10 device was available for UI, permission, FCM registration, notification-channel, or post-revocation testing.
- No production Google FCM request was sent. A passing source/contract test is not proof of provider acceptance or device presentation.

The physical Android 10 qualification gate remains mandatory after building and installing the updated APK. Verify checkbox toggling, persistence after closing/reopening Device settings, permission-denied and permission-granted paths, each of the six Android channels, server registration, service notification receipt, selection changes, disable/revoke, and unpair/revoke recovery.

## 6. Release identity

Release: **NESS SUITE M5.3.1.4A-R1**  
Scope: Device Settings native bridge + NESS Burn Newsreader typography  
Qualification details: `reports/NESS_SUITE_M5_3_1_4A_R1_QUALIFICATION_2026-11-30.json`

Source delta against the 283-file M5.3.1.4A archive: **24 existing files modified, 2 documentation/report files added, 0 files deleted; 285 files total**.

This release fixes the identified source defects. It does not certify the Android device path until the updated native binary has passed the physical qualification gate above.
