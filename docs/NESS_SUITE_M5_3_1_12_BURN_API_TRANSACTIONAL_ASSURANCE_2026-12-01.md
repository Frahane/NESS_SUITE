# NESS SUITE — M5.3.1.12
## NESS BURN Transactional & Runtime Assurance

**Baseline:** M5.3.1.11 — Developer Platform UX & Progressive Disclosure  
**Release date:** 2026-12-01  
**Status:** Source hardening delivered; production activation remains blocked pending real Flask/Werkzeug, NCH settlement and backup/restore qualification.

## 1. Executive decision

M5.3.1.12 hardens the boundary between an external NCH explorer verification and the local transactional entitlement commit. It also upgrades the encrypted backup/restore verifier so a cryptographically valid SQLite file is not accepted when the Burn payment ledger, global TXID replay ledger, license/key state or webhook outbox is inconsistent.

This release does not claim to have observed a real NCH settlement, a production database recovery, a remote webhook receiver or a deployed WSGI instance. The new transaction helper is exercised with SQLite-only tests, and the backup verifier is exercised against synthetic databases containing both valid and intentionally corrupted Burn ledger states.

## 2. Payment activation hardening

### The defect class addressed

NCH explorer verification necessarily happens before a database write lock is held. The payment intent and its Burn-specific payment row must therefore be treated as an immutable verification snapshot: after the network call returns, the application must not commit an entitlement if the local amount, receiving address, expiry or plan no longer match the values that were actually checked by the explorer.

### Implementation

`burn_public_api.py` now commits activation through `_commit_api_payment_activation()`:

1. Acquire `BEGIN IMMEDIATE` and re-read the Burn payment, central `payment_intents` row and license.
2. Require that both payment records are still pending, the license is not revoked, the subscription plan is the expected API Month plan and the payment intent is still live.
3. Compare the locked central intent with the pre-network verification snapshot: NCH amount, receiving address, creation timestamp, expiry timestamp and plan.
4. Require the Burn-specific `amount_nch` to match the central payment amount exactly and to be a strict positive integer. Fractional, non-numeric, non-finite and out-of-range values are rejected; they are never truncated to an integer.
5. Claim the TXID in the suite-wide replay ledger inside the same transaction.
6. Extend/activate the license, mark the Burn and central payment records paid, verify both update row counts, issue the initial API key only when no active key exists, and queue webhook events.
7. Commit the complete state transition once. Any SQL, key issuance or outbox failure rolls back the TX claim, both payment status updates, license extension, key issuance and webhook queue entries together.

The activation clock is captured after the write lock is acquired and after the external chain verification, so the entitlement does not use a stale pre-network timestamp. Missing license rows are handled fail-closed by `_license_active()` rather than raising an indexing error.

### New regression coverage

- Successful payment activation commits the payment, license, TXID claim and initial key together.
- Two concurrent verification commits for the same intent yield exactly one successful activation.
- A mismatch between the Burn amount and central intent amount is rejected before claiming the TXID.
- A receiving-address, creation-time or expiry snapshot change during explorer I/O is rejected before any entitlement write.
- A simulated webhook outbox insert failure rolls the entire financial activation transaction back.

## 3. Backup and restore integrity assurance

`scripts/backup_database.py` already creates encrypted AES-256-GCM snapshots through SQLite's online backup API and authenticates restored candidates before exposing them. M5.3.1.12 extends its database verification step:

- `PRAGMA integrity_check` must return `ok`.
- `PRAGMA foreign_key_check` must report no violations.
- The Burn API schema must be complete when any Burn API table is present.
- Every Burn payment must map to a central `burn_api` / `month` payment intent with the same positive integer NCH amount; fractional and non-numeric values are rejected.
- Paid state and transaction hash must agree between Burn and central payment records.
- Every paid Burn payment must have its matching `burn_api` TXID claim in the suite-wide replay ledger.
- Revoked licenses must not retain active API keys.
- Webhook outbox rows must agree with their parent endpoint/license and have consistent lease/delivery state; disabled endpoints may not retain pending/sending rows.

