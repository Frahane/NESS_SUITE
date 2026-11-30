/* Node-only regression test for the shared NESS local vault. No external npm packages. */
const { webcrypto } = require("node:crypto");
const assert = require("node:assert/strict");

global.window = global;
global.crypto = webcrypto;
const values = new Map();
global.localStorage = {
  getItem(key) { return values.has(key) ? values.get(key) : null; },
  setItem(key, value) { values.set(key, String(value)); },
  removeItem(key) { values.delete(key); },
  key(index) { return Array.from(values.keys())[index] ?? null; },
  get length() { return values.size; }
};

require("../static/js/ness-crypto.js");

(async () => {
  const initialized = await NessVault.ensureVault();
  assert.equal(initialized.ok, true);
  assert.equal(NessVault.isUnlocked(), true);

  const original = { format: "NESS-VAULT-REGRESSION", version: 1, value: "round-trip-only" };
  const sealed = await NessVault.encryptJson(original);
  assert.deepEqual(await NessVault.decryptJson(sealed), original);

  const metadata = localStorage.getItem("ness_vault_meta_v1");
  localStorage.setItem("ness_vault_meta_v1", "{malformed");
  const corrupt = await NessVault.ensureVault();
  assert.equal(corrupt.ok, false);
  assert.match(corrupt.error, /corrupt or unsupported/i);
  assert.equal(localStorage.getItem("ness_vault_meta_v1"), "{malformed");

  localStorage.setItem("ness_vault_meta_v1", metadata);
  localStorage.removeItem("ness_vault_device_wrap_v1");
  const missingWrapKey = await NessVault.ensureVault();
  assert.equal(missingWrapKey.ok, false);
  assert.equal(localStorage.getItem("ness_vault_device_wrap_v1"), null);

  process.stdout.write("NESS Vault: device-mode round-trip, corrupt metadata, and missing wrap-key fail-closed checks passed.\n");
})().catch((error) => {
  process.stderr.write(`${error.stack || error}\n`);
  process.exitCode = 1;
});
