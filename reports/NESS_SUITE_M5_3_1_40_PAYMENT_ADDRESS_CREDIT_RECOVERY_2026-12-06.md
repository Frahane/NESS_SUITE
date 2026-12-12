# NESS SUITE M5.3.1.40 — Atomic Payment Address Credit & Late xPub Recovery

**Date:** 2026-12-06  
**Base:** M5.3.1.39 — Fast-Finality Payment Recovery  
**Scope:** payment verification, durable inbound-address accounting, safe late recovery, service fulfillment, diagnostics

## Executive result

M5.3.1.40 closes the gap between a successful canonical Fiber proof and durable accounting of the funds received at the exact payment destination. A verified transfer is now written to an append-only `payment_address_credits` journal before service fulfillment. The receipt records the actual NCH output total, not merely the displayed service price. A later provisioning failure therefore cannot erase evidence that NCH reached the address.

For the user's reported TempMail Flash transfer, the previously supplied read-only diagnostic established:

- TXID `7c7fd30f0d11f65f88c15c114cdf1e408b42e14b35f60d40c215478df54a4eb2` was found by the configured Fiber explorer.
- The transaction was reported confirmed and had one computed canonical confirmation in block sequence 2562.
- The exact target intent `enlNRqKeg8nRpw-gvX_tk9je` matched the xPub receiving address at wallet `privateness-treasury`, branch 0, index 12.
- The exact output total was 81 NCH against an 80 NCH minimum.
- The intent was expired but complete and eligible for strict late xPub recovery.

That diagnostic did not credit the service and did not create a permanent address-credit receipt. The new release enables the real verification endpoint to proceed under the strict policy and records the actual inbound receipt before fulfillment. The live transaction has not been re-queried from this build environment; final activation must be confirmed after deployment using the same TXID and intent.

## 1. Age policy — limited late xPub recovery

`PAYMENT_TX_MAX_AGE_SEC` remains 1,800 seconds for ordinary verification. The limit is bypassed only when all of the following are true:

1. The payment intent is pending/expired and belongs to the requested product.
2. The saved address source is exactly `xpub`.
3. Wallet ID, branch 0, derivation index, plan, amount, destination, timestamps and chain genesis identity are present and valid.
4. The operational intent, permanent `payment_intent_ledger` snapshot, allocator row and wallet registry agree exactly.
5. The intent has no previously claimed TXID.
6. The Fiber verifier still proves canonical block inclusion, at least one confirmation, the exact destination, sufficient actual NCH output and a block timestamp not preceding intent creation.

The age bypass is not available to the shared/static legacy address mode. It is not available to merchant invoices. The 30-minute window is not disabled globally, and zero-confirmation/mempool settlement remains forbidden.

## 2. Permanent inbound-address credit journal

`payment_address_credits` is an append-only financial receipt journal, separate from the operational intent lifecycle and separate from service entitlement state.

Each receipt stores:

- TXID and immutable intent identity (unique constraints prevent rebinding)
- product and plan
- exact payment destination and address source (`xpub`, `legacy`, or `merchant`)
- wallet ID and derivation path when applicable
- expected amount and actual received NCH
- Fiber asset identity and chain genesis hash
- canonical block sequence/hash, observed head, confirmation depth and block timestamp
- matched destination outputs and explorer source
- receipt timestamp and an SHA-256 fingerprint of the fulfillment reference

SQLite triggers reject update/delete operations on the receipt table. `payment_address_credit_totals` aggregates **total received** by exact address/source/wallet/asset. It is an accounting total, not a spendable-wallet balance and does not move or sweep on-chain funds.

Bearer-style fulfillment references are never kept in plaintext in this permanent journal; only their SHA-256 fingerprint is recorded.

## 3. Settlement and fulfillment boundary

The payment flow has two deliberate commit boundaries:

**Stage A — financial receipt:** after canonical chain proof, the server opens `BEGIN IMMEDIATE`, reloads the exact intent, compares its immutable snapshot, re-evaluates the strict recovery policy, checks global TXID reuse and inserts the permanent address-credit receipt. It commits this short transaction before service provisioning.

**Stage B — service fulfillment:** the service then opens its own transaction, rechecks the intent, claims the TXID, verifies the same receipt as an exact idempotent replay, records the actual amount where applicable, activates/renews the service and marks the intent paid. These writes commit together. If Stage B fails, Stage A remains durable and only the same TXID + same intent + same product may retry. Cross-product/cross-intent rebinding is rejected.

