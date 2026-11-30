import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const nativeRoot = path.resolve(here, '..');
const appRoot = path.join(nativeRoot, 'android', 'app');
const gradle = fs.readFileSync(path.join(appRoot, 'build.gradle'), 'utf8');
const enginePath = path.join(appRoot, 'src/nativeWebRtc/java/network/privateness/nesssuite/NativeWebRtcEngine.java');
const sessionPath = path.join(appRoot, 'src/nativeWebRtc/java/network/privateness/nesssuite/NativeWebRtcCallSession.java');
const validatorPath = path.join(appRoot, 'src/nativeWebRtc/java/network/privateness/nesssuite/NativeWebRtcProtocolValidator.java');
const engine = fs.readFileSync(enginePath, 'utf8');
const session = fs.readFileSync(sessionPath, 'utf8');
const validator = fs.readFileSync(validatorPath, 'utf8');
const mainActivity = fs.readFileSync(path.join(appRoot, 'src/main/java/network/privateness/nesssuite/MainActivity.java'), 'utf8');


test('M5.3.1 Android WebRTC implementation is isolated behind the explicit SDK opt-in', () => {
  assert.match(gradle, /getOrElse\('false'\)\.toBoolean\(\)/);
  assert.match(gradle, /src\/nativeWebRtc\/java/);
  assert.match(gradle, /io\.github\.webrtc-sdk:android:150\.7871\.09/);
  assert.match(gradle, /if \(nativeWebRtcSdkEnabled\)/);
  assert.match(engine, /not reachable from the WebView bridge/i);
  assert.match(session, /Package-private by design/i);
  assert.match(mainActivity, /nativeWebRTCMedia", false/);
  assert.doesNotMatch(mainActivity, /NativeWebRtcEngine\.open/);
});

test('Android runtime enforces one native session and owns one process-wide PeerConnectionFactory', () => {
  assert.match(engine, /private static NativeWebRtcCallSession activeSession/);
  assert.match(engine, /native_webrtc_session_already_owned/);
  assert.match(engine, /PeerConnectionFactory\.initialize\(/);
  assert.match(engine, /PeerConnectionFactory\.builder\(\)/);
  assert.match(engine, /import org\.webrtc\.audio\.AudioDeviceModule;/);
  assert.match(engine, /import org\.webrtc\.audio\.JavaAudioDeviceModule;/);
  assert.match(engine, /createdAudioDeviceModule\.setMicrophoneMute\(true\)/);
  assert.match(engine, /static void setMicrophoneMuted\(boolean muted\)/);
  assert.doesNotMatch(engine, /import org\.webrtc\.AudioDeviceModule;/);
  assert.doesNotMatch(engine, /peerConnectionFactory\.dispose/); // Factory is process-owned and outlives every call.
  assert.match(engine, /releaseSession\(NativeWebRtcCallSession session\)/);
  assert.match(engine, /createdAudioDeviceModule\.setMicrophoneMute\(true\)/);
  assert.match(engine, /static void setMicrophoneMuted\(boolean muted\)/);
  assert.match(engine, /controlExecutorPoisoned/);
  assert.match(engine, /native_webrtc_control_executor_lost/);
  assert.match(engine, /native_webrtc_control_executor_start_failed/);
});

test('Native PeerConnection uses encrypted Unified Plan audio-only transport with TURN fallback', () => {
  assert.match(engine, /options\.disableEncryption = false/);
  assert.match(session, /PeerConnection\.SdpSemantics\.UNIFIED_PLAN/);
  assert.match(session, /PeerConnection\.BundlePolicy\.MAXBUNDLE/);
  assert.match(session, /PeerConnection\.RtcpMuxPolicy\.REQUIRE/);
  assert.match(session, /PeerConnection\.KeyType\.ECDSA/);
  assert.match(session, /factory\.createPeerConnection\(rtcConfig, this\)/);
  assert.match(session, /factory\.createAudioSource/);
  assert.match(session, /factory\.createAudioTrack/);
  assert.match(session, /peerConnection\.addTrack\(localAudioTrack/);
  assert.match(session, /onRemoveTrack\(RtpReceiver receiver\)/);
  assert.match(session, /remoteAudioTracks\.remove\(trackId\)/);
  assert.match(session, /Map<String, AudioTrack> remoteAudioTracks/);
  assert.match(session, /remoteAudioTracks\.containsKey\(trackId\)/);
  assert.match(session, /for \(AudioTrack track : remoteAudioTracks\.values\(\)\)/);
  assert.match(session, /native_webrtc_turn_fallback_required/);
  assert.doesNotMatch(session, /createVideoSource|createVideoTrack|createDataChannel/);
});

test('ICE candidate ownership is bound to MID, m-line index and M150 usernameFragment', () => {
  assert.match(session, /candidate\.usernameFragment/);
  assert.match(session, /new IceCandidate\(\s*pending\.mid,\s*pending\.mLineIndex,\s*pending\.candidate\s*\)/);
  assert.match(validator, /extensions\.get\(\"ufrag\"\)/);
  assert.match(validator, /inlineUfrag\.equals\(usernameFragment\)/);
  assert.match(session, /localSdp\.mid\.equals\(pending\.mid\)/);
  assert.match(session, /remoteSdp\.iceUfrag\.equals\(pending\.usernameFragment\)/);
  assert.match(session, /MAX_PENDING_CANDIDATES = 64/);
  assert.match(session, /PENDING_CANDIDATE_TTL_MS = 15_000L/);
  assert.match(session, /pendingLocalCandidates/);
  assert.match(session, /localDescriptionCommitted/);
  assert.match(session, /drainPendingLocalCandidates\(\)/);
  assert.match(session, /emitLocalDescription\(description\.type\.canonicalForm\(\), description\.description\);\s*drainPendingLocalCandidates\(\);/);
  assert.match(session, /pending\.mLineIndex != 0/);
  assert.match(session, /iceGatheringCompletePending/);
  assert.match(session, /emitPendingIceGatheringComplete\(\)/);
  assert.match(session, /emitLocalDescription\(description\.type\.canonicalForm\(\), description\.description\);\s*drainPendingLocalCandidates\(\);\s*emitPendingIceGatheringComplete\(\);/);
});

test('SDP gate rejects non-audio, non-DTLS, malformed and multi-m-line descriptions', () => {
  assert.match(session, /NativeWebRtcProtocolValidator\.parseAndValidateAudioSdp/);
  assert.match(validator, /non_audio_media_section_rejected/);
  assert.match(validator, /mediaSections != 1/);
  assert.match(validator, /fingerprintFound/);
  assert.match(validator, /setupFound/);
  assert.match(validator, /rtcpMuxFound/);
  assert.match(validator, /ICE_PASSWORD/);
  assert.match(validator, /secureRtpProfile/);
  assert.match(validator, /audio_media_port_invalid/);
  assert.match(validator, /audio_payload_type_invalid/);
});

test('Microphone capture requires runtime permission and audio focus; interruption never auto-unmutes', () => {
  assert.match(engine, /Manifest\.permission\.RECORD_AUDIO/);
  assert.match(session, /requestAudioFocus/);
  assert.match(session, /AudioManager\.MODE_IN_COMMUNICATION/);
  assert.match(session, /microphone_permission_revoked/);
  assert.match(session, /localAudioTrack\.setEnabled\(false\);/);
  assert.match(session, /emitFailure\("microphone_permission_revoked"\)/);
  assert.match(session, /Microphone transmission remains muted/);
  assert.match(session, /resumeAudioAfterInterruption/);
  assert.match(session, /peerConnection\.setAudioRecording\(false\)/);
  assert.match(session, /NativeWebRtcEngine\.setMicrophoneMuted\(true\)/);
  assert.match(session, /applyMicrophoneGate\(false\)/);
  assert.match(session, /applyMicrophoneGate\(true\)/);
  assert.match(session, /NativeWebRtcEngine\.setMicrophoneMuted\(true\)/);
  assert.match(session, /native_webrtc_control_executor_unavailable/);
  assert.match(session, /controlHandler\.getLooper\(\)/);
  assert.match(session, /Looper\.myLooper\(\) != controlHandler\.getLooper\(\)/);
  assert.match(session, /controlExecutorUnavailable/);
  assert.equal((session.match(/controlHandler\.post\(/g) ?? []).length, 1,
    'All session work must cross the single fail-closed control-executor gate.');
  assert.match(session, /ownership lock held and non-terminal/);
  assert.match(session, /private boolean postToControl\(Runnable action\)/);
  assert.match(session, /Looper looper = controlHandler == null \? null : controlHandler.getLooper\(\)/);
  assert.match(session, /Retain the active-session ownership lock/);
  assert.match(session, /All libwebrtc-owned objects are touched only on the dedicated control executor/);
  assert.match(session, /private void receiveAudioTrackOnControlThread\(RtpReceiver receiver\)/);
  assert.match(session, /onTrack\(RtpTransceiver transceiver\) \{\s*if \(transceiver == null\) return;\s*postToControl/);
  assert.match(session, /onRemoveTrack\(RtpReceiver receiver\) \{\s*if \(receiver == null\) return;\s*postToControl/);
  assert.match(session, /Runnable guardedAction = \(\) ->/);
  assert.doesNotMatch(session, /onDataChannel\(DataChannel dataChannel\) \{\s*if \(dataChannel != null\)/);
  assert.doesNotMatch(session, /if \(!controlHandler\.post\(\(\) -> closeOnControlThread\(false\)\)\) \{\s*NativeWebRtcEngine\.releaseSession/);
  assert.match(session, /native_microphone_authorization_not_installed/);
  assert.match(session, /microphoneTransmissionAuthorized/);
  assert.doesNotMatch(session, /microphoneTransmissionAuthorized\s*=\s*true/);
});

test('Native media resources are disposed in dependency order and audio mode is restored', () => {
  assert.match(session, /peerConnection\.dispose\(\)/);
  assert.match(session, /catch \(RuntimeException \| LinkageError failure\)/);
  assert.match(session, /localAudioTrack\.dispose\(\)/);
  assert.match(session, /localAudioSource\.dispose\(\)/);
  assert.match(session, /abandonAudioFocus/);
  assert.match(session, /audioManager\.setMode\(previousAudioMode\)/);
  assert.match(session, /NativeWebRtcEngine\.releaseSession\(this\)/);
  assert.match(session, /if \(success\) \{\s*NativeWebRtcEngine\.releaseSession\(this\)/);
  assert.match(session, /native_webrtc_teardown_incomplete/);
  assert.match(session, /catch \(RuntimeException \| LinkageError ignored\)/);
});

test('M5.3.1 does not expose native media ownership or activate a hidden fallback', () => {
  assert.match(mainActivity, /nativeWebRTCMedia", false/);
  assert.match(engine, /does not assert server media ownership/);
  assert.doesNotMatch(mainActivity, /startNativeWebRtc|createNativePeerConnection|claimNativeMedia/);
  assert.doesNotMatch(session, /NativeDeviceIdentity\.signPairingChallenge/);
});
