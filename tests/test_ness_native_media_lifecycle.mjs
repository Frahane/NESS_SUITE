import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const bridgeSource = fs.readFileSync(path.join(root, 'static/js/ness-platform-bridge.js'), 'utf8');
const validCallId = 'call_abcdefghijklmnopqrstu123456';

function makeWindow(nativeBridge = null) {
  const win = {
    navigator: {
      userAgent: 'Mozilla/5.0 (Linux; Android 10)',
      platform: 'Linux armv8l',
      maxTouchPoints: 5,
      mediaDevices: { getUserMedia() {} },
      serviceWorker: { register() {} }
    },
    isSecureContext: true,
    Notification: { permission: 'default' },
    PushManager: function PushManager() {},
    AudioContext: function AudioContext() {},
    RTCPeerConnection: function RTCPeerConnection() {},
    setTimeout,
    clearTimeout,
    matchMedia: () => ({ matches: true })
  };
  if (nativeBridge) win.NessSuiteNativeBridge = nativeBridge;
  vm.runInNewContext(bridgeSource, {
    window: win, Date, Promise, Number, String, Object, Set, RegExp, Error, Math
  });
  return win;
}

function completeNativeBridge(overrides = {}) {
  const calls = [];
  const bridge = {
    async getRuntimeInfo() {
      return {
        productId: 'ness-suite', protocolVersion: 1, nativeShell: true,
        platform: 'android', appId: 'com.privateness.nesssuite', appVersion: '1.0.0',
        capabilities: {
          incomingCallAlerts: true,
          nativePushRegistration: true,
          callAlertDiagnostics: true,
          nativeCallMediaLifecycle: true
        }
      };
    },
    async requestCallAlertPermissions() { return { success: true }; },
    async registerCallAlertTransport() { return { success: true }; },
    async startIncomingCallAlert() { return { success: true }; },
    async stopIncomingCallAlert() { return { success: true }; },
    async getCallAlertDiagnostics() { return { success: true, diagnostics: {} }; },
    async prepareCallMediaSession(payload) { calls.push(['prepare', payload]); return { success: true, state: 'prepared' }; },
    async startCallMediaSession(payload) { calls.push(['start', payload]); return { success: true, state: 'active' }; },
    async renewCallMediaSession(payload) { calls.push(['renew', payload]); return { success: true, state: 'active' }; },
    async stopCallMediaSession(payload) { calls.push(['stop', payload]); return { success: true, state: 'stopped' }; },
    async getCallMediaDiagnostics() {
      calls.push(['media-diagnostics', {}]);
      return { success: true, diagnostics: {
        state: 'active', route: 'speaker', interruption: false,
        fcmToken: 'secret-token-must-not-cross', privateKey: 'secret-key-must-not-cross',
        deviceName: 'Private Device Name'
      } };
    },
    __calls: calls,
    ...overrides
  };
  return bridge;
}

test('browser/PWA never advertises native media lifecycle, even with Android User-Agent', async () => {
  const bridge = makeWindow().NessPlatformBridge;
  const state = await bridge.initialize();
  assert.equal(state.runtime, 'web');
  assert.equal(state.platform, 'android');
  assert.equal(state.capabilities.nativeCallMediaLifecycle, false);
  assert.equal((await bridge.startCallMediaSession({ callId: validCallId })).supported, false);
});

test('native media capability requires a complete ready handshake and every lifecycle method', async () => {
  const native = completeNativeBridge();
  delete native.getCallMediaDiagnostics;
  const bridge = makeWindow(native).NessPlatformBridge;
  const state = await bridge.initialize();
  assert.equal(state.nativeBridgeStatus, 'ready');
  assert.equal(state.capabilities.nativeCallMediaLifecycle, false);
  assert.equal((await bridge.prepareCallMediaSession({ callId: validCallId })).supported, false);
});

test('native media lifecycle operations are explicit, call-bound and ordered by caller', async () => {
  const native = completeNativeBridge();
  const bridge = makeWindow(native).NessPlatformBridge;
  const state = await bridge.initialize();
  assert.equal(state.capabilities.nativeCallMediaLifecycle, true);
  assert.equal(native.__calls.length, 0, 'initialization must not start a media session');

  const prepared = await bridge.prepareCallMediaSession({ callId: validCallId });
  const started = await bridge.startCallMediaSession({ callId: validCallId });
  const renewed = await bridge.renewCallMediaSession({ callId: validCallId });
  const stopped = await bridge.stopCallMediaSession({ callId: validCallId, reason: 'ended' });
  assert.deepEqual([prepared.success, started.success, renewed.success, stopped.success], [true, true, true, true]);
  assert.deepEqual(native.__calls.map(call => call[0]), ['prepare', 'start', 'renew', 'stop']);
  assert.equal(native.__calls[3][1].reason, 'ended');
});

test('malformed media call IDs and teardown reasons are rejected before native invocation', async () => {
  const native = completeNativeBridge();
  const bridge = makeWindow(native).NessPlatformBridge;
  await bridge.initialize();
  assert.equal((await bridge.prepareCallMediaSession({ callId: '../bad' })).success, false);
  assert.equal((await bridge.startCallMediaSession({ callId: 'short' })).reason, 'invalid_media_call_id');
  assert.equal((await bridge.stopCallMediaSession({ callId: validCallId, reason: 'accept_and_charge' })).reason, 'invalid_media_stop_contract');
  assert.equal(native.__calls.length, 0);
});

test('media diagnostics are reduced to bounded enums and never expose native secrets or hardware names', async () => {
  const native = completeNativeBridge();
  const bridge = makeWindow(native).NessPlatformBridge;
  await bridge.initialize();
  const result = await bridge.getCallMediaDiagnostics();
  assert.deepEqual({ ...result.diagnostics }, { state: 'active', route: 'speaker', interruption: false });
  assert.equal('fcmToken' in result.diagnostics, false);
  assert.equal('privateKey' in result.diagnostics, false);
  assert.equal('deviceName' in result.diagnostics, false);
});

test('unknown native diagnostic states and routes degrade to unknown', async () => {
  const native = completeNativeBridge({
    async getCallMediaDiagnostics() {
      return { success: true, diagnostics: { state: 'secret_internal_state', route: 'BT-device-xyz', interruption: true } };
    }
  });
  const bridge = makeWindow(native).NessPlatformBridge;
  await bridge.initialize();
  const result = await bridge.getCallMediaDiagnostics();
  assert.equal(result.diagnostics.state, 'unknown');
  assert.equal(result.diagnostics.route, 'unknown');
  assert.equal(result.diagnostics.interruption, true);
});
