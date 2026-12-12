# NESS SUITE M5.3.1.38 — Payment Checkout Continuity Audit

**Release date:** 2026-12-06  
**Base:** M5.3.1.37 — Permanent Payment Intent Ledger  
**Scope:** payment-intent creation, browser persistence, verifier retries, fulfillment replay, cross-service checkout lifecycle.

## Executive result

M5.3.1.37 preserved payment-intent evidence but did not guarantee that a customer returning after an application close or page reload would resume the same commercial operation. Several frontends could create another intent when the payment request was opened again. This could allocate a second xPub address even though the first address had already received funds.

M5.3.1.38 introduces a shared browser checkout identity and a permanent server-side idempotency mapping. The same product, owner, checkout key, plan and amount resolve to the original intent. The server does not allocate a second address on replay. A different plan or amount cannot reuse the same key.

This release also fixes defects found while auditing adjacent service flows. It is not a claim that real-money production settlement, Android process death or live explorer behavior has been tested in this offline build environment.

## Root cause and service audit

### Confirmed UI defects in the base implementation

- **TempMail:** `openPayModal()` cleared the pending intent and created a new one before the previous checkout identity was recovered. Restoration happened later in the verification path, too late to preserve the address.
- **NESS Storage:** purchase and renewal payment-entry paths created new intents on each open rather than resolving an already persisted checkout operation.
- **NESS BURN:** the payment modal did not restore the prior intent before creating another. The paid replay path also needed to avoid asking for/re-uploading content that had already been fulfilled.
- **NESS SSH:** the client stored fragments of the intent/session state, but creation needed a stable idempotency key bound to the existing owner/device.
- **Wormhole:** reopening the tool payment flow could create another intent unless the server and browser shared a durable operation identity.
- **NESS BURN Developer API:** creating a subscription again could create another intent/license binding; the initial recovery secret also needed a safe one-time delivery/recovery model.
- **NESS Voice:** its client now uses the shared continuity runtime, but package sales remain hard-locked. No active commercial checkout is asserted.

### NESS Pay / Invoice boundary

NESS Pay / Invoice is a distinct merchant-created payment-link flow. Its `pay_to_address` is supplied by the invoice author and remains the settlement destination. It does **not** use the NESS treasury xPub allocator. Its existing one-unpaid-link-per-device/purpose guard prevents duplicate active invoice links; this release does not convert invoice payees to xPub or merge invoice settlement into the suite-intent ledger.

## Architecture delivered

### Browser

`static/js/payment-checkout.js` provides `window.NessPaymentCheckout`:

- Generates a 256-bit checkout key with Web Crypto.
- Persists it before making the first intent request.
- Binds the record to product, operation scope and resource context. The resource context is also part of the localStorage key, so two mailboxes or two Storage/BURN resources on the same plan retain separate recovery records.
- Reuses the same key on page reload/application reopen for the same operation.
- Persists intent ID, amount, plan, expiry, address, status and the TXID as entered.
- Refuses to create a new key when browser storage is unavailable or a stored recovery record is malformed.
- Clears the client pointer only after the exact fulfillment result has been durably saved where the product requires it.

The key is a recovery handle, not evidence that a payment occurred. The on-chain verifier and backend owner binding remain authoritative.

### Server-side idempotency

`payment_checkout_keys` permanently binds:

`product + checkout_owner + SHA-256(checkout_key) -> intent_id + plan + server-priced amount`

The raw browser key is not written to the mapping table. The mapping and payment-intent/address allocation are written transactionally under SQLite `BEGIN IMMEDIATE`. A retry returns the same intent/address/status. A key reused for another plan or amount fails with a binding conflict. An existing checkout replay does not require a live explorer or current treasury configuration; those dependencies are needed only for genuinely new allocation.

### Payment fulfillment

`payment_intent_fulfillments` provides a durable exact replay receipt bound to intent, product, owner, fulfillment kind, resource and TXID. The same TXID can recover the original result after a lost HTTP response. A different TXID cannot substitute for a previously fulfilled operation. TXID claiming and product entitlement writes remain transactional where the service supports SQLite transaction ownership.

### Expired xPub intents

The original address never changes. An expired intent can be verified only if its permanent snapshot proves a complete unique xPub allocation, original plan and amount, wallet, branch, index, address and chain identity. The same original intent and TXID must still pass strict chain, canonical block, destination, amount, freshness and six-confirmation rules. Static/shared, legacy, incomplete or conflicting records are not eligible for automatic late verification.

## Service-specific changes

