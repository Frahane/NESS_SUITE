# NCH payment safety refinement — 2026-11-24

This release extends the previous explorer/anti-replay hardening with the first complete code connection between the xPub allocator and paid product payment-intent creation.

## Implemented in this refinement

1. The central `payment_intents.py` service uses `BEGIN IMMEDIATE` to reserve a receiving address and insert the corresponding intent atomically.
2. It writes the reserved address to `payment_intents.pay_address`, together with wallet ID, external branch, derivation index and address source.
3. TempMail, Burn, Storage, SSH Access, Wormhole and NESS Voice creation paths use this helper.
4. All six product verification families read their expected destination from the persisted intent row.
5. Checkout UI no longer falls back to a global static address after an intent creation failure.
6. The xPub-enabled path is fail-closed: no missing-key, missing-dependency or derivation-error fallback to `NCH_PAYMENT_ADDRESS`.
7. The legacy shared-address path remains explicitly available only when `NCH_XPUB_ENABLED=0`, for staged migration and old deployments.
8. Merchant invoices remain outside this treasury allocator and keep their merchant-specific payment destination.

The core explorer verification remains bound to the configured node response and canonical block checks: transaction identity, block inclusion, current head, confirmation depth, timestamp bounds, output address and NCH hours are independently checked. The default minimum remains six confirmations. TXID claims are globally unique and permanent.

## Database invariants

The payment-intent table now carries `wallet_id`, `derivation_branch`, `derivation_index` and `address_source`. A partial unique index rejects duplicate wallet/branch/index assignments. `nch_address_allocator` enforces its own uniqueness on address, intent, and derivation path. `nch_wallet_registry` pins the wallet namespace to one SHA-256 Account xPub fingerprint and the BIP44/coin-8000 profile without storing the xPub. It rejects key rotation under the same ID, duplicate IDs for one xPub, and pre-existing unregistered allocations. Public payment-intent responses no longer disclose derivation indexes. Expired or abandoned allocated addresses are not recycled.

## Key-intake result — structural validation passed, vector validation pending

The user re-supplied the Account xPub from the wallet screenshot on 2026-11-25. Its Base58Check checksum, 82-byte extended-key serialization, xpub version and depth-3 account metadata passed the local structural checks performed in-session. This supersedes the earlier rejection of the differently transcribed string from 2026-11-24.

The public key strings are intentionally not copied to source, tests, docs, logs or the release archive. The deployment validator requires only the Account xPub and must still prove the `/0/0`, `/0/1` and `/0/2` derivations against all three wallet-address vectors using the pinned BIP32 library. Receiving/change branch xPubs remain optional supplemental checks. Structural validation alone does not prove that the three derived Skycoin addresses match the wallet.

## Validation executed

- Python compilation: passed.
- JavaScript syntax checks: passed.
- Deployment shell syntax checks: passed.
- `PYTHONPATH=. pytest -q --disable-warnings --ignore=tests/test_burn_download_quota.py`: **192 passed, 64 subtests passed**.
- Full pytest collection is still blocked by missing `werkzeug` for `tests/test_burn_download_quota.py`; this is not a full-suite pass.
- `bip_utils==2.9.3` could not be installed because package network/DNS is unavailable. Actual Account xPub → `/0/0..2` derivation is therefore still pending.

## Release boundaries

`NCH_XPUB_ENABLED=1` is the fail-closed default; the legacy shared-address path requires explicit opt-out. NESS Voice paid sales remain hard-locked. This release does not add a persistent chain reorg watcher, late-payment reconciliation worker, treasury sweeper, independent multi-node quorum, or Storage backend reconciliation worker. Live PrivateNess endpoint compatibility and production acceptance are not certified.

See `docs/NCH_XPUB_PAYMENT_INTENT_INTEGRATION_2026-11-24.md` for the exact route and configuration contract.
