package network.privateness.nesssuite;

/** Dependency-free executable regression suite for the production protocol validator. */
public final class NativeWebRtcProtocolValidatorTest {
    private static int passed;

    public static void main(String[] args) {
        validAudioSdpUsesSessionLevelIceCredentials();
        validAudioSdpSupportsMediaLevelCredentialOverride();
        rejectsNonAudioAndAdditionalMediaSections();
        rejectsWeakOrMalformedSdpSecurityAttributes();
        rejectsMalformedSdpEnvelopeAndMediaLine();
        acceptsValidUdpAndTcpCandidates();
        rejectsInvalidCandidateComponentsAndNumericRanges();
        rejectsCandidateExtensionAmbiguityAndGenerationMismatch();
        System.out.println("NativeWebRtcProtocolValidatorTest: " + passed + " assertions passed");
    }

    private static String validSdp() {
        return "v=0\r\n" +
            "o=- 123456 2 IN IP4 127.0.0.1\r\n" +
            "s=-\r\n" +
            "t=0 0\r\n" +
            "a=group:BUNDLE 0\r\n" +
            "a=ice-ufrag:abcd1234\r\n" +
            "a=ice-pwd:abcdefghijklmnopqrstuv\r\n" +
            "a=fingerprint:sha-256 01:02:03:04:05:06:07:08:09:0A:0B:0C:0D:0E:0F:10:11:12:13:14:15:16:17:18:19:1A:1B:1C:1D:1E:1F:20\r\n" +
            "m=audio 9 UDP/TLS/RTP/SAVPF 111 0 8 9 101\r\n" +
            "c=IN IP4 0.0.0.0\r\n" +
            "a=rtcp-mux\r\n" +
            "a=mid:0\r\n" +
            "a=setup:actpass\r\n" +
            "a=sendrecv\r\n" +
            "a=rtpmap:111 opus/48000/2\r\n";
    }

    private static void validAudioSdpUsesSessionLevelIceCredentials() {
        NativeWebRtcProtocolValidator.ParsedSdp parsed =
            NativeWebRtcProtocolValidator.parseAndValidateAudioSdp(validSdp());
        equal("0", parsed.mid, "session-level credentials: MID");
        equal("abcd1234", parsed.iceUfrag, "session-level credentials: ufrag");
        equal("abcdefghijklmnopqrstuv", parsed.icePassword, "session-level credentials: password");
        passed += 3;
    }

    private static void validAudioSdpSupportsMediaLevelCredentialOverride() {
        String sdp = validSdp()
            .replace("a=ice-ufrag:abcd1234\r\n", "a=ice-ufrag:session12\r\n")
            .replace("a=ice-pwd:abcdefghijklmnopqrstuv\r\n", "a=ice-pwd:abcdefghijklmnopqrstuv\r\n")
            .replace("a=rtcp-mux\r\n", "a=ice-ufrag:audio1234\r\na=ice-pwd:zyxwvutsrqponmlkjihgfedc\r\na=rtcp-mux\r\n");
        NativeWebRtcProtocolValidator.ParsedSdp parsed =
            NativeWebRtcProtocolValidator.parseAndValidateAudioSdp(sdp);
        equal("audio1234", parsed.iceUfrag, "media-level ufrag overrides session-level");
        equal("zyxwvutsrqponmlkjihgfedc", parsed.icePassword, "media-level password overrides session-level");
        passed += 2;
    }

    private static void rejectsNonAudioAndAdditionalMediaSections() {
        rejects(validSdp().replace("m=audio 9", "m=video 9"), "video section");
        rejects(validSdp() + "m=audio 9 UDP/TLS/RTP/SAVPF 111\r\n", "second media section");
        rejects(validSdp().replace("m=audio 9 UDP/TLS/RTP/SAVPF 111 0 8 9 101\r\n", "m=audio 9 UDP/TLS/RTP/SAVPF 111\r\nm=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\n"), "application data section");
    }

    private static void rejectsWeakOrMalformedSdpSecurityAttributes() {
        rejects(validSdp().replace("UDP/TLS/RTP/SAVPF", "RTP/AVP"), "unencrypted RTP profile");
        rejects(validSdp().replace("a=fingerprint:sha-256", "a=fingerprint:sha-1"), "weak fingerprint algorithm");
        rejects(validSdp().replace("a=setup:actpass", "a=setup:invalid"), "invalid DTLS setup");
        rejects(validSdp().replace("a=rtcp-mux\r\n", ""), "missing RTCP mux");
        rejects(validSdp().replace("a=mid:0\r\n", "a=mid:0\r\na=mid:1\r\n"), "duplicate MID");
        rejects(validSdp().replace("a=ice-ufrag:abcd1234\r\n", "a=ice-ufrag:abcd1234\r\na=ice-ufrag:efgh5678\r\n"), "duplicate ICE ufrag");
        String fingerprintLine = validSdp().lines().filter(line -> line.startsWith("a=fingerprint:")).findFirst().orElseThrow();
        rejects(validSdp().replace("m=audio", fingerprintLine + "\r\nm=audio"), "duplicate fingerprint");
        rejects(validSdp().replace("a=setup:actpass\r\n", "a=setup:actpass\r\na=setup:active\r\n"), "duplicate setup");
        rejects(validSdp().replace("a=ice-pwd:abcdefghijklmnopqrstuv\r\n", "a=ice-pwd:abcdefghijklmnopqrstuv\r\na=ice-pwd:abcdefghijklmnopqrstuv\r\n"), "duplicate ICE password");
    }

