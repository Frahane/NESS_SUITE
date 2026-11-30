import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import path from 'node:path';
import { webcrypto } from 'node:crypto';
import { TextDecoder } from 'node:util';

const source = fs.readFileSync(
  path.join(path.dirname(new URL(import.meta.url).pathname), '..', 'static', 'js', 'ness-native-host-adapter.js'),
  'utf8'
);

function makeContext(windowObject) {
  const context = vm.createContext({
    window: windowObject,
    console,
    TextDecoder
  });
  vm.runInContext(source, context, { timeout: 1000 });
  return context;
}

function baseWindow(extra = {}) {
  return {
    navigator: { userAgent: 'Mozilla/5.0 (Linux; Android 10)' },
    crypto: webcrypto,
    TextDecoder,
    atob: (value) => Buffer.from(value, 'base64').toString('binary'),
    setTimeout,
    clearTimeout,
    ...extra
  };
}

function runtimeInfo(platform = 'android') {
  return {
    productId: 'ness-suite',
    protocolVersion: 1,
    nativeShell: true,
    platform,
    appId: platform === 'android' ? 'com.privateness.nesssuite.dev' : 'network.privateness.nesssuite.dev',
    appVersion: '0.2.0',
    capabilities: {
      incomingCallAlerts: false,
      nativePushRegistration: false,
      callAlertDiagnostics: false
    }
  };
}

test('browser and Android User-Agent alone never create a native host', () => {
  const win = baseWindow();
  makeContext(win);
  assert.equal(win.NessSuiteNativeBridge, undefined);
  assert.equal(win.NessNativeShellContext, undefined);
});

test('Android transport correlates protocol requests and keeps alerts explicitly unavailable', async () => {
  const native = {
    postMessage(raw) {
      const request = JSON.parse(raw);
      const result = request.method === 'getRuntimeInfo'
        ? runtimeInfo('android')
        : { success: false, reason: 'native_call_alerts_not_implemented' };
      queueMicrotask(() => native.onmessage({ data: JSON.stringify({
        protocolVersion: 1,
        requestId: request.requestId,
        success: true,
        result
      }) }));
    }
  };
  const win = baseWindow({ NessSuiteNativeHost: native });
  const context = makeContext(win);
  assert.equal(win.NessNativeShellContext, true);
  assert.equal(Object.getOwnPropertyDescriptor(win, 'NessNativeShellContext').writable, false);
  assert.equal(Object.isFrozen(win.NessSuiteNativeBridge), true);
  assert.equal(win.NessSuiteNativeBridge.platform, 'android');

  const info = await win.NessSuiteNativeBridge.getRuntimeInfo();
  assert.equal(info.platform, 'android');
  assert.equal(info.capabilities.incomingCallAlerts, false);

  const startPromise = vm.runInContext(
    `window.NessSuiteNativeBridge.startIncomingCallAlert({
      callId: 'abcdefghijklmnopqrstuvwx01234567',
      eventId: 'evt_abcdefghijklmnopqrstu',
      expiresAt: Date.now() + 30000,
      opaqueAlertToken: 'opaque_alert_token_value_12345'
    })`,
    context
  );
  const unavailable = await startPromise;
  assert.deepEqual({ ...unavailable }, { success: false, reason: 'native_call_alerts_not_implemented' });
});

test('iOS transport decodes a UTF-8-safe base64 reply and resolves the pending request', async () => {
  const handler = {
    postMessage(raw) {
      const request = JSON.parse(raw);
      const response = {
        protocolVersion: 1,
        requestId: request.requestId,
        success: true,
        result: runtimeInfo('ios')
      };
      const encoded = Buffer.from(JSON.stringify(response), 'utf8').toString('base64');
      queueMicrotask(() => win.__NESS_NATIVE_RESPONSE_B64(encoded));
    }
  };
  const win = baseWindow({ webkit: { messageHandlers: { nessSuiteNativeHost: handler } } });
  makeContext(win);
  assert.equal(win.NessNativeShellContext, true);
  assert.equal(win.NessSuiteNativeBridge.platform, 'ios');
  const info = await win.NessSuiteNativeBridge.getRuntimeInfo();
  assert.equal(info.platform, 'ios');
});

