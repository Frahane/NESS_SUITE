"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

const source = fs.readFileSync(path.join(__dirname, "../static/js/ness-platform-bridge.js"), "utf8");

function baseWindow(userAgent = "Mozilla/5.0 (Linux; Android 10) AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36") {
  const events = [];
  const win = {
    navigator: {
      userAgent,
      platform: "Linux armv8l",
      maxTouchPoints: 5,
      serviceWorker: { register() {} },
      mediaDevices: { getUserMedia() {} }
    },
    isSecureContext: true,
    Notification: { permission: "default" },
    PushManager: function PushManager() {},
    AudioContext: function AudioContext() {},
    RTCPeerConnection: function RTCPeerConnection() {},
    matchMedia: () => ({ matches: true }),
    setTimeout,
    clearTimeout,
    CustomEvent: class CustomEvent { constructor(type, options) { this.type = type; this.detail = options.detail; } },
    dispatchEvent(event) { events.push(event); },
    __events: events
  };
  return win;
}

function loadBridge(win) {
  vm.runInNewContext(source, { window: win, Date, Promise, Number, String, Object, Set, RegExp, Error, Math });
  return win.NessPlatformBridge;
}

async function testWebRuntimeAndAndroidHintDoNotClaimNative() {
  const win = baseWindow();
  // Even a native-looking Capacitor flag is not a Platform Bridge handshake.
  win.Capacitor = { isNativePlatform: () => true, getPlatform: () => "android" };
  const bridge = loadBridge(win);
  const state = await bridge.initialize();
  assert.equal(state.runtime, "web");
  assert.equal(state.platform, "android");
  assert.equal(state.platformIsHint, true);
  assert.equal(state.capabilities.nativeShell, false);
  assert.equal(state.capabilities.nativeIncomingCallAlerts, false);
  assert.equal(state.web.foregroundWebAudio, true);
  assert.equal(state.web.webPushApi, true);
  assert.equal(state.capabilities.foregroundWebAudio, true);
  assert.equal(state.capabilities.webPushApi, true);
  assert.equal(state.web.standalone, true);
}

async function testInvalidNativeHandshakeFailsClosed() {
  const win = baseWindow();
  win.NessSuiteNativeBridge = {
    async getRuntimeInfo() {
      return {
        productId: "ness-suite",
        protocolVersion: 999,
        nativeShell: true,
        platform: "android",
        appId: "com.example.nesssuite",
        appVersion: "1.0.0",
        capabilities: { incomingCallAlerts: true }
      };
    },
    requestCallAlertPermissions() {},
    registerCallAlertTransport() {},
    startIncomingCallAlert() {},
    stopIncomingCallAlert() {},
    getCallAlertDiagnostics() {}
  };
  const state = await loadBridge(win).initialize();
  assert.equal(state.runtime, "web");
  assert.equal(state.nativeBridgeStatus, "rejected");
  assert.equal(state.capabilities.nativeIncomingCallAlerts, false);
}

async function testIncompleteNativeHostDoesNotAdvertiseAlerts() {
  const win = baseWindow();
  win.NessSuiteNativeBridge = {
    async getRuntimeInfo() {
      return {
        productId: "ness-suite",
        protocolVersion: 1,
        nativeShell: true,
        platform: "android",
        appId: "com.example.nesssuite",
        appVersion: "1.0.0",
        capabilities: { incomingCallAlerts: true, nativePushRegistration: true, callAlertDiagnostics: true }
      };
    }
  };
  const state = await loadBridge(win).initialize();
  assert.equal(state.runtime, "native");
  assert.equal(state.nativeBridgeStatus, "incomplete");
  assert.equal(state.capabilities.nativeShell, true);
  assert.equal(state.capabilities.nativeIncomingCallAlerts, false);
}

