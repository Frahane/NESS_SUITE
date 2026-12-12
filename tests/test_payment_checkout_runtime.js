'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { webcrypto } = require('node:crypto');

const source = fs.readFileSync(require('node:path').join(__dirname, '..', 'static', 'js', 'payment-checkout.js'), 'utf8');
const values = new Map();
const writes = [];
const localStorage = {
  getItem(key) { return values.has(key) ? values.get(key) : null; },
  setItem(key, value) { writes.push(key); values.set(key, String(value)); },
  removeItem(key) { values.delete(key); }
};
const window = { localStorage, crypto: webcrypto };
vm.runInNewContext(source, { window, Date, Uint8Array, Object, String, RegExp, Error, Math }, { filename: 'payment-checkout.js' });
const checkout = window.NessPaymentCheckout;
assert.ok(checkout, 'checkout helper must be exposed');
assert.equal(checkout.formatNchExact('15000000'), '15,000,000', 'checkout values must use full integer precision');
assert.equal(checkout.formatNchExact('1,500,000'), '1,500,000', 'grouped input must normalize safely');
assert.equal(checkout.formatNchCompact('999'), '999');
assert.equal(checkout.formatNchCompact('1000'), '1K', 'thousands use uppercase K');
assert.equal(checkout.formatNchCompact('2500'), '2.5K');
assert.equal(checkout.formatNchCompact('15000000'), '15M', 'millions use uppercase M');
assert.equal(checkout.formatNchCompact('invalid'), '—', 'invalid quote data must not be rendered as a price');

const first = checkout.begin('mail', 'purchase_week', 'new');
assert.match(first.checkout_key, /^[a-f0-9]{64}$/);
assert.ok(writes.length === 1, 'checkout identity must be persisted before any network request');
const same = checkout.begin('mail', 'purchase_week', 'new');
assert.equal(same.checkout_key, first.checkout_key, 'reopening same operation must reuse key');
assert.equal(writes.length, 1, 'reopening same operation must not rewrite/create a new key');

const changedContext = checkout.begin('mail', 'purchase_week', 'mailbox-token-2');
assert.notEqual(changedContext.checkout_key, first.checkout_key, 'different resource context must be a new operation');
assert.equal(checkout.begin('mail', 'purchase_week', 'new').checkout_key, first.checkout_key,
  'switching back to a prior resource must recover its original checkout key');
assert.equal(checkout.begin('mail', 'purchase_week', 'mailbox-token-2').checkout_key, changedContext.checkout_key,
  'each resource context must retain its independent checkout key');
assert.throws(() => checkout.begin('mail', 'purchase_week', 'unsafe/context'), /Invalid payment checkout/);
const changedScope = checkout.begin('mail', 'purchase_month', 'new');
assert.notEqual(changedScope.checkout_key, first.checkout_key, 'different plan scope must be a new operation');

const intent = checkout.saveIntent(first, {
  intent_id: 'intent-123', amount_nch: 950, plan: 'week',
  expires_at: '2026-12-06T10:00:00+00:00', pay_address: 'xpub-address',
  address_source: 'xpub', recoverable_after_expiry: true, status: 'pending'
});
assert.equal(checkout.read('mail', 'purchase_week', 'new').intent_id, 'intent-123');
assert.equal(checkout.state(intent), 'pending');
const withTx = checkout.saveTx(intent, 'a'.repeat(64));
assert.equal(checkout.read('mail', 'purchase_week', 'new').tx_hash, 'a'.repeat(64));
checkout.saveTx(withTx, 'not-a-txid');
assert.equal(checkout.read('mail', 'purchase_week', 'new').tx_hash, 'a'.repeat(64), 'invalid TXID must not overwrite previously saved evidence');
assert.equal(checkout.state({ status: 'expired', recoverable_after_expiry: true }), 'recover');
assert.equal(checkout.state({ status: 'expired', recoverable_after_expiry: false }), 'closed');
assert.equal(checkout.state({ status: 'paid' }), 'paid');
checkout.clear(first);
assert.equal(checkout.read('mail', 'purchase_week', 'new'), null);

// Corrupt state must fail closed rather than silently creating another checkout.
const corruptKey = 'ness.payment.checkout.v1:mail:purchase_corrupt:new';
values.set(corruptKey, '{broken');
assert.throws(() => checkout.begin('mail', 'purchase_corrupt', 'new'), /damaged/);
assert.equal(values.get(corruptKey), '{broken', 'corrupt evidence must be preserved for support');

// Blocked storage must prevent checkout key creation and therefore prevent any API call.
const blockedWindow = { crypto: webcrypto, localStorage: { getItem() { throw new Error('blocked'); }, setItem() { throw new Error('blocked'); } } };
vm.runInNewContext(source, { window: blockedWindow, Date, Uint8Array, Object, String, RegExp, Error, Math }, { filename: 'payment-checkout-blocked.js' });
assert.throws(() => blockedWindow.NessPaymentCheckout.begin('storage', 'purchase_basic', 'new'), /unavailable/);

console.log('19 passed');
