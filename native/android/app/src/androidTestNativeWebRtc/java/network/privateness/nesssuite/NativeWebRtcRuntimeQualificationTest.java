package network.privateness.nesssuite;

import android.Manifest;
import android.content.Context;

import androidx.test.ext.junit.runners.AndroidJUnit4;
import androidx.test.platform.app.InstrumentationRegistry;
import androidx.test.rule.GrantPermissionRule;

import org.junit.Rule;
import org.junit.Test;
import org.junit.runner.RunWith;

import java.util.Collections;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

/**
 * Device-side smoke qualification against the exact pinned M150 AAR.
 * It proves factory/ADM/PeerConnection construction, SDP generation, exclusive
 * session ownership and deterministic teardown. It does not claim TURN reachability,
 * two-party connectivity, microphone capture, speaker playout or acoustic quality.
 */
@RunWith(AndroidJUnit4.class)
public final class NativeWebRtcRuntimeQualificationTest {
    private static final long CALLBACK_TIMEOUT_SECONDS = 25L;

    @Rule
    public final GrantPermissionRule microphonePermission =
        GrantPermissionRule.grant(Manifest.permission.RECORD_AUDIO);

    @Test
    public void createsRealPeerConnectionGeneratesSecureAudioOfferAndCloses() throws Exception {
        TestListener callbacks = new TestListener();
        NativeWebRtcCallSession session = NativeWebRtcEngine.open(
            targetContext(), config("ness-native-webrtc-qualification-20261128-a"), callbacks);
        try {
            assertTrue("Native engine did not become ready within the deadline",
                callbacks.ready.await(CALLBACK_TIMEOUT_SECONDS, TimeUnit.SECONDS));
            assertNull("Native engine reported failure: " + callbacks.failure.get(), callbacks.failure.get());

            // A live PeerConnection and Android microphone permission are not media consent.
            // No call-bound native ownership verifier is installed in M5.3.1.x, so an attempt
            // to open the microphone must be explicitly rejected while the session stays alive.
            session.setMicrophoneEnabled(true);
            assertTrue("Unproven native microphone authorization was not rejected",
                callbacks.microphoneAuthorizationDenied.await(5, TimeUnit.SECONDS));
            assertEquals("native_microphone_authorization_not_installed", callbacks.failure.getAndSet(null));
            assertEquals("Authorization denial must not corrupt the ready PeerConnection",
                NativeWebRtcCallSession.State.READY, session.state());

            session.createOffer();
            assertTrue("libwebrtc did not deliver a local SDP offer within the deadline",
                callbacks.localDescription.await(CALLBACK_TIMEOUT_SECONDS, TimeUnit.SECONDS));
            assertNull("Native negotiation reported failure: " + callbacks.failure.get(), callbacks.failure.get());

            String sdp = callbacks.generatedSdp.get();
            assertNotNull("libwebrtc returned an empty SDP offer", sdp);
            NativeWebRtcProtocolValidator.ParsedSdp parsed =
                NativeWebRtcProtocolValidator.parseAndValidateAudioSdp(sdp);
            assertNotNull("Validated SDP must contain one MID", parsed.mid);
            assertNotNull("Validated SDP must contain an ICE username fragment", parsed.iceUfrag);
            assertTrue("Only one media section is permitted", countMediaSections(sdp) == 1);
        } finally {
            session.close();
            assertTrue("Native session did not reach a terminal state after close/failure",
                callbacks.terminal.await(CALLBACK_TIMEOUT_SECONDS, TimeUnit.SECONDS));
        }
    }

