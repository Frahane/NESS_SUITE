# NESS SUITE native shell (M5.1)

This directory contains the integrated Android and iOS application shells for NESS SUITE. It is not a second NESS Voice product and does not create a second Voice identity.

## Architecture

- Android: one launcher application backed by Android WebView and AndroidX WebKit's origin-scoped `WebMessageListener`.
- iOS/iPadOS: one application target backed by `WKWebView` and a main-frame-only `WKScriptMessageHandler`.
- Both shells load the deployed NESS SUITE application from one exact, build-time-approved HTTPS origin, starting at `/suite`.
- The privileged bridge is exposed only to the exact origin and only authorizes messages while the top-level page is `/voip`.
- The bridge does not use `addJavascriptInterface`, wildcards, arbitrary external page privileges, or Capacitor's production `server.url` pattern.
- The browser/PWA application remains the universal path for Android, iOS/iPadOS, Windows, macOS and Linux. Native applications are optional platform distributions, not prerequisites for using NESS SUITE.

A native binary is intentionally pinned to one server origin. This avoids granting native privileges to arbitrary tenant hosts. Multiple independent server domains currently require separately approved builds; a signed tenant-routing/bootstrap protocol must be designed before widening this trust boundary.

## Build prerequisites (developer/CI only)

Android build: JDK 17 or newer, Gradle 8.13 or newer, Android SDK Platform 36 and Android Build Tools installed. The Android app declares `minSdk 24`, so Android 10/API 29 meets the configured minimum, but physical-device validation is still required.

iOS build: macOS with Xcode and the iOS 15+ SDK. This container cannot compile or sign an iOS application.

**End users install only a prebuilt, signed NESS SUITE application. They do not install Android SDK, Gradle, Xcode, Node.js or development dependencies.**

## Configure a development build

Set the following in a protected local build environment (do not commit secrets):

```sh
export NESS_SERVER_ORIGIN='https://your-approved-ness-suite-host.example'
export NESS_APP_ID='com.privateness.nesssuite.dev'
export NESS_BUILD_CHANNEL='development'
```

The origin must be a canonical origin only: no path, credentials, query, fragment or wildcard. The script generates ignored build files:

- `android/app/build-config.properties`
- `ios/Config/Native.xcconfig`

Build Android debug:

```sh
npm run preflight
npm run build:android:debug
```

Build iOS simulator:

```sh
npm run preflight
npm run build:ios:simulator
```

Run native contract tests without a device SDK:

```sh
npm test
```

## M4 Android FCM setup

Place the environment-specific Firebase configuration at:

```text
android/app/google-services.json
```

The JSON must contain the exact `applicationId` used by the selected Gradle variant. Debug appends `.debug` to `NESS_APP_ID`; release uses the production app ID unchanged. Preflight rejects a config file without the exact variant. The file is ignored and excluded from ZIP deliveries.

The backend requires `NESS_FCM_PROJECT_ID` and Google Application Default Credentials / workload identity (or a protected equivalent service credential). Do not place service-account JSON or private keys in the archive, application assets, client configuration or source repository.

The Android receiver validates invitation identifiers and expiry, checks delivered FCM priority before attempting a background foreground-service start, and falls back to a regular notification if the high-priority exemption is unavailable. The repeating ringtone uses asynchronous `MediaPlayer` preparation and follows the sound and importance configured by the user for the `NESS Voice calls` notification channel. The Android 14+ full-screen intent path is conditional on the special access reported by `NotificationManager.canUseFullScreenIntent()`.

FCM provider acceptance is not evidence of device delivery or audible output. Priority may be downgraded when messages do not consistently result in user-visible notifications. Battery policy, notification permission, channel settings, Do Not Disturb, mute and OEM lifecycle controls remain authoritative.

## M4 Apple PushKit / CallKit setup

The iOS target declares the VoIP background mode and the `aps-environment` entitlement. The application must be registered with Apple Push Notifications and have a matching provisioning profile and VoIP topic. The backend configuration is deployment-only:

- `NESS_APNS_AUTH_KEY_PATH`
- `NESS_APNS_KEY_ID`
- `NESS_APNS_TEAM_ID`
- `NESS_APNS_VOIP_TOPIC` (exact bundle ID plus `.voip`)
- `NESS_APNS_USE_SANDBOX`

