import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

const root = new URL('../', import.meta.url);
const read = (path) => readFile(new URL(path, root), 'utf8');

test('paid IP privacy accepts only TLS/TCP TURN and relay-only transport policy', async () => {
  const source = await read('static/js/voip.js');
  const start = source.indexOf('async function loadCallIceConfig(callId)');
  const end = source.indexOf('function sanitizeRelayCandidate(', start);
  assert.ok(start >= 0 && end > start);
  const body = source.slice(start, end);
  assert.match(body, /policy !== "relay"/);
  assert.match(body, /\^turns:/i);
  assert.match(body, /onlyTlsTurn/);
  assert.match(body, /Direct or plaintext TURN fallback is forbidden/);
  assert.doesNotMatch(body, /turn:/i);
});

test('paid IP privacy renews short-lived TURN credentials before expiry and verifies a new relay ICE generation', async () => {
  const source = await read('static/js/voip.js');
  assert.match(source, /function scheduleTurnCredentialRenewal\(/);
  assert.match(source, /expiryMs - renewBeforeMs \+ 5000 - nowMs/);
  assert.match(source, /async function renewTurnCredentialsAndRestart\(/);
  assert.match(source, /turnCredentialGeneration/);
  assert.match(source, /createOffer\(\{ iceRestart: true \}\)/);
  assert.match(source, /localIceUfrag/);
  assert.match(source, /selectedRelayCandidatePairState\(\)/);
  assert.match(source, /privacy_relay_renewal_failed/);
  assert.match(source, /scheduleTurnCredentialRenewal\(\)/);
  assert.match(source, /clearTimeout\(turnCredentialRenewalTimer\)/);
});

test('protected ICE signaling strips related addresses and rejects non-relay candidates', async () => {
  const source = await read('static/js/voip.js');
  const start = source.indexOf('async function sendSignal(type, data)');
  const end = source.indexOf('function startSignalPolling()', start);
  assert.ok(start >= 0 && end > start);
  const body = source.slice(start, end);
  assert.match(body, /sanitizeRelayCandidate\(data\.candidate\)/);
  assert.match(body, /sanitizeRelaySdp\(data\.sdp\)/);
  assert.match(body, /non-relay ICE candidate/);
  assert.match(source, /if \(token === "raddr" \|\| token === "rport"\)/);
});

test('protected media starts only after the selected candidate pair is relay-to-relay', async () => {
  const source = await read('static/js/voip.js');
  const start = source.indexOf('async function ensureRelayPathVerified(callId)');
  const end = source.indexOf('async function preparePeerConnection()', start);
  assert.ok(start >= 0 && end > start);
  const body = source.slice(start, end);
  assert.match(body, /selectedRelayCandidatePairState\(\)/);
  assert.match(body, /result === false/);
  assert.match(body, /finishCall\("media_recovery_exhausted"/);
});


test('both participants renew their own TURN lease and recipient renewal is signed, generation-bound and caller-offered', async () => {
  const source = await read('static/js/voip.js');
  const scheduleStart = source.indexOf('function scheduleTurnCredentialRenewal(');
  const scheduleEnd = source.indexOf('function waitForIceRestartConnection(', scheduleStart);
  assert.ok(scheduleStart >= 0 && scheduleEnd > scheduleStart);
  const schedule = source.slice(scheduleStart, scheduleEnd);
  assert.match(schedule, /\[\"caller\", \"callee\"\]/);
  assert.match(schedule, /renewCalleeTurnCredentialsAndRequestRestart/);
  assert.match(source, /async function renewCalleeTurnCredentialsAndRequestRestart\(\)/);
  assert.match(source, /sendSignal\(\"relay-renewal-request\", \{ generation:/);
  assert.match(source, /async function handleRelayRenewalRequest\(data\)/);
  assert.match(source, /renewTurnCredentialsAndRestart\(\{ peerRequested: true \}\)/);
  assert.match(source, /type === \"relay-renewal-request\"/);
  assert.match(source, /lastPeerRenewalGeneration/);
  const server = await read('voip.py');
  assert.match(server, /sender != str\(call\[\"callee_id\"\]\)/);
  assert.match(server, /generation.*expires_at.*route_operator_id/s);
  assert.match(server, /voip_relay_renewal:/);
});
