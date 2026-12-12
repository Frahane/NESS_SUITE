# NESS SUITE M5.3.1.41 — Source-Bound Late xPub Recovery Integrity Fix

**Release date:** 2026-12-07  
**Base:** M5.3.1.40 — Atomic Payment Address Credit & Late xPub Recovery  
**Scope:** source-bound chain policy, late xPub eligibility, forensic diagnostics, permanent address-credit receipt regression

## 1. Production finding

The operator's read-only database audit identified one failed check in the TempMail Flash intent `enlNRqKeg8nRpw-gvX_tk9je`: `chain_genesis_hash` was empty in both `payment_intents` and `payment_intent_ledger`. All other supplied checks passed: complete permanent record, exact xPub allocator address, wallet derivation profile, branch 0/index 12, matching timestamps/status/plan/amount and unclaimed TXID.

This empty value is not database corruption under the shipped configuration. `config.py` enforces `NCH_PAYMENT_CHAIN_IDENTITY_MODE=source-bound`, and `resolve_chain_genesis_hash()` deliberately returns an empty string in that mode. The runtime verifier deliberately does not demand a static genesis pin; it binds the transaction, canonical block, repeated block read and chain-head observations to one configured and allow-listed source.

M5.3.1.40 nevertheless required every late xPub intent to contain a 64-character genesis hash. This contradicted the active source-bound policy and made otherwise complete, legitimate source-bound expired xPub intents ineligible for recovery. The same condition was copied into the separately supplied audit script, causing that tool to report a false integrity failure.

## 2. Correction

`payment_intent_late_xpub_recovery_allowed()` now evaluates the chain identity snapshot according to the active policy:

- In `source-bound` mode, both the operational intent and permanent ledger may have an empty genesis field. This is accepted only if both are empty.
- If either record contains a genesis hash, both must contain the identical, valid 64-character lowercase hexadecimal value.
- One-sided pins, malformed pins, mismatches, incomplete ledgers, allocator divergence, wallet-profile mismatch, claimed TXIDs, static/shared addresses and invalid timestamps remain rejected.
- The subsequent on-chain verifier still requires the TX, canonical block inclusion, repeated block reads and all chain-head reads to use the same trusted configured source. No payment is settled from an untrusted base URL or from mixed explorers.

No genesis value is fabricated, backfilled or written into the user's historical intent. No schema migration is required for this fix.

## 3. Receipt and service-credit behavior

The M5.3.1.40 `payment_address_credits` append-only financial journal remains in place. Once the exact source-bound chain proof succeeds, the API records the full matched output amount (81 NCH for the reported transfer, against an 80 NCH plan requirement) against the original intent and address. Only the original product and intent may replay the receipt to finish service fulfillment. The receipt is not a spendable wallet balance and does not move on-chain funds.

The exact intent and TXID remain unchanged. Static/shared treasury addresses and merchant invoice addresses do not receive the late-xPub exception.

## 4. Diagnostic correction

Added `scripts/audit_payment_intent_binding.py` to the release. It is read-only: it does not import `app.py`, initialize schemas, call an explorer, mutate SQLite, credit a receipt or activate a service.

Its chain identity check now reports `source-bound: no static genesis pin by design` as valid only when the operational and permanent values are both empty and the effective configuration is source-bound. It continues to reject a one-sided or malformed pin. In addition to detailed field-by-field output, the tool now invokes the exact production `payment_intent_late_xpub_recovery_allowed()` predicate against the same read-only SQLite connection, preventing diagnostic-policy drift. It optionally reports the exact receipt state for a supplied TXID.

## 5. Regression coverage

Added tests for:

- expired xPub intent with matching empty genesis values under source-bound mode;
- rejection of one-sided or malformed genesis values;
- rejection of an empty genesis pair outside source-bound mode;
- recording an 81 NCH address-credit receipt when source-bound mode has no static genesis pin;
- the stand-alone read-only audit accepting the matching empty pair and rejecting a one-sided pin.

## 6. Validation

- Python suite: **664 passed, 12 skipped, 80 subtests passed**.
- `tests/test_burn_download_quota.py` remains excluded because `werkzeug.test` is unavailable in the build environment; its tests are not represented as passed.
- Native Node suite: **98 passed, 0 failed**.
- Focused payment, intent, credit-ledger, checkout and diagnostic suite: **68 passed**.
- Python compilation: modified payment module, audit script and payment-ledger tests passed.
- Stand-alone audit was exercised against an isolated synthetic SQLite snapshot: source-bound empty genesis pair returned `ELIGIBLE`; a one-sided genesis pin returned `BLOCKED`.
- ZIP CRC and per-file manifest SHA-256 verification are performed during packaging.

No live blockchain request, live payment credit, production database write, or Android installation was performed by the build environment. The device must retry the original TXID against the original intent after deployment. Do not send a second payment.

## 7. Operator acceptance procedure

1. Back up the active SQLite database before upgrading.
2. Install M5.3.1.41 and restart the NESS SUITE server.
3. Keep `NCH_PAYMENT_CHAIN_IDENTITY_MODE=source-bound`, `NCH_XPUB_ENABLED=1`, `PAYMENT_MIN_CONFIRMATIONS>=1` and `PAYMENT_TX_MAX_AGE_SEC=1800`.
4. Run the packaged read-only audit:

```bash
python scripts/audit_payment_intent_binding.py \
  --intent-id "enlNRqKeg8nRpw-gvX_tk9je" \
  --txid "7c7fd30f0d11f65f88c15c114cdf1e408b42e14b35f60d40c215478df54a4eb2"
```

5. It should report `SUMMARY | ELIGIBLE | failed_checks=0` if the active database still matches the supplied snapshot. Before verification, `RECEIPT` may still be absent; the audit itself does not write one.
6. Return to the original TempMail Flash checkout, submit the original TXID once, and inspect the API response. After successful receipt persistence, run the audit again; it should report `RECEIPT | FOUND_EXACT` and show 81 NCH received. Confirm TempMail Flash entitlement separately.

The receipt can be durable even if provisioning later fails. In that case, only the same original TXID, intent and product may resume fulfillment. Never create a replacement intent or send a second transfer to recover the same payment.