This is intentional: an inbound payment must remain auditable even when an email box, storage object, BURN drop, SSH entitlement, Wormhole license, Voice wallet credit or BURN Developer API activation fails after verification.

## 4. Service and address-mode coverage

The common payment proof and receipt service is wired into:

- TempMail — new mailbox, upgrade and renewal
- NESS Storage — paid storage creation and renewal
- NESS BURN — paid drop and renewal
- NESS SSH
- Wormhole
- NESS Voice — payment receipt plus the separate atomic Voice seconds-ledger credit
- NESS BURN Developer API
- NESS Pay / Invoice — merchant address snapshot and receipt inside the invoice settlement transaction

Address selection remains intentionally separate:

- xPub mode allocates a unique address per service intent.
- Legacy/static mode uses the configured `NCH_PAYMENT_ADDRESS` and remains usable for live intents, but cannot claim the late-xPub exception.
- Invoice settlement uses the merchant's own `pay_to_address`; treasury xPub selection never overrides it.

Changing the configured mode does not rewrite an existing intent's saved `pay_address` or `address_source`.

## 5. Diagnostic hardening

`scripts/diagnose_payment_tx.py` now checks the actual operational intent through a read-only SQLite connection and invokes the same database-backed verification policy as the API. It therefore fails closed if the permanent intent ledger, allocator or wallet registry is missing or inconsistent. It can also report whether the permanent address-credit receipt exists and whether its TXID/intent binding is exact. The diagnostic remains read-only and never credits an account or activates a service.

## 6. Regression tests

### Python

Broad suite (excluding only the module that cannot be collected in this environment):

- **658 passed**
- **12 skipped**
- **80 subtests passed**
- `tests/test_burn_download_quota.py` excluded because `werkzeug.test` is unavailable in the build environment; it was not represented as passing.

Focused payment/diagnostic suites (`test_payment_address_credit_ledger.py`, `test_diagnose_payment_tx.py`, `test_nch_payment_verification.py`): **39 passed**.

Coverage includes strict xPub late-recovery eligibility, rejection of static/shared late recovery, actual 81 NCH receipt against an 80 NCH requirement, immutable address/output proof, append-only behavior, exact replay, protection against cross-intent and cross-product TXID binding, persistence across simulated fulfillment failure, and fail-closed diagnostics on allocator divergence.

### Native JavaScript tests

`native` test suite: **98 passed, 0 failed**. One stale hard-coded cache-version assertion in `native/tests/native-shell.test.mjs` was corrected to assert the actual script-order invariant rather than requiring obsolete `voip.js?v=50` when the template currently serves `voip.js?v=63`.

### Static validation

`py_compile` passed for the modified payment modules and diagnostic script. No live blockchain call or Android device installation was performed by this build environment.

## 7. Deployment and user verification

1. Back up the current SQLite database using the project's supported backup process before installing.
2. Install the archive and restart the NESS SUITE server so the additive `payment_address_credits` schema migration runs.
3. Keep `NCH_XPUB_ENABLED=1` for the current xPub treasury mode. Do not switch to the legacy shared address to recover an xPub payment.
4. Keep `PAYMENT_TX_MAX_AGE_SEC=1800`; it is intentionally not globally disabled.
5. Keep `PAYMENT_MIN_CONFIRMATIONS` at 1 or a higher operator-selected value; never set it to 0.
6. Re-open the original TempMail Flash intent and submit the original TXID. Do not send another transfer and do not create a replacement payment intent.
7. Run the read-only `scripts/diagnose_payment_tx.py --txid ... --intent-id ...` again. After successful API verification, it should report the exact permanent address-credit receipt separately from the service entitlement state.

A successful chain proof alone is not the same thing as a service credit. M5.3.1.40 records the inbound receipt first, then completes entitlement and TXID consumption atomically in the service transaction. If the endpoint returns a recovery-required response, preserve the same intent and TXID and do not pay again.

## 8. Explicit limits

- The journal is local SQLite accounting evidence. It does not custody, transfer, sweep or create spendable NCH balances.
- A canonical one-confirmation result follows the configured Fiber fast-finality policy; operators may choose a higher confirmation floor.
- The previously observed user's transfer has not yet been activated by this build process. Deployment and the same-TXID endpoint retry are still required to establish the final application-level result.
- Nine Flask/Werkzeug-dependent test cases in the excluded test module could not be run because `werkzeug.test` is not installed in this environment.
