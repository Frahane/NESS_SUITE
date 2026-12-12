# NESS SUITE M5.3.1.39 — Fast-Finality Payment Verification and Intent-Bound Diagnostics

**Release date:** 2026-12-06  
**Base:** M5.3.1.38 — Payment Checkout Continuity  
**Scope:** NCH/Fiber confirmation policy, exact payment-intent diagnosis, Android/WebView asset freshness.

## Executive result

The first device-side TempMail payment test confirmed that checkout continuity works: reopening the same service operation retained the same xPub address. The subsequent verification attempts returned HTTP 402. A read-only transaction diagnosis established:

- Explorer found the exact TXID and marked it `confirmed`.
- The transaction was included in a canonical block; the canonical inclusion proof passed.
- The computed canonical depth was one confirmation.
- One output matched an address in the permanent xPub intent ledger, identifying a complete `mail / flash` intent with an expected amount of 80 NCH and an output of 81 NCH.
- The ledger record was marked expired at diagnosis time, but complete xPub records are eligible for exact late-payment recovery when all other checks pass.
- The manually supplied `--address` argument did not match an output in the transaction. This is a separate address-comparison discrepancy and must not be hidden by the confirmation-policy correction.

The service rejection was explained by a hard-coded six-confirmation floor, not by a missing transaction or insufficient NCH at the ledger-matched output.

## Root cause

Three locations enforced the six-confirmation minimum regardless of operator configuration:

- `config.py`: `max(6, PAYMENT_MIN_CONFIRMATIONS)` prevented `.env` from lowering the configured value.
- `app.py`: the on-chain verifier independently repeated the same six-confirmation floor.
- `scripts/diagnose_payment_tx.py`: diagnostics independently repeated the same floor.

The network's transaction had already reached a canonical, explorer-confirmed block, but the verifier refused settlement at depth 1 of 6. Repeating the verification quickly could therefore return the same 402 until more blocks were appended.

## Confirmation policy

The default NCH/Fiber policy is now **one canonical confirmation**, not zero confirmations:

1. The explorer must explicitly report `confirmed=true` and `unconfirmed=false`.
2. The exact TXID must be present in the reported canonical block.
3. Chain identity remains source-bound and pinned to the payment intent.
4. The inclusion block is read twice and its hash/timestamp must remain identical.
5. The chain head is read before, during and after verification; rollback or an inconsistent same-height hash fails closed.
6. Computed depth remains `head.seq - block_seq + 1`; depth must be at least one.
7. Intent creation-time binding, TXID age, exact receiving address, required NCH amount, and global TXID anti-replay remain mandatory.

`PAYMENT_MIN_CONFIRMATIONS` remains configurable. Its minimum accepted value is one; operators may raise it to two or more. Setting zero never enables mempool settlement. The policy is explicitly for the PrivateNess Skycoin/Fiber rail; it is not a generic recommendation for unrelated proof-of-work or account-based chains.

Rationale: PrivateNess identifies its NESS/NCH rail as a Skycoin Fiber chain, and Skycoin's published ecosystem description characterizes transaction settlement as approximately ten seconds. A Bitcoin-style six-block floor is therefore not a suitable hard-coded invariant for this network when the verifier already requires confirmed status and repeated canonical inclusion proof. This is a chain-specific operational policy, not a claim that any single explorer response is infallible.

Public technical references:

- https://privateness.network/official-ness-litepaper/
- https://www.skycoin.com/ecosystem/
- https://www.skycoin.com/obelisk/

## Exact intent-bound diagnostic

`scripts/diagnose_payment_tx.py` now accepts `--intent-id` and compares chain outputs directly with the exact `payment_intent_ledger` row. It reports, without disclosing the full receiving address:

- exact target-intent destination match;
- NCH received at that exact destination;
- expected NCH from the permanent intent snapshot;
- whether a manually supplied comparison address equals the target intent address;
- whether the block timestamp is at or after intent creation;
- whether the exact intent is eligible for verification, including the expired-xPub late-recovery rule;
- the actual configured confirmation requirement.

The database is opened in read-only mode. The script never marks an intent paid, claims a TXID, allocates an xPub index or activates a service.

Example for the reported intent:

```bash
python scripts/diagnose_payment_tx.py \
  --intent-id enlNRqKeg8nRpw-gvX_tk9je
```

To compare the address copied from the UI as well, add `--address "<exact-address-from-ui>"`. A mismatch between the UI string and the permanent intent address is reported explicitly rather than being confused with the amount check.

## UI cache correctness

The payment verification JavaScript URL was still `app.js?v=14`. That allowed a previously cached Android/WebView asset to survive a server update and potentially show an outdated generic failure instead of the current HTTP 402 message. The page now references `app.js?v=15`. Dynamic HTML responses now use `Cache-Control: no-store, private, max-age=0` and `Pragma: no-cache`, so the installed app shell must fetch the current asset references after deployment.

## Files changed

- `config.py`
- `app.py`
- `scripts/diagnose_payment_tx.py`
- `.env.example`
- `scripts/deploy-user.sh`
- `scripts/deploy-vps.sh`
- `templates/index.html`
- `docs/PAYMENTS.md`
- `README.md`
- `redteam/engine/probes/p_payments.py`
- `tests/test_nch_payment_verification.py`
- `tests/test_payment_security.py`
- `tests/test_payment_intent_error_ui.py`
- `tests/test_diagnose_payment_tx.py` (new)

## Validation

- Broad Python suite: **648 passed, 12 skipped, 80 subtests passed**.
- The full collection attempt was blocked by the environment's missing `werkzeug.test`; the broad suite was rerun with only `tests/test_burn_download_quota.py` excluded.
- Focused payment, intent, security and recovery suite: **87 passed**.
- Node verification UI and checkout runtime suites: **2 test files passed**, including 12 checkout runtime assertions.
- Python bytecode compilation: `config.py`, `app.py`, `scripts/diagnose_payment_tx.py` and the new diagnostic test module passed.
- JavaScript syntax check: `static/js/app.js` passed.
- Exact intent diagnostic tests cover correct destination/amount matching, a wrong manually supplied address and byte-for-byte read-only database behavior.

No live payment was credited during the build. No test bypasses the chain proof, intent/address binding, amount threshold, age check, owner binding or TXID anti-replay. The real transaction still needs a device-side retry against its original intent and original TXID after deployment.

## Operational invariants

- Never send a second payment because verification returned 402 or the screen was reloaded.
- Keep the exact original TXID and exact original intent.
- Never accept a transaction solely because it belongs to the treasury wallet; it must match the exact intent's receiving address.
- Never lower the policy to zero confirmations.
- Never credit from amount resemblance or a manually supplied address that differs from the intent snapshot.
- Keep NESS Pay / Invoice merchant pay-to addresses separate from the suite xPub treasury allocator.