The native app acquires the PushKit VoIP token, stores it in device-only Keychain storage and registers it through the paired-device proof protocol. A normal APNs token is not accepted as a VoIP token.

Apple's documented flow is followed: only an actual incoming-call VoIP push is sent to PushKit; remote call cancellation is communicated over the established network connection/status endpoint, not by a second VoIP push. The CallKit action remains pending until the existing NESS Voice server operation succeeds. If the app is suspended or offline, status reconciliation can be delayed; the server-side call expiry remains the bounded fallback. No background-execution guarantee is claimed.

## M3 device identity and pairing

M3 adds an independent per-installation P-256 signing key:

- Android: generated in Android Keystore; the private key is never exported. The reported hardware/software storage class is diagnostic metadata, **not remote attestation**.
- Apple: Secure Enclave P-256 signing key where available; without Secure Enclave, a software CryptoKit P-256 key is stored as device-only Keychain-protected data and loaded into the app process for signing. The fallback is not a non-exportable hardware key. No App Attest or hardware-attestation claim is made.
- Pairing requires both the existing NESS Voice identity signature and a one-use challenge signed by the native installation key. The native private key is never copied into IndexedDB or sent to the server.
- `getDeviceIdentity` is read-only. A key is created only after the explicit “Secure this installation” action.
- The server enforces an exact application-ID allowlist. An app ID and a client-reported key-storage class are metadata, not proof that a genuine signed binary or genuine hardware is present.
- The server inventory never returns push tokens. Revocation clears the stored native token and invalidates outstanding proof challenges.

Configure exact deployment application identifiers in the protected server environment:

```sh
NESS_NATIVE_ANDROID_APP_IDS='com.privateness.nesssuite'
NESS_NATIVE_IOS_APP_IDS='com.privateness.nesssuite'
```

For development, configure the exact debug and development bundle IDs separately. Empty allowlists disable native pairing. Wildcards and prefix matching are not supported.

## Production release gates

Android release requires `--android-release` preflight, an exact production `google-services.json`, an existing absolute keystore path, and the store password, alias and key password in protected environment variables. iOS release requires `--ios-release`, a valid Apple Team ID and an approved provisioning profile identifier. Release signing secrets are never written into generated app configuration or printed by preflight.

Both release paths require `NESS_RELEASE_ORIGIN_APPROVED=1`. A generic `NESS_RELEASE_SIGNING_READY=1` flag is deliberately not accepted as a substitute for actual signing inputs.

Still mandatory before production: Play Integrity / App Attest, store policy review (including Android full-screen intent eligibility), release signing, live provider credential tests, APNs sandbox/production checks, physical-device testing across supported OS versions, offline/Doze/OEM battery tests, push-delivery observability and incident/revocation drills.


### M4 media boundary

M4 adds native push reception, alert playback and OS call-surface integration. It does not migrate the WebRTC/media engine: media remains owned by the existing NESS Voice WebView path.

### M5.1 native media-session lifecycle supervisor

M5.1 adds an explicitly limited lifecycle supervisor around the existing WebView WebRTC session. It is **not** a native RTP engine and does not transfer `RTCPeerConnection`, tracks, DTLS/SRTP, signaling or billing ownership out of `static/js/voip.js`.

Android:

- `NativeCallMediaSessionService` exposes a short, call-ID-bound foreground-service lease (60 seconds), renewed by the active Voice heartbeat at a 15-second cadence.
- The service requires `RECORD_AUDIO`; the bridge starts it only while the native Activity is resumed and after WebView microphone capture has been granted. This ordering matters because microphone foreground-service starts are restricted by Android's while-in-use permission rules.
- The service uses microphone + mediaPlayback foreground-service types on API 30+, and mediaPlayback only on API 29. The foreground notification is separate from the incoming-call ringtone channel.
- A mismatched/replayed start cannot stop or downgrade an already active call service. A missing renewal expires the lease, removes the ongoing notification and returns the service to an inactive state. The service is `START_NOT_STICKY`; it does not pretend to recover an active media session after process death.
- `MainActivity` avoids calling `WebView.onPause()` only while the matching native supervisor is confirmed active. Otherwise WebView lifecycle is handled normally.