The same validation runs for the live snapshot before encryption and for every decrypted restore candidate. An authenticated backup with financial or outbox inconsistencies is therefore rejected as unqualified.

## 4. OpenAPI and developer documentation

The `/api/burn/api/verify` contract now describes the locked payment-snapshot revalidation and the expanded HTTP 409 condition. The checked-in OpenAPI 3.1 JSON remains structurally identical to the runtime `_openapi_document()` output. The developer platform guide now documents the payment transaction boundary and the Burn ledger backup/restore gate.

## 5. Verification performed

| Check | Result |
|---|---:|
| Focused SQLite payment transaction tests | 8 passed |
| Backup/restore regression tests | 12 passed |
| Full collectable Python suite (`python -m pytest -q --ignore=tests/test_burn_download_quota.py`) | 451 passed, 9 skipped, 79 subtests passed |
| Node test suite (`node --test tests/*.js`) | 5 passed |
| Modified Python source compilation | PASS |
| Runtime OpenAPI vs checked-in OpenAPI JSON | PASS — exact object equality |
| Synthetic NESS BURN ledger mismatch rejection | PASS |
| Synthetic valid paid ledger acceptance | PASS |

### Qualification limits — explicit

Flask and Werkzeug are not installed in this audit runtime. Installing Flask was attempted but package index access failed due unavailable DNS/network. Consequently, seven Flask/Werkzeug route tests remain skipped, and `tests/test_burn_download_quota.py` remains uncollectable because `werkzeug.test` is unavailable; that module was explicitly excluded and is not counted as passing. Two Chromium-dependent tests also remain skipped. The nine reported skips are not represented as successes.

No real NCH transaction was submitted or observed. No live explorer confirmation, production TLS/DNS endpoint, remote webhook delivery, deployed worker race, production database snapshot, offsite backup, or actual restore drill was performed in this environment. Synthetic SQLite tests establish code-path properties only; they do not remove those deployment gates.

## 6. Production decision

**M5.3.1.12 source delivered; NESS BURN production sales, webhooks and sandbox remain not approved.** Keep:

```dotenv
BURN_API_ENABLED=0
BURN_API_WEBHOOKS_ENABLED=0
BURN_API_SANDBOX_ENABLED=0
```

before completing real Flask/Werkzeug route qualification, an approved NCH staging settlement, real HTTPS webhook delivery/retry and disable tests, and a controlled encrypted backup/restore exercise against a representative deployment database.

The rate limiter and webhook outbox remain single-host SQLite components. Horizontal multi-host deployment still requires a distributed atomic limiter and shared transactional queue/database, followed by failover and consistency qualification.

## 7. Files changed

- `burn_public_api.py` — extracted locked transactional activation, payment-snapshot and amount equality checks, strict row-count verification, fresh locked activation timestamp, null-safe license activity check.
- `scripts/backup_database.py` — SQLite foreign-key and NESS BURN financial/outbox invariant validation on snapshot and restore candidates.
- `tests/test_burn_api_transactional_assurance.py` — race, snapshot drift, amount mismatch and rollback tests.
- `tests/test_backup_database.py` — invalid and valid Burn database integrity fixture tests.
- `docs/NESS_BURN_PUBLIC_API_OPENAPI_3_1.json` — payment verification contract detail.
- `docs/NESS_BURN_DEVELOPER_PLATFORM_M5_3_1_9.md` — transaction and backup/restore guidance.
- `README.md` — M5.3.1.12 release reference.
- `docs/NESS_SUITE_M5_3_1_12_BURN_API_TRANSACTIONAL_ASSURANCE_2026-12-01.json` — release manifest and source hashes.

**Release decision:** transactional source hardening delivered and SQLite regression suite passed; actual HTTP/runtime, blockchain and recovery qualification remains open.