| Service | Change |
|---|---|
| TempMail | Restores the same purchase/renewal intent and address; restores the saved TXID; supports exact paid-result replay |
| NESS Storage | Restores purchase/renewal checkout; paid replay returns the existing resource result without re-uploading content |
| NESS BURN | Restores publish/renewal intent; paid replay skips file re-upload; validates content/encryption before claiming TXID and settling fulfillment |
| NESS BURN link encryption | Generates the share key before payment; stores it only encrypted in NESS Vault; server never receives it; missing legacy key disables share controls |
| NESS SSH | Uses the shared checkout identity and exact intent/TXID replay |
| Wormhole | Uses a stable per-tool checkout and exact license replay |
| BURN Developer API | Uses stable subscription checkout per device/license; pending one-time license recovery secret encrypted at rest and destroyed on activation |
| NESS Voice | Continuity client included, but package sales remain locked pending separate production acceptance |
| NESS Pay / Invoice | Merchant-supplied address remains authoritative; no xPub behavior added |

## Additional high-severity defects fixed during this audit

1. **Recovery path incorrectly depended on explorer availability.** An already mapped checkout now resolves before treasury validation and chain-genesis discovery. A retry therefore does not fail simply because the explorer is unavailable or treasury configuration has since changed.
2. **BURN could claim TXID before validating content/encryption metadata.** File size, password/tier and E2E envelope validation now happen before the TXID claim. The claim, intent paid-state update and drop insert commit together; failure rolls back and removes uncommitted drop files.
3. **BURN link-key state was not stable through active-drop restoration.** The encrypted active-drop record now preserves the `link_key_missing` marker and saved key. The UI never falls back to a process-global key from another checkout and never presents a share URL when the required key is unavailable.
4. **BURN `showActive()` referenced a block-scoped variable outside its scope.** The link display logic now uses a correctly scoped value, avoiding a runtime exception on the active-drop view.
5. **SQLite row/parser edge cases in intent rehydration.** Recovery code handles `sqlite3.Row` and uses the correct timestamp parsing path; dedicated regression tests cover it.

## Validation

Validation performed in the development container:

- Checkout idempotency, immutable binding, expired-intent replay, permanent ledger and payment-security tests.
- Browser checkout helper runtime tests for same-operation reuse, independent resource-context records (including A → B → A restoration), plan separation, durable TXID persistence, invalid TXID rejection, corrupt-record fail-closed behavior and storage-unavailable behavior.
- JavaScript syntax checks on modified first-party checkout clients.
- Python bytecode compilation for modified payment routes and core modules.
- Full Python suite excluding one module that cannot be collected because `werkzeug` is absent from this environment.

Final validation: 643 tests passed, 12 skipped, 80 subtests passed in the broad suite (19.89 seconds); 61 focused payment/security tests passed and 9 were skipped (2.78 seconds). The 9 focused skips are dependency-gated integration cases. Nine modified JavaScript files passed `node --check`, and 10 Python modules passed bytecode compilation. The BURN download quota test module was excluded because `werkzeug.test` is unavailable in this environment. The archive checksum and per-file hashes are recorded in the release manifest delivered with the archive. No real NCH transfer, live explorer settlement, Android device lifecycle or production database migration was exercised in this offline container.

## Operational invariants

- Never send a second payment because verification timed out or a screen was reloaded.
- Reopen the same service and same commercial operation to retrieve the same intent/address.
- Keep and retry the same TXID; never substitute a different transaction for the same intent.
- Never match a payment by amount resemblance or by wallet ownership alone.
- Never mix NESS Pay / Invoice merchant payees with treasury xPub addresses.
- Never mark BURN paid before file/encryption validation and atomic entitlement persistence.
- Never expose a BURN client-side share key to the server or store it in plaintext browser storage.

## Device acceptance procedure

After installing the release, use an existing test/service operation only; do not send a second payment for an already funded intent.

1. Open TempMail and choose a paid tier. Record the displayed intent ID and address.
2. Close the app/page without sending funds, reopen TempMail and choose the same tier. Confirm the intent ID and address are unchanged.
3. For an already funded historical intent, reopen the same checkout and retry the original TXID. Confirm the same original address is displayed and no new xPub index is allocated.
4. Repeat reload/close/reopen for Storage, BURN, SSH and Wormhole using their same plan/resource context.
5. Verify that changing plan or renewal target creates a separate checkout key/intent, while the old intent remains immutable.
6. In BURN, verify the recovered paid result does not request a second upload and that the share link works only when the original Vault key is present.

Capture the original intent ID, displayed address, device/browser context and TXID for any failure. Do not share seeds, xPrv, mnemonics, Vault passphrases or private credentials.
