# NESS SUITE M5.3.1.49 — Live Audio Client Lifecycle & Android Media Ordering

**Release date:** 2026-12-08  
**Base:** M5.3.1.48 — SFU Authorization Race Hardening  
**Release class:** staging / control-plane and client-lifecycle hardening  
**Production group audio:** BLOCKED — fail-closed gates remain disabled

## 1. Executive decision

M5.3.1.49 advances the PWA/Android client lifecycle around the LiveKit-backed NESS Voice conference control plane. It fixes media retention after an unconfirmed membership heartbeat, provides a user-gesture path to resume speaker playback when browser autoplay is denied, and orders Android microphone capture so the foreground media service is active before LiveKit publishes a microphone track.

This is **not** a production audio activation. The actual local SDK bundle is not present, there is no Android SDK/Gradle/ADB toolchain in the build environment, no physical Android device was available, no remote self-hosted SFU was reachable, and the currently reviewed official LiveKit self-hosted server release is blocked by upstream Pion advisories. The only responsible release decision is to keep all media activation and attestation flags at `0`.

The NESS conference lifecycle/control plane remains available. The group audio data plane must not be enabled on a server that has not passed the exact build, dependency, browser, Android, ICE, audio and revocation qualification described below.

## 2. Changes

### 2.1 Heartbeat authority is now fail-closed

`static/js/voip-conferences.js` now suspends the local media transport whenever the participant heartbeat cannot be confirmed. This includes rate limiting (429), server errors, timeouts and network failures. A transient failure is not proof that the participant remains authorized, so the client turns the microphone off, disconnects LiveKit and retains a reconnect-pending state.

A fresh NESS room-state response must show a live conference, active member, ready media plane and current media generation before reconnect is attempted. A 401/403/404 resets the client media session and stops the room timers; a 409 performs the controlled room-session recovery path and still reconnects only after a fresh state read.

### 2.2 Explicit speaker playback control

The media toolbar now includes a separate **Enable speaker audio** action. It is displayed after media connection and invokes `Room.startAudio()` and attached audio element `play()` calls directly in the user interaction handler, before awaiting them. This provides a recovery path for browser/WebView autoplay policies without granting microphone permission or publication rights.

Speaker playback and microphone publication remain independent. A listener can enable playback without receiving a microphone permission. The microphone continues to require a new NESS `/media/authorize` response and `canPublish=true` at the time of the user action.

### 2.3 Optional legacy Android WebView-host foreground-media ordering

Only when running inside a separately maintained trusted Android WebView host that exposes `NessSuiteNativeBridge` (not in a browser-installed PWA), the microphone enable flow now:

1. rechecks current NESS publication authorization;
2. requests WebView/OS microphone permission while the Activity is foregrounded using a short-lived permission probe;
3. stops every probe track;
4. starts the private `NativeConferenceMediaSessionService`;
5. waits for the native service to report `active` through its bounded lease handshake;
6. only then asks LiveKit to create and publish the microphone track.

If the permission probe, foreground-service start, service confirmation or LiveKit publication fails, the microphone remains unpublished and the service is stopped. The Java service uses the microphone foreground-service type on API 30+ and avoids referring to the microphone type as a media-playback-only session on API 29. This adapter is optional and is not required on Android PWA, iOS/iPadOS, macOS, Windows or Linux. Android OS enforcement still requires physical-device qualification only if this legacy host adapter is retained.

### 2.4 Versioned assets

The PWA script cache identifiers were advanced:

- `voip-conference-media.js?v=2`
- `voip-conferences.js?v=5`

The browser SDK remains pinned to `livekit-client@2.26.2`, served only from the local static vendor directory. There is no CDN fallback. Build it from the pinned upstream npm package with:

```sh
cd native
npm run build:sfu-sdk
```

The builder validates package name/version, file-size bounds and local artifact output, copies the Apache-2.0 license and writes a SHA-256 file. The operator must independently verify the final artifact hash before setting the matching environment gate.

## 3. Security gates and activation state

The following must remain `0` in `.env` until their individual evidence is available:

| Gate | Required evidence | Current state |
|---|---|---:|
| `NESS_VOIP_SFU_ENABLED` | exact audited server image, HTTPS/WSS control path, credentials and network policy | `0` |
| `NESS_VOIP_GROUP_CALLS_ENABLED` | end-to-end browser-PWA/SFU audio and moderation qualification across supported OS/browser combinations | `0` |
| `NESS_VOIP_SFU_GUARDRAILS_CONFIRMED` | server control-plane and media enforcement tests | `0` |
| `NESS_VOIP_SFU_SERVER_IMAGE_ATTESTED` | signed/provenanced image, immutable digest and fixed DTLS/WebRTC dependencies | `0` |
| `NESS_VOIP_SFU_CLIENT_SDK_READY` | local SDK bundle exists and its exact SHA-256 is pinned | `0` |
| `NESS_VOIP_SFU_ANDROID_HOST_ATTESTED` | optional legacy native Android host/bridge only; never required for browser-installed PWA | `0` |
| `NESS_VOIP_SFU_TOKEN_REVOCATION_READY` | exact deployed server proves epoch rotation and old-token reconnect rejection | `0` |

