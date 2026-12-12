# NESS SUITE M5.3.1.50 — Universal PWA Audio-Only Media Client

**Date:** 2026-12-08  
**Base:** M5.3.1.49 — Live Audio Client Lifecycle  
**Release class:** PWA media integration / staging  
**Group audio production state:** BLOCKED — the SFU server image and real media path are not yet production-qualified.

## Executive decision

M5.3.1.50 advances the universal browser-installed PWA path. The supported product client is one web application served from NESS, using the same locally vendored LiveKit JavaScript bundle in secure browsers on Android, iOS/iPadOS, macOS, Windows and Linux. It does not require an APK, Android SDK, Gradle, Xcode or a native LiveKit SDK.

The optional `NessSuiteNativeBridge` and `NativeConferenceMediaSessionService` are retained only as an optional adapter for a separately maintained trusted Android WebView host. They are not called by an ordinary browser-installed PWA and do not gate the universal PWA release readiness path.

## Changes

### 1. Strict voice-only SFU permissions

- Bootstrap JWTs explicitly deny publishing, subscribing, data channels, metadata updates and every publish source.
- The authoritative SFU participant permission grants only `MICROPHONE` for an unmuted owner/moderator/speaker. Listeners, muted members and unauthorized members receive an empty `canPublishSources` list.
- The reconciliation/readback path compares `canPublish`, `canSubscribe`, `canPublishData` and the exact `canPublishSources` allowlist. Missing or unexpected sources are treated as permission drift.
- `/media/authorize` returns the exact source allowlist to the browser only after it has verified the currently connected opaque participant against current NESS membership, room state, lease, role, mute, subscription and SFU permission state.

### 2. Explicit PWA subscription behavior

- LiveKit connects with `autoSubscribe: false`.
- After NESS authorization and exact local permission propagation, the browser explicitly subscribes to remote audio publications only.
- Video, camera, screen share and screen-share audio are not subscribed; data-channel publication remains denied.
- Existing remote publications are enumerated after authorization; later publications are handled by `RoomEvent.TrackPublished`.
- The client verifies the SDK's local permission snapshot before declaring media connected. Permission drift, missing API or invalid source grants fail closed.
- `RemoteTrackPublication.setSubscribed()` is used as a synchronous request API. Actual track arrival continues through LiveKit subscription events.

### 3. Browser/PWA cross-platform contract

- PWA microphone capture uses secure-context browser `navigator.mediaDevices.getUserMedia` and LiveKit's WebRTC transport.
- Speaker playback remains a distinct user-gesture action to handle autoplay policy.
- No native bridge is required for browser-installed PWA microphone capture or playback.
- Secure context and browser media APIs are checked before requesting a media token.
- The browser-installed PWA is the product path. Browser/OS differences in permissions, autoplay, suspension and background execution are respected; the client cuts media when NESS authority cannot be refreshed.

### 4. Android native host is optional

The legacy Android native WebView bridge remains isolated behind explicit bridge detection. It may start a microphone foreground service before publication when a separately maintained trusted host provides the bridge. This path is not used in ordinary Chrome/Android PWA, iOS Safari PWA, desktop PWA or normal browser tabs and is not a prerequisite for cross-platform release qualification.

### 5. Operational readiness

`scripts/ness_voice_ops.py` separates required universal PWA/SFU gates from optional native-host diagnostics. `NESS_VOIP_SFU_ANDROID_HOST_ATTESTED` is reported under `optional_platforms` and is deliberately excluded from the universal release gate.

## Validation

- Targeted Python SFU/conference/ops tests: **73 passed**.
- Full Python suite excluding the uncollectable `tests/test_burn_download_quota.py`: **806 passed, 12 skipped, 82 subtests passed, 9 warnings**.
- Node suite: **118/118 passed**.
- JavaScript syntax checks passed for the modified PWA client.
- The new browser-PWA contract test proves that microphone publication does not require `NessSuiteNativeBridge` or an Android foreground service.
- The SFU server request is checked to grant microphone source only; the media-authorize endpoint readback is checked for the speaker role.

`tests/test_burn_download_quota.py` could not be collected because `werkzeug` is not installed in this isolated test environment. It is not counted as passing.

The operator built the exact browser SDK in SmartIDE/Termux and reported:

- package: `livekit-client@2.26.2`
- bundle: `static/vendor/livekit-client-2.26.2.umd.js`
- bytes: `647526`
- SHA-256: `98f28b9999472f45fb933b1ee566fefb6abed399f8154345642fce8de4aa2494`
- `sha256sum -c`: `OK`
- `node --check`: passed

The generated SDK bundle is a local build artifact from the operator's SmartIDE workspace and is not overwritten by this source patch. Preserve it when applying the patch.

## LiveKit server security decision

As of 2026-12-08, the official LiveKit release page still lists `v1.13.11` as latest. LiveKit issue #5303 remains open. A LiveKit contributor confirmed that the v1.13.11 `livekit/dtls` fork is affected by CVE-2026-135388 and that the LiveKit WebRTC fork is affected by GHSA-9pr8-85xc-qhv7; the contributor also clarified that CVE-2026-135389's session-cache condition is not applicable to LiveKit's configured server. Do not use a scanner-clean result alone because the binary embeds forked module identities. No production image is approved by this release. [LiveKit release page](https://github.com/livekit/livekit/releases) · [LiveKit issue #5303](https://github.com/livekit/livekit/issues/5303).

## Production gate decision

Do not set the following global activation flags yet:

- `NESS_VOIP_SFU_ENABLED`
- `NESS_VOIP_GROUP_CALLS_ENABLED`
- `NESS_VOIP_SFU_GUARDRAILS_CONFIRMED`
- `NESS_VOIP_SFU_SERVER_IMAGE_ATTESTED`
- `NESS_VOIP_SFU_TOKEN_REVOCATION_READY`

The operator may set only the browser SDK artifact readiness flag and hash in a staging environment after verifying the file on the actual NESS server. That does not enable group calling. Real browser-to-SFU ICE/audio, permission update, mute/kick, room-generation rotation, token-rejoin, reconnect, packet-loss and multi-platform tests remain mandatory against a patched, audited, digest-pinned SFU build.

The existing 1:1 call implementation and already-validated foreground/background notifications are outside this increment and must remain unchanged.
