"""Local Chromium-to-Chromium WebRTC media smoke test.

Uses synthetic Web Audio tracks and a data channel; it does not contact a STUN,
TURN, NESS server, or real microphone. It validates native browser negotiation,
DTLS/SRTP audio RTP flow, Opus preference, and a low sender bitrate ceiling.
It is not an Android-device or impaired-WAN acceptance test.
"""
from __future__ import annotations

import shutil
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass


def test_two_browser_peers_negotiate_encrypted_audio_and_datachannel():
    playwright_api = pytest.importorskip("playwright.sync_api")
    chromium_path = shutil.which("chromium") or shutil.which("chromium-browser")
    if not chromium_path:
        pytest.skip("Chromium executable is unavailable")

    handler = lambda *args, **kwargs: QuietHandler(*args, directory=str(ROOT), **kwargs)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/tests/browser/webrtc-smoke.html"

    try:
        with playwright_api.sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=chromium_path,
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--autoplay-policy=no-user-gesture-required",
                    "--force-webrtc-ip-handling-policy=default_public_and_private_interfaces",
                ],
            )
            context = browser.new_context()
            peer_a = context.new_page()
            peer_b = context.new_page()
            try:
                peer_a.goto(url, wait_until="load")
                peer_b.goto(url, wait_until="load")
            except Exception as error:
                if "ERR_BLOCKED_BY_ADMINISTRATOR" in str(error):
                    pytest.skip("Managed Chromium policy blocks local test pages")
                raise

            setup = """async () => {
              const pc = new RTCPeerConnection({ iceServers: [], bundlePolicy: 'max-bundle' });
              const audio = new AudioContext();
              await audio.resume();
              const oscillator = audio.createOscillator();
              oscillator.frequency.value = 440;
              const gain = audio.createGain();
              gain.gain.value = 0.015;
              const destination = audio.createMediaStreamDestination();
              oscillator.connect(gain).connect(destination);
              oscillator.start();
              const track = destination.stream.getAudioTracks()[0];
              const sender = pc.addTrack(track, destination.stream);
              const transceiver = pc.getTransceivers().find(item => item.sender === sender);
              const capabilities = RTCRtpSender.getCapabilities('audio');
              const codecs = capabilities && capabilities.codecs ? capabilities.codecs : [];
              const opus = codecs.filter(codec => String(codec.mimeType).toLowerCase() === 'audio/opus');
              if (opus.length && transceiver && typeof transceiver.setCodecPreferences === 'function') {
                transceiver.setCodecPreferences(opus.concat(codecs.filter(codec => String(codec.mimeType).toLowerCase() !== 'audio/opus')));
              }
              const params = sender.getParameters();
              params.encodings = params.encodings && params.encodings.length ? params.encodings : [{}];
              params.encodings[0].maxBitrate = 16000;
              await sender.setParameters(params);
              window.testPeer = { pc, audio, oscillator, sender, opusAvailable: opus.length > 0, trackReceived: false, dataReceived: '' };
              pc.ontrack = event => { window.testPeer.trackReceived = event.track.kind === 'audio'; };
              pc.ondatachannel = event => {
                event.channel.onmessage = message => { window.testPeer.dataReceived = String(message.data); };
              };
              window.testPeer.channel = pc.createDataChannel('ness-voice-smoke');
              return { opusAvailable: opus.length > 0, maxBitrate: sender.getParameters().encodings[0].maxBitrate };
            }"""
            a_setup = peer_a.evaluate(setup)
            b_setup = peer_b.evaluate(setup)
            assert a_setup["maxBitrate"] == 16000
            assert b_setup["maxBitrate"] == 16000
            assert a_setup["opusAvailable"] and b_setup["opusAvailable"]

            offer = peer_a.evaluate("""async () => {
              const pc = window.testPeer.pc;
              const waitIce = () => pc.iceGatheringState === 'complete' ? Promise.resolve() : new Promise(resolve => {
                const timeout = setTimeout(resolve, 8000);
                pc.addEventListener('icegatheringstatechange', () => {
                  if (pc.iceGatheringState === 'complete') { clearTimeout(timeout); resolve(); }
                });
              });
              await pc.setLocalDescription(await pc.createOffer());
              await waitIce();
              return { type: pc.localDescription.type, sdp: pc.localDescription.sdp };
            }""")
            answer = peer_b.evaluate("""async offer => {
              const pc = window.testPeer.pc;
              const waitIce = () => pc.iceGatheringState === 'complete' ? Promise.resolve() : new Promise(resolve => {
                const timeout = setTimeout(resolve, 8000);
                pc.addEventListener('icegatheringstatechange', () => {
                  if (pc.iceGatheringState === 'complete') { clearTimeout(timeout); resolve(); }
                });
              });
              await pc.setRemoteDescription(offer);
              await pc.setLocalDescription(await pc.createAnswer());
              await waitIce();
              return { type: pc.localDescription.type, sdp: pc.localDescription.sdp };
            }""", offer)
            peer_a.evaluate("answer => window.testPeer.pc.setRemoteDescription(answer)", answer)

            peer_a.wait_for_function("window.testPeer.pc.connectionState === 'connected'", timeout=20000)
            peer_b.wait_for_function("window.testPeer.pc.connectionState === 'connected'", timeout=20000)
            peer_a.wait_for_function("window.testPeer.channel.readyState === 'open'", timeout=10000)
            peer_a.evaluate("window.testPeer.channel.send('NESS-VOICE-DTLS-SRTP-OK')")
            peer_b.wait_for_function("window.testPeer.dataReceived === 'NESS-VOICE-DTLS-SRTP-OK'", timeout=10000)
            peer_b.wait_for_function("window.testPeer.trackReceived === true", timeout=10000)

            stats = peer_b.evaluate("""async () => {
              const report = await window.testPeer.pc.getStats();
              const inbound = Array.from(report.values()).filter(item => item.type === 'inbound-rtp' && (item.kind === 'audio' || item.mediaType === 'audio'));
              const senderTransport = window.testPeer.sender.transport;
              return {
                inboundAudio: inbound.length > 0,
                packetsReceived: inbound.reduce((sum, item) => sum + (item.packetsReceived || 0), 0),
                bytesReceived: inbound.reduce((sum, item) => sum + (item.bytesReceived || 0), 0),
                dtlsState: senderTransport ? senderTransport.state : 'unavailable'
              };
            }""")
            assert stats["inboundAudio"] is True
            assert stats["packetsReceived"] > 0
            assert stats["bytesReceived"] > 0
            assert stats["dtlsState"] == "connected"

            peer_a.evaluate("window.testPeer.pc.close(); window.testPeer.audio.close()")
            peer_b.evaluate("window.testPeer.pc.close(); window.testPeer.audio.close()")
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
