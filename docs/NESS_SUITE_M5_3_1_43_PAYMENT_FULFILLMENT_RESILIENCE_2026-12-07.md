# NESS SUITE M5.3.1.43 — Payment & Fulfillment Resilience Audit

**Release date:** 2026-12-07  
**Baseline:** M5.3.1.42 — Post-Settlement Payment Diagnostic Correction  
**Scope:** cross-service financial-receipt integrity, idempotent fulfillment replay, paid-state verification, backup validation, local artifact recovery, and Storage backend correctness.

## 1. Audit objective

The previous production recovery demonstrated that a settled TempMail payment could be recovered after checkout expiry, credited in the permanent address-credit ledger, and provisioned without a second transfer. M5.3.1.43 extends that assurance beyond the successful happy path. It checks whether each service can safely answer a repeated verification after a response loss, application restart, service-side failure, or altered financial record.

This release does not change the Fiber transaction acceptance policy, confirmation threshold, source-bound chain identity model, xPub derivation policy, or any already-settled production data.

## 2. Shared fulfillment receipt and replay integrity

`record_payment_fulfillment()` now requires a single exact `payment_address_credits` receipt before it can commit a commercial fulfillment. The receipt must agree on TXID, intent, product, destination, Fiber Coin Hours asset, amount, canonical block metadata, confirmation evidence, and normalized outputs. The permanent intent ledger must exist and agree on product, plan, expected amount, address, address source, wallet/path, completeness state, terminal status, TXID and chain-genesis snapshot.

`load_payment_fulfillment()` no longer treats an immutable commercial result alone as sufficient for a successful replay. Before returning an existing result, it revalidates:

- unique exact receipt by TXID and intent;
- receipt product, plan, address, address source, actual/expected amounts and output total;
- Fiber asset and positive block/confirmation proof fields;
- permanent intent-ledger state, TXID and chain identity;
- operational intent paid/consumed state and exact TXID;
- one exact global anti-replay claim (`used_transactions`);
- xPub allocator address, wallet, branch/index and registered derivation profile when the source is xPub.

Any missing, duplicate or conflicting proof returns no replay result. The service route must then return its existing recovery-required/fail-closed response rather than silently return a successful entitlement.

The address-credit receipt remains a distinct financial proof; it does not by itself assert that a mailbox, object, drop, SSH entitlement or other commercial resource has been provisioned.

## 3. Service-specific paid replay checks

### NESS Voice

The paid replay path validates the exact address-credit receipt and its binding to the Voice purchase, as well as exactly one matching `PURCHASE` record in the wallet ledger. The wallet ID, purchased seconds, TXID, intent, idempotency key, package and amount must agree. A generic `already_paid` response without its financial and wallet-ledger evidence is rejected.

### NESS BURN Developer API

The `already_verified` path now verifies the paid API payment, permanent intent, exact address-credit receipt, and global anti-replay claim. An active license alone is not accepted as proof that its payment settled correctly.

### NESS Pay / Invoice

Paid invoices are retained by normal invoice cleanup. Replay of an already-paid invoice checks the permanent receipt, merchant destination, amount received, invoice purpose, chain snapshot and global TXID claim. Paid commercial invoices are not deleted by the expiry cleanup path.

### TempMail, Storage, BURN, SSH and Wormhole

Their shared fulfillment replay now rechecks the financial receipt and anti-replay evidence before returning an immutable prior result. A mismatch enters recovery-required handling; it never creates a second entitlement or consumes a different transaction.

## 4. Storage backend and expiry integrity

Each Storage object is resolved using its persisted `storage_objects.backend` value. Changing the global `STORAGE_BACKEND` after an object was created cannot redirect reads, deletion or cleanup to a different backend. Unsupported backend values and unavailable IPFS configuration fail closed; there is no silent local-storage fallback.

The direct file retrieval path now checks both the persisted active status and the object's expiry timestamp. A stale cleanup worker cannot leave a directly retrievable expired object merely because its database status has not yet been updated.

Local deletion is strict: symlinked object paths are refused, deletion errors do not get ignored, and the database row remains retryable when local bytes could not be removed.

IPFS requires a deliberate limitation. The implementation does **not** unpin CIDs automatically because it has no durable CID ownership/reference-count registry proving that a CID is not shared. Expiry revokes application access and marks the object expired, but the pin may remain until an operator runs safe garbage collection. Explicit delete does not claim success when IPFS cannot safely release the content. A future release must add CID ownership/reference counting before automated unpin is enabled.

## 5. Local crash-artifact recovery

BURN and local Storage cleanup scan only their dedicated storage roots, ignore symlinks and unexpected directory names, preserve database-backed active objects, and remove stale unregistered local token directories only after a 24-hour grace period. BURN API staging directories receive the same conservative grace. This avoids deleting an in-progress upload during ordinary slow operations while reclaiming abandoned local temporary data after a crash.

This local filesystem cleanup is not a substitute for a distributed lease across multiple application workers. BURN download-session cleanup remains process-local; multi-worker deployments still require shared finishing-session coordination before a stronger cross-worker guarantee can be claimed.

## 6. Backup and restore qualification

The backup database validator now checks the permanent address-credit receipt ledger and immutable fulfillment ledger. It validates:

- receipt table schema and financial/block fields;
- every recorded output's exact destination and aggregate amount;
- xPub allocation and wallet derivation profile;
- permanent and operational intent binding;
- merchant invoice parent schema, paid state and merchant destination;
- global anti-replay claim for settled receipts;
- immutable fulfillment JSON and exact settled parent.

Missing schema columns produce a controlled `BackupError`, not an unhandled SQLite exception or a silent qualification. A snapshot that cannot prove its financial invariants is rejected.

## 7. Validation

- Full Python suite excluding `tests/test_burn_download_quota.py`: **710 passed, 12 skipped, 80 subtests passed**.
- Native Node suite (`npm test`): **98 passed, 0 failed**.
- Focused payment, fulfillment, Voice, invoice, BURN API, Storage, BURN cleanup and backup-integrity suite: **173 passed, 9 skipped**.
- Python compilation of modified modules: passed.

`tests/test_burn_download_quota.py` was explicitly excluded because `werkzeug.test` is unavailable in the build environment. Its tests were not collected and are not counted as successful. The nine skipped tests in the focused suite and twelve skipped tests in the full suite are reported as skipped, not passed. The Node suite is a source-level test suite; it is not a physical Android/iOS device qualification.

## 8. Operational limits and non-claims

- The build environment did not open or modify the operator's live SQLite database.
- No live Fiber transaction was sent, credited or re-verified during this build.
- The successful 81 NCH TempMail Flash recovery belongs to the operator-provided M5.3.1.42 production evidence; M5.3.1.43 preserves and strengthens those code paths but does not alter that database.
- IPFS pin deletion remains operator-managed until CID reference counting is implemented.
- Multi-worker BURN finishing-session cleanup still needs a shared lease/registry for a full distributed guarantee.

## 9. Upgrade guidance

Install this code update over the existing deployment while preserving `.env`, `tempmail.db`, wallet registry, xPub configuration, local Vault material, BURN/Storage data and backup archives. Do not replace the live database with a packaged file. Keep `NCH_XPUB_ENABLED=1` and preserve the active source-bound Fiber policy. No re-payment is required for already-settled intents.
