const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.resolve(__dirname, '..');
const source = fs.readFileSync(path.join(root, 'static/js/app.js'), 'utf8');
const start = source.indexOf('function paymentVerificationFailureMessage(xhr) {');
const end = source.indexOf('\nfunction confirmPay()', start);
assert.ok(start >= 0 && end > start, 'payment error classifier must exist before confirmPay');

const sandbox = { navigator: { onLine: false } };
vm.createContext(sandbox);
vm.runInContext(
  source.slice(start, end) + '\nglobalThis.classifyPaymentFailure = paymentVerificationFailureMessage;',
  sandbox
);

// A real HTTP 402 must win over navigator.onLine=false. This reproduced the
// false Network error shown by the Android UI despite the server replying.
const pending = sandbox.classifyPaymentFailure({
  status: 402,
  responseJSON: {
    success: false,
    code: 'confirmations_pending',
    error: 'confirmations_pending',
    message: 'Your transfer has 2 of 6 required confirmations. Keep the same transaction hash and try again after more confirmations. Do not send another payment.'
  }
});
assert.match(pending, /2 of 6 required confirmations/);
assert.doesNotMatch(pending, /network error|no internet connection/i);

// The client also handles a JSON body when jQuery did not populate responseJSON.
const unconfirmed = sandbox.classifyPaymentFailure({
  status: 402,
  responseText: JSON.stringify({
    code: 'transaction_unconfirmed',
    message: 'Your transfer has been found but is not confirmed yet.'
  })
});
assert.match(unconfirmed, /not confirmed yet/);

// Only status=0 is a transport failure; navigator.onLine is not consulted for
// non-zero HTTP statuses.
const offline = sandbox.classifyPaymentFailure({ status: 0, responseText: '' });
assert.match(offline, /No internet connection/);

const serverFailure = sandbox.classifyPaymentFailure({
  status: 503,
  responseJSON: {
    error: 'payment_verification_unavailable',
    message: 'Keep the same transaction hash; do not send another payment.',
    reference: 'AB12CD34'
  }
});
assert.match(serverFailure, /AB12CD34/);
assert.match(serverFailure, /do not send another payment/);

console.log('PASS payment verification UI: HTTP errors are not misreported as network failures');
