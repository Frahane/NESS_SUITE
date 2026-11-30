package network.privateness.nesssuite;

import android.Manifest;
import android.content.Context;
import android.content.pm.PackageManager;
import android.media.AudioAttributes;
import android.os.Build;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.Process;

import org.webrtc.audio.AudioDeviceModule;
import org.webrtc.audio.JavaAudioDeviceModule;
import org.webrtc.PeerConnectionFactory;

/**
 * Process-wide owner of the pinned libwebrtc runtime.
 *
 * This source set is compiled only with -PnessNativeWebRtcSdk=true. It is not reachable from the WebView bridge.
 * It does not assert server media ownership.
 * The signed call-bound ownership grant and signaling adapter are later gates.
 */
final class NativeWebRtcEngine {
    private static final Object LOCK = new Object();
    private static final String THREAD_NAME = "NESS-WebRTC-control";

    private static HandlerThread controlThread;
    private static Handler controlHandler;
    private static PeerConnectionFactory peerConnectionFactory;
    private static AudioDeviceModule audioDeviceModule;
    private static NativeWebRtcCallSession activeSession;
    // A dead control executor cannot safely be replaced while native factory/ADM objects exist.
    // Keep the process fail-closed instead of silently binding old JNI state to a new thread.
    private static boolean controlExecutorPoisoned;

    private NativeWebRtcEngine() { }

    static NativeWebRtcCallSession open(
        Context context,
        NativeWebRtcCallSession.Config config,
        NativeWebRtcCallSession.Listener listener
    ) {
        if (context == null || config == null || listener == null) {
            throw new IllegalArgumentException("native_webrtc_invalid_open_arguments");
        }
        Context appContext = context.getApplicationContext();
        if (appContext == null) {
            throw new IllegalStateException("native_webrtc_application_context_unavailable");
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M &&
            appContext.checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            throw new SecurityException("native_webrtc_microphone_permission_required");
        }

        synchronized (LOCK) {
            if (activeSession != null && !activeSession.isTerminal()) {
                throw new IllegalStateException("native_webrtc_session_already_owned");
            }
            ensureControlThreadLocked();
            NativeWebRtcCallSession session = new NativeWebRtcCallSession(
                appContext, config, listener, controlHandler);
            activeSession = session;
            if (!controlHandler.post(session::initializeOnControlThread)) {
                activeSession = null;
                throw new IllegalStateException("native_webrtc_control_executor_unavailable");
            }
            return session;
        }
    }

    private static void ensureControlThreadLocked() {
        if (controlExecutorPoisoned) {
            throw new IllegalStateException("native_webrtc_control_executor_poisoned");
        }
        if (controlThread != null && controlThread.isAlive() && controlHandler != null) return;
        if (controlThread != null || peerConnectionFactory != null || audioDeviceModule != null) {
            controlExecutorPoisoned = true;
            throw new IllegalStateException("native_webrtc_control_executor_lost");
        }

        HandlerThread createdThread = new HandlerThread(THREAD_NAME, Process.THREAD_PRIORITY_AUDIO);
        createdThread.start();
        if (!createdThread.isAlive() || createdThread.getLooper() == null) {
            createdThread.quitSafely();
            controlExecutorPoisoned = true;
            throw new IllegalStateException("native_webrtc_control_executor_start_failed");
        }
        controlThread = createdThread;
        controlHandler = new Handler(createdThread.getLooper());
    }

    static PeerConnectionFactory getOrCreateFactory(Context context) {
        assertControlThread();
        if (peerConnectionFactory != null) return peerConnectionFactory;

        PeerConnectionFactory.initialize(
            PeerConnectionFactory.InitializationOptions.builder(context)
                .setEnableInternalTracer(false)
                .createInitializationOptions());

        AudioDeviceModule createdAudioDeviceModule = null;
        try {
            AudioAttributes attributes = new AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION)
                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                .build();
            createdAudioDeviceModule = JavaAudioDeviceModule.builder(context)
                .setAudioAttributes(attributes)
                .setUseHardwareAcousticEchoCanceler(true)
                .setUseHardwareNoiseSuppressor(true)
                .setUseLowLatency(Build.VERSION.SDK_INT >= Build.VERSION_CODES.O)
                .setEnableVolumeLogger(false)
                .createAudioDeviceModule();
            // Defense in depth: keep the actual AudioDeviceModule input muted in addition
            // to PeerConnection.setAudioRecording(false) and MediaStreamTrack.enabled=false.
            createdAudioDeviceModule.setMicrophoneMute(true);

            PeerConnectionFactory.Options options = new PeerConnectionFactory.Options();
            // DTLS-SRTP encryption is mandatory. There is no clear-media mode.
            options.disableEncryption = false;

            PeerConnectionFactory createdFactory = PeerConnectionFactory.builder()
                .setOptions(options)
                .setAudioDeviceModule(createdAudioDeviceModule)
                .createPeerConnectionFactory();
            if (createdFactory == null) {
                throw new IllegalStateException("native_webrtc_factory_creation_failed");
            }
            audioDeviceModule = createdAudioDeviceModule;
            peerConnectionFactory = createdFactory;
            return peerConnectionFactory;
        } catch (RuntimeException | LinkageError failure) {
            if (createdAudioDeviceModule != null) {
                try { createdAudioDeviceModule.release(); } catch (RuntimeException | LinkageError ignored) { }
            }
            throw failure;
        }
    }

    static void setMicrophoneMuted(boolean muted) {
        assertControlThread();
        if (audioDeviceModule != null) audioDeviceModule.setMicrophoneMute(muted);
    }

    static void releaseSession(NativeWebRtcCallSession session) {
        synchronized (LOCK) {
            if (activeSession == session) activeSession = null;
        }
    }

    private static void assertControlThread() {
        if (controlThread == null || Thread.currentThread() != controlThread) {
            throw new IllegalStateException("native_webrtc_wrong_control_thread");
        }
    }
}
