import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const nativeRoot = path.resolve(here, '..');
const appBuild = fs.readFileSync(path.join(nativeRoot, 'android/app/build.gradle'), 'utf8');
const gradleProperties = fs.readFileSync(path.join(nativeRoot, 'android/gradle.properties'), 'utf8');
const instrumentation = fs.readFileSync(path.join(nativeRoot,
  'android/app/src/androidTestNativeWebRtc/java/network/privateness/nesssuite/NativeWebRtcRuntimeQualificationTest.java'), 'utf8');
const runner = fs.readFileSync(path.join(nativeRoot, 'scripts/qualify-android-native-webrtc.mjs'), 'utf8');
const packageJson = JSON.parse(fs.readFileSync(path.join(nativeRoot, 'package.json'), 'utf8'));
const engine = fs.readFileSync(path.join(nativeRoot, 'android/app/src/nativeWebRtc/java/network/privateness/nesssuite/NativeWebRtcEngine.java'), 'utf8');
const session = fs.readFileSync(path.join(nativeRoot, 'android/app/src/nativeWebRtc/java/network/privateness/nesssuite/NativeWebRtcCallSession.java'), 'utf8');
const dependencyLock = JSON.parse(fs.readFileSync(path.join(nativeRoot, 'webrtc/WEBRTC_DEPENDENCY_LOCK.json'), 'utf8'));

test('Android native WebRTC device tests are absent unless the exact SDK opt-in is enabled', () => {
  assert.match(appBuild, /if \(nativeWebRtcSdkEnabled\)\s*\{\s*androidTest\.java\.srcDirs \+= \['src\/androidTestNativeWebRtc\/java'\]/);
  assert.match(appBuild, /androidTestImplementation 'androidx\.test:runner:1\.7\.0'/);
  assert.match(appBuild, /androidTestImplementation 'androidx\.test:rules:1\.7\.0'/);
  assert.match(appBuild, /androidTestImplementation 'androidx\.test\.ext:junit:1\.3\.0'/);
  assert.match(gradleProperties, /^nessNativeWebRtcSdk=false\s*$/m);
});

test('Instrumented qualification drives the real engine and validates a generated audio-only offer', () => {
  assert.match(instrumentation, /NativeWebRtcEngine\.open\(/);
  assert.match(instrumentation, /session\.createOffer\(\)/);
  assert.match(instrumentation, /parseAndValidateAudioSdp\(sdp\)/);
  assert.match(instrumentation, /GrantPermissionRule\.grant\(Manifest\.permission\.RECORD_AUDIO\)/);
  assert.match(instrumentation, /Native session did not reach a terminal state after close\/failure/);
  assert.match(instrumentation, /enforcesSingleActiveNativeSessionAndAllowsReuseAfterTeardown/);
  assert.match(instrumentation, /setMicrophoneEnabled\(true\)/);
  assert.match(instrumentation, /microphoneAuthorizationDenied/);
  assert.match(instrumentation, /native_microphone_authorization_not_installed/);
  assert.match(instrumentation, /NativeWebRtcCallSession.State.FAILED/);
  assert.doesNotMatch(instrumentation, /NativeWebRtcEngine\.claim|nativeWebRTCMedia\s*=\s*true/);
});

test('Qualification runner is fail-closed, enforces exact artifact hash verification and never builds release', () => {
  assert.equal(packageJson.scripts['qualify:android:native-webrtc'], 'node ./scripts/qualify-android-native-webrtc.mjs');
  assert.match(runner, /nessNativeWebRtcSdk=true/);
  assert.match(runner, /verification-metadata\.xml/);
  assert.match(runner, /Resolved M150\.7871\.09 AAR SHA-256 is not pinned/);
  assert.match(runner, /:app:connectedDebugAndroidTest/);
  assert.match(runner, /android10PhysicalDevicePresent/);
  assert.match(runner, /minimumBuildToolsVersion: '36\.0\.0'/);
  assert.match(runner, /qualifyingBuildToolsPresent/);
  assert.match(runner, /device\.sdk === 29/);
  assert.match(runner, /:app:assembleDebug/);
  assert.doesNotMatch(runner, /bundleRelease|assembleRelease|signingConfig/);
  assert.match(runner, /status = 'BLOCKED'/);
  assert.match(runner, /compilerVersion/);
  assert.match(runner, /ANDROID_SERIAL/);
  assert.match(runner, /pinnedM150JavaApiContractMatches/);
  assert.match(runner, /api\.remoteTrackAccess === 'org\.webrtc\.RtpReceiver#track\(\)'/);
  assert.match(runner, /api\.remoteTrackEnableGate === 'org\.webrtc\.MediaStreamTrack#setEnabled\(boolean\)'/);
  assert.match(runner, /api\.provenance\.length >= 9/);
  assert.match(runner, /exactM150AarSha256Pinned/);
  assert.match(runner, /M5_3_1_3_ANDROID_NATIVE_WEBRTC_RUNTIME_GATE/);
  assert.equal(dependencyLock.android.javaApiContract.audioDeviceModule, 'org.webrtc.audio.AudioDeviceModule');
  assert.equal(dependencyLock.android.javaApiContract.microphoneRecordingGate, 'org.webrtc.PeerConnection#setAudioRecording(boolean)');
  assert.equal(dependencyLock.android.javaApiContract.microphoneDeviceModuleGate, 'org.webrtc.audio.AudioDeviceModule#setMicrophoneMute(boolean)');
  assert.equal(dependencyLock.android.javaApiContract.remoteTrackAccess, 'org.webrtc.RtpReceiver#track()');
  assert.equal(dependencyLock.android.javaApiContract.remoteTrackIdentity, 'org.webrtc.MediaStreamTrack#id()');
  assert.ok(dependencyLock.android.javaApiContract.provenance.length >= 9);
  assert.match(engine, /import org\.webrtc\.audio\.AudioDeviceModule;/);
  assert.match(engine, /createdAudioDeviceModule\.setMicrophoneMute\(true\)/);
  assert.match(session, /peerConnection\.setAudioRecording\(false\)/);
  assert.match(session, /applyMicrophoneGate\(false\)/);
  assert.match(session, /controlExecutorUnavailable/);
});
