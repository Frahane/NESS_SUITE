# NCH xPub engine — implementation status (2026-11-24)

The original watch-only derivation and SQLite allocator foundation in `nch_xpub.py` is now connected to a centralized payment-intent persistence path in `payment_intents.py`.

## Implemented

- Strict Base58Check parsing of standard xpub serialization.
- Depth-3 Account xPub enforcement and account 0' profile check.
- Public BIP32 secp256k1 external-branch derivation `/0/index` through pinned `bip_utils==2.9.3`.
- Skycoin/PrivateNess version-0 address encoding.
- Monotonic per-wallet receiving-address allocation with unique address, intent and wallet/branch/index constraints.
- A durable wallet registry pins each wallet ID to one Account xPub fingerprint and BIP44/coin-8000 profile without storing the xPub; it blocks silent key changes and unsafe legacy allocator migrations.
- A hidden-input validator verifies the Account xPub directly against all three `/0/0..2` wallet address vectors. Optional `--stdin-with-branches` mode can additionally verify `/0` and `/1` branch serializations; branch xPubs are not required by the deployment flow. It prints neither keys nor derivation metadata.
- New payment intents persist their reserved address, wallet ID, branch, index and address source in the same `BEGIN IMMEDIATE` transaction as the allocator reservation.
- TempMail, Burn, Storage, SSH Access, Wormhole and NESS Voice intent-creation paths call the shared persistence helper.
- Their verifiers use the address loaded from the server-side intent record, never a browser-supplied address or the global static address.
- Checkout UI no longer falls back to a page-wide shared address if intent creation returns no address.
- Public payment responses do not expose wallet IDs or monotonically increasing derivation indexes.
- Production deployment scripts now default to unique xPub mode, prompt for the minimum required Account xPub without echo, validate `/0/0..2` against the three wallet vectors, and persist only the Account xPub; optional branch-xPub hierarchy validation remains available. Legacy shared-address mode requires an explicit operator choice.
- In xPub mode, missing/invalid key material or derivation failure blocks the intent; no shared-address fallback is permitted.
- No xPub, seed, mnemonic or xprv is embedded in the archive.

NESS Pay merchant invoices remain separate and continue to use the merchant-provided `pay_to_address`.

## Rollout state

`NCH_XPUB_ENABLED=1` is now the application and `.env.example` default. A missing or invalid Account xPub/dependency therefore blocks new paid-intent creation instead of silently using a shared address. Operators must set `NCH_XPUB_ENABLED=0` explicitly and configure `NCH_PAYMENT_ADDRESS` only when deliberately choosing the legacy compatibility mode. Existing deployments whose `.env` omits the flag will now fail closed until an Account xPub is configured; pending legacy intents remain verified against their stored destination.

The Account xPub re-pasted in the 2026-11-24 conversation failed Base58Check and cannot be used. The receiving-branch candidate decoded to 83 instead of 82 bytes; the change-branch candidate has a valid checksum but cannot be linked to the invalid Account candidate. Branch xPubs are optional for deployment. The earlier audit's contrary validation statement is withdrawn. No key was copied into the project.

The actual wallet address vectors also remain unexecuted: `bip_utils==2.9.3` could not be installed in the isolated environment due unavailable package-network access. Do not activate xPub mode until the Account xPub is corrected and `/0/0..2` matches all three wallet references byte-for-byte.

## Not yet production-certified

- Live PrivateNess endpoint compatibility has not been validated.
- No persistent reorg/late-payment reconciliation watcher exists.
- No automated sweep procedure for funds accumulated on derived receiving addresses exists.
- Independent multi-node consensus verification is not implemented.
- NESS Voice paid-minute sales remain protected by `_voip_purchase_binding_ready() == False`.
- Storage external backend reconciliation still needs a durable worker.

See `docs/NCH_XPUB_PAYMENT_INTENT_INTEGRATION_2026-11-24.md` for the route map, DB invariants, key custody, current blocker and release criteria.


## Wallet-key validation status (2026-11-24)

The three public extended-key strings re-pasted in the current session were checked without persisting them: the Account candidate fails Base58Check, the receiving-branch candidate decodes to 83 bytes instead of the standard 82, and the change branch cannot be linked to the supplied Account candidate. The validator therefore rejects this set. Re-export/copy the values before deployment; do not bypass validation.


## 2026-12-01 operator configuration clarification

The three original wallet receive-address references remain in `nch_xpub_vectors.py`. The optional `.env` keys `NCH_XPUB_VECTOR_0`, `NCH_XPUB_VECTOR_1`, and `NCH_XPUB_VECTOR_2` are now wired into the validator and production preflight:

- Leave all three empty to use the three original project-pinned references.
- When migrating to another treasury wallet/account, set all three to the first three external receive addresses for that exact Account xPub (`/0/0`, `/0/1`, `/0/2`).
- Partial values or duplicates fail closed. The validator never mixes built-in and operator-provided addresses.
- The vectors are public receiving addresses, not private keys. They are validation-only and are not used to select runtime payment destinations.

The validator now loads `NCH_ACCOUNT_XPUB` from the private `.env` automatically (without displaying it) and can still accept one-off hidden input when no key is configured.