Apple:

- `NESSNativeMediaSession` configures `AVAudioSession` as `.playAndRecord` / `.voiceChat`, uses the platform Bluetooth HFP option available to the OS version, and reports only a bounded output-route class.
- For a CallKit answer, the VoIP category is configured before the `CXAnswerCallAction` is fulfilled. CallKit remains the sole activator/deactivator for calls owned by a CallKit action. Non-CallKit initiated calls are activated by the native shell.
- Audio interruption notifications are observed. The shell reactivates only when the OS signals `.shouldResume`; otherwise diagnostics fail closed.
- A 60-second lifecycle lease is renewed by the WebView call heartbeat. If renewal ceases while the process is executing, the supervisor clears its state and deactivates only sessions it owns. iOS may suspend the process; this timer is not a promise of execution while suspended.
- `UIBackgroundModes` includes `audio` for legitimate ongoing audio use. This setting does not itself guarantee that a WKWebView WebRTC session survives every suspension, route change, thermal or OS lifecycle decision.

Cross-platform limits:

- A `RINGING` or `CONNECTED` server state still comes from the existing authenticated NESS Voice flow. Native lifecycle diagnostics are not proof that sound reached a speaker or that a human heard it.
- Android's foreground-service lease and Apple's AVAudioSession ownership reduce avoidable lifecycle interruptions; neither is an absolute background execution guarantee.
- There is no native libwebrtc build, no native RTP/DTLS/SRTP transport, no native track ownership and no media handoff from the WebView. Full background call continuity remains **uncertified** until a dedicated native WebRTC media-engine migration and physical-device validation are completed.
- PWA, desktop browsers, Web Push, NCH billing and the existing browser WebRTC path remain the universal baseline. The native shell is optional and users do not install development SDKs.


### M5.2 native WebRTC dependency pin and media ownership guard

M5.2 establishes the dependency and ownership boundary for a later native PeerConnection implementation. It does **not** instantiate native WebRTC and does not move media out of the WebView.

- `native/webrtc/WEBRTC_DEPENDENCY_LOCK.json` pins the Android AAR and Apple XCFramework distribution to M150.7871.09, records the upstream revision and the Apple binary SHA-256 supplied by its Swift package manifest.
- Android dependency resolution is opt-in only: `-PnessNativeWebRtcSdk=true`. The default `nessNativeWebRtcSdk=false` leaves the shipped Android dependency graph and application footprint unchanged.
- The Apple wrapper package is isolated under `native/webrtc/ios/`. It is not referenced by the production NESS_SUITE Xcode target in M5.2.
- No prebuilt SDK binary is vendored in the source archive. The Android artifact SHA-256 was not independently acquired in this environment; do not promote the artifact to a production supply-chain allowlist until CI verifies it and generates Gradle dependency-verification metadata.
- The SDK release is a third-party distribution. The complete binary and transitive license notices must be audited and bundled before any store release. The presence of a package-repository license is not sufficient clearance for every binary component.

The server now locks a participant to one media engine for a call. The existing WebView path claims `web` before microphone capture and before constructing `RTCPeerConnection`; heartbeats declare the same owner. A participant cannot switch from Web to Native inside the same call, and the two call participants have independent ownership columns. A missing/invalid server acknowledgement fails closed.

The native claim path deliberately returns HTTP 403 even for a paired device. Pairing plus the ordinary NESS identity signature is not yet a call-bound proof from the native device key. Native media stays disabled until M5.3 supplies a device-key-signed call ownership grant, the native PeerConnection/signaling adapter, and release qualification. Both native hosts and the Platform Bridge report `nativeWebRTCMedia=false`.

M5.2's ownership lock is a safety boundary, not a handoff protocol. There is no mid-call engine switching, no dual PeerConnection tolerance, and no fallback that starts a second transport after a native failure. A call must end before an engine change can be attempted on a future call.

### M5.3.1 Android native PeerConnection source implementation

