# NESS SUITE — Android Native PeerConnection (M5.3.1)

**Date:** 2026-11-27  
**Baseline:** NESS SUITE M5.2 — Native WebRTC Engine Foundation  
**Scope:** Android libwebrtc runtime, audio-only PeerConnection, SDP/ICE primitives and audio lifecycle  
**Status:** Source implementation delivered; Android SDK compilation and device qualification remain open.  
**Runtime activation:** Disabled. `nativeWebRTCMedia=false` remains authoritative.

## Executive decision

M5.3.1 adds the first real Android-side libwebrtc implementation to the repository. It is no longer a placeholder interface: the source constructs a `PeerConnectionFactory`, a Java audio device module, an actual `PeerConnection`, a local audio source and a local audio track using the pinned M150.7871.09 API.

It is intentionally not connected to `MainActivity`, the JavaScript bridge, the M5.2 media-owner claim endpoint or the production call coordinator. This is a controlled engine implementation, not permission to migrate a live NESS Voice call. Native media remains disabled and the existing WebView PeerConnection continues to own every production call.

The Android implementation is gated by the explicit Gradle property `nessNativeWebRtcSdk`. The property is `false` in `native/android/gradle.properties`; the optional source directory and Maven dependency are both excluded from the default build.

## 1. Files changed

### New source files

- `native/android/app/src/nativeWebRtc/java/network/privateness/nesssuite/NativeWebRtcEngine.java`
- `native/android/app/src/nativeWebRtc/java/network/privateness/nesssuite/NativeWebRtcCallSession.java`
- `native/tests/native-webrtc-engine.test.mjs`

### Modified files

- `native/android/app/build.gradle`
- `native/README.md`

No production WebRTC JavaScript, server ownership endpoint, NCH billing rule, identity-key flow, iOS source or production WebView bridge was modified for this milestone.

## 2. Build isolation and supply-chain boundary

The Android application Gradle configuration adds `src/nativeWebRtc/java` to the application source path only when `nessNativeWebRtcSdk=true`. The corresponding Maven dependency is added under the same condition and remains strictly pinned to:

`io.github.webrtc-sdk:android:150.7871.09`

The repository default is explicitly `nessNativeWebRtcSdk=false`. This preserves the default production dependency graph and prevents an accidental native-runtime activation through an ordinary build.

The SDK is not vendored into the archive. Its Android artifact SHA-256 has not yet been independently downloaded and verified in this environment. The existing M5.2 supply-chain requirement therefore remains open: verify the resolved AAR in clean CI, generate Gradle dependency-verification metadata, audit the full transitive license set and retain the exact artifact provenance.

## 3. Process-wide runtime ownership

`NativeWebRtcEngine` owns one process-wide `PeerConnectionFactory` and one active native call session.

- One dedicated `HandlerThread` serializes PeerConnection, SDP, ICE and audio-state operations.
- A synchronized process-level guard rejects a second active native session.
- The factory is initialized once and remains process-owned; it is not disposed when an individual call ends.
- The Java audio device module is retained for the lifetime of that process-wide factory.
- Session release clears the active-session reservation only when the closing session is still the current owner.

This is an Android-process invariant. It does not replace the durable server-side per-participant/per-call ownership lock introduced in M5.2.

## 4. Actual audio-only PeerConnection

`NativeWebRtcCallSession` creates a real libwebrtc peer connection with:

- Unified Plan semantics.
- `MAXBUNDLE` and required RTCP multiplexing.
- ECDSA DTLS certificate key type.
- ICE transport set to `ALL`.
- Continuous candidate gathering.
- Zero pre-gathered ICE candidates.
- Enforced DTLS-SRTP encryption (`disableEncryption=false`).
- Audio source and audio track only; no video source, video track or data channel API.
- A required TURN server in the validated ICE configuration, with STUN entries allowed alongside it.

ICE configuration is bounded: at most eight ICE servers and eight URLs per server. Only `stun`, `stuns`, `turn` and `turns` URI schemes are accepted. TURN entries require credentials, STUN entries reject credentials, ports are range checked, and mixing credential modes inside a single ICE-server entry is refused. Production must supply short-lived TURN credentials from the trusted backend; credentials must never be embedded in the app archive.

The engine deliberately does not support ICE restart in this milestone. A changed remote ICE username fragment is rejected rather than interpreted as an implicit restart.

## 5. SDP validation

Before an SDP description reaches libwebrtc, the session applies bounded validation:

- Maximum SDP size: 32 KiB.
- Exactly one media section.
- That section must be `m=audio`; video and application sections are rejected.
- The RTP profile must be exactly `UDP/TLS/RTP/SAVPF` or `TCP/TLS/RTP/SAVPF`.
- A SHA-256 DTLS fingerprint is mandatory.
- `a=setup` must be one of `actpass`, `active` or `passive`.
- `a=rtcp-mux` is mandatory.
- A valid MID, ICE username fragment and ICE password are required, including support for session-level ICE credentials inherited by the audio section.
- Local SDP is validated before `setLocalDescription`; remote SDP is validated before `setRemoteDescription`.

Only `offer` and `answer` are accepted. Signaling-state checks prevent offers/answers from being applied in invalid states. Glare resolution, renegotiation policy, signed signaling envelopes and ICE restart are deliberately outside this milestone and must be solved by the later native call coordinator and signaling protocol.

## 6. ICE candidate binding

