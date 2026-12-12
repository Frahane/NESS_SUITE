/* NESS SUITE native host adapter — protocol v1 transport normalization.
 *
 * The browser/PWA path is intentionally inert. Only the platform-injected,
 * origin-scoped Android WebMessageListener or iOS WKScriptMessageHandler can
 * activate this adapter. No User-Agent or JavaScript-visible native flag is
 * accepted as native proof.
 */
(function (global) {
  "use strict";

  if (global.NessSuiteNativeBridge) return;

  const androidHost = global.NessSuiteNativeHost;
  const iosHost = global.webkit && global.webkit.messageHandlers &&
    global.webkit.messageHandlers.nessSuiteNativeHost;
  const isAndroidTransport = !!(androidHost && typeof androidHost.postMessage === "function");
  const isAppleTransport = !!(iosHost && typeof iosHost.postMessage === "function");
  const hasNativeTransport = isAndroidTransport || isAppleTransport;
  if (!hasNativeTransport) return;

  // This flag is only a local storage-continuity guard. Server authorization
  // MUST use cryptographic enrollment/attestation, never this JavaScript flag.
  try {
    Object.defineProperty(global, "NessNativeShellContext", {
      configurable: false, enumerable: false, writable: false, value: true
    });
  } catch (_) {}

  // Ambiguous dual transports indicate a broken or injected host environment.
  // Preserve the identity-continuity guard, but expose no privileged adapter.
  if (isAndroidTransport === isAppleTransport) return;

  const PROTOCOL_VERSION = 1;
  const PENDING_TIMEOUT_MS = 9000;
  const MAX_PENDING_REQUESTS = 64;
  const MAX_MESSAGE_CHARS = 8192;
  const REQUEST_ID_RE = /^[A-Za-z0-9_-]{16,80}$/;
  const CALL_ID_RE = /^[A-Za-z0-9_-]{20,80}$/;
  const EVENT_ID_RE = /^[A-Za-z0-9_-]{16,96}$/;
  const TOKEN_RE = /^[A-Za-z0-9._~-]{16,2048}$/;
  const WALLET_ID_RE = /^nv_[A-Za-z0-9_-]{27}$/;
  const DEVICE_ID_RE = /^nd_[A-Za-z0-9_-]{27}$/;
  const CHALLENGE_ID_RE = /^[A-Za-z0-9_-]{20,80}$/;
  const STOP_REASONS = new Set([
    "answered", "rejected", "cancelled", "expired", "ended",
    "revoked", "user_dismissed", "superseded", "unknown"
  ]);
  const pending = new Map();

  function makeRequestId() {
    // Request IDs are correlation/replay identifiers, not credentials. Still,
    // refuse weak or predictable IDs rather than falling back to Math.random().
    if (!global.crypto || typeof global.crypto.getRandomValues !== "function") {
      throw new Error("native_secure_random_unavailable");
    }
    const bytes = new Uint8Array(24);
    global.crypto.getRandomValues(bytes);
    return Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join("");
  }

  function isPlainRecord(value) {
    if (!value || typeof value !== "object" || Array.isArray(value)) return false;
    const prototype = Object.getPrototypeOf(value);
    return prototype === Object.prototype || prototype === null;
  }

  function hasExactKeys(value, expected) {
    if (!isPlainRecord(value)) return false;
    const keys = Object.keys(value).sort();
    const allowed = expected.slice().sort();
    return keys.length === allowed.length && keys.every((key, index) => key === allowed[index]);
  }

  function validatePayload(method, payload) {
    if (!isPlainRecord(payload)) return false;
    switch (method) {
      case "getNativeSuiteNotificationPreferences":
      case "getRuntimeInfo":
      case "getDeviceIdentity":
      case "createDeviceIdentity":
      case "requestCallAlertPermissions":
      case "registerCallAlertTransport":
      case "getCallAlertDiagnostics":
      case "openBackgroundCallSettings":
      case "openCallNotificationSettings":
      case "getCallMediaDiagnostics":
      case "getConferenceMediaDiagnostics":
        return hasExactKeys(payload, []);
      case "prepareCallMediaSession":
      case "startCallMediaSession":
      case "renewCallMediaSession":
        return hasExactKeys(payload, ["callId"]) && CALL_ID_RE.test(String(payload.callId));
      case "stopCallMediaSession":
        return hasExactKeys(payload, ["callId", "reason"]) &&
          CALL_ID_RE.test(String(payload.callId)) &&
          ["ended", "failed", "cancelled", "media_setup_failed", "user_ended", "lease_lost", "unknown"].includes(String(payload.reason));
      case "startConferenceMediaSession":
      case "renewConferenceMediaSession":
        return hasExactKeys(payload, ["conferenceId"]) && /^[A-Za-z0-9_-]{20,64}$/.test(String(payload.conferenceId));
      case "stopConferenceMediaSession":
        return hasExactKeys(payload, ["conferenceId", "reason"]) &&
          /^[A-Za-z0-9_-]{20,64}$/.test(String(payload.conferenceId)) &&
          ["ended", "failed", "cancelled", "media_setup_failed", "user_ended", "lease_lost", "revoked", "unknown"].includes(String(payload.reason));
      case "setNativeSuiteNotificationPreferences":
        return hasExactKeys(payload, ["services"]) && Array.isArray(payload.services) &&
          payload.services.length <= 6 &&
          payload.services.every((service) => ["tempmail", "burn", "pay", "ssh", "storage", "wormhole"].includes(String(service))) &&
          new Set(payload.services.map(String)).size === payload.services.length;
      case "markDevicePaired":
        return hasExactKeys(payload, ["walletId", "deviceId"]) &&
          WALLET_ID_RE.test(String(payload.walletId)) && DEVICE_ID_RE.test(String(payload.deviceId));
      case "clearDevicePairing":
        return hasExactKeys(payload, ["deviceId"]) && DEVICE_ID_RE.test(String(payload.deviceId));
      case "completeCallKitAction":
        return hasExactKeys(payload, ["callId", "action", "success"]) &&
          CALL_ID_RE.test(String(payload.callId)) &&
          ["answer", "decline", "end"].includes(String(payload.action)) &&
          typeof payload.success === "boolean";
      case "signPairingChallenge":
        return hasExactKeys(payload, ["walletId", "deviceId", "challengeId", "challenge", "expiresAt"]) &&
          WALLET_ID_RE.test(String(payload.walletId)) &&
          DEVICE_ID_RE.test(String(payload.deviceId)) &&
          CHALLENGE_ID_RE.test(String(payload.challengeId)) &&
          /^[A-Za-z0-9_-]{43}$/.test(String(payload.challenge)) &&
          Number.isSafeInteger(payload.expiresAt) &&
          payload.expiresAt >= Math.floor(Date.now() / 1000) &&
          payload.expiresAt <= Math.floor(Date.now() / 1000) + 120;
      case "startIncomingCallAlert":
        return hasExactKeys(payload, ["callId", "eventId", "expiresAt", "opaqueAlertToken"]) &&
          CALL_ID_RE.test(String(payload.callId)) &&
          EVENT_ID_RE.test(String(payload.eventId)) &&
          Number.isSafeInteger(payload.expiresAt) &&
          payload.expiresAt > Date.now() && payload.expiresAt <= Date.now() + 90000 &&
          TOKEN_RE.test(String(payload.opaqueAlertToken));
      case "stopIncomingCallAlert":
        return hasExactKeys(payload, ["callId", "eventId", "reason"]) &&
          CALL_ID_RE.test(String(payload.callId)) &&
          (payload.eventId === null || EVENT_ID_RE.test(String(payload.eventId))) &&
          STOP_REASONS.has(String(payload.reason));
      default:
        return false;
    }
  }

  function settleResponse(raw) {
    let response = raw;
    if (typeof response === "string") {
      if (response.length > MAX_MESSAGE_CHARS) return;
      try { response = JSON.parse(response); } catch (_) { return; }
    }
    if (!isPlainRecord(response) || response.protocolVersion !== PROTOCOL_VERSION ||
        !REQUEST_ID_RE.test(String(response.requestId || "")) ||
        typeof response.success !== "boolean") return;
    const waiter = pending.get(response.requestId);
    if (!waiter) return;
    pending.delete(response.requestId);
    global.clearTimeout(waiter.timer);
    if (response.success === true && isPlainRecord(response.result)) waiter.resolve(response.result);
    else waiter.reject(new Error(String(response.reason || "native_operation_failed")));
  }

  function receiveAppleBase64(encoded) {
    if (typeof encoded !== "string" || encoded.length > 16384 || !global.TextDecoder) return;
    try {
      const binary = global.atob(encoded);
      const bytes = Uint8Array.from(binary, (character) => character.charCodeAt(0));
      settleResponse(new global.TextDecoder("utf-8", { fatal: true }).decode(bytes));
    } catch (_) {}
  }

  if (isAndroidTransport) {
    androidHost.onmessage = function (event) {
      settleResponse(event && event.data);
    };
  } else {
    try {
      Object.defineProperty(global, "__NESS_NATIVE_RESPONSE_B64", {
        configurable: false,
        enumerable: false,
        writable: false,
        value: receiveAppleBase64
      });
    } catch (_) { return; }
  }

  function invoke(method, payload) {
    try {
      if (!validatePayload(method, payload)) return Promise.reject(new Error("invalid_native_payload"));
    } catch (_) {
      return Promise.reject(new Error("invalid_native_payload"));
    }
    if (pending.size >= MAX_PENDING_REQUESTS) {
      return Promise.reject(new Error("native_request_capacity_exceeded"));
    }

    let requestId;
    try { requestId = makeRequestId(); }
    catch (error) { return Promise.reject(error); }

    return new Promise((resolve, reject) => {
      const timer = global.setTimeout(() => {
        pending.delete(requestId);
        reject(new Error("native_host_timeout"));
      }, PENDING_TIMEOUT_MS);
      pending.set(requestId, { resolve, reject, timer });
      try {
        const message = JSON.stringify({
          protocolVersion: PROTOCOL_VERSION,
          requestId,
          method,
          payload
        });
        if (message.length > MAX_MESSAGE_CHARS) throw new Error("native_request_too_large");
        if (isAndroidTransport) androidHost.postMessage(message);
        else iosHost.postMessage(message);
      } catch (error) {
        global.clearTimeout(timer);
        pending.delete(requestId);
        reject(error);
      }
    });
  }

  const adapter = Object.freeze({
    // The shared web runtime routes ordinary Suite alerts through platform-
    // specific, separately enrolled providers. iOS APNs is never PushKit/VoIP.
    platform: isAndroidTransport ? "android" : "ios",
    getNativeSuiteNotificationPreferences: () => invoke("getNativeSuiteNotificationPreferences", {}),
    setNativeSuiteNotificationPreferences: (payload) => invoke("setNativeSuiteNotificationPreferences", payload),
    getRuntimeInfo: () => invoke("getRuntimeInfo", {}),
    getDeviceIdentity: () => invoke("getDeviceIdentity", {}),
    createDeviceIdentity: () => invoke("createDeviceIdentity", {}),
    signPairingChallenge: (payload) => invoke("signPairingChallenge", payload),
    markDevicePaired: (payload) => invoke("markDevicePaired", payload),
    clearDevicePairing: (payload) => invoke("clearDevicePairing", payload),
    completeCallKitAction: (payload) => invoke("completeCallKitAction", payload),
    requestCallAlertPermissions: () => invoke("requestCallAlertPermissions", {}),
    registerCallAlertTransport: () => invoke("registerCallAlertTransport", {}),
    startIncomingCallAlert: (payload) => invoke("startIncomingCallAlert", payload),
    stopIncomingCallAlert: (payload) => invoke("stopIncomingCallAlert", payload),
    getCallAlertDiagnostics: () => invoke("getCallAlertDiagnostics", {}),
    openBackgroundCallSettings: () => invoke("openBackgroundCallSettings", {}),
    openCallNotificationSettings: () => invoke("openCallNotificationSettings", {}),
    prepareCallMediaSession: (payload) => invoke("prepareCallMediaSession", payload),
    startCallMediaSession: (payload) => invoke("startCallMediaSession", payload),
    renewCallMediaSession: (payload) => invoke("renewCallMediaSession", payload),
    stopCallMediaSession: (payload) => invoke("stopCallMediaSession", payload),
    getCallMediaDiagnostics: () => invoke("getCallMediaDiagnostics", {}),
    startConferenceMediaSession: (payload) => invoke("startConferenceMediaSession", payload),
    renewConferenceMediaSession: (payload) => invoke("renewConferenceMediaSession", payload),
    stopConferenceMediaSession: (payload) => invoke("stopConferenceMediaSession", payload),
    getConferenceMediaDiagnostics: () => invoke("getConferenceMediaDiagnostics", {})
  });

  try {
    Object.defineProperty(global, "NessSuiteNativeBridge", {
      configurable: false, enumerable: false, writable: false, value: adapter
    });
  } catch (_) {
    // Fail closed; the generic Platform Bridge will retain web capability state.
  }
})(window);
