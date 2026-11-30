/* NESS Voice QR invitation parser. QR contents are data, never navigation commands. */
(function (global) {
  "use strict";
  const PREFIX = "NESSVOICE1:";
  const MAX_INPUT_CHARS = 24000;

  function reject(message) { return { ok: false, message: message || "This QR code is not a valid NESS Voice invitation." }; }

  function extractIdentityCode(rawValue, currentHref) {
    const raw = String(rawValue == null ? "" : rawValue).trim();
    if (!raw) return reject("The QR code is empty. Try again with the full NESS Voice QR visible.");
    if (raw.length > MAX_INPUT_CHARS + 2048) return reject("This QR content is larger than the supported NESS invitation format.");
    if (raw.slice(0, PREFIX.length).toUpperCase() === PREFIX) {
      return raw.length <= MAX_INPUT_CHARS
        ? { ok: true, identityCode: raw, source: "identity-code" }
        : reject("The identity code exceeds the supported size.");
    }

    let invitation;
    let application;
    try {
      invitation = new URL(raw);
      application = new URL(String(currentHref));
    } catch (_) {
      return reject("This QR is not a complete NESS Voice invitation link or identity code.");
    }
    const secureScheme = invitation.protocol === "https:" ||
      (invitation.protocol === "http:" && ["localhost", "127.0.0.1", "[::1]"].includes(invitation.hostname));
    if (!secureScheme || invitation.username || invitation.password || invitation.origin !== application.origin ||
        !/^\/voip\/?$/.test(invitation.pathname) || invitation.search) {
      return reject("This QR does not point to this NESS Voice service. For your safety, external QR links are not opened automatically.");
    }
    const fragment = invitation.hash.startsWith("#") ? invitation.hash.slice(1) : invitation.hash;
    let params;
    try { params = new URLSearchParams(fragment); }
    catch (_) { return reject("The NESS invitation link is malformed."); }
    const codes = params.getAll("ness_voice_identity");
    let parameterCount = 0;
    params.forEach(() => { parameterCount += 1; });
    if (codes.length !== 1 || parameterCount !== 1 || !codes[0]) {
      return reject("The QR link does not contain exactly one NESS Voice public identity.");
    }
    if (codes[0].length > MAX_INPUT_CHARS || codes[0].slice(0, PREFIX.length).toUpperCase() !== PREFIX) {
      return reject("The QR does not contain a complete NESS Voice public identity code.");
    }
    return { ok: true, identityCode: codes[0], source: "invitation-link" };
  }

  global.NessVoiceQr = Object.freeze({ extractIdentityCode, PREFIX, MAX_INPUT_CHARS });
})(window);
