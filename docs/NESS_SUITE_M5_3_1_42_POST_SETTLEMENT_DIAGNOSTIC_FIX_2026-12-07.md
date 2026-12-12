# NESS SUITE M5.3.1.42 — Post-Settlement Payment Diagnostic Correction

**Release date:** 2026-12-07  
**Base:** M5.3.1.41 — Source-Bound Late xPub Recovery  
**Scope:** read-only post-settlement diagnosis; no payment-engine policy or database schema changes

## 1. Production observation

The operator completed the original TempMail Flash payment recovery in the UI. The service was activated. A subsequent read-only `scripts/diagnose_payment_tx.py` run showed all of the following:

- canonical Fiber transaction proof: PASS;
- exact destination for intent `enlNRqKeg8nRpw-gvX_tk9je`: MATCH;
- 81 NCH received against the 80 NCH minimum: PASS;
- operational/permanent intent status: `paid`;
- permanent `payment_address_credits` receipt: FOUND with exact TXID/intent binding, `mail/flash`, xPub path `privateness-treasury / 0/12`, 81 NCH, Fiber Coin Hours, block 2562 and one confirmation.

The diagnostic nevertheless ended in `FAIL` and printed `Strict database-backed intent verification policy: BLOCKED`.

## 2. Root cause

`_payment_intent_verification_policy()` intentionally authorizes only unpaid intents in `pending` or `expired` states. Once settlement changes the intent to `paid`, that predicate correctly returns `(False, False)` because no recovery is required. The diagnostic incorrectly applied that pre-settlement predicate to a terminal `paid` record and folded its expected false result into the overall transaction verdict.

This was a diagnostic state-model defect. It did not reverse the paid intent, remove the durable receipt, undo TempMail activation or invalidate the accepted transaction.

## 3. Correction

The read-only diagnostic now has two explicit paths:

### Before settlement (`pending` / `expired`)

- Continue invoking the exact production `_payment_intent_verification_policy()` predicate.
- Preserve all existing expiry, xPub, source-bound chain identity, ledger, allocator, wallet, amount, address and anti-replay checks.
- Do not write to SQLite, create a receipt or activate an entitlement.

### After settlement (`paid`)

- Do not call the late-recovery predicate; it is not applicable to a terminal paid state.
- Require the operational intent and permanent ledger snapshot to agree on immutable fields.
- Require both records to be `paid` and to carry the exact TXID supplied to the diagnostic.
- Require the transaction output destination and amount to match the exact intent.
- Require one unique durable address-credit receipt bound to the same TXID and intent.
- Compare receipt product/plan, address, address source, wallet and derivation path, expected amount, actual received amount, Fiber asset, normalized output records, genesis snapshot, canonical block sequence/hash/timestamp and confirmation observation against the intent and the freshly verified chain proof.
- Return `PASS` only when the paid state and exact durable receipt agree. A paid status with a missing, duplicate or inconsistent receipt remains a hard failure.

A receipt may exist while fulfillment is still being retried after a post-receipt service failure. In that case the diagnostic reports the permanent receipt separately from the service entitlement state; it does not claim activation solely from the receipt.

The diagnostic also performed `_verify_canonical_inclusion()` twice consecutively. The redundant second lookup has been removed; the single canonical proof function itself continues to perform repeated same-source block and chain-head reads internally.

## 4. Regression coverage

Added tests cover:

- paid terminal state does not call the pending/expired recovery predicate;
- exact paid TXID agreement across operational and permanent rows;
- exact receipt binding to intent, output records and canonical block;
- rejection of wrong TXIDs even when an intent is marked paid;
- rejection of receipt address divergence;
- continued use of the strict recovery predicate for `pending` and `expired` intents;
- full diagnostic returns PASS for a fully paid, exactly receipted intent;
- full diagnostic returns FAIL when a paid intent has no exact durable receipt;
- canonical inclusion is queried once by the diagnostic (the verifier's internal repeated-read protections remain intact).

## 5. Validation

- Python suite: **670 passed, 12 skipped, 80 subtests passed**.
- `tests/test_burn_download_quota.py` was explicitly excluded because `werkzeug.test` is not installed in the build environment. Its tests were not collected and are not counted as successful.
- Native Node suite: **98 passed, 0 failed**.
- Focused diagnostic regression file: **10 passed**.
- Python syntax compilation: `scripts/diagnose_payment_tx.py` and `tests/test_diagnose_payment_tx.py` passed.
- Packaging checks: ZIP CRC, every per-file SHA-256 in the release manifest, and forbidden-file exclusions.

No live transaction was sent, no production database was opened by this build, and no payment or service entitlement was mutated by the build environment. The operator-provided production output already demonstrates the successful TempMail activation and receipt; this release corrects the diagnostic's post-settlement classification.

## 6. Operator guidance

Install M5.3.1.42 as a normal code update, preserving the existing `.env`, SQLite database, wallet registry, xPub configuration and backups. Do not change the original intent, TXID, address or amount. No payment retry is required for the already-paid TempMail Flash transaction. Run the updated diagnostic with the original TXID and intent ID; the expected final classification is:

```text
Strict database-backed intent verification policy: NOT APPLICABLE — intent is already in terminal paid state
Paid-state operational/ledger agreement: PASS
Settled TXID exact binding: PASS
Address-credit receipt: FOUND — exact TXID/intent key
Receipt-to-intent/block binding: PASS
Result: PASS — canonical proof, paid intent and exact permanent address-credit receipt agree; service entitlement is separate
```

The service entitlement remains independently confirmed by the application UI and service status. Never send a second payment to reconcile a diagnostic-only false negative.
