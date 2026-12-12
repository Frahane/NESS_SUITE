# NESS SUITE M5.3.1.36 — Payment HTTP 402 diagnostics

## Root cause

The checkout's jQuery failure handler consulted `navigator.onLine` before examining the actual XHR status. On some Android/browser combinations, `navigator.onLine` can report `false` even though the request received an HTTP response. A legitimate server-side HTTP 402 was therefore rendered as a generic “Network error”.

## Client correction

- HTTP status is now authoritative whenever it is non-zero.
- Only status `0` is classified as a transport/connectivity failure.
- JSON is parsed from `responseJSON` first and `responseText` as a fallback.
- HTTP 402, 404, 409, 410, 429 and 5xx outcomes receive distinct, actionable messages.
- Explorer-unavailable responses retain their safe operator reference and existing wording.

## Server correction

Payment verification errors now expose stable machine-readable codes and safe customer messages for:

- `transaction_not_found`
- `transaction_status_unavailable`
- `transaction_unconfirmed`
- `transaction_inclusion_pending`
- `confirmations_pending` (includes current and required confirmation depth)
- `payment_address_mismatch`
- `payment_amount_insufficient`
- `payment_amount_mismatch`

The verifier still fails closed. No 402 response credits a payment, claims the TXID, activates an entitlement or consumes the payment intent. Retryable confirmation conditions explicitly tell the customer to reuse the same transaction hash and not send a second payment. A destination or amount mismatch is not presented as a blind retry.

## Transaction hash input

The primary checkout accepts exactly 64 hexadecimal characters and limits the input to 64 characters. Customer-facing copy asks for the complete hash from the wallet. It no longer mentions a transaction explorer or an optional `0x` prefix. Backend normalization remains compatible with existing API integrations; the stricter rule applies to this customer checkout.

## Cache

`templates/index.html` now references `static/js/app.js?v=12`.

## Qualification

Targeted Python and Node tests cover the 402 response payload and browser-offline false negative. Full-suite counts are recorded in the release report after the complete validation run.

## Test results

- Python: 620 passed, 10 skipped, 79 subtests passed.
- The BURN download-quota test module was excluded from collection because `werkzeug.test` is not installed in this build environment.
- All repository Node.js tests passed, including the new payment-error UI runtime test.
- `python -m compileall -q .` and `node --check static/js/app.js` passed.
- The release ZIP was created with `scripts/package.py` and passed ZIP integrity and exclusion checks.

The access log alone does not identify which 402 business rule rejected the reported transaction. After this release, the checkout displays the structured reason; the server also logs a safe rejection code without recording the full transaction hash or payment address.
