package network.privateness.nesssuite;

import android.Manifest;
import android.content.Context;
import android.content.pm.PackageManager;
import android.media.AudioAttributes;
import android.media.AudioFocusRequest;
import android.media.AudioManager;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;

import org.webrtc.AudioSource;
import org.webrtc.AudioTrack;
import org.webrtc.DataChannel;
import org.webrtc.IceCandidate;
import org.webrtc.MediaConstraints;
import org.webrtc.MediaStream;
import org.webrtc.MediaStreamTrack;
import org.webrtc.PeerConnection;
import org.webrtc.PeerConnectionFactory;
import org.webrtc.RtpReceiver;
import org.webrtc.RtpSender;
import org.webrtc.RtpTransceiver;
import org.webrtc.SdpObserver;
import org.webrtc.SessionDescription;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Map;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * A real audio-only libwebrtc PeerConnection session.
 *
 * Package-private by design: no JavaScript bridge exposes this class. Callers
 * must be the future native call coordinator after the server/device ownership
 * grant and signed signaling protocol have been completed.
 */
final class NativeWebRtcCallSession implements PeerConnection.Observer {
    private static final int MAX_PENDING_CANDIDATES = 64;
    private static final long PENDING_CANDIDATE_TTL_MS = 15_000L;
    private static final int MAX_ICE_SERVERS = 8;
    private static final int MAX_ICE_URLS_PER_SERVER = 8;

    private static final Pattern CALL_ID = Pattern.compile("^[A-Za-z0-9_-]{20,80}$");
    private static final Pattern ICE_URL = Pattern.compile(
        "(?i)^(stun|stuns|turn|turns):((?:\\[[0-9a-f:]+\\])|(?:[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?))(?::([0-9]{1,5}))?(?:\\?transport=(udp|tcp))?$");
    enum State {
        NEW, INITIALIZING, READY, NEGOTIATING, CONNECTING, CONNECTED,
        RECONNECTING, FAILED, CLOSING, CLOSED
    }

    interface Listener {
        void onStateChanged(String callId, State state);
        void onReady(String callId);
        void onLocalDescription(String callId, String type, String sdp);
        void onLocalIceCandidate(String callId, String sdpMid, int sdpMLineIndex,
                                 String candidate, String usernameFragment);
        void onIceGatheringComplete(String callId);
        void onAudioFocusChanged(String callId, boolean focused);
        void onRemoteAudioTrack(String callId, boolean available);
        void onFailure(String callId, String safeReason);
    }

    static final class IceServerConfig {
        private final List<String> urls;
        private final String username;
        private final String credential;
        private final boolean turn;

        private IceServerConfig(List<String> urls, String username, String credential) {
            this.urls = Collections.unmodifiableList(new ArrayList<>(urls));
            this.username = username;
            this.credential = credential;
            this.turn = urls.get(0).toLowerCase(Locale.ROOT).startsWith("turn:") ||
                urls.get(0).toLowerCase(Locale.ROOT).startsWith("turns:");
        }

        static IceServerConfig create(List<String> urls, String username, String credential) {
            if (urls == null || urls.isEmpty() || urls.size() > MAX_ICE_URLS_PER_SERVER) {
                throw new IllegalArgumentException("native_webrtc_invalid_ice_urls");
            }
            String safeUsername = username == null ? "" : username;
            String safeCredential = credential == null ? "" : credential;
            boolean hasTurn = false;
            List<String> checkedUrls = new ArrayList<>();
            for (String url : urls) {
                if (url == null || url.length() > 512) {
                    throw new IllegalArgumentException("native_webrtc_invalid_ice_url");
                }
                Matcher matcher = ICE_URL.matcher(url);
                if (!matcher.matches()) {
                    throw new IllegalArgumentException("native_webrtc_invalid_ice_url");
                }
                String scheme = matcher.group(1).toLowerCase(Locale.ROOT);
                String port = matcher.group(3);
                if (port != null) {
                    try {
                        int value = Integer.parseInt(port);
                        if (value < 1 || value > 65535) throw new NumberFormatException();
                    } catch (NumberFormatException invalidPort) {
                        throw new IllegalArgumentException("native_webrtc_invalid_ice_port");
                    }
                }
                if (scheme.startsWith("turn")) hasTurn = true;
                checkedUrls.add(url);
            }
            boolean turn = checkedUrls.get(0).toLowerCase(Locale.ROOT).startsWith("turn:") ||
                checkedUrls.get(0).toLowerCase(Locale.ROOT).startsWith("turns:");
            if (hasTurn != turn) {
                throw new IllegalArgumentException("native_webrtc_split_ice_credentials_not_supported");
            }
            if (turn) {
                if (safeUsername.isEmpty() || safeUsername.length() > 256 ||
                    safeCredential.isEmpty() || safeCredential.length() > 512) {
                    throw new IllegalArgumentException("native_webrtc_turn_credentials_required");
                }
            } else if (!safeUsername.isEmpty() || !safeCredential.isEmpty()) {
                throw new IllegalArgumentException("native_webrtc_stun_credentials_forbidden");
            }
            return new IceServerConfig(checkedUrls, safeUsername, safeCredential);
        }