M5.3.1 adds an actual Android libwebrtc `PeerConnectionFactory` and audio-only `PeerConnection` implementation in `app/src/nativeWebRtc/java/`. It creates a Java audio device module, an audio source/track, uses Unified Plan + DTLS-SRTP, validates one-audio-section SDP, binds ICE candidates to MID/m-line/username fragment, requires TURN availability, starts the local microphone muted, and restores owned audio resources on teardown.

The implementation is compiled only when the explicit Gradle property `nessNativeWebRtcSdk=true` is supplied. The repository default remains `false`. It is package-private, is not called by `MainActivity` or the WebView bridge, does not claim server media ownership and does not change `nativeWebRTCMedia=false`. The production WebView remains the only active media engine.

This is a source implementation, not a qualified Android release. The pinned AAR has not yet been resolved/compiled in this environment; no APK/AAB, hardware audio test, TURN test or background-call qualification is claimed. See `docs/NESS_SUITE_ANDROID_NATIVE_PEERCONNECTION_M5_3_1_2026-11-27.md` for design, verification and release blockers.

### M5.3.1.1 Android WebRTC protocol hardening

M5.3.1.1 extracts the native audio-only SDP/ICE gate into a pure-Java production validator. It applies strict SDP envelope, secure RTP profile, DTLS fingerprint, ICE credential, media-port and payload-type checks; validates ICE candidate component, priority, transport, candidate/related ports and extension semantics; and binds local candidates to the exact locally applied SDP MID and ICE username fragment. Microphone permission revocation explicitly mutes the local track before reporting failure.

The exact production validator is compiled by the native Node test suite using `javac -Xlint:all -Werror` and exercised by a dependency-free Java regression suite. This does not replace a full Android build against M150.7871.09 or physical-device qualification. Native runtime activation remains disabled, and `nativeWebRTCMedia=false` remains authoritative. See `docs/NESS_SUITE_ANDROID_WEBRTC_PROTOCOL_HARDENING_M5_3_1_1_2026-11-27.md`.

### M5.3.1.2 Android native WebRTC qualification harness

M5.3.1.2 adds an opt-in Android instrumentation smoke test that instantiates the production `NativeWebRtcEngine`, asks the actual libwebrtc `PeerConnection` to generate an audio-only SDP offer, validates that offer with the production SDP parser, and checks orderly session close. The instrumentation source and AndroidX test dependencies are included only with `-PnessNativeWebRtcSdk=true`; the default build remains unchanged.

Run `npm run qualify:android:native-webrtc` from `native/` in a trusted Android build environment. The strict runner requires reviewed Gradle SHA-256 dependency-verification metadata, Gradle/JDK, Android SDK API 36, deployment preflight configuration and a connected physical Android 10 (API 29) device. `npm run qualify:android:native-webrtc -- --build-only` performs debug build/lint without device instrumentation and is explicitly reported as partial. Neither path builds a release artifact.

The instrumented smoke test does not prove TURN connectivity, two-party RTP, acoustic quality, background survival or production readiness. Native media remains disabled and server `engine=native` claims remain rejected. See `docs/NESS_SUITE_ANDROID_NATIVE_WEBRTC_QUALIFICATION_HARNESS_M5_3_1_2_2026-11-28.md`.


### M5.3.1.3 Android M150 API alignment and native runtime gate

M5.3.1.3 corrects the Android audio-module type to the exact M150 package (`org.webrtc.audio.AudioDeviceModule`) and records the pinned Java API contract against upstream source revision `bcc1cac333`. The contract includes the `PeerConnectionFactory.Builder#setAudioDeviceModule` parameter type, the native `PeerConnection#setAudioRecording` microphone gate, `PeerConnection.dispose()` teardown semantics, and the three-argument public ICE-candidate constructor. The source provenance is recorded in `webrtc/WEBRTC_DEPENDENCY_LOCK.json`; it is a source/API contract, not a substitute for compiling against the resolved AAR.

