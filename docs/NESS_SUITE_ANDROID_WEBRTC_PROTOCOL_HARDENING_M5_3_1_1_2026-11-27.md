# NESS SUITE — Android WebRTC Protocol Hardening (M5.3.1.1)

**Date:** 2026-11-27  
**Baseline:** M5.3.1 — Android Native PeerConnection source implementation  
**Scope:** SDP parser hardening, ICE candidate validation, local-candidate generation binding, microphone-permission revocation  
**Runtime activation:** Disabled. `nativeWebRTCMedia=false` remains authoritative.

## Executive decision

M5.3.1 delivered a real Android libwebrtc `PeerConnection` source implementation, but a focused review of its security boundary found that some of the SDP/ICE checks were expressed as broad regular expressions. They bounded input length and matched the expected general shape, but did not strictly validate several numeric fields, candidate component semantics, extension ambiguity, or all duplicate SDP security attributes.

M5.3.1.1 hardens that protocol boundary before any native signaling bridge is permitted. The validator is now a pure-Java production component with a dependency-free executable test suite. Android media ownership, signaling, server claims and production activation remain unchanged and disabled.

## 1. Strict SDP validation

New production component:

`native/android/app/src/nativeWebRtc/java/network/privateness/nesssuite/NativeWebRtcProtocolValidator.java`

The validator is independent of Android and libwebrtc APIs, allowing the exact production parser to be compiled and exercised by a stock JDK.

It now enforces:

- UTF-8 byte size and character bounds, ASCII SDP content, valid CRLF/LF line endings, bounded line count and bounded individual line length.
- An exact `v=0` version line and required session origin, session-name and timing declarations.
- Exactly one audio media section. Video, application/DataChannel and additional media sections are rejected.
- A valid non-zero media port in the 1–65535 range.
- The secure `UDP/TLS/RTP/SAVPF` or `TCP/TLS/RTP/SAVPF` profile only.
- Numeric RTP payload types in the 0–127 range.
- A single syntactically valid SHA-256 DTLS fingerprint.
- One valid DTLS setup role, one MID and one `rtcp-mux` attribute.
- Valid ICE username fragment and password values, including session-level inheritance and media-level override, while rejecting duplicate attributes at the same level.

The SDP remains intentionally audio-only. This is not a general-purpose SDP parser and must not be reused for video or data-channel negotiation.

## 2. Strict ICE candidate validation

The ICE validator now tokenizes the candidate instead of trusting a permissive shape regex. It checks:

- Foundation syntax and size.
- Component `1` only, consistent with the enforced RTCP-mux-only audio session.
- UDP/TCP transport only.
- Priority within the unsigned 32-bit range.
- Candidate and related ports within 1–65535.
- Valid candidate address token and candidate type (`host`, `srflx`, `prflx`, `relay`).
- Unambiguous key/value extensions with duplicate extension names rejected.
- Exact explicit username-fragment binding when an inline `ufrag` exists.
- Paired `raddr`/`rport` attributes and valid TCP `tcptype` semantics.

Remote candidates are still checked against the active remote SDP MID, m-line index and ICE username fragment. Local candidates are now also checked against the actual local SDP MID and ICE username fragment before being exposed to the future signaling coordinator. A stale or foreign local candidate cannot be emitted merely because its MID is syntactically valid.

The existing bounded pre-SDP candidate queue remains at 64 entries with a 15-second maximum lifetime. ICE restart remains unsupported.

## 3. Microphone permission revocation

If microphone permission is revoked while the coordinator tries to enable transmission, the local audio track is explicitly disabled before the failure is reported. The implementation does not rely only on the operating system to block capture.

The existing invariant remains: audio focus regain may restore remote playback, but it never automatically unmutes the local microphone.

## 4. Executable test coverage

New tests:

- `native/tests/java/network/privateness/nesssuite/NativeWebRtcProtocolValidatorTest.java`
- `native/tests/native-webrtc-protocol-validator.test.mjs`

The Node test compiles the actual production Java validator with:

`javac -encoding UTF-8 -Xlint:all -Werror`

It then executes the Java regression suite. The regression suite currently reports **51 assertions passed**, covering valid session/media ICE credentials, audio-only SDP, malformed SDP attributes, media and payload boundaries, malformed line endings and empty-line injection, candidate address/port/priority ranges, RTCP component rejection, extension ambiguity, TCP candidate semantics, multi-line candidate injection and ICE-generation mismatch.

This is materially stronger than a source-pattern assertion, but it still does not compile `NativeWebRtcCallSession.java` against the Android SDK and the exact M150 AAR.

## 5. Verification results

| Verification | Result |
|---|---:|
| Native Node suite | **53 passed, 0 failed** |
| Pure-Java production validator | **51 assertions passed** |
| Java compiler warnings | **0** (`-Xlint:all -Werror`) |
| Python suite | **259 passed, 2 skipped, 68 subtests passed** |
| ZIP integrity | Passed on final release archive |
| Android Gradle compilation | Not run — Gradle and Android SDK unavailable |
| M150.7871.09 AAR resolution / SHA-256 | Not run — external artifact not available in this environment |
| APK/AAB | Not produced |
| Physical-device / microphone / TURN / acoustic tests | Not run |

The Python run excluded `tests/test_burn_download_quota.py`, because its Werkzeug dependency is unavailable in this environment. The two skipped tests retain their existing local-Chromium HTTP limitation.

## 6. Repository preservation audit

Compared with the supplied M5.3.1 archive:

| Control | Result |
|---|---:|
| Baseline files | 222 |
| Byte-identical files retained | 219 |
| Existing files modified | 3 |
| New files | 4 |
| Files removed | **0** |
| Final repository files | **226** |

The modified files are the Android call-session implementation, its native contract tests and the native README. No unrelated production module, billing path or user interface was modified.

## 7. Safety and compatibility

No production WebRTC JavaScript, server media-ownership endpoint, call billing, NCH settlement, device identity, push registration, Apple media source or WebView bridge was changed.

The native Android source set remains opt-in with `nessNativeWebRtcSdk=false` by default. `MainActivity` continues to advertise `nativeWebRTCMedia=false`. The server continues rejecting `engine=native`. WebView remains the exclusive production media owner.

## 8. Remaining release blockers

1. Resolve and compile the exact pinned M150.7871.09 AAR in a clean Android build environment.
2. Generate and commit Gradle dependency-verification metadata from independently resolved artifact checksums; complete transitive license review.
3. Add Android instrumentation for PeerConnection creation, SDP/ICE exchange, audio capture/playback and lifecycle events.
4. Execute tests on physical Android devices, including Android 10 and low-memory/OEM variants.
5. Qualify microphone permission revocation, audio focus, route changes, Bluetooth HFP, Doze, background/foreground transitions, process death, IPv4/IPv6 and TURN-only operation.
6. Only after Android qualification proceed to Apple Native PeerConnection and then the signed signaling / cryptographic ownership grant.

**M5.3.1.1 verdict:** the SDP/ICE protocol boundary is now more strictly specified and directly executable under JDK tests. This is a hardening increment, not Android runtime qualification and not permission to enable native calls.