`NESS_VOIP_CONFERENCES_ENABLED=1` enables the conference governance/control plane only. It is not a statement that group audio is enabled.

## 4. External security finding — LiveKit server

The LiveKit JS SDK and the LiveKit server are separate components. The npm `livekit-client@2.26.2` package is the current published JS SDK on the release date and its upstream release notes include fixes relevant to microphone publication and WebKit in-app views. The npm page identifies the package as Apache-2.0. These package facts do not establish that a self-hosted LiveKit server image is safe. [npm package](https://www.npmjs.com/package/livekit-client) · [upstream release](https://github.com/livekit/client-sdk-js/releases/tag/v2.26.2).

The official LiveKit server release `v1.13.11` was not approved for production after checking the upstream issue #5303. That issue records an affected LiveKit-fork DTLS dependency for CVE-2026-135388 and an affected WebRTC fork for GHSA-9pr8-85xc-qhv7. A scanner that matches only canonical upstream Pion package names may not identify forked modules. Do not deploy that official image for NESS group audio until a fixed build is released, audited, pinned by immutable digest and verified against the actual source/fork revisions. [LiveKit issue #5303](https://github.com/livekit/livekit/issues/5303) · [Pion DTLS advisory](https://github.com/pion/dtls/security/advisories/GHSA-9pr8-85xc-qhv7).

## 5. Validation results

- **Python:** 803 passed, 12 skipped, 82 subtests passed, 9 warnings.
- **Node/native contract suite:** 112/112 passed.
- `tests/test_burn_download_quota.py` was excluded from collection because `werkzeug.test` is not installed in this environment. It is not included in the successful count.
- JavaScript syntax checks passed for the modified conference client and UI controller.
- The test suite exercises fail-closed heartbeat handling, explicit speaker playback recovery, microphone authorization, optional legacy Android-host ordering, lease failure, room-generation rotation and reconnect gating.

These are automated source and contract tests. They do **not** prove real audio packets crossed an ICE path, that a microphone works on a physical device, or that a production SFU image is secure.

## 6. Unperformed qualification / remaining blockers

The following actions could not be performed in this isolated environment and remain mandatory:

- fetch and vendor the exact `livekit-client@2.26.2` UMD package; the package registry was unreachable and no local cache was available;
- qualify the optional legacy Android native-host bridge if it is retained; this is not required for the browser-installed PWA and no APK is a product deliverable;
- test browser PWA microphone/speaker behavior, process suspension, background/foreground transitions, Bluetooth/wired routing and device-specific playback restrictions on real devices;
- connect Termux backend to the exact deployed remote SFU and test firewall/NAT/ICE over Wi-Fi and cellular networks;
- test owner/moderator/speaker/listener roles, mute/unmute, floor revoke, kick, ban, room close, server restarts and repeated token-refresh/rejoin attempts against the exact fixed LiveKit server build;
- run concurrent capacity, CPU, memory, packet-loss, jitter, reconnect and egress load tests;
- verify owner-paid monthly subscription creation, renewal and expiry end-to-end against the production payment binding.

No APK is required or represented as a product deliverable. No SFU image or media bundle is represented as qualified by this report.

## 7. Termux and VPS operating model

The same NESS Flask/SQLite control plane serves Termux and Linux/VPS. SQLite remains a single-host database and must not be shared across multiple VPS nodes using NFS. A stable Linux/VPS host must run the public SFU separately; Termux can run the NESS backend for local development or connect to a remote VPS SFU. Exposing a mobile Termux process as a public high-bandwidth media relay is not a supported production topology.

## 8. Release decision

**M5.3.1.49 is delivered for staging and client lifecycle hardening. Production group-audio activation is explicitly blocked.** Do not change the gates to `1` to bypass the missing bundle, missing signed/device evidence, unresolved LiveKit server advisories or untested media transport. The next valid activation decision requires a fixed, immutable and audited SFU build plus the completed browser/Android/Termux/VPS evidence matrix.

## Archive integrity

The delivered ZIP is checked with CRC validation and an extraction-based SHA-256 verification of every packaged project file. The SHA-256 manifest is included in the ZIP and supplied separately; the archive digest is supplied in the adjacent checksum file.