test('ambiguous dual native transports fail closed but retain the identity guard', () => {
  const win = baseWindow({
    NessSuiteNativeHost: { postMessage() {} },
    webkit: { messageHandlers: { nessSuiteNativeHost: { postMessage() {} } } }
  });
  makeContext(win);
  assert.equal(win.NessNativeShellContext, true);
  assert.equal(win.NessSuiteNativeBridge, undefined);
});

test('adapter rejects malformed payloads before crossing the native boundary', async () => {
  let requests = 0;
  const native = { postMessage() { requests += 1; } };
  const win = baseWindow({ NessSuiteNativeHost: native });
  const context = makeContext(win);
  const promise = vm.runInContext(
    'window.NessSuiteNativeBridge.startIncomingCallAlert({callId:"bad",eventId:"bad",expiresAt:Date.now()+30000,opaqueAlertToken:"bad"})',
    context
  );
  await assert.rejects(promise, /invalid_native_payload/);
  assert.equal(requests, 0);
});

test('adapter times out unanswered host requests and releases the pending slot', async () => {
  let nextId = 0;
  const timers = new Map();
  const win = baseWindow({
    NessSuiteNativeHost: { postMessage() {} },
    setTimeout(callback) { const id = ++nextId; timers.set(id, callback); return id; },
    clearTimeout(id) { timers.delete(id); }
  });
  const context = makeContext(win);
  const promise = win.NessSuiteNativeBridge.getRuntimeInfo();
  assert.equal(timers.size, 1);
  const [[timerId, timerCallback]] = [...timers.entries()];
  timers.delete(timerId);
  timerCallback();
  await assert.rejects(promise, /native_host_timeout/);
  assert.equal(timers.size, 0);
  assert.ok(context);
});

test('native identity methods return only constrained identity material and accept a bounded pairing proof', async () => {
  const methods = [];
  const native = {
    postMessage(raw) {
      const request = JSON.parse(raw);
      methods.push(request.method);
      let result;
      if (request.method === 'getDeviceIdentity' || request.method === 'createDeviceIdentity') {
        result = {
          success: true,
          device_id: `nd_${'D'.repeat(27)}`,
          platform: 'android',
          app_id: 'com.privateness.nesssuite.dev.debug',
          app_version: '0.2.0-debug',
          public_jwk: { kty: 'EC', crv: 'P-256', x: 'A'.repeat(43), y: 'B'.repeat(43) },
          key_fingerprint: 'ABCD EFGH',
          key_storage_claim: 'android_keystore_hardware',
          hardware_attestation: false
        };
      } else if (request.method === 'signPairingChallenge') {
        result = { success: true, device_id: request.payload.deviceId, device_signature: 'S'.repeat(86) };
      } else {
        result = { success: false, reason: 'unexpected_method' };
      }
      queueMicrotask(() => native.onmessage({ data: JSON.stringify({
        protocolVersion: 1,
        requestId: request.requestId,
        success: true,
        result
      }) }));
    }
  };
  const win = baseWindow({ NessSuiteNativeHost: native });
  const context = makeContext(win);
  const bridge = win.NessSuiteNativeBridge;
  const existing = await bridge.getDeviceIdentity();
  const created = await bridge.createDeviceIdentity();
  assert.equal(existing.device_id, created.device_id);
  assert.equal(existing.hardware_attestation, false);
  const proof = await vm.runInContext(`window.NessSuiteNativeBridge.signPairingChallenge({
    walletId: 'nv_${'W'.repeat(27)}',
    deviceId: 'nd_${'D'.repeat(27)}',
    challengeId: '${'C'.repeat(32)}',
    challenge: '${'A'.repeat(43)}',
    expiresAt: Math.floor(Date.now() / 1000) + 60
  })`, context);
  assert.equal(proof.device_signature.length, 86);
  assert.deepEqual(methods, ['getDeviceIdentity', 'createDeviceIdentity', 'signPairingChallenge']);
  assert.equal('signArbitraryMessage' in bridge, false);
});

