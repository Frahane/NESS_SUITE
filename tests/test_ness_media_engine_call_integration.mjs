import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

const root = new URL('../', import.meta.url);
const read = (path) => readFile(new URL(path, root), 'utf8');

test('Web media ownership is claimed before microphone capture and PeerConnection construction', async () => {
  const source = await read('static/js/voip.js');
  const start = source.indexOf('async function preparePeerConnection()');
  const end = source.indexOf('function setAudioProfileStatus(', start);
  assert.ok(start >= 0 && end > start);
  const body = source.slice(start, end);
  assert.ok(body.indexOf('await claimWebMediaEngine(callId)') < body.indexOf('await prepareMedia()'));
  assert.ok(body.indexOf('await prepareMedia()') < body.indexOf('new RTCPeerConnection(rtcConfig())'));
  assert.match(body, /Call ended before media ownership was established/);
});

test('Web heartbeats report the locked media engine and teardown releases local ownership', async () => {
  const source = await read('static/js/voip.js');
  assert.match(source, /media_state: mediaState, media_engine: "web"/);
  assert.match(source, /media_state: state, media_engine: "web"/);
  assert.match(source, /NessMediaEngineAuthority\.release\(finishedCallId, "web"\)/);
});

test('server never enables Native engine on pairing alone', async () => {
  const source = await read('voip.py');
  const start = source.indexOf('def voip_call_media_engine_claim(call_id):');
  const end = source.indexOf('@app.route("/api/voip/calls/<call_id>/signal"', start);
  assert.ok(start >= 0 && end > start);
  const route = source.slice(start, end);
  assert.match(route, /if engine == "native":/);
  assert.match(route, /return jsonify\(\{"success": False, "error": "Native WebRTC media ownership is not release-qualified"\}\), 403/);
  assert.doesNotMatch(route, /NESS_NATIVE_WEBRTC_MEDIA_ENABLED/);
});