    @Test
    public void enforcesSingleActiveNativeSessionAndAllowsReuseAfterTeardown() throws Exception {
        TestListener firstCallbacks = new TestListener();
        NativeWebRtcCallSession first = NativeWebRtcEngine.open(
            targetContext(), config("ness-native-webrtc-qualification-20261128-b"), firstCallbacks);
        try {
            assertTrue("First native session did not become ready",
                firstCallbacks.ready.await(CALLBACK_TIMEOUT_SECONDS, TimeUnit.SECONDS));
            assertNull("First native session failed: " + firstCallbacks.failure.get(), firstCallbacks.failure.get());

            boolean secondOpenRejected = false;
            try {
                NativeWebRtcEngine.open(targetContext(),
                    config("ness-native-webrtc-qualification-20261128-c"), new TestListener());
            } catch (IllegalStateException expected) {
                secondOpenRejected = "native_webrtc_session_already_owned".equals(expected.getMessage());
            }
            assertTrue("A second native session must not acquire process ownership", secondOpenRejected);
        } finally {
            first.close();
            assertTrue("First native session did not release process ownership",
                firstCallbacks.terminal.await(CALLBACK_TIMEOUT_SECONDS, TimeUnit.SECONDS));
        }

        TestListener secondCallbacks = new TestListener();
        NativeWebRtcCallSession second = NativeWebRtcEngine.open(
            targetContext(), config("ness-native-webrtc-qualification-20261128-d"), secondCallbacks);
        try {
            assertTrue("A new native session could not be opened after teardown",
                secondCallbacks.ready.await(CALLBACK_TIMEOUT_SECONDS, TimeUnit.SECONDS));
            assertNull("Reopened native session failed: " + secondCallbacks.failure.get(), secondCallbacks.failure.get());
        } finally {
            second.close();
            assertTrue("Reopened native session did not terminate",
                secondCallbacks.terminal.await(CALLBACK_TIMEOUT_SECONDS, TimeUnit.SECONDS));
        }
    }

    private static Context targetContext() {
        return InstrumentationRegistry.getInstrumentation().getTargetContext();
    }

    private static NativeWebRtcCallSession.Config config(String callId) {
        NativeWebRtcCallSession.IceServerConfig turn = NativeWebRtcCallSession.IceServerConfig.create(
            Collections.singletonList("turn:127.0.0.1:3478?transport=udp"),
            "ness-qualification-user", "ness-qualification-credential");
        return NativeWebRtcCallSession.Config.create(callId, Collections.singletonList(turn));
    }

    private static int countMediaSections(String sdp) {
        int count = 0;
        for (String line : sdp.split("\\r?\\n")) {
            if (line.startsWith("m=")) count++;
        }
        return count;
    }

    private static final class TestListener implements NativeWebRtcCallSession.Listener {
        final CountDownLatch ready = new CountDownLatch(1);
        final CountDownLatch localDescription = new CountDownLatch(1);
        final CountDownLatch terminal = new CountDownLatch(1);
        final CountDownLatch microphoneAuthorizationDenied = new CountDownLatch(1);
        final AtomicReference<String> failure = new AtomicReference<>();
        final AtomicReference<String> generatedSdp = new AtomicReference<>();

        @Override public void onStateChanged(String callId, NativeWebRtcCallSession.State state) {
            if (state == NativeWebRtcCallSession.State.CLOSED ||
                state == NativeWebRtcCallSession.State.FAILED) terminal.countDown();
        }
        @Override public void onReady(String callId) { ready.countDown(); }
        @Override public void onLocalDescription(String callId, String type, String sdp) {
            if (!"offer".equals(type)) failure.compareAndSet(null, "unexpected_local_description_type");
            else generatedSdp.set(sdp);
            localDescription.countDown();
        }
        @Override public void onLocalIceCandidate(String callId, String sdpMid, int sdpMLineIndex,
                                                   String candidate, String usernameFragment) { }
        @Override public void onIceGatheringComplete(String callId) { }
        @Override public void onAudioFocusChanged(String callId, boolean focused) { }
        @Override public void onRemoteAudioTrack(String callId, boolean available) { }
        @Override public void onFailure(String callId, String safeReason) {
            failure.compareAndSet(null, safeReason);
            if ("native_microphone_authorization_not_installed".equals(safeReason)) {
                microphoneAuthorizationDenied.countDown();
            }
            ready.countDown();
            localDescription.countDown();
        }
    }
}