    private static void rejectsMalformedSdpEnvelopeAndMediaLine() {
        rejects(validSdp().replace("m=audio 9", "m=audio 0"), "zero media port");
        rejects(validSdp().replace("m=audio 9", "m=audio 70000"), "out-of-range media port");
        rejects(validSdp().replace("m=audio 9 UDP/TLS/RTP/SAVPF 111 0 8 9 101", "m=audio 9 UDP/TLS/RTP/SAVPF 128"), "out-of-range payload type");
        rejects(validSdp().replace("m=audio 9 UDP/TLS/RTP/SAVPF 111 0 8 9 101", "m=audio 9 UDP/TLS/RTP/SAVPF"), "missing payload type");
        rejects(validSdp().replace("v=0\r\n", "v=0\r"), "bare CR line ending");
        rejects(validSdp().replace("v=0\r\n", "v=0suffix\r\n"), "invalid SDP version token");
        rejects(validSdp().replace("v=0", "v=0\n" + (char) 1), "control character");
        rejects(validSdp().replace("v=0\r\n", "v=0\r\n\r\n"), "empty interior SDP line");
        rejects(validSdp().replace("v=0", "v=0\né"), "non-ASCII protocol content");
        rejects(validSdp() + "x".repeat(33 * 1024), "oversized SDP");
    }

    private static void acceptsValidUdpAndTcpCandidates() {
        truth(NativeWebRtcProtocolValidator.isValidCandidateShape(
            "0", 0,
            "candidate:abcd 1 udp 2122260223 192.0.2.1 54400 typ host generation 0 ufrag abcd1234 network-id 1",
            "abcd1234"), "valid UDP host candidate");
        truth(NativeWebRtcProtocolValidator.isValidCandidateShape(
            "0", 0,
            "candidate:efgh 1 tcp 1518280447 2001:db8::1 9 typ host tcptype passive ufrag abcd1234",
            "abcd1234"), "valid TCP IPv6 candidate");
        passed += 2;
    }

    private static void rejectsInvalidCandidateComponentsAndNumericRanges() {
        rejectsCandidate("candidate:abcd 2 udp 2122260223 192.0.2.1 54400 typ host", "RTCP component despite rtcp-mux");
        rejectsCandidate("candidate:abcd 1 udp 4294967296 192.0.2.1 54400 typ host", "priority overflow");
        rejectsCandidate("candidate:abcd 1 udp 2122260223 192.0.2.1 70000 typ host", "candidate port overflow");
        rejectsCandidate("candidate:abcd 1 udp 2122260223 192.0.2.1 0 typ host", "candidate port zero");
        rejectsCandidate("candidate:abcd 1 icmp 2122260223 192.0.2.1 54400 typ host", "unsupported transport");
        rejectsCandidate("candidate:abcd 1 udp 2122260223 192.0.2.1 54400 bogus host", "missing typ token");
        rejectsCandidate("candidate:abcd 1 udp 2122260223 192.0.2.1 54400 typ unknown", "unknown candidate type");
        rejectsCandidate("candidate:abcd 1 udp 0 192.0.2.1 54400 typ host", "zero priority");
        rejectsCandidate("candidate:abcd 1 udp +2122260223 192.0.2.1 54400 typ host", "signed priority token");
    }

    private static void rejectsCandidateExtensionAmbiguityAndGenerationMismatch() {
        rejectsCandidate("candidate:abcd 1 udp 2122260223 192.0.2.1 54400 typ host ufrag other123", "ufrag generation mismatch");
        rejectsCandidate("candidate:abcd 1 udp 2122260223 192.0.2.1 54400 typ host ufrag abcd1234 ufrag abcd1234", "duplicate ufrag extension");
        rejectsCandidate("candidate:abcd 1 udp 2122260223 192.0.2.1 54400 typ host raddr 192.0.2.2", "unpaired related address");
        rejectsCandidate("candidate:abcd 1 udp 2122260223 192.0.2.1 54400 typ host raddr 192.0.2.2 rport 70000", "related port overflow");
        rejectsCandidate("candidate:abcd 1 tcp 1518280447 192.0.2.1 9 typ host ufrag abcd1234", "TCP without tcptype");
        rejectsCandidate("candidate:abcd 1 udp 2122260223 192.0.2.1 54400 typ host tcptype passive", "UDP with tcptype");
        rejectsCandidate("candidate:abcd 1 udp 2122260223 192.0.2.1 54400 typ host\nufrag abcd1234", "multi-line candidate injection");
        truth(!NativeWebRtcProtocolValidator.isValidCandidateShape("bad;mid", 0,
            "candidate:abcd 1 udp 2122260223 192.0.2.1 54400 typ host", "abcd1234"), "malformed MID rejected");
        truth(!NativeWebRtcProtocolValidator.isValidCandidateShape("0", 1,
            "candidate:abcd 1 udp 2122260223 192.0.2.1 54400 typ host", "abcd1234"), "wrong m-line index rejected");
        passed += 2;
    }

    private static void rejectsCandidate(String candidate, String label) {
        truth(!NativeWebRtcProtocolValidator.isValidCandidateShape("0", 0, candidate, "abcd1234"), label);
    }

    private static void rejects(String sdp, String label) {
        try {
            NativeWebRtcProtocolValidator.parseAndValidateAudioSdp(sdp);
            throw new AssertionError("Expected SDP rejection: " + label);
        } catch (IllegalArgumentException expected) {
            passed++;
        }
    }

    private static void truth(boolean condition, String label) {
        if (!condition) throw new AssertionError(label);
        passed++;
    }

    private static void equal(String expected, String actual, String label) {
        if (!expected.equals(actual)) {
            throw new AssertionError(label + ": expected=" + expected + " actual=" + actual);
        }
    }
}
