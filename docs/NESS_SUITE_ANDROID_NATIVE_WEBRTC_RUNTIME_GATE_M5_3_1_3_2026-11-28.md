# NESS SUITE — M5.3.1.3
## Android Native WebRTC — M150 API Alignment & Runtime Qualification Gate

**Date:** 2026-11-28  
**Baseline:** M5.3.1.2 — Android Native WebRTC Qualification Harness  
**Delivery status:** Source hardening delivered; Android runtime qualification **BLOCKED**  
**Production status:** Native media disabled; no native server media claim permitted.

---

## 1. Executive result

M5.3.1.3 is a source-level hardening and qualification-gate milestone. It resolves an identified Android M150 Java API package mismatch, records the API contract against the exact upstream source revision, strengthens the single-thread ownership and microphone safety rules, and extends the device-side smoke test.

It does **not** establish that the Android engine compiles against the downloaded M150 AAR, runs on a handset, captures microphone audio, exchanges RTP, reaches TURN, or survives background/device lifecycle transitions. The qualification runner was executed and returned **BLOCKED**. This is the correct result for the available environment.

The runtime locks remain:

```text
nativeWebRTCMedia = false
serverNativeMediaClaim = false
productionFeatureFlag = false
```

No native engine can acquire production media ownership in this milestone.

## 2. M150 API contract correction

The Android audio device API belongs to `org.webrtc.audio`, not `org.webrtc`:

```java
import org.webrtc.audio.AudioDeviceModule;
import org.webrtc.audio.JavaAudioDeviceModule;
```

The dependency lock records the inspected upstream source revision:

```text
webrtc-sdk/webrtc
M150.7871.09
source revision: bcc1cac333
```

The pinned API contract now explicitly records:

- `org.webrtc.audio.AudioDeviceModule`;
- `org.webrtc.audio.JavaAudioDeviceModule`;
- `PeerConnectionFactory.Builder#setAudioDeviceModule(AudioDeviceModule)`;
- `PeerConnection#setAudioRecording(boolean)`;
- `AudioDeviceModule#setMicrophoneMute(boolean)`;
- `PeerConnection#dispose()`;
- the public three-argument `IceCandidate(String, int, String)` constructor;
- `RtpReceiver#track()` and `RtpTransceiver#getReceiver()`;
- `MediaStreamTrack#id()` and `MediaStreamTrack#setEnabled(boolean)`.

Nine exact-revision source URLs are recorded in `native/webrtc/WEBRTC_DEPENDENCY_LOCK.json`. The source review establishes API shape; it does not prove binary compatibility with the unresolved AAR.

The Android AAR SHA-256 remains deliberately unset. No guessed checksum has been committed.

## 3. Runtime ownership and control-executor hardening

### 3.1 Dedicated control executor

`NativeWebRtcEngine` owns one process-wide libwebrtc factory and audio device module. Session operations and libwebrtc callbacks are serialized through a dedicated audio-priority `HandlerThread`.

A single fail-closed `postToControl(...)` gateway handles session work. If the control looper is dead or rejects a task:

- the session enters non-terminal `CLOSING`;
- the process-level executor is marked unavailable;
- the active media-owner lock is retained;
- the engine does not create a replacement control thread around existing JNI objects;
- cleanup is not attempted from an arbitrary caller or observer-callback thread.

This intentionally prefers a process restart over risking a second live native PeerConnection while the release state of the first is uncertain.

### 3.2 Microphone gates

The microphone remains unavailable for transmission in M5.3.1.x because no call-bound device-key authorization verifier has been delivered.

The source enforces all three independent gates:

1. `MediaStreamTrack#setEnabled(false)`;
2. `PeerConnection#setAudioRecording(false)`;
3. `AudioDeviceModule#setMicrophoneMute(true)`.

`microphoneTransmissionAuthorized` remains permanently `false` in this milestone. An attempt to enable transmission without the future authorization capability produces the explicit reason:

```text
native_microphone_authorization_not_installed
```

Permission to use the microphone, creation of a PeerConnection, UI acceptance, or audio-focus ownership is not treated as proof of media ownership or consent.

Any JNI failure while applying the microphone gates fails the session closed.

### 3.3 Track callback ownership and identity

The M150 Java callback surface can report the same receiver through `onAddTrack` and `onTrack`. The session now stores remote audio tracks by their immutable WebRTC track ID rather than assuming callback uniqueness.

- `onTrack` resolves `RtpTransceiver#getReceiver()` on the control executor.
- `onAddTrack`, `onTrack`, and `onRemoveTrack` are marshalled through the same executor before session state is touched.
- Duplicate notifications for the same track ID are idempotent.
- A second distinct remote audio track is rejected because this engine is audio-only and expects one audio m-line/track.
- Removal disables the matching track before updating the listener state.

The exact M150 source lock includes the receiver/transceiver/track API provenance. The upstream peer-connection implementation retains Java receiver/transceiver wrappers for the lifetime of the PeerConnection, which is why callback references are marshalled for use on the owning control executor and released with the PeerConnection.

### 3.4 Teardown order

Teardown attempts to mute first, disables live Java-facing tracks, then calls `PeerConnection#dispose()` once. M150 `dispose()` closes the connection and disposes its attached senders, receivers and transceivers. The source does not separately dispose a receiver-owned remote track after the PeerConnection has taken responsibility for it.

The local audio track and source are disposed afterward, then audio focus and communication mode are restored. If any required release cannot be confirmed, the session does not release the process-wide ownership lock or report a successful terminal close.