The local M150.7871.09 candidate callback reads the pinned SDK's `IceCandidate.usernameFragment` field. The upstream M150 change documents that this is a public, read-only field populated for candidates emitted by the PeerConnection; the public Java constructor remains the three-argument constructor. Consequently, the implementation does not invent a four-argument constructor.

Every candidate is constrained by:

- A valid MID.
- M-line index `0` (the sole audio section).
- A bounded candidate line with a valid candidate structure.
- A valid explicit username fragment.
- If a `ufrag` candidate extension is present inline, it must match the explicit username fragment; duplicate `ufrag` extensions are rejected.
- The candidate username fragment must match the validated remote SDP currently installed on the PeerConnection.

Candidates arriving before the remote SDP is committed are held in a bounded queue of at most 64 entries with a 15-second lifetime. Expired candidates are discarded. A candidate from another MID, m-line or ICE generation is rejected.

The public SDK constructor does not accept a separate username-fragment parameter. The implementation therefore validates the separately signaled fragment against the active remote SDP before constructing the SDK candidate object. This is safe only while ICE restart remains disabled; adding ICE restart later requires a generation-aware signaling adapter and explicit requalification.

## 7. Microphone consent and Android audio lifecycle

The native media track starts muted. Creating a `PeerConnection`, obtaining Android microphone permission or receiving audio focus is not treated as user consent to transmit audio.

The native call coordinator must explicitly call `setMicrophoneEnabled(true)` only after the authenticated call-answer and user-consent sequence. Enabling the microphone checks both the runtime permission and audio-focus ownership. Permission loss fails the active media session closed.

The audio path requests voice-communication attributes, configures `MODE_IN_COMMUNICATION`, requests audio focus, enables low-latency output where the OS supports it, and requests hardware AEC/NS when available. On focus loss, local transmission and remote playback are disabled. On focus regain, remote playback can resume, but local microphone transmission remains muted until explicitly reauthorized. The receive-only recovery path does not incorrectly require microphone permission.

Remote audio-track removal events are observed and the detached receiver track is removed from the playback-control set; stale track references are not retained.

On teardown, resources are released in dependency order: PeerConnection, local track, local source, remote-track playback state, queued ICE, audio focus and owned audio mode. The previous audio mode is restored only when the session still owns `MODE_IN_COMMUNICATION`.

Audio-device selection/routing (speaker, earpiece, wired headset and Bluetooth HFP), Android 14+ foreground-service integration for this native engine, long-call route-change behavior and OS interruption qualification are not claimed as complete here.

## 8. Fail-closed integration boundary

The new classes are package-private. No JavaScript bridge method exposes them. `MainActivity` continues reporting `nativeWebRTCMedia=false`; no code path invokes `NativeWebRtcEngine.open()` from the production app.

M5.2's native media claim remains denied. This implementation does not create a device-key-signed call-bound ownership grant, does not authenticate or sign native signaling messages, does not receive server call events, and does not claim the native engine against the server. It cannot be used to start a production NESS Voice call yet.

There is no WebView-to-native media transfer, no mid-call handoff, no dual PeerConnection fallback and no automatic engine switch. The WebView is still the sole production media owner.

## 9. Verification

| Check | Result |
|---|---:|
| Native Node test suite | **52 passed, 0 failed** |
| Python suite excluding the uncollectable Werkzeug-dependent file | **259 passed, 2 skipped, 68 subtests passed** |
| ZIP integrity | Must be confirmed in release archive |
| Android Gradle compilation | **Not run** — Gradle and Android SDK are unavailable |
| Pinned Android AAR resolution / SHA-256 verification | **Not run** — external artifact could not be fetched in this environment |
| Android APK/AAB output | Not produced |
| Physical Android device / acoustic loopback / TURN connectivity | Not tested |
| Android background/Doze/OEM/route-change soak | Not tested |
| Server native ownership integration | Intentionally not implemented |
| iOS Native PeerConnection | Not implemented in M5.3.1 |

The Node tests are source-contract/guardrail tests. They are not a substitute for compiling against the exact M150.7871.09 AAR or exercising a real microphone, audio route and network connection. The Python test run excludes `tests/test_burn_download_quota.py` because `werkzeug` is missing from this execution environment; two existing tests remain skipped for their pre-existing local Chromium HTTP limitation.

## 10. Release blockers before native calls are enabled

1. Resolve and compile the exact pinned Android AAR in clean CI, including Gradle dependency verification and a complete license audit.
2. Run Android instrumented tests on supported Android versions and at least one low-end device; the owner's Android 10 class device must be included in the qualification matrix.
3. Verify mic mute/unmute, permission revocation, audio-focus loss/gain, process death, audio-route changes, Bluetooth HFP and foreground/background transitions.
4. Complete IPv4/IPv6, STUN/TURN-only, TURN over UDP/TCP/TLS, NAT-restricted and packet-loss tests.
5. Implement and verify the signed/versioned native signaling envelope and the short-lived device-key-signed call-bound ownership grant.
6. Implement the corresponding Apple engine and cross-platform negotiation tests.
7. Only after the above gates pass may the server authorize `engine=native` and the runtime advertise native media capability.

**M5.3.1 verdict:** the Android source now contains a real, audio-only libwebrtc PeerConnection implementation, but it is an isolated engineering component and is not production-callable. The next quality gate is a true build against the pinned AAR and controlled physical-device validation—not a premature bridge or server-claim activation.