        PeerConnection.IceServer toWebRtcIceServer() {
            PeerConnection.IceServer.Builder builder = PeerConnection.IceServer.builder(urls);
            if (turn) builder.setUsername(username).setPassword(credential);
            return builder.createIceServer();
        }
    }

    static final class Config {
        private final String callId;
        private final List<IceServerConfig> iceServers;

        private Config(String callId, List<IceServerConfig> iceServers) {
            this.callId = callId;
            this.iceServers = Collections.unmodifiableList(new ArrayList<>(iceServers));
        }

        static Config create(String callId, List<IceServerConfig> iceServers) {
            if (callId == null || !CALL_ID.matcher(callId).matches()) {
                throw new IllegalArgumentException("native_webrtc_invalid_call_id");
            }
            if (iceServers == null || iceServers.isEmpty() || iceServers.size() > MAX_ICE_SERVERS) {
                throw new IllegalArgumentException("native_webrtc_ice_configuration_required");
            }
            boolean turnAvailable = false;
            for (IceServerConfig server : iceServers) {
                if (server == null) throw new IllegalArgumentException("native_webrtc_invalid_ice_server");
                turnAvailable |= server.turn;
            }
            if (!turnAvailable) throw new IllegalArgumentException("native_webrtc_turn_fallback_required");
            return new Config(callId, iceServers);
        }
    }

    private static final class PendingCandidate {
        final String mid;
        final int mLineIndex;
        final String candidate;
        final String usernameFragment;
        final long receivedAt;

        PendingCandidate(String mid, int mLineIndex, String candidate, String usernameFragment) {
            this.mid = mid;
            this.mLineIndex = mLineIndex;
            this.candidate = candidate;
            this.usernameFragment = usernameFragment;
            this.receivedAt = SystemClock.elapsedRealtime();
        }
    }

    private static final class PendingLocalCandidate {
        final String mid;
        final int mLineIndex;
        final String candidate;
        final String usernameFragment;
        final long receivedAt;

        PendingLocalCandidate(IceCandidate candidate) {
            this.mid = candidate.sdpMid;
            this.mLineIndex = candidate.sdpMLineIndex;
            this.candidate = candidate.sdp;
            this.usernameFragment = candidate.usernameFragment;
            this.receivedAt = SystemClock.elapsedRealtime();
        }
    }

    private final Context appContext;
    private final Config config;
    private final Listener listener;
    private final Handler controlHandler;
    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private final AtomicBoolean closeRequested = new AtomicBoolean(false);
    private final AtomicBoolean controlExecutorUnavailable = new AtomicBoolean(false);
    private final Map<String, AudioTrack> remoteAudioTracks = new LinkedHashMap<>();
    private final List<PendingCandidate> pendingRemoteCandidates = new ArrayList<>();
    private final List<PendingLocalCandidate> pendingLocalCandidates = new ArrayList<>();

    private volatile State state = State.NEW;
    private PeerConnectionFactory factory;
    private PeerConnection peerConnection;
    private AudioSource localAudioSource;
    private AudioTrack localAudioTrack;
    private RtpSender localAudioSender;
    private AudioManager audioManager;
    private AudioFocusRequest audioFocusRequest;
    private AudioManager.OnAudioFocusChangeListener legacyAudioFocusListener;
    private boolean audioFocusHeld;
    private boolean audioFocusRequested;
    // No native transmission grant verifier exists yet. Keep this permanently false in M5.3.1.x.
    // M5.3.4 may replace it with a call-bound, device-key-verified authorization capability.
    private boolean microphoneTransmissionAuthorized = false;
    private boolean audioModeOwned;
    private int previousAudioMode = AudioManager.MODE_NORMAL;
    private boolean negotiationInFlight;
    private boolean remoteDescriptionInFlight;
    private boolean cleaned;
    private boolean cleanupSucceeded;
    private boolean localDescriptionCommitted;
    private boolean iceGatheringCompletePending;
    private boolean iceGatheringCompleteEmitted;
    private NativeWebRtcProtocolValidator.ParsedSdp localSdp;
    private NativeWebRtcProtocolValidator.ParsedSdp remoteSdp;

    NativeWebRtcCallSession(Context context, Config config, Listener listener, Handler controlHandler) {
        this.appContext = context.getApplicationContext();
        this.config = config;
        this.listener = listener;
        this.controlHandler = controlHandler;
    }

    String callId() { return config.callId; }
    State state() { return state; }
    boolean isTerminal() { return state == State.FAILED || state == State.CLOSED; }

    void createOffer() {
        postToControl(() -> createLocalDescription(SessionDescription.Type.OFFER));
    }

    void createAnswer() {
        postToControl(() -> createLocalDescription(SessionDescription.Type.ANSWER));
    }

    void setRemoteDescription(String type, String sdp) {
        postToControl(() -> setRemoteDescriptionOnControlThread(type, sdp));
    }

    void addRemoteIceCandidate(String sdpMid, int sdpMLineIndex,
                               String candidate, String usernameFragment) {
        postToControl(() -> addRemoteIceCandidateOnControlThread(
            sdpMid, sdpMLineIndex, candidate, usernameFragment));
    }

