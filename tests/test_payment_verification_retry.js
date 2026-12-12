'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { webcrypto } = require('node:crypto');

const source = fs.readFileSync(require('node:path').join(__dirname, '..', 'static', 'js', 'payment-checkout.js'), 'utf8');
const localStorage = { getItem() { return null; }, setItem() {}, removeItem() {} };
const window = { localStorage, crypto: webcrypto, setTimeout };
vm.runInNewContext(source, { window, Date, Uint8Array, Object, String, RegExp, Error, Math, Promise, Number, JSON }, {
  filename: 'payment-checkout.js'
});
const checkout = window.NessPaymentCheckout;
assert.equal(typeof checkout.verifyWithRetry, 'function');

(async () => {
  const attempts = [];
  let calls = 0;
  const result = await checkout.verifyWithRetry(async (attempt) => {
    calls += 1;
    attempts.push(attempt);
    if (calls < 3) {
      const error = new Error('not indexed yet');
      error.code = 'transaction_not_found';
      throw error;
    }
    return { success: true, intent_id: 'same-intent', tx_hash: 'a'.repeat(64) };
  }, { delaysMs: [0, 0], onAttempt: (attempt) => attempts.push(`ui:${attempt}`) });
  assert.equal(calls, 3, 'a transient chain status should be attempted at most three times');
  assert.deepEqual(attempts, ['ui:1', 1, 'ui:2', 2, 'ui:3', 3]);
  assert.equal(result.intent_id, 'same-intent');

  let nonRetryCalls = 0;
  await assert.rejects(() => checkout.verifyWithRetry(async () => {
    nonRetryCalls += 1;
    const error = new Error('amount mismatch');
    error.code = 'payment_amount_mismatch';
    throw error;
  }, { delaysMs: [0, 0] }), /amount mismatch/);
  assert.equal(nonRetryCalls, 1, 'amount/address/business errors must never auto-retry');

  let timeoutCalls = 0;
  await assert.rejects(() => checkout.verifyWithRetry(async () => {
    timeoutCalls += 1;
    const error = new Error('request timed out');
    error.code = 'NESS_REQUEST_TIMEOUT';
    throw error;
  }, { delaysMs: [0, 0] }), /timed out/);
  assert.equal(timeoutCalls, 1, 'ambiguous client/network timeouts must never auto-retry');

  let recoveryCalls = 0;
  await assert.rejects(() => checkout.verifyWithRetry(async () => {
    recoveryCalls += 1;
    const error = new Error('receipt recovery needed');
    error.code = 'transaction_not_found';
    error.recovery_required = true;
    throw error;
  }, { delaysMs: [0, 0] }), /recovery needed/);
  assert.equal(recoveryCalls, 1, 'recovery-required state must never auto-retry');

  let maxCalls = 0;
  await assert.rejects(() => checkout.verifyWithRetry(async () => {
    maxCalls += 1;
    const error = new Error('still unconfirmed');
    error.code = 'transaction_unconfirmed';
    throw error;
  }, { delaysMs: [0, 0] }), (error) => error.verificationAttempts === 3);
  assert.equal(maxCalls, 3, 'transient failure must stop after exactly three attempts');

  let jqxhrCalls = 0;
  const jqxhr = { responseJSON: { error_code: 'confirmations_pending', success: false, retryable: true } };
  const jqxhrResult = await checkout.verifyWithRetry(async () => {
    jqxhrCalls += 1;
    if (jqxhrCalls === 1) throw jqxhr;
    return { success: true };
  }, { delaysMs: [0, 0] });
  assert.equal(jqxhrCalls, 2, 'jQuery responseJSON machine code must be recognized');
  assert.equal(jqxhrResult.success, true);

  let fetchCalls = 0;
  window.fetch = async (url, init) => {
    fetchCalls += 1;
    assert.equal(url, "/api/payment/verify");
    assert.equal(init.method, "POST");
    if (fetchCalls < 3) {
      return {
        ok: false, status: 402,
        async json() { return { success: false, error_code: "transaction_unconfirmed", retryable: true }; }
      };
    }
    return { ok: true, status: 200, async json() { return { success: true, settled: true }; } };
  };
  const fetchResult = await checkout.verifyFetch("/api/payment/verify", { method: "POST" }, { delaysMs: [0, 0] });
  assert.equal(fetchCalls, 3, 'verifyFetch must reuse the same request settings and retry only the explicit chain state');
  assert.equal(fetchResult.settled, true);

  await assert.rejects(() => checkout.verifyWithRetry(async () => ({
    success: false, error_code: 'transaction_inclusion_pending', retryable: true,
    message: 'still indexing'
  }), { delaysMs: [0, 0], maxAttempts: 2 }), (error) => error.verificationAttempts === 2);

  console.log('payment verification retry: 7 scenarios passed');
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
