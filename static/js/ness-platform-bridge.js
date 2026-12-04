/* NESS SUITE Platform Bridge — versioned capability boundary.
 *
 * The browser path is always available as a truthful baseline. A native host is
 * accepted only after a protocol handshake; user-agent strings and the mere
 * presence of Capacitor are never treated as proof of native alert capability.
 * This module does not request permissions or start alerts during boot.
 */
(function (global) {
  "use strict";

  const PROTOCOL_VERSION = 1;
  const PRODUCT_ID = "ness-suite";
  const NATIVE_BRIDGE_NAME = "NessSuiteNativeBridge";
  const NATIVE_PLATFORMS = new Set(["android", "ios"]);
  const STOP_REASONS = new Set([
    "answered", "rejected", "cancelled", "expired", "ended",
    "revoked", "user_dismissed", "superseded", "unknown"
  ]);
  const CALL_ID_RE = /^[A-Za-z0-9_-]{20,80}$/;
  const EVENT_ID_RE = /^[A-Za-z0-9_-]{16,96}$/;
  const TOKEN_RE = /^[A-Za-z0-9._~-]{16,2048}$/;
  const HANDSHAKE_TIMEOUT_MS = 900;
  const NATIVE_OPERATION_TIMEOUT_MS = 8000;
  const DIAGNOSTIC_ENUMS = Object.freeze({
    notificationPermission: new Set(["granted", "denied", "prompt", "not_applicable", "unknown"]),
    notificationChannelImportance: new Set(["none", "min", "low", "default", "high", "unknown"]),
    ringerMode: new Set(["normal", "silent", "vibrate", "unknown"]),
    pushRegistration: new Set(["registered", "unregistered", "pending", "error", "unknown"]),
    keystoreSecurityLevel: new Set(["software", "hardware", "strongbox", "secure_enclave", "unknown"])
  });

  let initializePromise = null;
  let nativeAdapter = null;
  let snapshot = null;

  function isObject(value) {
    return value !== null && typeof value === "object" && !Array.isArray(value);
  }

  function boundedString(value, maxLength) {
    return typeof value === "string" && value.length > 0 && value.length <= maxLength;
  }

  function withTimeout(promise, timeoutMs) {
    let timer;
    return Promise.race([
      Promise.resolve(promise),
      new Promise((_, reject) => {
        timer = global.setTimeout(() => reject(new Error("Native bridge handshake timed out.")), timeoutMs);
      })
    ]).finally(() => global.clearTimeout(timer));
  }

  function detectPlatformHint() {
    const nav = global.navigator || {};
    const ua = String(nav.userAgent || "");
    const platform = String(nav.userAgentData && nav.userAgentData.platform || nav.platform || "");
    const touchPoints = Number(nav.maxTouchPoints || 0);
    if (/Android/i.test(ua)) return "android";
    if (/iPhone|iPad|iPod/i.test(ua) || (/Mac/i.test(platform) && touchPoints > 1)) return "ios";
    if (/Win/i.test(platform) || /Windows/i.test(ua)) return "windows";
    if (/Mac/i.test(platform) || /Macintosh/i.test(ua)) return "macos";
    if (/Linux/i.test(platform) || /Linux/i.test(ua)) return "linux";
    return "unknown";
  }

  function detectWebCapabilities() {
    const nav = global.navigator || {};
    const hasNotifications = typeof global.Notification !== "undefined";
    const secure = global.isSecureContext === true;
    const serviceWorker = !!(nav.serviceWorker && typeof nav.serviceWorker.register === "function");
    const pushManager = typeof global.PushManager !== "undefined";
    const audioContext = typeof global.AudioContext === "function" || typeof global.webkitAudioContext === "function";
    return {
      secureContext: secure,
      foregroundWebAudio: secure && audioContext,
      serviceWorker,
      notifications: hasNotifications,
      notificationPermission: hasNotifications ? String(global.Notification.permission || "default") : "unsupported",
      webPushApi: secure && serviceWorker && pushManager && hasNotifications,
      webRTC: !!(global.RTCPeerConnection || global.webkitRTCPeerConnection),
      mediaDevices: !!(nav.mediaDevices && typeof nav.mediaDevices.getUserMedia === "function"),
      standalone: !!(
        (global.matchMedia && global.matchMedia("(display-mode: standalone)").matches) ||
        nav.standalone === true
      )
    };
  }

  function initialSnapshot() {
    const web = detectWebCapabilities();
    return freezeSnapshot({
      protocolVersion: PROTOCOL_VERSION,
      productId: PRODUCT_ID,
      runtime: "web",
      platform: detectPlatformHint(),
      platformIsHint: true,
      nativeBridgeStatus: "unavailable",
      appVersion: null,
      appId: null,
      capabilities: {
        foregroundWebAudio: web.foregroundWebAudio,
        webPushApi: web.webPushApi,
        webRTC: web.webRTC,
        mediaDevices: web.mediaDevices,
        nativeShell: false,
        nativeIncomingCallAlerts: false,
        nativePushRegistration: false,
        nativeCallAlertDiagnostics: false,
        nativeCallMediaLifecycle: false,
        nativeWebRTCMedia: false
      },
      web
    });
  }

  function freezeSnapshot(value) {
    Object.freeze(value.capabilities);
    Object.freeze(value.web);
    return Object.freeze(value);
  }

  function nativeHandshakeIsValid(info) {
    if (!isObject(info)) return false;
    if (info.productId !== PRODUCT_ID || info.protocolVersion !== PROTOCOL_VERSION || info.nativeShell !== true) return false;
    if (!NATIVE_PLATFORMS.has(String(info.platform || ""))) return false;
    if (!boundedString(info.appId, 160) || !/^[A-Za-z0-9][A-Za-z0-9._-]{2,159}$/.test(info.appId)) return false;
    if (!boundedString(info.appVersion, 48) || !/^[0-9][A-Za-z0-9.+_-]{0,47}$/.test(info.appVersion)) return false;
    return isObject(info.capabilities);
  }

  function requiredAlertMethods(adapter) {
    return [
      "requestCallAlertPermissions",
      "registerCallAlertTransport",
      "startIncomingCallAlert",
      "stopIncomingCallAlert",
      "getCallAlertDiagnostics"
    ].every((name) => typeof adapter[name] === "function");
  }

  function makeNativeSnapshot(info, status) {
    const web = detectWebCapabilities();
    const nativeAlerts = status === "ready" && info.capabilities.incomingCallAlerts === true;
    const nativePush = nativeAlerts && info.capabilities.nativePushRegistration === true;
    const nativeDiagnostics = nativeAlerts && info.capabilities.callAlertDiagnostics === true;
    return freezeSnapshot({
      protocolVersion: PROTOCOL_VERSION,
      productId: PRODUCT_ID,
      runtime: "native",
      platform: info.platform,
      platformIsHint: false,
      nativeBridgeStatus: status,
      appVersion: info.appVersion,
      appId: info.appId,
      capabilities: {
        foregroundWebAudio: web.foregroundWebAudio,
        webPushApi: web.webPushApi,
        webRTC: web.webRTC,
        mediaDevices: web.mediaDevices,
        nativeShell: true,
        nativeIncomingCallAlerts: nativeAlerts,
        nativePushRegistration: nativePush,
        nativeCallAlertDiagnostics: nativeDiagnostics,
        nativeCallMediaLifecycle: status === "ready" &&
          info.capabilities.nativeCallMediaLifecycle === true &&
          ["prepareCallMediaSession", "startCallMediaSession", "renewCallMediaSession",
            "stopCallMediaSession", "getCallMediaDiagnostics"].every((name) =>
              typeof global[NATIVE_BRIDGE_NAME][name] === "function"),
        // SDK presence is not a running native PeerConnection. Keep this false
        // until a call-bound signaling/media adapter has passed device tests.
        nativeWebRTCMedia: false
      },
      web
    });
  }

  async function initialize() {
    if (snapshot) return snapshot;
    if (initializePromise) return initializePromise;
    initializePromise = (async () => {
      const webSnapshot = initialSnapshot();
      const adapter = global[NATIVE_BRIDGE_NAME];
      if (!isObject(adapter) || typeof adapter.getRuntimeInfo !== "function") {
        snapshot = webSnapshot;
        return snapshot;
      }
      let info;
      try {
        info = await withTimeout(adapter.getRuntimeInfo.call(adapter), HANDSHAKE_TIMEOUT_MS);
      } catch (_) {
        snapshot = webSnapshot;
        return snapshot;
      }
      if (!nativeHandshakeIsValid(info)) {
        snapshot = freezeSnapshot(Object.assign({}, webSnapshot, { nativeBridgeStatus: "rejected" }));
        return snapshot;
      }
      const methodsPresent = requiredAlertMethods(adapter);
      const capabilityClaim = info.capabilities.incomingCallAlerts === true;
      const status = methodsPresent && capabilityClaim ? "ready" : "incomplete";
      nativeAdapter = adapter;
      snapshot = makeNativeSnapshot(info, status);
      return snapshot;
    })().catch(() => {
      snapshot = initialSnapshot();
      return snapshot;
    });
    return initializePromise;
  }

  async function refresh() {
    initializePromise = null;
    snapshot = null;
    nativeAdapter = null;
    return initialize();
  }

  function getSnapshot() {
    return snapshot || initialSnapshot();
  }

  async function invokeNative(method, payload) {
    const state = await initialize();
    if (!nativeAdapter || state.nativeBridgeStatus !== "ready" ||
        !state.capabilities.nativeIncomingCallAlerts || typeof nativeAdapter[method] !== "function") {
      return { supported: false, reason: "native_alerts_unavailable" };
    }
    let result;
    try {
      result = await withTimeout(
        nativeAdapter[method].call(nativeAdapter, payload || {}),
        NATIVE_OPERATION_TIMEOUT_MS
      );
    } catch (_) {
      return { supported: true, success: false, reason: "native_operation_failed" };
    }
    if (!isObject(result) || result.success !== true) {
      return { supported: true, success: false, reason: "native_operation_not_confirmed" };
    }
    // Never return arbitrary native payloads to page JavaScript. In particular,
    // never leak FCM/APNs tokens, keystore metadata blobs or opaque credentials.
    return { supported: true, success: true };
  }

  async function requestCallAlertPermissions() {
    // Call only from an explicit user gesture; initialize() never prompts.
    return invokeNative("requestCallAlertPermissions", {});
  }

  async function registerCallAlertTransport() {
    const state = await initialize();
    if (!state.capabilities.nativePushRegistration) {
      return { supported: false, reason: "native_push_registration_unavailable" };
    }
    return invokeNative("registerCallAlertTransport", {});
  }


  async function openBackgroundCallSettings() {
    return invokeNative("openBackgroundCallSettings", {});
  }

  async function openCallNotificationSettings() {
    return invokeNative("openCallNotificationSettings", {});
  }

  async function startIncomingCallAlert(input) {
    const data = input || {};
    const now = Date.now();
    const expiresAt = Number(data.expiresAt);
    if (!CALL_ID_RE.test(String(data.callId || "")) || !EVENT_ID_RE.test(String(data.eventId || "")) ||
        !Number.isFinite(expiresAt) || expiresAt <= now || expiresAt > now + 90000 ||
        !TOKEN_RE.test(String(data.opaqueAlertToken || ""))) {
      return { supported: false, success: false, reason: "invalid_alert_contract" };
    }
    return invokeNative("startIncomingCallAlert", {
      callId: data.callId,
      eventId: data.eventId,
      expiresAt,
      opaqueAlertToken: data.opaqueAlertToken
    });
  }

  async function stopIncomingCallAlert(input) {
    const data = input || {};
    const reason = String(data.reason || "unknown");
    if (!CALL_ID_RE.test(String(data.callId || "")) || !STOP_REASONS.has(reason)) {
      return { supported: false, success: false, reason: "invalid_stop_contract" };
    }
    // Stops are idempotent by contract; the native host must also enforce this.
    return invokeNative("stopIncomingCallAlert", {
      callId: data.callId,
      eventId: EVENT_ID_RE.test(String(data.eventId || "")) ? data.eventId : null,
      reason
    });
  }

  async function getCallAlertDiagnostics() {
    const state = await initialize();
    if (!nativeAdapter || state.nativeBridgeStatus !== "ready" ||
        !state.capabilities.nativeCallAlertDiagnostics) {
      return { supported: false, reason: "native_diagnostics_unavailable" };
    }
    let raw;
    try {
      raw = await withTimeout(
        nativeAdapter.getCallAlertDiagnostics.call(nativeAdapter, {}),
        NATIVE_OPERATION_TIMEOUT_MS
      );
    } catch (_) {
      return { supported: true, success: false, reason: "native_diagnostics_failed" };
    }
    if (!isObject(raw) || raw.success !== true) {
      return { supported: true, success: false, reason: "native_diagnostics_not_confirmed" };
    }
    // Android protocol v1 returns diagnostics as top-level fields. Accept the
    // older nested shape too, but normalize both through the same safe contract.
    const input = isObject(raw.diagnostics) ? raw.diagnostics : raw;
    const enumOrUnknown = (key) => DIAGNOSTIC_ENUMS[key].has(input[key]) ? input[key] : "unknown";
    const permission = typeof input.notificationPermission === "boolean"
      ? (input.notificationPermission ? "granted" : "denied") : enumOrUnknown("notificationPermission");
    const rawRinger = input.ringerMode;
    const ringer = typeof rawRinger === "number"
      ? (rawRinger === 2 ? "normal" : rawRinger === 1 ? "vibrate" : rawRinger === 0 ? "silent" : "unknown")
      : enumOrUnknown("ringerMode");
    const pushRegistration = DIAGNOSTIC_ENUMS.pushRegistration.has(input.pushRegistrationState)
      ? input.pushRegistrationState : enumOrUnknown("pushRegistration");
    return {
      supported: true,
      success: true,
      diagnostics: {
        notificationPermission: permission,
        notificationChannelImportance: enumOrUnknown("notificationChannelImportance"),
        notificationChannelSoundEnabled: typeof input.notificationChannelSoundEnabled === "boolean" ? input.notificationChannelSoundEnabled : null,
        notificationChannelVibrationEnabled: typeof input.notificationChannelVibrationEnabled === "boolean" ? input.notificationChannelVibrationEnabled : null,
        ringerMode: ringer,
        pushRegistration: pushRegistration,
        keystoreSecurityLevel: enumOrUnknown("keystoreSecurityLevel"),
        playerActive: typeof input.playerActive === "boolean" ? input.playerActive :
          typeof input.ringtonePlayerActive === "boolean" ? input.ringtonePlayerActive : null,
        hardwareBackedKey: typeof input.hardwareBackedKey === "boolean" ? input.hardwareBackedKey : null,
        firebaseConfigured: typeof input.firebaseConfigured === "boolean" ? input.firebaseConfigured : null,
        paired: typeof input.paired === "boolean" ? input.paired : null,
        batteryOptimizationExempt: typeof input.batteryOptimizationExempt === "boolean" ? input.batteryOptimizationExempt : null,
        powerSaveMode: typeof input.powerSaveMode === "boolean" ? input.powerSaveMode : null,
        deviceIdleMode: typeof input.deviceIdleMode === "boolean" ? input.deviceIdleMode : null,
        fullScreenIntentAllowed: typeof input.fullScreenIntentAllowed === "boolean" ? input.fullScreenIntentAllowed : null
      }
    };
  }


  async function invokeMediaNative(method, payload) {
    const state = await initialize();
    if (!nativeAdapter || state.nativeBridgeStatus !== "ready" ||
        !state.capabilities.nativeCallMediaLifecycle || typeof nativeAdapter[method] !== "function") {
      return { supported: false, success: false, reason: "native_media_lifecycle_unavailable" };
    }
    let result;
    try {
      result = await withTimeout(
        nativeAdapter[method].call(nativeAdapter, payload || {}),
        NATIVE_OPERATION_TIMEOUT_MS
      );
    } catch (_) {
      return { supported: true, success: false, reason: "native_media_operation_failed" };
    }
    if (!isObject(result) || result.success !== true) {
      return { supported: true, success: false, reason: "native_media_operation_not_confirmed" };
    }
    return { supported: true, success: true, state: boundedString(result.state, 32) ? result.state : "unknown" };
  }

  function validMediaCallId(callId) {
    return CALL_ID_RE.test(String(callId || ""));
  }

  function prepareCallMediaSession(input) {
    const callId = input && input.callId;
    if (!validMediaCallId(callId)) return Promise.resolve({ supported: false, success: false, reason: "invalid_media_call_id" });
    return invokeMediaNative("prepareCallMediaSession", { callId });
  }

  function startCallMediaSession(input) {
    const callId = input && input.callId;
    if (!validMediaCallId(callId)) return Promise.resolve({ supported: false, success: false, reason: "invalid_media_call_id" });
    return invokeMediaNative("startCallMediaSession", { callId });
  }

  function renewCallMediaSession(input) {
    const callId = input && input.callId;
    if (!validMediaCallId(callId)) return Promise.resolve({ supported: false, success: false, reason: "invalid_media_call_id" });
    return invokeMediaNative("renewCallMediaSession", { callId });
  }

  function stopCallMediaSession(input) {
    const callId = input && input.callId;
    const reason = String(input && input.reason || "unknown");
    if (!validMediaCallId(callId) || !["ended", "failed", "cancelled", "media_setup_failed", "user_ended", "lease_lost", "unknown"].includes(reason)) {
      return Promise.resolve({ supported: false, success: false, reason: "invalid_media_stop_contract" });
    }
    return invokeMediaNative("stopCallMediaSession", { callId, reason });
  }

  async function getCallMediaDiagnostics() {
    const state = await initialize();
    if (!nativeAdapter || state.nativeBridgeStatus !== "ready" ||
        !state.capabilities.nativeCallMediaLifecycle || typeof nativeAdapter.getCallMediaDiagnostics !== "function") {
      return { supported: false, reason: "native_media_diagnostics_unavailable" };
    }
    try {
      const raw = await withTimeout(nativeAdapter.getCallMediaDiagnostics.call(nativeAdapter, {}), NATIVE_OPERATION_TIMEOUT_MS);
      if (!isObject(raw) || raw.success !== true || !isObject(raw.diagnostics)) {
        return { supported: true, success: false, reason: "native_media_diagnostics_invalid" };
      }
      const allowedStates = new Set(["inactive", "prepared", "starting", "active", "interrupted", "permission_denied", "start_rejected", "start_failed", "lease_expired", "process_stopped", "waiting_for_callkit_audio", "activation_failed", "conflicting_session", "unknown"]);
      const allowedRoutes = new Set(["speaker", "receiver", "bluetooth", "wired", "other", "unknown", "not_applicable"]);
      return {
        supported: true,
        success: true,
        diagnostics: {
          state: allowedStates.has(raw.diagnostics.state) ? raw.diagnostics.state : "unknown",
          route: allowedRoutes.has(raw.diagnostics.route) ? raw.diagnostics.route : "unknown",
          interruption: raw.diagnostics.interruption === true
        }
      };
    } catch (_) {
      return { supported: true, success: false, reason: "native_media_diagnostics_failed" };
    }
  }

  const api = Object.freeze({
    protocolVersion: PROTOCOL_VERSION,
    productId: PRODUCT_ID,
    initialize,
    refresh,
    getSnapshot,
    requestCallAlertPermissions,
    registerCallAlertTransport,
    startIncomingCallAlert,
    stopIncomingCallAlert,
    getCallAlertDiagnostics,
    openBackgroundCallSettings,
    prepareCallMediaSession,
    startCallMediaSession,
    renewCallMediaSession,
    stopCallMediaSession,
    getCallMediaDiagnostics
  });

  global.NessPlatformBridge = api;
  initialize().then((state) => {
    try {
      if (typeof global.dispatchEvent === "function" && typeof global.CustomEvent === "function") {
        global.dispatchEvent(new global.CustomEvent("ness-platform-ready", { detail: state }));
      }
    } catch (_) { /* Diagnostics events must never break Voice startup. */ }
  });
})(window);
