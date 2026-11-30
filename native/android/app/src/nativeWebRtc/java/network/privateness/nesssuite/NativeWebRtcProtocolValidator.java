package network.privateness.nesssuite;

import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;

/**
 * Pure-Java validation of the deliberately narrow NESS Voice audio-only SDP/ICE contract.
 * This class has no Android or libwebrtc dependencies so its security boundary can be
 * exercised on a stock JDK before the Android SDK/AAR build is available.
 */
final class NativeWebRtcProtocolValidator {
    static final int MAX_SDP_CHARS = 32 * 1024;
    static final int MAX_CANDIDATE_CHARS = 2048;

    private static final Pattern ICE_UFRAG = Pattern.compile("^[A-Za-z0-9+/]{4,256}$");
    private static final Pattern ICE_PASSWORD = Pattern.compile("^[A-Za-z0-9+/]{22,256}$");
    private static final Pattern MID = Pattern.compile("^[A-Za-z0-9_-]{1,64}$");
    private static final Pattern SHA256_FINGERPRINT = Pattern.compile(
        "(?i)^a=fingerprint:sha-256\\s+(?:[0-9a-f]{2}:){31}[0-9a-f]{2}$");
    private static final Pattern FOUNDATION = Pattern.compile("^[A-Za-z0-9+/]{1,32}$");
    private static final Pattern CANDIDATE_ADDRESS = Pattern.compile("^[A-Za-z0-9._:%-]{1,253}$");

    static final class ParsedSdp {
        final String mid;
        final String iceUfrag;
        final String icePassword;

        ParsedSdp(String mid, String iceUfrag, String icePassword) {
            this.mid = mid;
            this.iceUfrag = iceUfrag;
            this.icePassword = icePassword;
        }
    }

    private NativeWebRtcProtocolValidator() { }

