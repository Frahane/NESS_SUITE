import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

const root = new URL('../', import.meta.url);
const read = (path) => readFile(new URL(path, root), 'utf8');

test('Android and Apple WebRTC SDKs share the same exact M150 pin', async () => {
  const lock = JSON.parse(await read('native/webrtc/WEBRTC_DEPENDENCY_LOCK.json'));
  const gradle = await read('native/android/app/build.gradle');
  const swiftPackage = await read('native/webrtc/ios/Package.swift');
  assert.equal(lock.upstream.release, 'M150.7871.09');
  assert.equal(lock.android.version, '150.7871.09');
  assert.equal(lock.apple.swiftPackageVersion, '150.7871.09');
  assert.match(gradle, /io\.github\.webrtc-sdk:android:150\.7871\.09/);
  assert.match(swiftPackage, /exact: "150\.7871\.09"/);
});

test('WebRTC SDK cannot enter the shipped runtime by default', async () => {
  const lock = JSON.parse(await read('native/webrtc/WEBRTC_DEPENDENCY_LOCK.json'));
  const gradleProperties = await read('native/android/gradle.properties');
  const androidHost = await read('native/android/app/src/main/java/network/privateness/nesssuite/MainActivity.java');
  const iosHost = await read('native/ios/NESS_SUITE/NESSMainViewController.swift');
  const webBridge = await read('static/js/ness-platform-bridge.js');
  assert.equal(lock.android.defaultEnabled, false);
  assert.equal(lock.runtimeActivation.nativeWebRTCMedia, false);
  assert.match(gradleProperties, /^nessNativeWebRtcSdk=false$/m);
  assert.match(androidHost, /nativeWebRTCMedia", false/);
  assert.match(iosHost, /"nativeWebRTCMedia": false/);
  assert.match(webBridge, /nativeWebRTCMedia: false/);
});

test('Apple binary checksum is a 64-character SHA-256', async () => {
  const lock = JSON.parse(await read('native/webrtc/WEBRTC_DEPENDENCY_LOCK.json'));
  assert.match(lock.apple.binarySha256, /^[a-f0-9]{64}$/);
  assert.equal(lock.apple.linkedIntoAppTarget, false);
});


test('Android M150 Java API package and media-gate signatures match the pinned upstream source contract', async () => {
  const lock = JSON.parse(await read('native/webrtc/WEBRTC_DEPENDENCY_LOCK.json'));
  const engine = await read('native/android/app/src/nativeWebRtc/java/network/privateness/nesssuite/NativeWebRtcEngine.java');
  const session = await read('native/android/app/src/nativeWebRtc/java/network/privateness/nesssuite/NativeWebRtcCallSession.java');
  const api = lock.android.javaApiContract;
  assert.equal(api.sourceRevision, lock.upstream.sourceRevision);
  assert.equal(api.audioDeviceModule, 'org.webrtc.audio.AudioDeviceModule');
  assert.equal(api.javaAudioDeviceModule, 'org.webrtc.audio.JavaAudioDeviceModule');
  assert.equal(api.peerConnectionFactorySetter, 'org.webrtc.PeerConnectionFactory.Builder#setAudioDeviceModule(org.webrtc.audio.AudioDeviceModule)');
  assert.equal(api.microphoneRecordingGate, 'org.webrtc.PeerConnection#setAudioRecording(boolean)');
  assert.equal(api.microphoneDeviceModuleGate, 'org.webrtc.audio.AudioDeviceModule#setMicrophoneMute(boolean)');
  assert.equal(api.peerConnectionDispose, 'org.webrtc.PeerConnection#dispose()');
  assert.equal(api.iceCandidateConstructor, 'org.webrtc.IceCandidate#IceCandidate(String,int,String)');
  assert.equal(api.remoteTrackAccess, 'org.webrtc.RtpReceiver#track()');
  assert.equal(api.remoteTransceiverReceiver, 'org.webrtc.RtpTransceiver#getReceiver()');
  assert.equal(api.remoteTrackIdentity, 'org.webrtc.MediaStreamTrack#id()');
  assert.equal(api.remoteTrackEnableGate, 'org.webrtc.MediaStreamTrack#setEnabled(boolean)');
  assert.equal(api.provenance.length, 9);
  assert.match(engine, /import org\.webrtc\.audio\.AudioDeviceModule;/);
  assert.doesNotMatch(engine, /import org\.webrtc\.AudioDeviceModule;/);
  assert.match(session, /peerConnection\.setAudioRecording\(false\)/);
});