The runtime gate also hardens catastrophic teardown behavior: if the media control executor is no longer accepting work, the session deliberately retains its active-owner lock and remains non-terminal rather than freeing ownership while native resources may still exist. A dead process-level control thread is poisoned; the engine will not silently create a replacement thread and reuse factory/ADM JNI objects whose thread state is no longer trusted. Cleanup paths also continue after JNI `LinkageError` failures where a safe best-effort release is possible.
Remote `onAddTrack`/`onTrack` notifications are serialized through the control executor and deduplicated by `MediaStreamTrack.id()`. A second distinct remote audio track is rejected under the audio-only session contract. The pinned-source contract now includes the M150 `RtpReceiver`, `RtpTransceiver` and `MediaStreamTrack` APIs; the qualification runner verifies these entries rather than only checking the minimum factory/microphone signatures.

The device instrumentation smoke test now attempts to enable microphone transmission without a call-bound native authorization capability and requires the explicit `native_microphone_authorization_not_installed` denial before creating the SDP offer. It also tests exclusive active-session ownership and reuse after completed teardown. This verifies the fail-closed authorization contract; it does not measure microphone hardware capture, RTP delivery, acoustics or TURN reachability.

Run `npm run qualify:android:native-webrtc` from `native/` in a controlled Android build host. The runner now independently checks the source-pinned M150 API contract, immutable runtime-disable flags, the exact component/artifact SHA-256 entry in `android/gradle/verification-metadata.xml`, JDK/Javac/Gradle/API 36, deployment preflight, and (for full qualification) a connected physical API 29 Android 10 device. The generated report is `docs/qualification/M5_3_1_3_ANDROID_NATIVE_WEBRTC_RUNTIME_GATE.json`. Missing build tools, missing approved deployment configuration, an absent reviewed dependency hash, or absence of the target handset keep the result BLOCKED.

This remains a source and qualification-gate milestone, not Android Native WebRTC production qualification. Native media remains disabled, native server claims remain denied, and no release build is produced. See `docs/NESS_SUITE_ANDROID_NATIVE_WEBRTC_RUNTIME_GATE_M5_3_1_3_2026-11-28.md`.


## M5.3.1.4B — ordinary iOS APNs service notifications

The iOS shell now implements the ordinary APNs alert channel for the six NESS
SUITE service events. It is deliberately independent from `NativePushRegistrar`
and `NESSCallCoordinator`: PushKit (`apns_voip`) remains reserved exclusively
for genuine NESS Voice call invitations.

- `NativeSuiteNotificationRegistrar.swift` stores the ordinary APNs device token
  in a dedicated device-only Keychain item; the PushKit token has a separate
  registrar and namespace.
- The registration protocol reuses the server's signed challenge/register/revoke
  endpoints with provider `apns` and the three `NESS-SUITE-NATIVE-PUSH-*` domains.
- Product consent is explicit, empty by default, persisted per installation,
  and mapped to the server's six-service allowlist. System authorization is
  requested only after the user selects product alerts.
- APNs payloads use `apns-push-type: alert` and static generic presentation copy.
  `NativeSuiteNotificationContract` validates service/event pairs, expiry and
  event identifiers before display or fixed-route navigation.
- Device pairing removal queues Suite registration revocation before local pair
  metadata is cleared. The raw ordinary APNs token is deleted from Keychain after
  a successful opt-out/unpair revocation.
- Shared Device Settings bridge methods are exposed on a narrow first-party
  route allowlist. Suite preference methods are method-scoped; the privileged
  Voice/media methods remain confined to `/voip`.

Server-side iOS readiness is reported only when the dedicated native token
storage key, an absolute readable P-256 APNs auth-key path, 10-character Apple
Key ID and Team ID, HTTP/2 dependencies, and a valid sandbox selector are
configured. The optional `NESS_APNS_ALERT_TOPIC`, when set, must equal the paired
iOS bundle identifier. The existing APNs key credentials may be shared with
Voice, but token namespaces, provider identifiers, push types and routing are
not shared.

`provider_accepted` means Apple accepted the HTTP/2 request. It is not proof that
iOS displayed a notification or that a user saw it. Device receipt/presentation
receipts remain a separate future milestone. The source must still pass Xcode
build, Apple entitlement/profile checks, APNs sandbox and production sends, and
physical-device lifecycle qualification before a production release claim. Restart the server process after changing APNs or Native Suite token-storage environment variables; the dispatcher worker is started during application registration and must be active for queued events to drain.

## Native release qualification (M5.3.1.6)

