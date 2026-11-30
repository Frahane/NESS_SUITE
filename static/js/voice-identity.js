/* NESS Voice public identity-code parser. No private-key material is accepted here. */
(function (global) {
  "use strict";

  const SHARE_PREFIX = "NESSVOICE1:";
  const VOICE_ID_RE = /^nv_[A-Za-z0-9_-]{27}$/;
  const COORDINATE_RE = /^[A-Za-z0-9_-]{43}$/;
  const MAX_INPUT_CHARS = 24000;
  const MAX_PAYLOAD_BYTES = 16000;
  const decoder = new TextDecoder("utf-8", { fatal: true });

  function decodeBase64Url(value) {
    const normalized = String(value).replace(/-/g, "+").replace(/_/g, "/");
    const binary = global.atob(normalized + "=".repeat((4 - normalized.length % 4) % 4));
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
    return bytes;
  }

  function result(kind, message, extra) {
    return Object.assign({ kind, message: message || "" }, extra || {});
  }

  function parseImportInput(raw, ownWalletId) {
    const original = String(raw == null ? "" : raw).trim();
    if (!original) {
      return result("error", "Paste the complete NESS Voice identity code shared by your contact.");
    }
    if (original.length > MAX_INPUT_CHARS) {
      return result("error", "This input is too large to be a valid NESS Voice identity code.");
    }

    // Base64url contains no whitespace. Removing pasted line breaks supports QR/export wrapping.
    const input = original.replace(/\s+/g, "");
    if (VOICE_ID_RE.test(input)) {
      if (input === ownWalletId) {
        return result("self", "This identity is already active in this browser profile.", { source: "local-identifier" });
      }
      return result("incomplete-code", "This is not a complete identity code. Ask the contact to tap “Copy identity code” in NESS Voice and share the code with you.");
    }

    if (input.slice(0, SHARE_PREFIX.length).toUpperCase() !== SHARE_PREFIX) {
      return result("error", "Unrecognized identity code. Paste the complete code copied from NESS Voice.");
    }

    const encoded = input.slice(SHARE_PREFIX.length);
    if (!encoded || !/^[A-Za-z0-9_-]+$/.test(encoded)) {
      return result("error", "The identity code is incomplete or contains invalid characters. Copy it again from ‘Share identity code’.");
    }

    let payload;
    try {
      const bytes = decodeBase64Url(encoded);
      if (bytes.length > MAX_PAYLOAD_BYTES) {
        return result("error", "The identity payload exceeds the supported size.");
      }
      payload = JSON.parse(decoder.decode(bytes));
    } catch (_) {
      return result("error", "The identity code is damaged or incomplete. Copy the complete code again.");
    }

    if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
      return result("error", "The identity code does not contain a valid identity record.");
    }
    if (payload.version !== 1) {
      return result("error", "This NESS Voice identity-code version is not supported by this build.");
    }
    if (payload.private_jwk || payload.private_key || payload.seed || payload.secret) {
      return result("error", "Rejected: a contact code must contain public information only. Never share a recovery backup, private key or seed.");
    }
    if (Object.keys(payload).some((key) => !["version", "wallet_id", "public_jwk"].includes(key))) {
      return result("error", "The identity code contains unsupported fields. Copy a fresh code from NESS Voice.");
    }

    const publicJwk = payload.public_jwk;
    if (!publicJwk || typeof publicJwk !== "object" || Array.isArray(publicJwk) ||
        publicJwk.kty !== "EC" || publicJwk.crv !== "P-256" ||
        typeof publicJwk.x !== "string" || typeof publicJwk.y !== "string" ||
        !COORDINATE_RE.test(publicJwk.x) || !COORDINATE_RE.test(publicJwk.y)) {
      return result("error", "The code does not contain a valid P-256 public identity key.");
    }
    if (Object.prototype.hasOwnProperty.call(publicJwk, "d")) {
      return result("error", "Rejected: this payload contains private-key material. Share only the public identity code.");
    }
    if (Object.keys(publicJwk).some((key) => !["kty", "crv", "x", "y"].includes(key))) {
      return result("error", "The public key contains unsupported fields. Copy a fresh public identity code.");
    }
    if (typeof payload.wallet_id !== "string" || !VOICE_ID_RE.test(payload.wallet_id)) {
      return result("error", "The identity code has an invalid NESS Voice ID.");
    }

    try {
      if (decodeBase64Url(publicJwk.x).length !== 32 || decodeBase64Url(publicJwk.y).length !== 32) {
        return result("error", "The public key coordinates have an invalid length.");
      }
    } catch (_) {
      return result("error", "The public key coordinates are malformed.");
    }

    return result("share-code", "", {
      walletId: payload.wallet_id,
      publicJwk: { kty: "EC", crv: "P-256", x: publicJwk.x, y: publicJwk.y }
    });
  }

  global.NessVoiceIdentity = Object.freeze({ parseImportInput, SHARE_PREFIX, VOICE_ID_RE });
})(window);
