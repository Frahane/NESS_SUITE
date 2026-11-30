# NESS SUITE — NCH xPub Payment-Intent Integration

Original integration date: 2026-11-24  
Status reviewed: **Code integration landed; Account xPub structural validation passed on 2026-11-25; actual address-vector derivation and independent runtime verification remain pending.**

## 1. What changed

The watch-only xPub allocator is no longer an isolated utility. New payment-intent creation has a single persistence path in `payment_intents.py`:

1. Start SQLite with `BEGIN IMMEDIATE`.
2. If `NCH_XPUB_ENABLED=1`, derive the next external receiving address from the configured depth-3 Account xPub using `nch_xpub.py` and the pinned `bip_utils` implementation.
3. Allocate the index monotonically and reserve `(wallet_id, branch=0, derivation_index, address, intent_id)` in `nch_address_allocator`.
4. Persist that same address in `payment_intents.pay_address`, alongside `wallet_id`, `derivation_branch`, `derivation_index` and `address_source='xpub'`.
5. Commit the address reservation and intent together. If any step fails, roll back both.

There is deliberately **no shared-address fallback when xPub mode is enabled**. A missing key, invalid extended key, missing dependency, exhausted index space, uniqueness conflict or database error blocks intent creation.

When `NCH_XPUB_ENABLED=0`, the compatibility path creates a `legacy` intent using `NCH_PAYMENT_ADDRESS`. This mode exists for staged migration and existing deployments; it is not unique-address settlement.

## 2. Integrated payment-intent paths

| Product | Intent creation path | Verification destination |
|---|---|---|
| TempMail | `POST /api/payment/intent` | `payment_intents.pay_address` |
| Burn | `POST /api/payment/intent` | `payment_intents.pay_address` |
| Storage | `POST /api/payment/intent` | `payment_intents.pay_address` |
| SSH Access | `POST /api/ssh/intent` | `payment_intents.pay_address` |
| Wormhole | `POST /api/wormhole/intent` | `payment_intents.pay_address` |
| NESS Voice | `POST /api/voip/payment-intent` | `payment_intents.pay_address` |

Every server-side verification path now obtains the destination from its persisted intent. No verifier in these six checkout families compares the transaction output to the process-wide `NCH_PAYMENT_ADDRESS` constant.

Voice still has a separate hard release gate: `_voip_purchase_binding_ready()` returns `False`. Address binding is integrated in the code, but Voice package sales remain unavailable until the actual wallet vectors, live chain integration, and Voice-specific adversarial acceptance suite are certified.

NESS Pay merchant invoices are intentionally separate: `invoice.py` verifies against the merchant's `pay_to_address`. The suite treasury xPub must never replace a merchant's invoice destination.

## 3. UI behavior

The checkout pages no longer use a globally injected static address as a fallback after an intent request. They display the address returned by that specific successful intent only. A missing address closes/blocks the payment dialog rather than asking the user to send funds to a generic destination.

Non-intent discovery/status responses for SSH and Wormhole no longer expose a static treasury destination. The address is returned only by a payment-intent creation response.

## 4. Database fields and invariants

The `payment_intents` table is extended with:

- `wallet_id TEXT`
- `derivation_branch INTEGER`
- `derivation_index INTEGER`
- `address_source TEXT NOT NULL DEFAULT 'legacy'`

A partial unique index prevents duplicate `(wallet_id, branch, index)` bindings. `nch_address_allocator` separately enforces unique address, intent ID and derivation path. `nch_wallet_registry` permanently binds each logical wallet ID to a SHA-256 fingerprint of one Account xPub and the expected BIP44/coin-8000 profile; the xPub itself is not stored. A wallet ID cannot silently switch keys, and the same xPub cannot be registered under a second wallet ID. Existing allocator rows without a registry binding are rejected for manual migration rather than guessed. Allocation requires an active transaction; the service helper begins `BEGIN IMMEDIATE` before allocation to serialize concurrent requests. Allocated indexes are not recycled after expiry or abandonment. The public intent responses disclose neither wallet ID nor derivation index.

## 5. Configuration and key custody

The project archive deliberately contains no user Account xPub or branch xPubs. Configure the deployment `.env` only after wallet validation:

```dotenv
NCH_XPUB_ENABLED=1
NCH_ACCOUNT_XPUB=<account-level xpub, depth 3>
NCH_XPUB_WALLET_ID=privateness-treasury
```

