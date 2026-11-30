# NESS SUITE — Native WebRTC Engine Foundation (M5.2)

**Date:** 2026-11-27  
**Scope:** Exact SDK pinning, single-owner media-engine protocol, WebRTC-WebView integration  
**Status:** Source-level foundation complete; native WebRTC engine is not activated

## Executive decision

M5.2 does not claim to deliver native WebRTC media. It prepares the migration boundary and pins a cross-platform libwebrtc distribution so M5.3 can build a native PeerConnection adapter against a known ABI/version.

The existing NESS Voice media path remains `RTCPeerConnection` in `static/js/voip.js`. Android and iOS shells continue to supervise the lifecycle, but do not own RTP, ICE, DTLS/SRTP, SDP negotiation or tracks.

## 1. Reproducible SDK selection

The pinned SDK release is **M150.7871.09** for both mobile platforms.

### Android

- Maven coordinate: `io.github.webrtc-sdk:android:150.7871.09`
- Repository: Maven Central
- Namespace: `org.webrtc`
- Gradle opt-in property: `nessNativeWebRtcSdk`
- Default: `false`
- Artifact SHA-256: not downloaded or independently verified in this environment. It is deliberately not represented as verified in `WEBRTC_DEPENDENCY_LOCK.json`.

The dependency is conditionally declared in `native/android/app/build.gradle`; normal builds do not resolve or package the AAR. An explicit build-time opt-in is required, and this opt-in does not set the runtime native-WebRTC capability to true.

### Apple

- Swift package: `https://github.com/webrtc-sdk/Specs.git`
- Exact package version: `150.7871.09`
- Product: `WebRTC`
- XCFramework URL and SHA-256 are recorded in `WEBRTC_DEPENDENCY_LOCK.json` and in the standalone package manifest.
- The wrapper package is under `native/webrtc/ios/` and is not linked to the production `NESS_SUITE.xcodeproj` target in M5.2.

The package manifest was parsed by Swift Package Manager using `swift package dump-package`. This validates the manifest structure; it does not download the XCFramework or build/link the native app.

### Upstream provenance

The dependency lock records the WebRTC source revision, build revision and wrapper revision associated with the M150.7871.09 release. The version is recorded as an exact pin rather than a floating range. Android's published README and Maven Central metadata expose the selected coordinate/version; the Apple package manifest identifies the exact release archive and checksum. Public provenance is listed in the delivery report and must be revalidated at release time.

## 2. Participant-scoped single media-owner lock

The `voip_calls` schema now tracks four values:

- `caller_media_engine`
- `callee_media_engine`
- `caller_media_engine_claimed_at`
- `callee_media_engine_claimed_at`

The new endpoint is:

`POST /api/voip/calls/<call_id>/media-engine/claim`

It requires the existing NESS Voice identity-authenticated request, an accepted/connected call, the exact device/tab already bound to that participant, protocol version 1, and an explicit engine label.

The first Web claim is persisted under `BEGIN IMMEDIATE`. A repeated claim for the same engine is idempotent. An attempted engine change returns HTTP 409. The caller and callee have separate locks because each endpoint independently owns its own PeerConnection.

The server heartbeat also receives `media_engine`. A heartbeat cannot silently change an existing owner. Legacy clients without the field continue to resolve to Web unless the call already has a persisted engine owner. The ordinary call-state and billing rules remain unchanged; media-engine ownership is not a billing signal.

## 3. Web client integration

`static/js/ness-media-engine-authority.js` is loaded before `voip.js` and enforces one local media owner per active call in that JavaScript realm.

For the current Web path, `preparePeerConnection()` now executes this order:

1. Claim `web` with the server.
2. Confirm that the same call is still active.
3. Request microphone access and prepare the media session.
4. Confirm that the same call is still active.
5. Construct the browser `RTCPeerConnection`.

The preparation operation is coalesced to prevent duplicate concurrent acquisition. The local authority rejects a second call or a different engine while an owner is active. If a call ends while a server claim is pending, the pending local claim is detached; a late server response cannot acquire local media. The normal teardown releases the local owner. Call heartbeats explicitly report `media_engine: "web"`.

This is a guard against accidental dual-engine starts. The durable server-side lock is authoritative across tabs and requests; the JavaScript singleton alone is not a cross-process security boundary.

## 4. Native engine remains fail-closed

A paired installation ID plus an ordinary NESS Voice identity signature is not sufficient proof that a native process owns the PeerConnection. The M5.2 server route therefore rejects every `engine=native` claim with HTTP 403, even when a native installation is paired.

Native hosts and the Platform Bridge expose:

`nativeWebRTCMedia = false`

No native PeerConnection, native SDP/ICE transport, native audio track, native DTLS/SRTP transport, media handoff or native call heartbeat is enabled.

The native SDK opt-in property only allows a developer to resolve the pinned Android library for upcoming implementation work. It does not make a native call possible.

## 5. Security invariants

- No simultaneous Web and Native PeerConnections for the same participant/call.
- No media engine change within an accepted call; end the call before a future engine change.
- No native claim based only on a paired device ID.
- No native SDK presence advertised as runtime capability.
- No native fallback that silently starts a second PeerConnection after failure.
- No modification to NESS Voice identity keys, signed signaling envelope format, WebRTC-WebView path, or NCH billing model.
- No APK/AAB/IPA generated in M5.2.

## 6. Required M5.3 work

1. Implement Android and Apple native PeerConnection factories against the pinned SDK.
2. Define a canonical, versioned native signaling envelope that preserves the existing peer identity signatures and server call membership checks.
3. Introduce a short-lived call-bound native ownership grant signed by the paired installation key; a pairing ID alone must never authorize native media.
4. Bind native ICE/SDP events to call ID, participant, device ID and engine lock. Validate candidate `sdpMid`, `sdpMLineIndex` and `usernameFragment` mapping.
5. Prove one active media owner, including cancellation/revocation and crash recovery.
6. Define and test migration policy. No mid-call engine switch in the first native release; the first supported native call starts natively from the beginning.
7. Test audio route changes, microphone permission changes, bluetooth HFP, interruption, ICE restart, TURN, IPv4/IPv6, low bandwidth, long-call soak and process death on physical devices.
8. Resolve Android artifact hash and generate Gradle dependency-verification metadata. Resolve the Swift package in clean CI and verify the XCFramework checksum. Audit and include all native third-party license notices.

## 7. Verification in this environment

- Native Node suite: 44 passed, 0 failed.
- Python suite: 259 passed, 2 skipped, 68 subtests passed.
- Python bytecode compilation: passed.
- Swift Package manifest parse: passed (`swift package dump-package`).
- Swift source parse: passed (`swiftc -frontend -parse` on the changed iOS host source).
- Xcode project syntax: passed (`plutil -lint`).
- Android manifest XML, iOS Info.plist and entitlements: parsed successfully.
- ZIP integrity and preservation comparison: required in the delivery build.

`tests/test_burn_download_quota.py` remains excluded because Werkzeug is unavailable. The two skipped Python tests retain the pre-existing Chromium local-HTTP limitation.

No Gradle executable, Android SDK, Xcode build toolchain, iOS SDK or physical device was available here. Consequently, no Android compilation, Xcode application build, AAR resolution, IPA/APK/AAB signing, runtime native WebRTC test, or end-to-end network test is claimed.
