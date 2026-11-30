# NESS SUITE — Native Call Alert Engine (M4.3 / M4.4)

**Date:** 26 November 2026  
**Status:** Android FCM receive/alert source and Apple PushKit/CallKit source integrated. Provider credentials, signed release binaries, live provider delivery and physical-device qualification remain required.

## Scope

This increment completes the platform receive/presentation source path on top of M4.1/M4.2 provider delivery and M3 native device identity:

- Android Firebase Messaging registration callback, FCM token registration through the paired-device proof protocol, incoming-call and call-stop message handling, bounded native alert playback, user-controlled notification channel, CallStyle notification, optional full-screen presentation and expiry fallback.
- Apple PushKit VoIP token acquisition/registration, genuine incoming-call handling, prompt CallKit presentation, CallKit answer/end action handoff into the existing NESS Voice WebView, and signed device-key status reconciliation.
- A narrowly scoped server endpoint, `POST /api/voip/native/device/call-status`, which lets an already-paired callee device read its own call state. It cannot accept, reject, connect, bill or mutate a call.
- A policy correction for Apple: the native push worker suppresses subsequent APNs VoIP pushes for `call_stopped`; Apple documents that after the initial VoIP push, hang-up/cancel information should use the established network connection rather than another VoIP push.

## Android receive and alert path

`IncomingCallMessagingService` accepts only bounded, correctly shaped NESS Voice data messages. It rejects unknown types and stale/overlong invitations. It checks the delivered FCM priority before attempting a background foreground-service start; a downgraded message cannot assume the high-priority exemption.

`NativeCallAlertService`:

- Creates a dedicated `NESS Voice calls` notification channel and respects the user's channel sound, notification permission, ringer mode and system controls.
- Uses a looping `MediaPlayer` against the user-selected channel ringtone, with asynchronous preparation to avoid blocking the service main thread.
- Publishes a CallStyle incoming-call notification. Answer/decline actions only open the trusted NESS Voice route; they do not authorize a call or NCH billing from notification code.
- Uses a full-screen intent only when platform permission is available. On Android 14+, this remains subject to `NotificationManager.canUseFullScreenIntent()` and store/user policy.
- Stops the alert on a server-originated `call_stopped` FCM control or at the invitation's original server expiry. Older Android versions have a bounded alarm fallback for notification expiry.
- Falls back to a regular user-visible notification when foreground service start is unavailable or the message priority has been downgraded. This fallback is not claimed to provide a repeating ringtone.

The ringtone player requests transient audio focus, pauses on transient focus loss, resumes on focus gain, and abandons focus when the alert ends. The ringtone player is not evidence that a person heard the sound. A muted device, disabled channel, audio routing, Do Not Disturb, battery restrictions, OEM process policy or denied permissions can still prevent audible presentation.

## Android configuration

Android Firebase Messaging is enabled only when the deployment-specific `native/android/app/google-services.json` exists and contains the exact Gradle application ID for the selected variant. The file is a private deployment input and is excluded from source archives. The release preflight fails closed when the exact production variant is not configured.

The server-side worker additionally requires `NESS_FCM_PROJECT_ID` and Google Application Default Credentials / workload identity or an equivalent protected service credential. No Firebase credential or provider request was available in this build environment.

## Apple PushKit and CallKit

`NESSCallCoordinator` starts a PushKit VoIP registry, stores the raw VoIP token in device-only Keychain storage, and registers it through M3's paired-device proof flow. The token hash is retained for diagnostics; the raw token is not sent to JavaScript.

Only a valid `incoming_call` event is accepted from the VoIP channel. The coordinator reports the call to CallKit without delaying the OS call presentation on a server preflight. CallKit answer/end actions are held pending until the existing NESS Voice WebView completes the authenticated server operation. Native code does not directly accept, reject, connect or bill a call.

The app persists a bounded record of active call identifiers and expiry, restores that small record on relaunch, and reconciles call state using a P-256 signature from the already-paired installation key. The server endpoint binds the query to both the active device and its paired wallet identity, applies timestamp and nonce replay protection, and returns only the call state and expiry. A short accepted-state grace handles the race where the server commits the WebView's accept operation immediately before the native bridge completion reaches CallKit; a call accepted elsewhere is dismissed when this installation never confirms its own authenticated action.

### Apple cancellation rule