`NCH_ACCOUNT_XPUB` is public but privacy-sensitive: anyone holding it can derive the account's public address tree and correlate its derived addresses. Keep it out of Git, client bundles, logs, issue trackers and shared ZIP files. Do not provide a seed, mnemonic, xprv or signing key; the application does not need spending authority.

The Account xPub alone is sufficient for production `/0/index` receiving derivation. The standard deployment validator requires only the Account xPub and compares derived `/0/0`, `/0/1` and `/0/2` against all three fixed wallet receive-address vectors. This is the essential correctness proof for the production path. An optional `--stdin-with-branches` / interactive branch check can additionally compare the full `/0` and `/1` BIP32 public-node serializations (depth, parent fingerprint, child index, chain code and public key). Branch xPubs are not required, not requested during standard deployment and never persisted. Inputs are hidden interactively or accepted through a private stdin pipe; the validator never writes keys to disk or logs them.

## 6. Current key-intake status

The user re-supplied the Account xPub from the wallet screenshot on 2026-11-25. The exact current string passed the local structural checks performed in-session: Base58 alphabet/decoding, 82-byte extended-key serialization, Base58Check checksum, xpub version and depth-3 account metadata. This supersedes the earlier rejection of the differently transcribed string from 2026-11-24.

The xPub is not persisted in this repository or archive. This is deliberate: an Account xPub is public but privacy-sensitive because its descendants can be correlated. The deployment `.env` must be configured securely by the operator. The actual cryptographic derivation of `/0/0`, `/0/1` and `/0/2` against all three fixed wallet receive-address vectors has **not** yet been executed; `bip_utils==2.9.3` was unavailable in the isolated build environment. Structural Base58Check validation is not a substitute for those vector comparisons.

Only the depth-3 Account xPub is required for standard receiving-address derivation. The receiving/change branch xPubs remain optional hierarchy-audit inputs and should not be requested again for normal deployment.

## 7. Verification and release boundaries

This integration does **not** yet deliver:

- a persistent address watcher or late-payment reconciliation worker;
- an automated treasury sweep process for the derived receiving addresses;
- a persistent reorg monitor capable of reviewing/reversing a post-credit settlement;
- independent multi-node quorum verification of the PrivateNess chain;
- a live compatibility certification of the actual PrivateNess node/explorer endpoints;
- a full production acceptance run on the deployment environment.

A verification-time canonical-block check is not a substitute for persistent reorg monitoring. Storage's external backend operations also need a durable reconciliation worker for ambiguous outcomes.

## 8. Tests executed in this build environment

- Python compilation: passed.
- `python -m compileall -q .`: passed.
- JavaScript syntax checks (`node --check` on payment checkout clients): passed.
- `bash -n` on both deployment scripts: passed.
- `PYTHONPATH=. pytest -q --disable-warnings --ignore=tests/test_burn_download_quota.py`: **192 passed, 64 subtests passed**.
- Added tests cover atomic intent+address persistence, fail-closed missing/invalid xPub, no fallback to the static address in xPub mode, unique derivation-path constraints, wallet-key fingerprint pinning, refusal of unregistered legacy allocator namespaces, and concurrent allocation serialization. Static architecture guards also assert that all six paid-suite server verification families use the address persisted on their own intent, the six checkout clients consume the intent response rather than a page-global address, and NESS Pay merchant invoices remain separate.
- Full test collection remains blocked because `werkzeug` is not installed (`tests/test_burn_download_quota.py`). It is not reported as a full-suite pass.
- `bip_utils==2.9.3` installation failed because package-network/DNS access is unavailable; real public-key derivation vectors remain pending.

## 9. Release decision

- Intent-to-address binding: **implemented in checkout code paths**.
- xPub mode default: **enabled fail-closed** (`NCH_XPUB_ENABLED=1`); a missing or invalid Account xPub blocks paid-intent creation.
- Account xPub intake: **structurally accepted on 2026-11-25; actual `/0/0..2` address-vector equality remains unverified**.
- NESS Voice package sales: **hard-locked**.
- Production financial activation: **not approved**.

Do not change these gates based solely on unit tests. First validate the exact wallet-derived addresses, confirm the production node/explorer schema, then exercise real payment and recovery cases in staging.