    static ParsedSdp parseAndValidateAudioSdp(String sdp) {
        if (sdp == null || sdp.length() < 128 || sdp.length() > MAX_SDP_CHARS ||
            !sdp.startsWith("v=0") || sdp.indexOf('\0') >= 0 ||
            sdp.getBytes(StandardCharsets.UTF_8).length > MAX_SDP_CHARS) {
            throw new IllegalArgumentException("invalid_sdp_envelope");
        }

        // SDP is an ASCII protocol. Accept CRLF and LF, but reject bare CR and controls.
        for (int index = 0; index < sdp.length(); index++) {
            char value = sdp.charAt(index);
            if (value == '\r') {
                if (index + 1 >= sdp.length() || sdp.charAt(index + 1) != '\n') {
                    throw new IllegalArgumentException("invalid_sdp_line_ending");
                }
            } else if (value != '\n' && (value < 0x20 || value > 0x7e)) {
                throw new IllegalArgumentException("invalid_sdp_character");
            }
        }

        String normalized = sdp.replace("\r\n", "\n");
        String[] lines = normalized.split("\n", -1);
        if (lines.length > 1024) throw new IllegalArgumentException("sdp_line_count_exceeded");
        if (lines.length == 0 || !"v=0".equals(lines[0])) {
            throw new IllegalArgumentException("sdp_version_line_invalid");
        }

        int mediaSections = 0;
        boolean inAudioSection = false;
        boolean audioFound = false;
        boolean secureRtpProfile = false;
        boolean fingerprintFound = false;
        boolean setupFound = false;
        boolean rtcpMuxFound = false;
        String sessionUfrag = null;
        String sessionPassword = null;
        String mediaUfrag = null;
        String mediaPassword = null;
        String mid = null;
        int originLines = 0;
        int sessionNameLines = 0;
        int timingLines = 0;

        for (int lineIndex = 0; lineIndex < lines.length; lineIndex++) {
            String line = lines[lineIndex];
            if (line.length() > 2048) throw new IllegalArgumentException("sdp_line_too_long");
            if (line.isEmpty()) {
                if (lineIndex == lines.length - 1) continue; // One final CRLF/LF terminator is conventional.
                throw new IllegalArgumentException("unexpected_empty_sdp_line");
            }

            if (!inAudioSection) {
                if (line.startsWith("o=")) originLines++;
                if (line.startsWith("s=")) sessionNameLines++;
                if (line.startsWith("t=")) timingLines++;
            }

            if (line.startsWith("m=")) {
                mediaSections++;
                inAudioSection = line.startsWith("m=audio ");
                if (!inAudioSection) {
                    throw new IllegalArgumentException("non_audio_media_section_rejected");
                }
                audioFound = true;
                String[] fields = line.split("\\s+");
                if (fields.length < 4 || !"m=audio".equals(fields[0])) {
                    throw new IllegalArgumentException("audio_media_line_invalid");
                }
                int port;
                try {
                    port = Integer.parseInt(fields[1]);
                } catch (NumberFormatException invalidPort) {
                    throw new IllegalArgumentException("audio_media_port_invalid");
                }
                if (port < 1 || port > 65535) {
                    throw new IllegalArgumentException("audio_media_port_invalid");
                }
                String profile = fields[2].toUpperCase(Locale.ROOT);
                secureRtpProfile = "UDP/TLS/RTP/SAVPF".equals(profile) ||
                    "TCP/TLS/RTP/SAVPF".equals(profile);
                if (!secureRtpProfile) {
                    throw new IllegalArgumentException("audio_rtp_profile_not_secure");
                }
                // WebRTC RTP payload IDs are 0..127. An audio m-line without a format is invalid.
                for (int formatIndex = 3; formatIndex < fields.length; formatIndex++) {
                    try {
                        int payloadType = Integer.parseInt(fields[formatIndex]);
                        if (payloadType < 0 || payloadType > 127) {
                            throw new NumberFormatException();
                        }
                    } catch (NumberFormatException invalidPayload) {
                        throw new IllegalArgumentException("audio_payload_type_invalid");
                    }
                }
            } else if (line.startsWith("a=ice-ufrag:")) {
                String value = line.substring("a=ice-ufrag:".length()).trim();
                if (inAudioSection) {
                    if (mediaUfrag != null) throw new IllegalArgumentException("duplicate_media_ice_ufrag");
                    mediaUfrag = value;
                } else {
                    if (sessionUfrag != null) throw new IllegalArgumentException("duplicate_session_ice_ufrag");
                    sessionUfrag = value;
                }
            } else if (line.startsWith("a=ice-pwd:")) {
                String value = line.substring("a=ice-pwd:".length()).trim();
                if (inAudioSection) {
                    if (mediaPassword != null) throw new IllegalArgumentException("duplicate_media_ice_password");
                    mediaPassword = value;
                } else {
                    if (sessionPassword != null) throw new IllegalArgumentException("duplicate_session_ice_password");
                    sessionPassword = value;
                }
            } else if (line.startsWith("a=fingerprint:")) {
                if (!SHA256_FINGERPRINT.matcher(line).matches() || fingerprintFound) {
                    throw new IllegalArgumentException("sdp_fingerprint_invalid_or_ambiguous");
                }
                fingerprintFound = true;
            } else if (inAudioSection && line.startsWith("a=mid:")) {
                if (mid != null) throw new IllegalArgumentException("duplicate_audio_mid");
                mid = line.substring("a=mid:".length()).trim();
            } else if (inAudioSection && line.startsWith("a=setup:")) {
                if (setupFound) throw new IllegalArgumentException("duplicate_audio_setup");
                String setup = line.substring("a=setup:".length()).trim();
                setupFound = "actpass".equals(setup) || "active".equals(setup) || "passive".equals(setup);
                if (!setupFound) throw new IllegalArgumentException("audio_setup_invalid");
            } else if (inAudioSection && "a=rtcp-mux".equals(line.trim())) {
                if (rtcpMuxFound) throw new IllegalArgumentException("duplicate_rtcp_mux");
                rtcpMuxFound = true;
            }
        }

        String ufrag = mediaUfrag != null ? mediaUfrag : sessionUfrag;
        String password = mediaPassword != null ? mediaPassword : sessionPassword;
        if (originLines != 1 || sessionNameLines != 1 || timingLines < 1 ||
            mediaSections != 1 || !audioFound || !secureRtpProfile || !fingerprintFound ||
            !setupFound || !rtcpMuxFound || mid == null || !MID.matcher(mid).matches() ||
            ufrag == null || !ICE_UFRAG.matcher(ufrag).matches() ||
            password == null || !ICE_PASSWORD.matcher(password).matches()) {
            throw new IllegalArgumentException("audio_sdp_security_validation_failed");
        }
        return new ParsedSdp(mid, ufrag, password);
    }

