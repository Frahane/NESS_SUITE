# NESS SUITE — Native Media Session Lifecycle Supervisor

**Milestone:** M5.1  
**Date:** 2026-11-27  
**Scope:** Native lifecycle/audio-session supervision around the existing WebView WebRTC engine.

## Executive decision

M5 is not being misrepresented as complete. This delivery implements a bounded lifecycle supervisor on Android and iOS. The WebRTC engine remains in `static/js/voip.js` and the WebView. There is no native libwebrtc integration, no RTP/DTLS/SRTP implementation and no ownership handoff of WebRTC tracks.

The supervisor does not accept calls, authorize identities, modify call state, or bill NCH. It is only allowed to prepare, start, renew, diagnose and stop the native OS media lifecycle for the exact active `call_id`.

## Android implementation

New source:

- `native/android/app/src/main/java/network/privateness/nesssuite/NativeCallMediaSessionService.java`

Integration:

- `MainActivity` exposes the lifecycle methods through the existing exact-origin, main-frame-only native host bridge.
- The bridge refuses to start the service unless the Activity is resumed and `RECORD_AUDIO` is granted.
- The WebView first obtains microphone capture; only after `getUserMedia()` succeeds does the JS flow request the native foreground service.
- API 30+ service start declares microphone + mediaPlayback FGS types; API 29 uses a foreground service with mediaPlayback because Android added the typed microphone FGS constant at API 30. Android documents that API 28+ microphone capture requires a foreground UI or foreground service; the exact Android 10 WebView/renderer/OEM path still needs physical validation.
- The ongoing low-importance notification has a dedicated channel and no sound/vibration. Incoming call ringtone behavior stays on its separate alert channel.
- Service lease: 60 seconds; JS renewal cadence: at most every 15 seconds while the authenticated call heartbeat is running.
- Missing renewal expires the lease, clears the active call binding and removes the foreground notification. Service restart policy is `START_NOT_STICKY`.
- A malformed or different call ID cannot stop/downgrade another valid active service session. This was explicitly hardened after reviewing Android `stopSelfResult(startId)` behavior for a later conflicting start request.
- `MainActivity.onPause()` does not invoke `WebView.onPause()` only while the native media service reports an active lease. If the lease is absent, standard WebView pause behavior remains.

## iOS implementation

New source:

- `native/ios/NESS_SUITE/NESSNativeMediaSession.swift`

Integration:

- `NESSMainViewController` exposes prepare/start/renew/stop/diagnostics through the existing WKScriptMessageHandler trust boundary.
- `AVAudioSession` uses `.playAndRecord`, `.voiceChat` and the OS-appropriate Bluetooth HFP option. It does not force `.defaultToSpeaker`; the system's private receiver route remains the default unless the OS/user changes routing.
- The CallKit answer path preconfigures the VoIP category before fulfilling the `CXAnswerCallAction`; the later WebView `prepare` call is idempotent for the same `call_id`.
- CallKit-owned sessions do not call `setActive(true/false)` from the supervisor. The `CXProviderDelegate` activation/deactivation callbacks remain authoritative.
- Non-CallKit sessions are activated/deactivated by the native shell.
- Interruption end reactivation is attempted only when the system supplies `.shouldResume`. Otherwise the reported state is `activation_failed`, not falsely `active`.
- A 60-second lease watchdog is armed on start and renewed by the JS heartbeat. If the app process is executing and renewals stop, the matching session is cleared. iOS suspension can delay timers; this watchdog is not claimed as an execution guarantee while suspended.
- The Info.plist declares the audio background mode for legitimate active call audio. That declaration alone does not certify WebKit WebRTC continuity under every OS lifecycle condition.

## JavaScript and bridge integration

Updated:

- `static/js/ness-native-host-adapter.js`
- `static/js/ness-platform-bridge.js`
- `static/js/voip.js`
- `templates/voip.html`

Properties:

- Browser/PWA baseline continues to report `nativeCallMediaLifecycle: false`.
- Native capability is advertised only after a ready native handshake and the presence of all five lifecycle methods.
- Call IDs and stop reasons are validated before crossing the privileged bridge.
- Android service start is asynchronous. JS checks native diagnostics over a bounded 1.4-second window and does not equate `startForegroundService()` request acceptance with an active service.
- iOS diagnostics distinguish `active`, `waiting_for_callkit_audio`, `interrupted` and `activation_failed`. A CallKit activation may arrive shortly after the WebView call setup; the lifecycle lease may be renewed while waiting, but the diagnostic state is not described as audio-ready.
- Diagnostics return only bounded enums/booleans. Device route labels, push tokens, private keys and raw native error details are not exposed.
- JS lease renewal runs within the existing Voice call heartbeat; it does not create an independent billing or call-state authority.
- Asset cache versions incremented: native host adapter v6, Platform Bridge v7, Voice v34.

## Preserved invariants

- One NESS SUITE product and existing NESS Voice identity.
- Existing NESS Voice signature and call authorization flow.
- Existing WebRTC signaling and NCH billing authority.
- Browser/PWA and desktop path unchanged.
- Native stop/diagnostic operations are idempotent and call-ID-bound.
- Native lifecycle status is not acoustic proof and does not imply a human heard audio.

## Known limitations / explicit non-claims

1. WebRTC remains in the WebView. There is no native libwebrtc engine and no media track handoff.
2. Android foreground service policy, mic permission, battery optimization, OEM process management and renderer behavior can still interrupt calls.
3. iOS may suspend WKWebView/process execution. `UIBackgroundModes=audio` and `AVAudioSession` do not guarantee that all WebRTC/WebKit calls continue across every background/suspension path.
4. A foreground notification or active AVAudioSession is not proof that RTP packets are flowing or that sound reached a physical transducer.
5. No Android Gradle build, Xcode build, signing, Firebase/APNs live request, simulator or physical-device test was run in this environment.
6. Android SDK/Gradle and Xcode remain developer/CI build tools. End users install only a prebuilt, signed NESS SUITE app; the PWA requires no SDK.

## Required next milestone (M5.2)

A genuine native media-engine feasibility and migration phase:

- pin a supported libwebrtc artifact/source revision and verify its license/SBOM;
- design a single call-session authority shared by WebView signaling and native media;
- specify authenticated SDP/ICE ownership transfer and rollback semantics;
- establish audio route, interruption, Bluetooth, mute and audio-focus policy per OS;
- prove no split-brain `RTCPeerConnection`/native PeerConnection can charge or connect concurrently;
- create Android/iOS device test matrices and release gates before enabling native media ownership.

No full native WebRTC migration is included in M5.1.

## Verification performed in this environment

- Native shell + native host adapter + media lifecycle Node tests: **32 passed, 0 failed** (`npm test` from `native/`).
- Standalone Platform Bridge runtime tests: **5 passed** (`node tests/test_ness_platform_bridge.js`).
- Python regression suite: **258 passed, 2 skipped, 67 subtests passed** with `PYTHONPATH` set to the project root. `tests/test_burn_download_quota.py` was not collected because the `werkzeug` module is unavailable in this environment.
- `node --check`: all three changed JavaScript files passed.
- Swift parser: all iOS Swift source files passed `swiftc -parse`; this is syntax parsing, not Apple SDK type-checking or compilation.
- Android manifest XML and iOS Info.plist parse: passed.
- Xcode project file: `plutil -lint` passed.
- ZIP integrity and source-path preservation: passed. All 205 paths from the M4.3/M4.4 input archive remain present; four new source/documentation/test files were added; no previous path was deleted.

No Android Gradle/SDK toolchain, Xcode build toolchain, simulator, Firebase/APNs credentials or physical devices were available. No APK/AAB/IPA was produced, and no live push or end-to-end call test was performed.