The worker deliberately does **not** send a second APNs VoIP push to cancel a previously announced call. `call_stopped` is suppressed for `apns_voip`; Android FCM can still receive that control event. On Apple, the app uses the authenticated server connection/status endpoint to notice a remote hang-up and dismiss CallKit. If iOS suspends the process or network access is unavailable, this reconciliation can be delayed; the server call deadline is the bounded local fallback. The 3-second status timer is best-effort while the process is scheduled, not a guarantee of continuous execution in the background. Both ringing and answered CallKit records are reconciled: answered calls are not expired by the original invitation deadline, and remain eligible for status reconciliation after that deadline. This is necessary to avoid ending a legitimately answered call merely because its original ringing lease elapsed, and to remove the native call surface after a remote hang-up. When iOS suspends the process, the server-side ringing deadline remains the fallback for unanswered calls; an active answered call still depends on the normal call-session lifecycle and cannot be promised continuous native reconciliation while the app is suspended.

## Server call-status endpoint

The endpoint accepts an exact fixed schema and a P-256 signature over:

`NESS-VOICE-NATIVE-CALL-STATUS-v1\n{wallet_id}\n{device_id}\n{call_id}\n{nonce}\n{timestamp}`

It verifies that the paired device is active, applies the 90-second timestamp window and one-use 24-byte nonce, rate-limits the route, scopes the call lookup to `callee_id == paired wallet`, invokes server cleanup for expired calls, and returns a read-only state. There is no call-control operation in this endpoint.

## Delivery-state semantics

The system continues to distinguish:

- `PROVIDER_ACCEPTED`: FCM/APNs accepted the provider request.
- `DEVICE_DELIVERED`: the app's native receiver actually processed the message (not inferred from provider acceptance).
- `ALERT_PRESENTED`: the platform notification/call UI was actually posted/reported.
- `RINGTONE_STARTED`: the local ringtone player actually entered its playing state.
- `ANSWERED` / `CONNECTED`: only the existing authenticated NESS Voice call engine can establish these states.

This increment does not claim acoustic proof or human hearing. It also does not claim a native event receipt unless the corresponding signed receipt has actually been sent and accepted by the server.

## Product-service notification boundary (M5.3.1.3C audit)

The native call-alert registration described above is not a general NESS SUITE notification transport. Its native device key and token registration are scoped to NESS Voice. It is not linked to the browser product `X-Device-Id`, and `IncomingCallMessagingService` intentionally accepts only Voice `incoming_call` and `call_stopped` event types. The iOS token is a PushKit VoIP token. It must not be used for TempMail, Burn, Pay, SSH, Storage or Wormhole alerts.

General product notifications are currently Web Push only, in supported HTTPS browser/PWA contexts. Native general alerts require a separately consented, signed binding between the paired native device and the product device ID, per-service preferences, a native event receiver/presenter, and a normal APNs alert-token registration path on iOS. This work is not implemented or qualified in M5.3.1.3C. Do not mark native product notifications complete and do not advance the WebRTC production gate until this separate capability is implemented and tested.

## Important limitations / production gates

- No real FCM or APNs provider request was sent; production credentials and device tokens were not available.
- No Android APK/AAB or iOS IPA was compiled or signed in this environment. Gradle/Android SDK and Xcode/iOS SDK were not installed.
- No emulator, Android 10 handset or physical iOS device was tested.
- Android FCM high-priority delivery can be downgraded; then the repeating foreground-service ringtone path is not guaranteed and the implementation falls back to a normal notification.
- Android notification permission, channel configuration, sound, DND, full-screen intent access and OEM battery policy remain user/system controlled.
- Apple background status reconciliation is subject to iOS scheduling and connectivity. No second PushKit VoIP cancellation push is sent by design.
- M4 implements native alerting and OS call-surface plumbing only. The actual WebRTC/media engine remains the existing NESS Voice WebView path; this delivery does not migrate media ownership to native code or certify uninterrupted voice media while the WebView is backgrounded, suspended or the device is locked.
- Play Integrity / App Attest, release signing, provider credential installation, store policy declarations, device matrix tests and end-to-end operational monitoring remain release gates.
- The Web/PWA path remains available on all supported desktop/mobile platforms; native alerts are an enhancement of the optional Android/iOS NESS SUITE distributions.

## Verification performed

- Python suite excluding `tests/test_burn_download_quota.py`: **258 passed, 2 skipped, 67 subtests passed**.
- The skipped tests are the suite's pre-existing browser tests whose local HTTP pages are blocked by this environment policy.
- `tests/test_burn_download_quota.py` could not be collected because Werkzeug is not installed.
- Native Node contract suite: **22/22 passed**.
- Swift source parse: passed (`swiftc -parse`).
- Python compilation: passed (`compileall`).
- No Gradle build, Xcode build, provider request or device test was possible in this environment.