    static boolean isValidCandidateShape(String mid, int mLineIndex,
                                         String candidate, String usernameFragment) {
        if (mid == null || !MID.matcher(mid).matches() || mLineIndex != 0 ||
            candidate == null || candidate.length() > MAX_CANDIDATE_CHARS ||
            !candidate.equals(candidate.trim()) ||
            usernameFragment == null || !ICE_UFRAG.matcher(usernameFragment).matches()) {
            return false;
        }

        for (int index = 0; index < candidate.length(); index++) {
            char value = candidate.charAt(index);
            if (value != ' ' && (value < 0x21 || value > 0x7e)) return false;
        }
        String[] fields = candidate.split("\\s+");
        if (fields.length < 8 || !fields[0].startsWith("candidate:")) return false;
        String foundation = fields[0].substring("candidate:".length());
        if (!FOUNDATION.matcher(foundation).matches()) return false;

        // With rtcp-mux there is exactly one ICE component: RTP component 1.
        if (!"1".equals(fields[1])) return false;
        String transport = fields[2].toLowerCase(Locale.ROOT);
        if (!"udp".equals(transport) && !"tcp".equals(transport)) return false;

        if (!fields[3].matches("^[0-9]{1,10}$") || !fields[5].matches("^[0-9]{1,5}$")) return false;
        try {
            long priority = Long.parseLong(fields[3]);
            int port = Integer.parseInt(fields[5]);
            if (priority < 1L || priority > 0xffffffffL || port < 1 || port > 65535) return false;
        } catch (NumberFormatException invalidNumber) {
            return false;
        }
        if (!CANDIDATE_ADDRESS.matcher(fields[4]).matches() ||
            !"typ".equalsIgnoreCase(fields[6])) return false;
        String candidateType = fields[7].toLowerCase(Locale.ROOT);
        if (!"host".equals(candidateType) && !"srflx".equals(candidateType) &&
            !"prflx".equals(candidateType) && !"relay".equals(candidateType)) return false;
        if ((fields.length - 8) % 2 != 0) return false;

        Map<String, String> extensions = new HashMap<>();
        for (int index = 8; index < fields.length; index += 2) {
            String key = fields[index].toLowerCase(Locale.ROOT);
            String value = fields[index + 1];
            if (!key.matches("^[a-z][a-z0-9-]{0,31}$") || value.isEmpty() ||
                extensions.put(key, value) != null) return false;
        }

        String inlineUfrag = extensions.get("ufrag");
        if (inlineUfrag != null && (!ICE_UFRAG.matcher(inlineUfrag).matches() ||
            !inlineUfrag.equals(usernameFragment))) return false;
        if (extensions.containsKey("raddr") != extensions.containsKey("rport")) return false;
        if (extensions.containsKey("raddr") &&
            !CANDIDATE_ADDRESS.matcher(extensions.get("raddr")).matches()) return false;
        if (extensions.containsKey("rport")) {
            if (!extensions.get("rport").matches("^[0-9]{1,5}$")) return false;
            try {
                int relatedPort = Integer.parseInt(extensions.get("rport"));
                if (relatedPort < 1 || relatedPort > 65535) return false;
            } catch (NumberFormatException invalidRelatedPort) {
                return false;
            }
        }
        if ("tcp".equals(transport)) {
            String tcpType = extensions.get("tcptype");
            if (!"active".equals(tcpType) && !"passive".equals(tcpType) && !"so".equals(tcpType)) {
                return false;
            }
        } else if (extensions.containsKey("tcptype")) {
            return false;
        }
        return true;
    }
}