## 4. Runtime instrumentation test

The opt-in instrumentation test at:

```text
native/android/app/src/androidTestNativeWebRtc/java/
  network/privateness/nesssuite/NativeWebRtcRuntimeQualificationTest.java
```

uses the production `NativeWebRtcEngine` and `NativeWebRtcCallSession` classes. It is designed to exercise:

1. Android microphone permission precondition;
2. actual `PeerConnectionFactory` and `JavaAudioDeviceModule` creation;
3. actual `PeerConnection` creation;
4. rejection of microphone transmission without native authorization;
5. actual libwebrtc audio-only SDP offer generation;
6. validation through the production SDP validator;
7. single-active-session enforcement;
8. teardown and reuse after successful teardown.

The test deliberately uses a TURN-shaped configuration for engine configuration validation only. It does not connect to that endpoint and is not a TURN/network test.

The instrumentation source is opt-in behind:

```bash
-PnessNativeWebRtcSdk=true
```

The default build remains with the native source set disabled.

## 5. Qualification runner

The qualification command is:

```bash
cd native
npm run qualify:android:native-webrtc
```

The runner fails closed unless it can establish:

- the exact pinned M150 coordinate and source API contract;
- all native production activation flags remain false;
- Gradle dependency verification is enabled;
- the exact `io.github.webrtc-sdk:android:150.7871.09` AAR SHA-256 is pinned in `android/gradle/verification-metadata.xml`;
- JDK/Javac 17 or later;
- Gradle 8.13 through the supported 8.x line;
- Android SDK platform API 36 and Build Tools 36.0.0 or later;
- a canonical approved HTTPS `NESS_SERVER_ORIGIN` deployment configuration;
- for full qualification, a connected physical Android 10/API 29 device.

It runs Debug compilation, Android Lint, unit tests and (in full mode) connected instrumentation. It never builds a Release APK/AAB or writes signing material. It verifies the exact locally resolved AAR against the already-reviewed Gradle metadata entry; it does not create or bless a checksum itself.

`--build-only` is a partial engineering gate. It cannot be reported as physical-device qualification and returns a distinct non-zero status when the build succeeds but device instrumentation was not requested.

## 6. Executed verification results

| Check | Result |
|---|---:|
| Node test suite (`npm test`) | **57 passed, 0 failed** |
| Production Java SDP/ICE validator regression suite | **51 assertions passed** (included in Node suite) |
| Python suite | **259 passed, 2 skipped, 68 subtests passed** |
| Java/Javac in this environment | **21.0.12.1 detected** |
| Pinned M150 Java API source contract | **PASS** |
| Native production activation lock | **PASS** |
| Static SDK coordinate/source-set contract | **PASS** |
| Android AAR hash metadata | **BLOCKED** |
| Gradle | **MISSING** |
| Android SDK API 36 | **MISSING** |
| Android Build Tools 36.0.0+ | **MISSING** |
| ADB / physical Android 10 device | **MISSING** |
| Approved `NESS_SERVER_ORIGIN` | **MISSING** |
| Android compile / instrumentation | **NOT RUN** |

The Python test `tests/test_burn_download_quota.py` was excluded because `werkzeug.test` is unavailable in this environment (`ModuleNotFoundError`). The two reported skipped tests remain skipped; no pass is claimed for them.

The qualification runner was executed on 2026-11-28 and emitted:

```text
status: BLOCKED
blockers:
  - dependencyVerificationMetadata
  - gradle
  - androidSdk
  - adb
  - deploymentBuildConfig
```

The machine-readable output is:

```text
native/docs/qualification/M5_3_1_3_ANDROID_NATIVE_WEBRTC_RUNTIME_GATE.json
```

## 7. Preservation audit

Comparison is against the complete M5.3.1.2 archive:

| File control | Result |
|---|---:|
| Baseline files | 231 |
| Baseline files preserved | 231 / 231 |
| Modified baseline files | 9 |
| Deleted baseline files | **0** |
| New report files | 2 |
| Final source/archive files | **233** |

The test-generated Python caches and local temporary database are not included in the delivery archive.

No NCH accounting, payment-intent, xpub, server media-authority, WebView WebRTC, or production call-signaling behavior was intentionally changed by this milestone.

## 8. Explicit non-claims and remaining blockers

This delivery does **not** claim:

- successful Android Gradle compilation;
- a generated APK or AAB;
- a verified Android AAR checksum;
- a PeerConnection executing on a physical handset;
- microphone capture or remote audio playout;
- Android 10 device qualification;
- Bluetooth HFP, wired headset, speaker/earpiece routing;
- STUN/TURN connectivity, TURN-only operation, IPv4/IPv6 or packet-loss recovery;
- background/Doze/process-death resilience;
- a successful two-party WebRTC call;
- production-safe native media ownership.

The next gate is not Apple implementation yet. It is the actual M5.3.1.4 Android build-and-device qualification in a controlled environment with the reviewed AAR hash, Gradle verification metadata, Android SDK, approved deployment origin and a physical Android 10 test device. Then the instrumented result must be followed by two-device audio/RTP and network tests. Only proven results may advance the release gate.

## 9. Immutable release rule

Until all server/device identity and call-bound media ownership proofs are implemented and independently tested:

```javascript
nativeWebRTCMedia = false;
```

and server-side native media claims remain denied.

**One participant, one call, one media owner.** Availability never takes precedence over preserving that invariant.
