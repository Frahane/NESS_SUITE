# NESS SUITE M5.3.1.35 — Payment Verification & QR Recovery

## Scope

This release repairs the NCH payment verification path and the payment-address QR presentation used by the TempMail checkout. It does not change prices, payment addresses, payment intent lifetime, minimum confirmation policy, destination matching, exact/overpayment policy, canonical inclusion checks, transaction replay protection, or settlement semantics.

## Explorer confirmation metadata

The transaction fetcher now uses the standard `/api/transaction?txid=...` response rather than requesting `verbose=1`. The verifier only needs the transaction status and outputs. The documented standard response includes `status.confirmed`, `status.unconfirmed`, `status.height`, `status.block_seq`, and `status.unknown`. The documented verbose example omits `status.unknown`.

The parser remains compatible with either documented status form:

- `confirmed` and `unconfirmed` must always be explicit, strict boolean/integer flags.
- If `unknown` is present, it must be a valid flag and must not contradict the other flags.
- If `unknown` is absent, it is inferred only from an unambiguous pair: `confirmed=true, unconfirmed=false` or `confirmed=false, unconfirmed=true`.
- An ambiguous pair remains unknown; contradictory flags fail closed.
- Confirmation height and inclusion block sequence remain strict positive integers.

The block fetcher now uses the standard `/api/block?seq=...` response as well. Canonical inclusion still checks the transaction ID in the block body, reads the block twice, checks the chain head before/mid/after, verifies the block hash/timestamp, computes confirmation depth from the canonical head, and requires at least the configured minimum (never below six).

The transaction and block reads stay pinned to one selected trusted source. A failure does not trigger source mixing during a verification attempt.

## Customer-safe verification failures

Business rejections remain specific (for example, unconfirmed transaction, insufficient amount, wrong destination or expired transaction). Upstream metadata and infrastructure failures now return a safe retryable response with a short support reference. Internal explorer URLs and parser details remain in the operator log.

The payment intent remains pending after a transient verification failure. The user is explicitly told to keep the same transaction hash and **not to send another payment**. Retrying the same hash is safe; the anti-replay ledger is still claimed only after successful chain verification.

## Payment QR rendering

The bundled local QR generator remains pinned by Subresource Integrity. No remote QR generation service is introduced.

The payment QR renderer now:

- Generates an SVG using the local QR library and inserts a strictly validated inline SVG DOM node.
- Accepts only the generator's expected SVG root and path elements/attributes; no scripts, external references or arbitrary markup are accepted.
- Falls back to the local Canvas renderer if SVG generation or validation fails.
- Keeps the request-sequence guard so an older payment dialog cannot overwrite a newer payment address.
- Binds the Show/Hide button directly instead of depending on event-target delegation.
- Keeps the QR frame mounted and announces ready/error state through the existing live status region.

The checkout accepts exactly 64 hexadecimal characters from the wallet and validates the full hash before sending the request. The customer-facing instructions do not expose hexadecimal prefix details.

Static asset cache keys are advanced to `app.js?v=10` and `app.css?v=5` so installed browsers do not retain the prior QR implementation.

## Read-only transaction diagnostic

A new Termux/VPS utility is available:

```bash
python scripts/diagnose_payment_tx.py
```

It prompts privately for the transaction hash. To inspect the destination and minimum amount too:

```bash
python scripts/diagnose_payment_tx.py --address 'PAYMENT_ADDRESS' --minimum-nch 80
```

The utility checks transaction identity, status flags, block inclusion, stable chain-head proof, computed confirmation depth and (when supplied) destination/amount. It never prints the full TXID or address and does not change payment intents, subscriptions or replay records. It is read-only and is not a substitute for the checkout's payment-intent age/binding checks.

## Validation

Automated validation covers:

- Standard and documented verbose transaction-status shapes.
- Missing, contradictory and malformed status flags.
- Standard transaction and block request query shapes (no unnecessary `verbose=1`).
- Canonical block inclusion and replay/amount/destination checks retained.
- Redaction of upstream metadata failures from the customer response, with operator reference logging.
- Local QR SVG generation, SVG shape contract, module matrix and exact vendor SRI.
- JavaScript syntax and the QR UI cache/version contract.

A real transaction was not re-queried from this build environment, so this release does not claim the supplied payment hash has been confirmed or credited. After deployment, run the read-only diagnostic from Termux or the VPS against the configured PrivateNess chain source, then retry the same hash in checkout. Do not broadcast a second payment for this intent.
