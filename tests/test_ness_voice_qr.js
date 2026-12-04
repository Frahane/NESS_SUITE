"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

const source = fs.readFileSync(path.join(__dirname, "../static/js/ness-voice-qr.js"), "utf8");
const window = {};
vm.runInNewContext(source, { window, URL, URLSearchParams, Object, String, RegExp }, { filename: "ness-voice-qr.js" });
const parser = window.NessVoiceQr;
assert.ok(parser, "NESS Voice QR parser is exposed");

const origin = "https://voice.example.test";
const code = "NESSVOICE1:" + "A".repeat(180);

let result = parser.extractIdentityCode(code, origin + "/voip");
assert.deepEqual(JSON.parse(JSON.stringify(result)), { ok: true, identityCode: code, source: "identity-code" });

const invite = new URL("/voip", origin);
invite.hash = new URLSearchParams({ ness_voice_identity: code }).toString();
result = parser.extractIdentityCode(invite.href, origin + "/voip");
assert.equal(result.ok, true, "same-origin NESS invitation links decode");
assert.equal(result.identityCode, code);
assert.equal(result.source, "invitation-link");

result = parser.extractIdentityCode("https://tunnel.example.net/voip#ness_voice_identity=" + encodeURIComponent(code), origin + "/voip");
assert.equal(result.ok, true, "secure cross-origin tunnel invitations decode as inert data");
assert.equal(result.identityCode, code);
assert.equal(result.source, "invitation-link");
// The parser returns only the public identity. The scanner never navigates to
// or fetches the origin carried by an invitation URL.

result = parser.extractIdentityCode("https://voice.example.test/burn#ness_voice_identity=" + encodeURIComponent(code), origin + "/voip");
assert.equal(result.ok, false, "a trusted host's non-Voice route is still rejected");

const duplicate = new URL(invite.href);
duplicate.hash = new URLSearchParams([["ness_voice_identity", code], ["ness_voice_identity", code]]).toString();
result = parser.extractIdentityCode(duplicate.href, origin + "/voip");
assert.equal(result.ok, false, "duplicate identity parameters are rejected");

const withQuery = new URL(invite.href);
withQuery.searchParams.set("redirect", "https://evil.example");
result = parser.extractIdentityCode(withQuery.href, origin + "/voip");
assert.equal(result.ok, false, "query-bearing invite URLs are rejected");

result = parser.extractIdentityCode("", origin + "/voip");
assert.equal(result.ok, false);
result = parser.extractIdentityCode("x".repeat(27000), origin + "/voip");
assert.equal(result.ok, false, "oversized QR payloads are rejected");
result = parser.extractIdentityCode("javascript:alert(1)", origin + "/voip");
assert.equal(result.ok, false, "active URL schemes are never accepted");

console.log("NESS Voice QR invitation parser checks passed.");