async function testCompleteNativeHostAndExplicitOperations() {
  const win = baseWindow();
  const calls = [];
  win.NessSuiteNativeBridge = {
    async getRuntimeInfo() {
      return {
        productId: "ness-suite",
        protocolVersion: 1,
        nativeShell: true,
        platform: "android",
        appId: "com.example.nesssuite",
        appVersion: "1.0.0+build7",
        capabilities: { incomingCallAlerts: true, nativePushRegistration: true, callAlertDiagnostics: true }
      };
    },
    async requestCallAlertPermissions(payload) { calls.push(["permission", payload]); return { success: true }; },
    async registerCallAlertTransport(payload) { calls.push(["register", payload]); return { success: true }; },
    async startIncomingCallAlert(payload) { calls.push(["start", payload]); return { success: true }; },
    async stopIncomingCallAlert(payload) { calls.push(["stop", payload]); return { success: true }; },
    async getCallAlertDiagnostics(payload) {
      calls.push(["diagnostics", payload]);
      return {
        success: true,
        diagnostics: {
          notificationPermission: "granted",
          notificationChannelImportance: "high",
          ringerMode: "normal",
          pushRegistration: "registered",
          keystoreSecurityLevel: "hardware",
          playerActive: true,
          hardwareBackedKey: true,
          fcmToken: "must-never-reach-page-code",
          privateKey: "must-never-reach-page-code"
        }
      };
    }
  };
  const bridge = loadBridge(win);
  const state = await bridge.initialize();
  assert.equal(state.runtime, "native");
  assert.equal(state.nativeBridgeStatus, "ready");
  assert.equal(state.capabilities.nativeIncomingCallAlerts, true);
  assert.equal(state.capabilities.nativePushRegistration, true);
  assert.equal(calls.length, 0, "boot must not prompt, register or start native alerts");

  const permission = await bridge.requestCallAlertPermissions();
  assert.equal(permission.success, true);
  assert.equal(calls[0][0], "permission");

  const now = Date.now();
  const start = await bridge.startIncomingCallAlert({
    callId: "abcdefghijklmnopqrstuvwx01234567",
    eventId: "evt_abcdefghijklmnopqrstu",
    expiresAt: now + 45000,
    opaqueAlertToken: "short_lived_opaque_alert_capability"
  });
  assert.equal(start.success, true);
  assert.equal(calls[1][0], "start");
  assert.deepEqual(Object.keys(calls[1][1]).sort(), ["callId", "eventId", "expiresAt", "opaqueAlertToken"].sort());

  const invalid = await bridge.startIncomingCallAlert({
    callId: "bad",
    eventId: "bad",
    expiresAt: now + 45000,
    opaqueAlertToken: "not-valid"
  });
  assert.equal(invalid.success, false);
  assert.equal(invalid.reason, "invalid_alert_contract");
  assert.equal(calls.length, 2, "invalid input must never reach native code");

  const stop = await bridge.stopIncomingCallAlert({
    callId: "abcdefghijklmnopqrstuvwx01234567",
    eventId: "evt_abcdefghijklmnopqrstu",
    reason: "cancelled"
  });
  assert.equal(stop.success, true);
  assert.equal(calls[2][0], "stop");

  const diagnostics = await bridge.getCallAlertDiagnostics();
  assert.equal(diagnostics.success, true);
  assert.equal(diagnostics.diagnostics.playerActive, true);
  assert.equal(diagnostics.diagnostics.keystoreSecurityLevel, "hardware");
  assert.equal("fcmToken" in diagnostics.diagnostics, false);
  assert.equal("privateKey" in diagnostics.diagnostics, false);
  assert.equal(calls[3][0], "diagnostics");
}

async function testNoNativePermissionPromptOnInitialization() {
  const win = baseWindow();
  let requests = 0;
  win.Notification = { permission: "default", requestPermission() { requests += 1; return Promise.resolve("granted"); } };
  const bridge = loadBridge(win);
  await bridge.initialize();
  assert.equal(requests, 0);
}

(async () => {
  await testWebRuntimeAndAndroidHintDoNotClaimNative();
  await testInvalidNativeHandshakeFailsClosed();
  await testIncompleteNativeHostDoesNotAdvertiseAlerts();
  await testCompleteNativeHostAndExplicitOperations();
  await testNoNativePermissionPromptOnInitialization();
  process.stdout.write("NESS Platform Bridge v1 runtime tests: 5 passed\n");
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
