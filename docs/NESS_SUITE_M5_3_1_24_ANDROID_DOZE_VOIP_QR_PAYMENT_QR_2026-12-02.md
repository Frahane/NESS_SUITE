# NESS SUITE M5.3.1.24

## Android Doze / Native FCM, Voice QR branding, Payment QR recovery

**Baseline:** M5.3.1.23  
**Date:** 2026-12-02  
**Status:** source delivered; physical Android/Doze qualification remains required.

## 1. User-visible defects addressed

### 1.1 Incoming call while the Android device is idle or locked

The Android source already contains the native FCM receiver and the server sender uses Android FCM priority `HIGH`. This release hardens the native wake path and makes its prerequisites explicit:

- Adds a bounded partial wake lock, capped at 90 seconds and the invitation expiry.
- Keeps the wake path driven only by a server-originated FCM invitation; WebView JavaScript cannot fabricate the native alert.
- Uses a one-use, expiring nonce for the full-screen Activity PendingIntent. The Activity only turns on the screen / shows over the lock screen after consuming that exact nonce.
- Does not allocate a pending full-screen wake record if Android denies full-screen intent permission.
- Exposes channel sound/vibration, notification permission, FCM setup/registration, ringer mode, full-screen permission and battery optimization diagnostics.
- Fixes the native diagnostic field name from `ringMode` to `ringerMode`, matching the JavaScript normalizer.
- Adds a direct OS notification-channel settings action and includes explicit OEM Auto-start/background activity guidance in readiness feedback.
- Uses the PrivateNess Network brand for native call notifications: a white alpha-mask small status icon and a blue brand large icon.
- Bumps native Android version to `versionCode 2` / `versionName 0.2.1` so the changed Java receiver/service is distinguishable from the prior installed binary.

**Transport distinction:** Browser/PWA Web Push (`pywebpush`, VAPID and a Service Worker) is separate from native APK incoming-call wake-up (Firebase Cloud Messaging). Installing `pywebpush` does not configure the native Firebase Messaging service.

The server-side FCM sender uses HTTP v1 Android `HIGH` priority. FCM can wake a sleeping/Doze device for urgent, user-visible messages, but it can downgrade high-priority traffic if the app repeatedly fails to produce visible notifications. Android notification settings, the call channel, battery policy, OEM Auto-start/power management and Do Not Disturb remain authoritative.

A native APK must be built with a Firebase Console `google-services.json` containing the exact package ID for the chosen build variant. The server separately requires `NESS_FCM_PROJECT_ID`, `GOOGLE_APPLICATION_CREDENTIALS` (or supported workload identity), `NESS_NATIVE_ANDROID_APP_IDS`, and `NESS_VOIP_NATIVE_PUSH_STORAGE_KEY`. The client `google-services.json` and server service-account credential are different files and neither is included in this archive.

A fail-closed build script was added:

```bash
cd native
npm run build:android:debug:push
```

It requires `NESS_SERVER_ORIGIN`, the selected `NESS_APP_ID` / build channel and the exact debug Firebase client file before building. For debug, the Firebase Android package is `NESS_APP_ID.debug`; release uses `NESS_APP_ID`.

### 1.2 NESS Voice identity QR

- Keeps the portable `NESSVOICE1:` identity payload; no origin-bound URL is encoded as identity data.
- Restores a small central PrivateNess Network mark on a white circular plate, with a thin brand-green edge.
- Uses error-correction level `Q`, a 40 px plate and 26 px mark on the 480 px canvas to preserve a safe data area.
- The imported public identity remains subject to fingerprint review and explicit user confirmation.

A local decoder check was run on a 269-character synthetic `NESSVOICE1:` payload generated with the same dimensions, Q-level correction and 40 px centre plate. OpenCV decoded the complete payload exactly. This is a codec check, not a physical-camera qualification on the user's two devices.

### 1.3 Payment QR (TempMail / NESS Pay invoice)