test('native host adapter rejects pairing proofs with mismatched IDs and expired challenges', async () => {
  let requests = 0;
  const win = baseWindow({ NessSuiteNativeHost: { postMessage() { requests += 1; } } });
  const context = makeContext(win);
  const badDevice = vm.runInContext(`window.NessSuiteNativeBridge.signPairingChallenge({
    walletId: 'nv_${'W'.repeat(27)}', deviceId: 'not-a-device-id', challengeId: '${'C'.repeat(32)}',
    challenge: '${'A'.repeat(43)}', expiresAt: Math.floor(Date.now()/1000)+60
  })`, context);
  await assert.rejects(badDevice, /invalid_native_payload/);
  const expired = vm.runInContext(`window.NessSuiteNativeBridge.signPairingChallenge({
    walletId: 'nv_${'W'.repeat(27)}', deviceId: 'nd_${'D'.repeat(27)}', challengeId: '${'C'.repeat(32)}',
    challenge: '${'A'.repeat(43)}', expiresAt: Math.floor(Date.now()/1000)-1
  })`, context);
  await assert.rejects(expired, /invalid_native_payload/);
  assert.equal(requests, 0);
});

test('native host adapter validates lifecycle call IDs and teardown vocabulary before posting', async () => {
  const methods = [];
  const native = {
    postMessage(raw) {
      const request = JSON.parse(raw);
      methods.push(request.method);
      queueMicrotask(() => native.onmessage({ data: JSON.stringify({
        protocolVersion: 1,
        requestId: request.requestId,
        success: true,
        result: { success: true, state: request.method === 'stopCallMediaSession' ? 'stopped' : 'active' }
      }) }));
    }
  };
  const win = baseWindow({ NessSuiteNativeHost: native });
  const context = makeContext(win);
  const bridge = win.NessSuiteNativeBridge;

  await assert.rejects(
    vm.runInContext('window.NessSuiteNativeBridge.prepareCallMediaSession({callId:"invalid"})', context),
    /invalid_native_payload/
  );
  await assert.rejects(
    vm.runInContext('window.NessSuiteNativeBridge.stopCallMediaSession({callId:"abcdefghijklmnopqrstuvwx01234567",reason:"arbitrary_native_command"})', context),
    /invalid_native_payload/
  );
  const started = await vm.runInContext(
    'window.NessSuiteNativeBridge.startCallMediaSession({callId:"abcdefghijklmnopqrstuvwx01234567"})', context
  );
  assert.equal(started.state, 'active');
  assert.deepEqual(methods, ['startCallMediaSession']);
  assert.equal(typeof bridge.getCallMediaDiagnostics, 'function');
});

test('native Suite notification preference bridge accepts only the exact service allowlist', async () => {
  const requests = [];
  const native = {
    postMessage(raw) {
      const request = JSON.parse(raw);
      requests.push(request);
      queueMicrotask(() => native.onmessage({ data: JSON.stringify({
        protocolVersion: 1,
        requestId: request.requestId,
        success: true,
        result: request.method === 'getNativeSuiteNotificationPreferences'
          ? { platform: 'android', supported: true, paired: true, consented: false, services: [], state: 'disabled' }
          : { saved: true, consented: true, services: request.payload.services, registered: false, state: 'pending_registration' }
      }) }));
    }
  };
  const win = baseWindow({ NessSuiteNativeHost: native });
  const context = makeContext(win);
  const status = await win.NessSuiteNativeBridge.getNativeSuiteNotificationPreferences();
  assert.equal(status.platform, 'android');
  const saved = await vm.runInContext('window.NessSuiteNativeBridge.setNativeSuiteNotificationPreferences({ services: ["burn", "tempmail"] })', context);
  assert.deepEqual(JSON.parse(JSON.stringify(saved)), {
    saved: true, consented: true, services: ['burn', 'tempmail'], registered: false, state: 'pending_registration'
  });
  assert.deepEqual(requests.map((request) => request.method), [
    'getNativeSuiteNotificationPreferences', 'setNativeSuiteNotificationPreferences'
  ]);
  assert.deepEqual(requests[1].payload, { services: ['burn', 'tempmail'] });
  await assert.rejects(
    vm.runInContext('window.NessSuiteNativeBridge.setNativeSuiteNotificationPreferences({services:["burn","burn"]})', context),
    /invalid_native_payload/
  );
  await assert.rejects(
    vm.runInContext('window.NessSuiteNativeBridge.setNativeSuiteNotificationPreferences({services:["calendar"]})', context),
    /invalid_native_payload/
  );
  assert.equal(requests.length, 2);
});