Release builds are routed through the fail-closed qualifier; do not invoke Gradle or
`xcodebuild` directly for a production release:

```bash
npm run qualify:release
npm run build:android:release
npm run build:ios:release
```

`qualify:release` is inspection-only. A production build requires the platform's
actual toolchain, production application identifier, approved canonical HTTPS
origin, provider configuration and protected signing inputs. Android release
signing also requires `NESS_ANDROID_SIGNING_CERT_SHA256`, pinned to the approved
certificate digest; the generated APK and AAB must both match that pin. The
qualifier never prints credentials or device identifiers. A build is not
runtime-qualified merely because an APK/AAB/IPA was signed. The build gate also
requires a clean Git worktree and a healthy current-index secret audit; archive
extracts without `.git` metadata are intentionally blocked from release builds.

After both artifacts are built and signatures verified, complete a copy of
`docs/qualification/M5_3_1_6_DEVICE_RUNTIME_MATRIX_TEMPLATE.json`. Record only
OS/API versions, artifact hashes, scenario outcomes and relative evidence
references. Each required PASS scenario must reference a unique `evidence/*.md`
or `evidence/*.json` file with its SHA-256 digest in `evidenceSha256`; the gate
verifies the file exists, remains inside the matrix directory, is not a symlink,
contains no detected credential material, and matches the pinned digest. Never
place push tokens, wallet IDs, device serials/UDIDs or raw notification payloads
in the matrix or evidence. Evidence hashes establish integrity, not reviewer
identity or truthfulness; a human release owner must still review the evidence.
Validate it with:

```bash
npm run qualify:device-matrix -- /path/to/completed-device-matrix.json
node ./scripts/qualify-native-release.mjs --platform all \
  --matrix /path/to/completed-device-matrix.json \
  --report build/qualification/M5_3_1_6-runtime.json
```

The runtime matrix requires a physical Android 10 / API 29 device, an Android 13+
permission test target, and a physical iPhone running iOS 15 or later. All 39
required scenarios need passing, reviewable evidence. The gate intentionally
remains BLOCKED until actual device runs have been recorded. It does not send
unsolicited FCM/APNs probes, grant consent, or claim OS presentation from a server
provider-acceptance receipt.

On Xcode 16 hosts, the qualifier searches the current provisioning-profile
location (`~/Library/Developer/Xcode/UserData/Provisioning Profiles`) first and
then the legacy `~/Library/MobileDevice/Provisioning Profiles` directory. Keep
Apple signing identities and provisioning profiles on the trusted macOS build
host; do not copy them into the source archive or commit them to Git.


## Android incoming-call wake-up requirements (mandatory for Doze/background ringing)

The Android shell source contains an FCM receiver, but **an APK built without the matching `android/app/google-services.json` cannot receive FCM messages**. A WebView/PWA install by itself cannot run the native FCM service or the native call foreground service. Do not treat a shell build without Firebase configuration as a background-call-capable release.

For the Android build variant, place the Firebase Console `google-services.json` at `native/android/app/google-services.json`. Its Android client package must exactly match the selected variant (`NESS_APP_ID.debug` for debug; `NESS_APP_ID` for release). Keep the file out of source archives and version control. Run `node scripts/preflight.mjs --require-android-push` before building. For a debug APK that is explicitly required to support FCM wake-up, use `npm run build:android:debug:push`; this command fails closed if the correct Firebase client configuration is absent.

The server that dispatches incoming calls must also be configured with the same Firebase project and a server-side credential:

- `NESS_FCM_PROJECT_ID` — the exact Firebase project ID.
- `GOOGLE_APPLICATION_CREDENTIALS` — absolute path to a service-account credential readable only by the server account (or an explicitly configured workload identity).
- `NESS_NATIVE_ANDROID_APP_IDS` — exact production/debug Android package IDs allowed for pairing.
- `NESS_NATIVE_SUITE_PUSH_STORAGE_KEY` — dedicated 32-byte key for encrypting stored FCM tokens.

The service account needs permission to send FCM messages for that Firebase project. Never place service-account JSON or private credentials in the Android APK or the project archive.