- Fixes the TempMail payment modal bug that emptied `#pay-qr-wrap` and deleted its `#pay-qr-frame` child. The frame and hint now remain mounted.
- Generates the QR locally when the payment intent returns an address and preserves the frame for later show/hide operations.
- Keeps a copyable address fallback if the QR library or encoding fails.
- Hardens the public invoice QR renderer with render sequence protection, local data-URL validation, image load/error handling and explicit status text.
- Continues using the bundled local `qrcode-1.5.3` script; no QR vendor request is required.

These changes repair the code paths, but a live payment page still needs a valid invoice/payment intent address from the running server before a QR can be rendered.

### 1.4 Open Graph assets

**No files from `static/og/` are included in this archive, by explicit user request.** Existing templates continue to reference the existing local assets by their established names. Extracting this archive over the user's project does not delete pre-existing files; their 11 local OG PNGs remain in place.

## 2. Important deployment distinction for Doze

A browser-installed PWA is not the native Android shell. It cannot execute `IncomingCallMessagingService`, the native call foreground service or the native full-screen call Activity.

For actual locked-screen wake-up, install an APK built from `native/android` with the matching Firebase client configuration, pair the installation, wait for FCM token registration, and configure the server-side FCM sender. In NESS Voice > Device settings > Check background call readiness, verify:

- Firebase client configured.
- Native installation paired.
- FCM push registration `registered`.
- Android notification permission granted.
- `NESS Voice calls` channel enabled at audible importance, with sound and vibration.
- Full-screen intent allowed where the Android version enforces that permission.
- Battery optimization/background allowance enabled.
- On some Infinix/XOS builds, Auto-start and background activity also allowed in vendor settings.

A successful readiness check proves local configuration only. The final acceptance test must use two physical identities and the receiving phone locked/in Doze. Confirm the server accepted the FCM send, the native `onMessageReceived` path ran, the notification appeared, ringtone playback became active, and call state was reconciled. Provider acceptance alone is not proof of device delivery.

The current build environment has no Gradle executable and no Android SDK (`ANDROID_HOME` / `ANDROID_SDK_ROOT` unset). Therefore this release does **not** claim a compiled APK or physical Doze test.

## 3. Files changed (principal)

- `static/js/app.js`
- `static/js/invoice.js`
- `static/js/voip.js`
- `templates/index.html`
- `templates/invoice.html`
- `templates/voip.html`
- `static/service-worker.js` (retained brand icon references)
- `native/android/app/src/main/AndroidManifest.xml`
- `native/android/app/src/main/java/network/privateness/nesssuite/NativeCallAlertService.java`
- `native/android/app/src/main/java/network/privateness/nesssuite/MainActivity.java`
- `native/android/app/src/main/java/network/privateness/nesssuite/NativeDeviceIdentity.java`
- `native/android/app/src/main/res/drawable-nodpi/ness_voice_notification_small.png`
- `native/android/app/src/main/res/drawable-nodpi/ness_voice_notification_large.png`
- `native/android/app/build.gradle`
- `native/package.json`
- `native/README.md`
- `.env.example`
- `tests/test_m5231_24_regressions.py`

## 4. Qualification results

- Python: **570 passed**, **9 skipped**, **79 subtests passed**.
- One test module, `tests/test_burn_download_quota.py`, was excluded from collection because this audit environment lacks `werkzeug.test`. It is not counted as passed.
- Native Node.js suites: **98 passed**, **0 failed**.
- Python `compileall`: PASS.
- JavaScript syntax checks (`voip.js`, `app.js`, `invoice.js`, `ness-platform-bridge.js`, `ness-native-host-adapter.js`): PASS.
- Android manifest XML parse: PASS.
- QR local decoder check: exact payload decoded with the small central brand mark.
- Android Gradle build: NOT RUN (Gradle and Android SDK are unavailable in this environment).
- Real FCM/Doze delivery and physical camera/payment checks: NOT RUN; require the user's Firebase configuration and physical Android devices.

## 5. Archive hygiene

The ZIP excludes:

- all `static/og/` files (the user's local images are intentionally retained in the working project but not bundled);
- private `.env` files (only `.env.example` is included);
- `.pem`, `.key`, Firebase `google-services.json`, service-account credentials, keystores and signing material;
- local SQLite databases, logs, Python caches, pytest cache, Gradle build output and generated binaries.

No user's local OG assets or private credentials are overwritten or removed by the archive.
