# NESS SUITE — Android Native WebRTC Qualification Harness (M5.3.1.2)

**Date:** 2026-11-28  
**Baseline:** M5.3.1.1 — Android WebRTC Protocol Hardening  
**Scope:** Device-side native PeerConnection smoke test, opt-in instrumentation source set, strict qualification runner, dependency-verification gate  
**Runtime activation:** Disabled. `nessNativeWebRtcSdk=false`, `nativeWebRTCMedia=false`; server native claim remains forbidden.

## Executive decision

M5.3.1.2 provides the missing qualification machinery needed to move from source-only review to a reproducible Android build and device smoke test. It does **not** claim that the Android native WebRTC implementation has passed that qualification.

The environment used for this delivery has JDK 21, but it has no Gradle executable, Android SDK, ADB/device, Android deployment origin configuration, or reviewed Gradle dependency-verification metadata. The build and instrumentation test therefore could not be executed here. The qualification runner records these blockers and refuses to convert an incomplete environment into a pass.

## 1. Device-side instrumentation

New test source:

`native/android/app/src/androidTestNativeWebRtc/java/network/privateness/nesssuite/NativeWebRtcRuntimeQualificationTest.java`

With `-PnessNativeWebRtcSdk=true`, the test:

1. Requests the real Android microphone runtime permission through `GrantPermissionRule`.
2. Opens the production `NativeWebRtcEngine` with a bounded, syntactically valid TURN configuration.
3. Waits for the actual engine readiness callback.
4. Requests a real libwebrtc SDP offer from the production `PeerConnection` implementation.
5. Applies the production audio-only SDP validator to the generated offer.
6. Asserts exactly one media section, one MID and an ICE username fragment.
7. Closes the native session and waits for its terminal callback.

The TURN address is a local placeholder used only to satisfy the current configuration contract and allow `PeerConnection` construction. This test does not contact a TURN service and does not prove ICE connectivity. It also does not measure microphone capture, remote playback, acoustic quality or two-party interoperability.

The AndroidX test dependencies are stable releases: runner 1.7.0, rules 1.7.0 and ext.junit 1.3.0. They are included only when the WebRTC SDK opt-in is enabled. The test source set is excluded from the default application build.

## 2. Strict qualification runner

New command:

`npm run qualify:android:native-webrtc`

Runner:

`native/scripts/qualify-android-native-webrtc.mjs`

It checks:

- Exact Gradle dependency coordinate and strict M150.7871.09 version constraint.
- SDK opt-in remains disabled in the checked-in default properties.
- JDK and Gradle toolchain availability.
- Android API 36 platform and build tools.
- Reviewed `native/android/gradle/verification-metadata.xml` presence.
- Canonical deployment configuration through the existing native preflight.
- A connected **physical Android 10 / API 29 device** for the default device qualification path. Emulator-only runs are not accepted as the hardware smoke qualification.

It then performs only debug qualification tasks:

- `:app:assembleDebug`
- `:app:lintDebug`
- `:app:testDebugUnitTest`
- `:app:connectedDebugAndroidTest`
- `:app:dependencyInsight` for the exact WebRTC dependency

It verifies the resolved AAR's local SHA-256 against the artifact hash in Gradle verification metadata and records the debug APK's SHA-256. The runner never invokes `assembleRelease`, `bundleRelease` or a signing task.

`--build-only` is available for a build/lint pass without a device. It intentionally returns a non-zero partial status because device instrumentation has not been completed.

## 3. Dependency verification is still a hard gate

The Android AAR version is pinned in Gradle and in `WEBRTC_DEPENDENCY_LOCK.json`, but its SHA-256 is still not independently established in this environment. I have not fabricated a checksum and have not silently promoted an observed repository value to a trusted binary allowlist.

Before qualification, in a controlled environment with the correct deployment origin:

```bash
cd native
export NESS_SERVER_ORIGIN='https://your-exact-ness-origin'
export NESS_APP_ID='com.yourcompany.nesssuite'
npm run preflight

gradle --write-verification-metadata sha256 -p android \
  -PnessNativeWebRtcSdk=true :app:assembleDebug
```

Review the generated file:

`native/android/gradle/verification-metadata.xml`

Verify that it contains the exact `io.github.webrtc-sdk:android:150.7871.09` AAR and POM hashes, compare the AAR digest with a separately trusted artifact record, review all newly resolved transitive components, and commit the verified metadata. Do not accept a generated checksum merely because the same download endpoint supplied it.

Then connect the physical Android 10 phone with USB debugging enabled and run:

```bash
npm run qualify:android:native-webrtc
```

The runner stores its result at:

`native/docs/qualification/M5_3_1_2_ANDROID_NATIVE_WEBRTC_QUALIFICATION.json`

Device serials and hardware model strings are not written to the report. API levels and anonymized device aliases are sufficient for this gate.

## 4. Verification performed in this delivery environment

| Verification | Result |
|---|---:|
| Native Node suite | **56 passed, 0 failed** |
| Pure-Java production SDP/ICE validator | **51 assertions passed** (through the native Node suite) |
| Python suite, excluding unavailable Werkzeug-dependent test | **259 passed, 2 skipped, 68 subtests passed** |
| JavaScript syntax check for qualification runner | Passed |
| Instrumentation Java source | Added, not compiled |
| Gradle Android build | Blocked — Gradle unavailable |
| Android SDK API 36 | Blocked — SDK unavailable |
| ADB / physical Android 10 test | Blocked — ADB/device unavailable |
| Dependency verification metadata | Not present; required before build qualification |
| APK/AAB | Not produced |
| TURN, two-party media, microphone and acoustic tests | Not run |

The complete Python collection command still cannot collect `tests/test_burn_download_quota.py` because Werkzeug is absent. Running the remaining suite with that file explicitly excluded yields the recorded 259-pass result. The two pre-existing skipped tests remain unchanged.

## 5. Current environment gate result

The qualification runner was executed once in this environment. It returned `BLOCKED`, not `PASSED`.

Recorded blockers:

- `native/android/gradle/verification-metadata.xml` does not yet exist.
- Gradle is unavailable.
- Android SDK / API 36 platform is unavailable.
- ADB and a physical Android 10 / API 29 device are unavailable.
- `NESS_SERVER_ORIGIN` was not supplied, so the existing deployment preflight correctly refused to generate native build configuration.

See `native/docs/qualification/M5_3_1_2_ANDROID_NATIVE_WEBRTC_QUALIFICATION.json` for the machine-readable report.

## 6. Safety and preservation

No production media-ownership endpoint, call signaling, cryptographic identity, billing, NCH settlement, WebRTC JavaScript, Apple media source or WebView bridge was modified.

`nativeWebRTCMedia` remains false. The server continues rejecting `engine=native`. The native WebRTC dependency and its instrumentation source remain opt-in; the browser/WebView engine remains the only production media owner.

## 7. Verdict and next gate

**M5.3.1.2 delivers a qualification harness, not a qualified Android engine.**

The next step is to execute the verified build and instrumentation test in a trusted Android environment, then test real TURN reachability and two-device audio. Only after that can we classify Android Native PeerConnection as runtime-qualified. Android 10, route changes, Bluetooth HFP, permission revocation, audio focus, Doze, process death, IPv4/IPv6 and long-call soak remain separate release gates.

Apple Native PeerConnection and native media ownership activation remain downstream. There is no justification to enable `engine=native` or allow a production media handoff before these gates pass.