    void setMicrophoneEnabled(boolean enabled) {
        postToControl(() -> {
            if (!isOperational() || localAudioTrack == null || peerConnection == null) return;
            if (!enabled) {
                applyMicrophoneGate(false);
                return;
            }
            // An authenticated call identity, UI acceptance, or microphone permission alone
            // is not a server/device-bound native-media authorization. Until that protocol is
            // implemented, this source set is deliberately incapable of transmitting capture.
            if (!microphoneTransmissionAuthorized) {
                if (applyMicrophoneGate(false)) {
                    emitFailure("native_microphone_authorization_not_installed");
                }
                return;
            }
            if (appContext.checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                if (applyMicrophoneGate(false)) emitFailure("microphone_permission_revoked");
                return;
            }
            if (!audioFocusHeld) {
                if (applyMicrophoneGate(false)) emitFailure("audio_focus_not_owned");
                return;
            }
            applyMicrophoneGate(true);
        });
    }

    void resumeAudioAfterInterruption(boolean microphoneEnabled) {
        postToControl(() -> {
            if (!isOperational() || !audioFocusHeld) return;
            for (AudioTrack track : remoteAudioTracks.values()) track.setEnabled(true);
            // Interruption recovery may restore playout, never re-authorize microphone capture.
            boolean mayTransmit = microphoneEnabled && microphoneTransmissionAuthorized &&
                appContext.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED;
            if (!applyMicrophoneGate(mayTransmit)) return;
            if (microphoneEnabled && !mayTransmit) {
                if (appContext.checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                    emitFailure("microphone_permission_revoked");
                } else if (!microphoneTransmissionAuthorized) {
                    emitFailure("native_microphone_authorization_not_installed");
                }
            }
        });
    }

    /**
     * Applies microphone state at every independent capture boundary.
     * Muting attempts all layers even if one JNI call fails; any failure terminates the session.
     */
    private boolean applyMicrophoneGate(boolean enabled) {
        boolean success = true;
        if (!enabled) {
            if (localAudioTrack != null) {
                try { localAudioTrack.setEnabled(false); }
                catch (RuntimeException | LinkageError failure) { success = false; }
            }
            if (peerConnection != null) {
                try { peerConnection.setAudioRecording(false); }
                catch (RuntimeException | LinkageError failure) { success = false; }
            }
            try { NativeWebRtcEngine.setMicrophoneMuted(true); }
            catch (RuntimeException | LinkageError failure) { success = false; }
        } else {
            // Unmute bottom-up: ADM first, then PeerConnection recording, then the local track.
            // This path is unreachable until a call-bound device-key proof is installed.
            try { NativeWebRtcEngine.setMicrophoneMuted(false); }
            catch (RuntimeException | LinkageError failure) { success = false; }
            if (success && peerConnection != null) {
                try { peerConnection.setAudioRecording(true); }
                catch (RuntimeException | LinkageError failure) { success = false; }
            }
            if (success && localAudioTrack != null) {
                try { localAudioTrack.setEnabled(true); }
                catch (RuntimeException | LinkageError failure) { success = false; }
            }
        }
        if (!success) {
            failAndCleanup("native_microphone_gate_failed");
            return false;
        }
        return true;
    }

    void close() {
        if (!closeRequested.compareAndSet(false, true)) return;
        // If the executor rejects this task, postToControl deliberately retains the active
        // ownership lock and reports a non-terminal CLOSING state. Disposal from this caller
        // thread would violate libwebrtc's signaling-thread ownership.
        postToControl(() -> closeOnControlThread(false));
    }

    void initializeOnControlThread() {
        if (state != State.NEW || closeRequested.get()) return;
        transition(State.INITIALIZING);
        try {
            if (appContext.checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                throw new SecurityException("native_webrtc_microphone_permission_required");
            }
            acquireAudioFocusAndMode();
            factory = NativeWebRtcEngine.getOrCreateFactory(appContext);

            List<PeerConnection.IceServer> servers = new ArrayList<>();
            for (IceServerConfig server : config.iceServers) servers.add(server.toWebRtcIceServer());
            PeerConnection.RTCConfiguration rtcConfig = new PeerConnection.RTCConfiguration(servers);
            rtcConfig.sdpSemantics = PeerConnection.SdpSemantics.UNIFIED_PLAN;
            rtcConfig.bundlePolicy = PeerConnection.BundlePolicy.MAXBUNDLE;
            rtcConfig.rtcpMuxPolicy = PeerConnection.RtcpMuxPolicy.REQUIRE;
            rtcConfig.iceTransportsType = PeerConnection.IceTransportsType.ALL;
            rtcConfig.continualGatheringPolicy = PeerConnection.ContinualGatheringPolicy.GATHER_CONTINUALLY;
            rtcConfig.iceCandidatePoolSize = 0;
            rtcConfig.keyType = PeerConnection.KeyType.ECDSA;

            peerConnection = factory.createPeerConnection(rtcConfig, this);
            if (peerConnection == null) throw new IllegalStateException("native_webrtc_peer_connection_creation_failed");
            // Keep the PeerConnection and ADM microphone gates closed until a future
            // call-bound native ownership grant is cryptographically verified.
            peerConnection.setAudioRecording(false);
            NativeWebRtcEngine.setMicrophoneMuted(true);

            localAudioSource = factory.createAudioSource(new MediaConstraints());
            if (localAudioSource == null) throw new IllegalStateException("native_webrtc_audio_source_creation_failed");
            String trackId = "ness-audio-" + UUID.randomUUID().toString().replace("-", "");
            localAudioTrack = factory.createAudioTrack(trackId, localAudioSource);
            if (localAudioTrack == null) throw new IllegalStateException("native_webrtc_audio_track_creation_failed");
            // A ready PeerConnection is not consent to transmit microphone audio.
            // The call coordinator must explicitly unmute after authenticated answer/consent.
            localAudioTrack.setEnabled(false);
            localAudioSender = peerConnection.addTrack(localAudioTrack, Collections.singletonList("ness-voice"));
            if (localAudioSender == null) throw new IllegalStateException("native_webrtc_audio_sender_creation_failed");
            if (!applyMicrophoneGate(false)) return;

            transition(State.READY);
            emitReady();
        } catch (SecurityException failure) {
            failAndCleanup("microphone_permission_required");
        } catch (RuntimeException | LinkageError failure) {
            // JNI/native-library linkage errors are initialization failures too; they must not
            // strand audio focus, the active-session lock, or a partially built PeerConnection.
            failAndCleanup("native_media_initialization_failed");
        }
    }