High-priority data-only FCM is used for a genuine incoming call. Android can wake a sleeping device for high-priority messages and permits the corresponding foreground-service start as an exemption; FCM may downgrade abusive or non-user-visible traffic. The receiver immediately posts a call notification and starts a bounded `mediaPlayback` foreground service. A partial wake lock is held only until the incoming call invitation expires (maximum 90 seconds). A validated full-screen call intent turns the display on and shows the call UI over the keyguard. User notification/channel settings, battery policy, OEM autostart controls and Do Not Disturb remain authoritative.

In NESS Voice > Call notifications & device availability, use **Check background call readiness**. If Android battery optimization is enabled, use **Open Android battery settings** and explicitly allow unrestricted background use for NESS SUITE. This opens the OS-managed allowlist; it does not silently grant the exemption. On some OEM builds (including some Infinix/XOS versions), the user may also need to allow Auto-start/background activity in the vendor-specific app settings.

FCM provider acceptance is not recipient delivery. Physical-device Doze testing must verify: server dispatch accepted; FCM callback received; notification posted; ringtone player active; full-screen activity shown; and call status reconciled with the server.


## Android locked-screen / Doze incoming-call acceptance

The Android WebView shell is a native APK only when it is built from `native/android`. A Chrome/Chromium “Install app” PWA does not contain `IncomingCallMessagingService`, the native foreground alert service, or the native full-screen call intent. Browser Web Push (`pywebpush` + VAPID) and native Android call wake-up (FCM) are separate transports; installing `pywebpush` does not configure FCM.

For an incoming call to wake an Android device while the app is backgrounded or the screen is off, all of the following must be true:

1. The installed APK was built with `android/app/google-services.json` from the correct Firebase project. Its `package_name` must exactly match the selected Gradle variant: `NESS_APP_ID.debug` for debug, or `NESS_APP_ID` for release. The app build version for this wake path is `0.2.1` / versionCode `2`. Updating Flask/PWA files alone does not update this native receiver; rebuild and update the APK with the same package ID and signing key.
2. The native installation is paired in NESS Voice and its FCM token state is `registered`.
3. The server has `NESS_FCM_PROJECT_ID` set to the same Firebase project, `GOOGLE_APPLICATION_CREDENTIALS` pointing to a protected service-account credential (or a supported workload identity), `NESS_NATIVE_ANDROID_APP_IDS` containing the exact installed app ID, and `NESS_VOIP_NATIVE_PUSH_STORAGE_KEY` containing the dedicated 32-byte base64url token-encryption key. `google-services.json` is a client configuration; it is not a server credential. Never exchange or substitute these two files.
4. Android notifications are enabled. The `NESS Voice calls` notification channel must remain enabled at high importance with sound and vibration allowed. On Android versions that restrict full-screen intents, allow NESS SUITE to present full-screen call alerts.
5. Allow unrestricted battery/background use. Some OEM builds (including some Infinix/XOS releases) additionally require Auto-start and background activity to be enabled in vendor-specific app settings. Do Not Disturb, silent/vibrate mode and OEM power controls still apply.

The server sends data-only FCM messages with Android priority `HIGH`. FCM high priority is intended for urgent, user-visible events and can wake a device from Doze; Firebase may downgrade high-priority traffic if it repeatedly fails to produce visible user notifications. The receiver immediately posts a call notification, starts the bounded native alert service when the delivered priority permits it, and uses a one-use expiring full-screen intent. It does not treat provider acceptance as device delivery.

Use **NESS Voice → Device settings → Check background call readiness** after installing the new APK. The diagnostics must show Firebase configured, device paired, push registration registered, notification permission granted, call channel importance high, channel sound/vibration enabled, and full-screen call presentation allowed where supported. A successful readiness check proves configuration only. Real acceptance requires a two-device test with the receiving phone locked and in Doze, then confirmation that the FCM callback was received, the call notification was posted, the ringtone player became active and the call state reconciled.

Official platform references: [Firebase Android message priority](https://firebase.google.com/docs/cloud-messaging/android-message-priority), [Android Doze and App Standby](https://developer.android.com/training/monitoring-device-state/doze-standby), [Android full-screen notification intents](https://developer.android.com/develop/ui/compose/notifications/create-notification#full-screen-intent).
