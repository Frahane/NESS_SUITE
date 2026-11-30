"use strict";

const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

const source = fs.readFileSync(path.join(__dirname, "../static/js/voice-identity.js"), "utf8");
const window = { atob: global.atob };
vm.runInNewContext(source, { window, atob: global.atob, TextDecoder, Uint8Array, Object, String, RegExp, JSON }, {
  filename: "voice-identity.js"
});
const parser = window.NessVoiceIdentity;
assert.ok(parser, "public identity parser is exposed");

const b64url = (buffer) => Buffer.from(buffer).toString("base64url");
function newPublicJwk() {
  const pair = crypto.generateKeyPairSync("ec", { namedCurve: "prime256v1" });
  const jwk = pair.publicKey.export({ format: "jwk" });
  return { kty: "EC", crv: "P-256", x: jwk.x, y: jwk.y };
}
function walletIdFor(jwk) {
  const canonicalPublicJwk = JSON.stringify({ crv: "P-256", kty: "EC", x: jwk.x, y: jwk.y });
  return "nv_" + b64url(crypto.createHash("sha256").update(canonicalPublicJwk).digest().subarray(0, 20));
}
const ownPublicJwk = newPublicJwk();
const otherPublicJwk = newPublicJwk();
const ownId = walletIdFor(ownPublicJwk);
const otherId = walletIdFor(otherPublicJwk);
const abbreviatedId = "nv_" + "X".repeat(27);
const payload = {
  version: 1,
  wallet_id: otherId,
  public_jwk: otherPublicJwk
};
crypto.createPublicKey({ key: otherPublicJwk, format: "jwk" }); // Reject malformed/off-curve test fixtures before parser assertions.
const shareCode = "NESSVOICE1:" + b64url(Buffer.from(JSON.stringify(payload), "utf8"));

let result = parser.parseImportInput("  " + ownId + "  ", ownId);
assert.equal(result.kind, "self", "own short ID is classified as self, not unrecognized");

result = parser.parseImportInput(abbreviatedId, ownId);
assert.equal(result.kind, "incomplete-code", "an abbreviated identifier is not mistaken for a complete public contact code");
assert.match(result.message, /Copy identity code/i);

result = parser.parseImportInput(ownId, ownId);
assert.equal(result.kind, "self", "the current profile identity is recognized without creating a duplicate contact");

result = parser.parseImportInput(shareCode, ownId);
assert.equal(result.kind, "share-code");
assert.equal(result.walletId, otherId);
assert.equal(result.publicJwk.x, otherPublicJwk.x);
assert.notEqual(result.walletId, ownId, "a code from a separate browser profile remains a distinct contact identity");

result = parser.parseImportInput(shareCode.slice(0, 32) + "\n" + shareCode.slice(32), ownId);
assert.equal(result.kind, "share-code", "line-wrapped codes can be pasted safely");

result = parser.parseImportInput(shareCode.replace("NESSVOICE1:", "nessvoice1:"), ownId);
assert.equal(result.kind, "share-code", "prefix casing is tolerant while payload remains case-sensitive");

assert.equal(parser.parseImportInput("", ownId).kind, "error");
assert.match(parser.parseImportInput("garbage", ownId).message, /Unrecognized identity code/i);
assert.match(parser.parseImportInput("NESSVOICE1:%%%", ownId).message, /invalid characters/i);
assert.match(parser.parseImportInput("NESSVOICE1:eyJ2ZXJzaW9uIjo", ownId).message, /damaged|incomplete/i);

const privatePayload = { ...payload, private_jwk: { d: "do-not-share" } };
result = parser.parseImportInput("NESSVOICE1:" + b64url(Buffer.from(JSON.stringify(privatePayload))), ownId);
assert.match(result.message, /private key|seed/i);

const jwkWithD = { ...payload, public_jwk: { ...payload.public_jwk, d: "private-material" } };
result = parser.parseImportInput("NESSVOICE1:" + b64url(Buffer.from(JSON.stringify(jwkWithD))), ownId);
assert.match(result.message, /private-key material/i);

const badCurve = { ...payload, public_jwk: { ...payload.public_jwk, crv: "P-384" } };
result = parser.parseImportInput("NESSVOICE1:" + b64url(Buffer.from(JSON.stringify(badCurve))), ownId);
assert.match(result.message, /P-256/i);

const badLength = { ...payload, public_jwk: { ...payload.public_jwk, x: b64url(Buffer.alloc(31, 0x11)) } };
result = parser.parseImportInput("NESSVOICE1:" + b64url(Buffer.from(JSON.stringify(badLength))), ownId);
assert.match(result.message, /P-256|length/i);

const badVersion = { ...payload, version: 9 };
result = parser.parseImportInput("NESSVOICE1:" + b64url(Buffer.from(JSON.stringify(badVersion))), ownId);
assert.match(result.message, /version is not supported/i);

result = parser.parseImportInput("x".repeat(24001), ownId);
assert.match(result.message, /too large/i);

console.log("NESS Voice identity parser checks passed.");