    private void acquireAudioFocusAndMode() {
        audioManager = (AudioManager) appContext.getSystemService(Context.AUDIO_SERVICE);
        if (audioManager == null) throw new IllegalStateException("native_webrtc_audio_manager_unavailable");

        AudioAttributes attributes = new AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION)
            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
            .build();
        int result;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            audioFocusRequest = new AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT)
                .setAudioAttributes(attributes)
                .setAcceptsDelayedFocusGain(false)
                .setWillPauseWhenDucked(true)
                .setOnAudioFocusChangeListener(this::handleAudioFocusChange, controlHandler)
                .build();
            result = audioManager.requestAudioFocus(audioFocusRequest);
        } else {
            legacyAudioFocusListener = this::handleAudioFocusChange;
            result = audioManager.requestAudioFocus(legacyAudioFocusListener,
                AudioManager.STREAM_VOICE_CALL, AudioManager.AUDIOFOCUS_GAIN_TRANSIENT);
        }
        if (result != AudioManager.AUDIOFOCUS_REQUEST_GRANTED) {
            throw new IllegalStateException("native_webrtc_audio_focus_denied");
        }
        audioFocusRequested = true;
        audioFocusHeld = true;
        previousAudioMode = audioManager.getMode();
        // Record intent before changing the global mode so cleanup also attempts restoration
        // if setMode() throws after partially applying the request.
        audioModeOwned = true;
        audioManager.setMode(AudioManager.MODE_IN_COMMUNICATION);
    }

    private void handleAudioFocusChange(int focusChange) {
        if (Looper.myLooper() != controlHandler.getLooper()) {
            postToControl(() -> applyAudioFocusChange(focusChange));
            return;
        }
        applyAudioFocusChange(focusChange);
    }

    private void applyAudioFocusChange(int focusChange) {
        if (cleaned || state == State.FAILED || state == State.CLOSING || state == State.CLOSED) return;
        if (focusChange == AudioManager.AUDIOFOCUS_GAIN) {
            audioFocusHeld = true;
            // Restore receive playback only. Microphone transmission remains muted until
            // the call coordinator explicitly re-authorizes it.
            if (!applyMicrophoneGate(false)) return;
            for (AudioTrack track : remoteAudioTracks.values()) track.setEnabled(true);
            emitAudioFocus(true);
            return;
        }
        audioFocusHeld = false;
        if (!applyMicrophoneGate(false)) return;
        for (AudioTrack track : remoteAudioTracks.values()) track.setEnabled(false);
        emitAudioFocus(false);
    }

    private void createLocalDescription(SessionDescription.Type type) {
        if (!isOperational() || peerConnection == null) return;
        if (negotiationInFlight || remoteDescriptionInFlight) {
            emitFailure("sdp_operation_already_in_flight");
            return;
        }
        if (type == SessionDescription.Type.OFFER && peerConnection.signalingState() != PeerConnection.SignalingState.STABLE) {
            emitFailure("offer_requires_stable_signaling_state");
            return;
        }
        if (type == SessionDescription.Type.ANSWER && peerConnection.signalingState() != PeerConnection.SignalingState.HAVE_REMOTE_OFFER) {
            emitFailure("answer_requires_remote_offer");
            return;
        }
        negotiationInFlight = true;
        transition(State.NEGOTIATING);
        SdpObserver observer = new SdpObserver() {
            @Override public void onCreateSuccess(SessionDescription description) {
                postToControl(() -> applyLocalDescription(description));
            }
            @Override public void onSetSuccess() { }
            @Override public void onCreateFailure(String error) {
                postToControl(() -> failNegotiation("local_sdp_creation_failed"));
            }
            @Override public void onSetFailure(String error) { }
        };
        MediaConstraints constraints = new MediaConstraints();
        if (type == SessionDescription.Type.OFFER) peerConnection.createOffer(observer, constraints);
        else peerConnection.createAnswer(observer, constraints);
    }

    private void applyLocalDescription(SessionDescription description) {
        if (!isOperational() || description == null) {
            negotiationInFlight = false;
            return;
        }
        final NativeWebRtcProtocolValidator.ParsedSdp parsed;
        try {
            parsed = NativeWebRtcProtocolValidator.parseAndValidateAudioSdp(description.description);
        } catch (IllegalArgumentException invalidSdp) {
            failNegotiation("local_sdp_validation_failed");
            return;
        }
        localSdp = parsed;
        localDescriptionCommitted = false;
        peerConnection.setLocalDescription(new SdpObserver() {
            @Override public void onCreateSuccess(SessionDescription ignored) { }
            @Override public void onSetSuccess() {
                postToControl(() -> {
                    if (!isOperational()) return;
                    negotiationInFlight = false;
                    localDescriptionCommitted = true;
                    // Deliver the authoritative SDP before any buffered trickle candidates.
                    // Both callbacks are posted to the main queue in this exact order.
                    emitLocalDescription(description.type.canonicalForm(), description.description);
                    drainPendingLocalCandidates();
                    emitPendingIceGatheringComplete();
                });
            }
            @Override public void onCreateFailure(String error) { }
            @Override public void onSetFailure(String error) {
                postToControl(() -> failNegotiation("local_description_commit_failed"));
            }
        }, description);
    }

    private void setRemoteDescriptionOnControlThread(String type, String sdp) {
        if (!isOperational() || peerConnection == null) return;
        if (negotiationInFlight || remoteDescriptionInFlight) {
            emitFailure("sdp_operation_already_in_flight");
            return;
        }
        SessionDescription.Type descriptionType;
        if ("offer".equals(type)) descriptionType = SessionDescription.Type.OFFER;
        else if ("answer".equals(type)) descriptionType = SessionDescription.Type.ANSWER;
        else {
            emitFailure("remote_sdp_type_not_allowed");
            return;
        }
        if (descriptionType == SessionDescription.Type.OFFER &&
            peerConnection.signalingState() != PeerConnection.SignalingState.STABLE) {
            emitFailure("remote_offer_requires_stable_signaling_state");
            return;
        }
        if (descriptionType == SessionDescription.Type.ANSWER &&
            peerConnection.signalingState() != PeerConnection.SignalingState.HAVE_LOCAL_OFFER) {
            emitFailure("remote_answer_requires_local_offer");
            return;
        }

        final NativeWebRtcProtocolValidator.ParsedSdp parsed;
        try {
            parsed = NativeWebRtcProtocolValidator.parseAndValidateAudioSdp(sdp);
            if (remoteSdp != null && !remoteSdp.iceUfrag.equals(parsed.iceUfrag)) {
                throw new IllegalArgumentException("remote_ice_restart_not_enabled");
            }
        } catch (IllegalArgumentException invalidSdp) {
            emitFailure("remote_sdp_validation_failed");
            return;
        }

        remoteDescriptionInFlight = true;
        SessionDescription description = new SessionDescription(descriptionType, sdp);
        peerConnection.setRemoteDescription(new SdpObserver() {
            @Override public void onCreateSuccess(SessionDescription ignored) { }
            @Override public void onSetSuccess() {
                postToControl(() -> {
                    if (!isOperational()) return;
                    remoteDescriptionInFlight = false;
                    remoteSdp = parsed;
                    drainPendingCandidates();
                    if (descriptionType == SessionDescription.Type.ANSWER) transition(State.CONNECTING);
                });
            }
            @Override public void onCreateFailure(String error) { }
            @Override public void onSetFailure(String error) {
                postToControl(() -> {
                    remoteDescriptionInFlight = false;
                    failAndCleanup("remote_description_commit_failed");
                });
            }
        }, description);
    }

    private void addRemoteIceCandidateOnControlThread(String mid, int mLineIndex,
                                                       String candidate, String usernameFragment) {
        if (!isOperational() || peerConnection == null) return;
        if (!NativeWebRtcProtocolValidator.isValidCandidateShape(mid, mLineIndex, candidate, usernameFragment)) {
            emitFailure("remote_ice_candidate_invalid");
            return;
        }
        PendingCandidate pending = new PendingCandidate(mid, mLineIndex, candidate, usernameFragment);
        if (remoteSdp == null || remoteDescriptionInFlight) {
            pruneExpiredCandidates();
            if (pendingRemoteCandidates.size() >= MAX_PENDING_CANDIDATES) {
                emitFailure("remote_ice_candidate_queue_full");
                return;
            }
            pendingRemoteCandidates.add(pending);
            return;
        }
        applyRemoteCandidate(pending);
    }

    private void drainPendingCandidates() {
        pruneExpiredCandidates();
        if (remoteSdp == null || pendingRemoteCandidates.isEmpty()) return;
        List<PendingCandidate> copy = new ArrayList<>(pendingRemoteCandidates);
        pendingRemoteCandidates.clear();
        for (PendingCandidate candidate : copy) applyRemoteCandidate(candidate);
    }

    private void pruneExpiredCandidates() {
        long now = SystemClock.elapsedRealtime();
        for (int index = pendingRemoteCandidates.size() - 1; index >= 0; index--) {
            if (now - pendingRemoteCandidates.get(index).receivedAt > PENDING_CANDIDATE_TTL_MS) {
                pendingRemoteCandidates.remove(index);
            }
        }
    }

    private void applyRemoteCandidate(PendingCandidate pending) {
        if (remoteSdp == null || !remoteSdp.mid.equals(pending.mid) ||
            pending.mLineIndex != 0 || !remoteSdp.iceUfrag.equals(pending.usernameFragment)) {
            emitFailure("remote_ice_candidate_context_mismatch");
            return;
        }
        // The pinned SDK exposes usernameFragment as a read-only field on candidates
        // emitted by libwebrtc. Its public constructor intentionally remains the legacy
        // three-argument form; validate the supplied ufrag against the active remote SDP
        // before handing the candidate to libwebrtc.
        IceCandidate candidate = new IceCandidate(
            pending.mid, pending.mLineIndex, pending.candidate);
        if (!peerConnection.addIceCandidate(candidate)) {
            emitFailure("remote_ice_candidate_rejected");
        }
    }

    private void failNegotiation(String reason) {
        negotiationInFlight = false;
        failAndCleanup(reason);
    }

    private void failAndCleanup(String safeReason) {
        if (isTerminal() || cleaned) return;
        emitFailure(safeReason);
        // FAILED is published only after every owned native/audio resource is released.
        if (closeOnControlThread(true)) {
            transition(State.FAILED);
        } else {
            // A partial JNI teardown is not terminal: keep the process lock held so a second
            // PeerConnection cannot coexist with resources whose release was not confirmed.
            transition(State.CLOSING);
            emitFailure("native_webrtc_teardown_incomplete");
        }
    }

    private boolean closeOnControlThread(boolean preserveFailure) {
        if (cleaned) return cleanupSucceeded;
        cleaned = true;
        if (!preserveFailure) transition(State.CLOSING);

        boolean success = true;
        try { NativeWebRtcEngine.setMicrophoneMuted(true); }
        catch (RuntimeException | LinkageError failure) { success = false; }

        // Mute every Java-facing track before PeerConnection.dispose() disposes its senders,
        // receivers and transceivers. Calling setEnabled on a disposed receiver track is invalid.
        if (localAudioTrack != null) {
            try { localAudioTrack.setEnabled(false); }
            catch (RuntimeException | LinkageError failure) { success = false; }
        }
        for (AudioTrack track : remoteAudioTracks.values()) {
            try { track.setEnabled(false); }
            catch (RuntimeException | LinkageError failure) { success = false; }
        }

        if (peerConnection != null) {
            // M150 PeerConnection.dispose() performs close() and releases attached senders/receivers.
            try { peerConnection.dispose(); }
            catch (RuntimeException | LinkageError failure) { success = false; }
            peerConnection = null;
        }
        if (localAudioTrack != null) {
            try { localAudioTrack.dispose(); }
            catch (RuntimeException | LinkageError failure) { success = false; }
            localAudioTrack = null;
        }
        if (localAudioSource != null) {
            try { localAudioSource.dispose(); }
            catch (RuntimeException | LinkageError failure) { success = false; }
            localAudioSource = null;
        }
        localAudioSender = null;
        remoteAudioTracks.clear();
        pendingRemoteCandidates.clear();
        pendingLocalCandidates.clear();
        iceGatheringCompletePending = false;
        if (!releaseAudioFocusAndMode()) success = false;

        cleanupSucceeded = success;
        if (success) {
            NativeWebRtcEngine.releaseSession(this);
            if (!preserveFailure) transition(State.CLOSED);
        } else if (!preserveFailure) {
            emitFailure("native_webrtc_teardown_incomplete");
        }
        return success;
    }

    private boolean releaseAudioFocusAndMode() {
        if (audioManager == null) return !audioFocusRequested && !audioModeOwned;
        boolean success = true;
        if (audioFocusRequested) {
            try {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && audioFocusRequest != null) {
                    audioManager.abandonAudioFocusRequest(audioFocusRequest);
                } else if (legacyAudioFocusListener != null) {
                    audioManager.abandonAudioFocus(legacyAudioFocusListener);
                }
            } catch (RuntimeException failure) { success = false; }
        }
        audioFocusRequested = false;
        audioFocusHeld = false;
        if (audioModeOwned) {
            try {
                if (audioManager.getMode() == AudioManager.MODE_IN_COMMUNICATION) {
                    audioManager.setMode(previousAudioMode);
                    if (audioManager.getMode() != previousAudioMode) success = false;
                }
            } catch (RuntimeException failure) { success = false; }
        }
        audioModeOwned = false;
        audioFocusRequest = null;
        legacyAudioFocusListener = null;
        audioManager = null;
        return success;
    }

    private boolean isOperational() {
        return state != State.NEW && state != State.INITIALIZING &&
            state != State.FAILED && state != State.CLOSING && state != State.CLOSED &&
            !cleaned && !closeRequested.get() && !controlExecutorUnavailable.get();
    }

    private void transition(State next) {
        state = next;
        postListener(() -> listener.onStateChanged(config.callId, next));
    }

    private void emitReady() { postListener(() -> listener.onReady(config.callId)); }
    private void emitLocalDescription(String type, String sdp) {
        postListener(() -> listener.onLocalDescription(config.callId, type, sdp));
    }
    private void emitAudioFocus(boolean focused) {
        postListener(() -> listener.onAudioFocusChanged(config.callId, focused));
    }
    private void emitFailure(String reason) {
        postListener(() -> listener.onFailure(config.callId, reason));
    }
    private void emitRemoteAudio(boolean available) {
        postListener(() -> listener.onRemoteAudioTrack(config.callId, available));
    }

    private void postListener(Runnable callback) {
        mainHandler.post(() -> {
            try { callback.run(); } catch (RuntimeException ignored) { }
        });
    }

    @Override public void onSignalingChange(PeerConnection.SignalingState newState) { }

    @Override public void onIceConnectionChange(PeerConnection.IceConnectionState newState) {
        postToControl(() -> {
            if (!isOperational()) return;
            switch (newState) {
                case CHECKING: transition(State.CONNECTING); break;
                case CONNECTED:
                case COMPLETED: transition(State.CONNECTED); break;
                case DISCONNECTED: transition(State.RECONNECTING); break;
                case FAILED: failAndCleanup("ice_connection_failed"); break;
                case CLOSED: closeOnControlThread(false); break;
                case NEW:
                default: break;
            }
        });
    }

    @Override public void onIceConnectionReceivingChange(boolean receiving) { }

    @Override public void onIceGatheringChange(PeerConnection.IceGatheringState newState) {
        if (newState != PeerConnection.IceGatheringState.COMPLETE) return;
        postToControl(() -> {
            if (!isOperational()) return;
            iceGatheringCompletePending = true;
            emitPendingIceGatheringComplete();
        });
    }

    private void emitPendingIceGatheringComplete() {
        if (!isOperational() || !localDescriptionCommitted || !iceGatheringCompletePending ||
            iceGatheringCompleteEmitted) return;
        iceGatheringCompletePending = false;
        iceGatheringCompleteEmitted = true;
        postListener(() -> listener.onIceGatheringComplete(config.callId));
    }

    @Override public void onIceCandidate(IceCandidate candidate) {
        if (candidate == null) return;
        postToControl(() -> {
            if (!isOperational()) return;
            PendingLocalCandidate pending = new PendingLocalCandidate(candidate);
            if (!localDescriptionCommitted || localSdp == null) {
                pruneExpiredLocalCandidates();
                if (pendingLocalCandidates.size() >= MAX_PENDING_CANDIDATES) {
                    failAndCleanup("local_ice_candidate_queue_full");
                    return;
                }
                pendingLocalCandidates.add(pending);
                return;
            }
            emitValidatedLocalCandidate(pending);
        });
    }

    private void drainPendingLocalCandidates() {
        pruneExpiredLocalCandidates();
        if (!localDescriptionCommitted || localSdp == null || pendingLocalCandidates.isEmpty()) return;
        List<PendingLocalCandidate> copy = new ArrayList<>(pendingLocalCandidates);
        pendingLocalCandidates.clear();
        for (PendingLocalCandidate candidate : copy) {
            if (!isOperational()) return;
            emitValidatedLocalCandidate(candidate);
        }
    }

    private void pruneExpiredLocalCandidates() {
        long now = SystemClock.elapsedRealtime();
        for (int index = pendingLocalCandidates.size() - 1; index >= 0; index--) {
            if (now - pendingLocalCandidates.get(index).receivedAt > PENDING_CANDIDATE_TTL_MS) {
                pendingLocalCandidates.remove(index);
            }
        }
    }

    private void emitValidatedLocalCandidate(PendingLocalCandidate pending) {
        if (localSdp == null || pending.mid == null || !localSdp.mid.equals(pending.mid) ||
            pending.mLineIndex != 0) {
            failAndCleanup("local_ice_candidate_context_mismatch");
            return;
        }
        // M150 may not populate usernameFragment on every candidate. When absent, bind it
        // to the only committed local ICE generation; ICE restart is disabled in this milestone.
        String ufrag = pending.usernameFragment == null || pending.usernameFragment.isEmpty()
            ? localSdp.iceUfrag : pending.usernameFragment;
        if (!localSdp.iceUfrag.equals(ufrag) ||
            !NativeWebRtcProtocolValidator.isValidCandidateShape(
                pending.mid, pending.mLineIndex, pending.candidate, ufrag)) {
            failAndCleanup("local_ice_candidate_context_mismatch");
            return;
        }
        postListener(() -> listener.onLocalIceCandidate(config.callId,
            pending.mid, pending.mLineIndex, pending.candidate, ufrag));
    }

    @Override public void onIceCandidatesRemoved(IceCandidate[] candidates) { }
    @Override public void onAddStream(MediaStream stream) { }
    @Override public void onRemoveStream(MediaStream stream) { }

    @Override public void onDataChannel(DataChannel dataChannel) {
        // All libwebrtc-owned objects are touched only on the dedicated control executor.
        postToControl(() -> {
            if (dataChannel != null) {
                try { dataChannel.close(); } catch (RuntimeException | LinkageError ignored) { }
                try { dataChannel.dispose(); } catch (RuntimeException | LinkageError ignored) { }
            }
            if (isOperational()) failAndCleanup("unexpected_data_channel_rejected");
        });
    }

    @Override public void onRenegotiationNeeded() {
        // addTrack() emits an initial negotiation-needed event. It is deliberately
        // not auto-negotiated here; the native call coordinator must start the
        // first offer/answer through the signed signaling transaction. Subsequent
        // renegotiation and ICE restart remain disabled in M5.3.1.
    }

    @Override public void onAddTrack(RtpReceiver receiver, MediaStream[] mediaStreams) {
        receiveAudioTrack(receiver);
    }

    @Override public void onTrack(RtpTransceiver transceiver) {
        if (transceiver == null) return;
        postToControl(() -> {
            if (!isOperational()) return;
            try { receiveAudioTrackOnControlThread(transceiver.getReceiver()); }
            catch (RuntimeException | LinkageError failure) {
                failAndCleanup("remote_audio_transceiver_unavailable");
            }
        });
    }

    @Override public void onRemoveTrack(RtpReceiver receiver) {
        if (receiver == null) return;
        postToControl(() -> {
            if (!isOperational()) return;
            try {
                MediaStreamTrack removedTrack = receiver.track();
                if (!(removedTrack instanceof AudioTrack)) return;
                String trackId = removedTrack.id();
                AudioTrack track = remoteAudioTracks.remove(trackId);
                if (track == null) return;
                track.setEnabled(false);
                emitRemoteAudio(!remoteAudioTracks.isEmpty());
            } catch (RuntimeException | LinkageError failure) {
                failAndCleanup("remote_audio_track_removal_failed");
            }
        });
    }

    /**
     * Single fail-closed gateway for every callback and command that touches libwebrtc
     * session state. If the signaling executor is gone or rejects work, do not dispose JNI
     * objects from an arbitrary thread and do not release the process-wide ownership lock.
     * The session stays non-terminal in CLOSING until process death/restart is the only safe
     * recovery boundary. This intentionally sacrifices availability to preserve ownership.
     */
    private boolean postToControl(Runnable action) {
        if (action == null || controlExecutorUnavailable.get()) return false;
        Looper looper = controlHandler == null ? null : controlHandler.getLooper();
        Runnable guardedAction = () -> {
            try {
                action.run();
            } catch (RuntimeException | LinkageError taskFailure) {
                if (isTerminal()) {
                    emitFailure("native_webrtc_stale_callback_failed");
                    return;
                }
                try {
                    if (!cleaned) {
                        failAndCleanup("native_webrtc_control_task_failed");
                        return;
                    }
                } catch (RuntimeException | LinkageError cleanupFailure) {
                    // Preserve ownership below; an unhandled JNI/control failure poisons this executor.
                }
                markControlExecutorUnavailable();
            }
        };
        if (looper != null && looper.getThread().isAlive() && controlHandler.post(guardedAction)) {
            return true;
        }
        markControlExecutorUnavailable();
        return false;
    }

    private void markControlExecutorUnavailable() {
        if (!controlExecutorUnavailable.compareAndSet(false, true)) return;
        // Do not call closeOnControlThread here: the required owning thread is unavailable.
        // Keep the ownership lock held and non-terminal; expose only the failure state.
        // Retain the active-session ownership lock until the process can safely restart.
        if (!isTerminal()) {
            state = State.CLOSING;
            postListener(() -> listener.onStateChanged(config.callId, State.CLOSING));
        }
        emitFailure("native_webrtc_control_executor_unavailable");
    }

    private void receiveAudioTrack(RtpReceiver receiver) {
        if (receiver == null) return;
        postToControl(() -> receiveAudioTrackOnControlThread(receiver));
    }

    private void receiveAudioTrackOnControlThread(RtpReceiver receiver) {
        if (!isOperational() || receiver == null) return;
        try {
            MediaStreamTrack receivedTrack = receiver.track();
            if (!(receivedTrack instanceof AudioTrack)) {
                failAndCleanup("unexpected_remote_media_track_rejected");
                return;
            }
            AudioTrack track = (AudioTrack) receivedTrack;
            String trackId = track.id();
            if (trackId == null || trackId.isEmpty() || trackId.length() > 128) {
                failAndCleanup("remote_audio_track_identity_invalid");
                return;
            }
            if (remoteAudioTracks.containsKey(trackId)) return; // OnAddTrack + OnTrack may report the same receiver.
            if (!remoteAudioTracks.isEmpty()) {
                failAndCleanup("multiple_remote_audio_tracks_rejected");
                return;
            }
            remoteAudioTracks.put(trackId, track);
            track.setEnabled(audioFocusHeld);
            emitRemoteAudio(true);
        } catch (RuntimeException | LinkageError failure) {
            failAndCleanup("remote_audio_track_activation_failed");
        }
    }

}
