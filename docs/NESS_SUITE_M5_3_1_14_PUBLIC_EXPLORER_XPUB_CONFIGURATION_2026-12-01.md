# NESS SUITE — M5.3.1.14

## Public Explorer-First Payments & xPub Configuration Clarification

**Date:** 2026-12-01  
**Baseline:** M5.3.1.13 — xPub Payment Engine & Fiber Chain Identity Hardening  
**Delivery status:** Source delivered; live Explorer and wallet qualification must still run from the deployment environment.  
**Production:** Not authorized by this release.

---

## 1. Executive decision

NESS Suite must not require the operator to run a PrivateNess daemon. The public PrivateNess Explorer JSON API is now the documented and default chain source whenever `NCH_NODE_URL` is blank. A direct Fiber node remains an optional advanced mode for a future operator who has an independently reachable node.

The previous release contained the explorer transport path, but its operational guide and the user's dotenv example led toward a local daemon. M5.3.1.14 removes that ambiguity, adds a chain-source inspector that works without a daemon, and makes the xPub wallet-reference variables functional.

The intended architecture is:

```text
NESS Suite Payment Engine
        |
        +-- normal: public PrivateNess Explorer API
        |       NESS_EXPLORER_URLS
        |       /api/health
        |       /api/transaction
        |       /api/block
        |
        +-- optional: operator-controlled Fiber node
                NCH_NODE_URL
                /api/v1/health
                /api/v1/transaction
                /api/v1/block
```

When a direct node is explicitly configured, the verifier remains pinned to that node and does not silently mix in explorer results. To use the public explorer, leave `NCH_NODE_URL` empty.

## 2. Environment corrections

### 2.1 Explorer API is the normal mode

The `.env.example` and `config.py` defaults now contain only the known historical JSON API base:

```dotenv
NESS_EXPLORER_URLS=https://ness-explorer.magnetosphere.net
NCH_NODE_URL=
```

`explorer.privateness.network` is not included by default. The project's previous probe record observed an HTML SPA response at `/api/health`, not the JSON object required by payment settlement. A browser-facing site is not a usable API failover merely because it is branded as an explorer.

Additional mirrors may be appended as comma-separated HTTPS origins only after they pass the new inspector and return the same API contract, chain identity and genesis hash. If two responding API mirrors disagree, the inspector refuses to select one.

### 2.2 Duplicate `NCH_NODE_URL` prevention

The user's supplied dotenv fragment defined `NCH_NODE_URL` twice, once empty and once as `http://127.0.0.1:6660`. The second setting could select a node that is not running. The new inspector detects duplicate critical chain settings and stops before contacting any source.

For a no-daemon deployment, the private `.env` must contain exactly one:

```dotenv
NCH_NODE_URL=
```

Do not put `http://127.0.0.1:6660` there unless a Fiber daemon is actually running on the same host as Flask.

## 3. Genesis discovery without a node

`NCH_CHAIN_GENESIS_HASH` is still mandatory for payment-intent creation and settlement. It pins every payment request to the chain's exact sequence-0 `block_hash`; it must not be guessed from a ticker or copied from another Fiberchain.

New command:

```bash
python scripts/inspect_nch_chain.py --write-dotenv
```

When `NCH_NODE_URL` is blank, the script:

1. Reads the configured `NESS_EXPLORER_URLS` in priority order.
2. Requires an HTTPS origin, without credentials, URL path, query or fragment.
3. Calls `/api/health` and requires the coin name, coin ticker, coin-hours ticker and canonical head metadata.
4. Calls `/api/block?seq=0&verbose=1` and requires sequence `0` plus a 64-character hexadecimal `block_hash`.
5. Checks the configured expected identity values (`privateness`, `NESS`, `NCH`).
6. Rejects HTML/non-JSON responses, HTTP redirects, endpoint changes, malformed genesis data and mirrors with conflicting genesis hashes.
7. If `NCH_CHAIN_GENESIS_HASH` is already set, refuses to overwrite a mismatch automatically.
8. With `--write-dotenv`, atomically writes the discovered hash into the private `.env`, preserves all other lines and enforces file mode `0600`.

The inspector never opens wallet files and never reads an xPub, seed, mnemonic or private key. It should be run from the same Termux/server environment that runs Flask because it tests that environment's actual DNS and outbound HTTPS path.

The source-audit container could not resolve the public explorer host because outbound DNS was unavailable. The inspector therefore received mocked-transport tests only in this build; live endpoint availability is explicitly **not certified** by this delivery.

## 4. xPub reference-vector configuration

The original three wallet receiving-address references remain in `nch_xpub_vectors.py`:

- `/0/0`
- `/0/1`
- `/0/2`

The user's `NCH_XPUB_VECTOR_0`, `_1`, `_2` variables previously had no effect. They are now supported by the validator and production preflight.

Rules:

- If all three variables are empty, the validator uses the three original project-pinned references.
- If a different treasury wallet is used, configure **all three** variables to the first three external receive addresses for the same Account xPub.
- Do not supply change addresses (`/1/*`), addresses from another account, or mixed-wallet values.
- A partial set or duplicate references fails closed. The system never combines built-in and custom vectors.
- These values are public receiving addresses used only to validate derivation. They are not runtime payment destinations and are not private keys.

The `.env` section is:

```dotenv
NCH_XPUB_ENABLED=0
NCH_ACCOUNT_XPUB=
NCH_XPUB_WALLET_ID=privateness-treasury
NCH_XPUB_VECTOR_0=
NCH_XPUB_VECTOR_1=
NCH_XPUB_VECTOR_2=
```

Keep `NCH_XPUB_ENABLED=0` temporarily while no Account xPub has been configured and validated. After the Account xPub is placed in `.env` and the validator reports PASS, set `NCH_XPUB_ENABLED=1` and restart Flask. With xPub mode enabled, a missing or invalid key blocks new paid intents; there is no silent legacy-address fallback.

### Validator command

```bash
python scripts/validate_nch_xpub.py
```

The validator now reads `NCH_ACCOUNT_XPUB` from the private `.env` without displaying it. If it is empty, an interactive terminal prompt requests the Account xPub with hidden input. It then uses the built-in vectors or the complete set of `.env` overrides. Its output reveals only the vector source and PASS/FAIL; it does not print the xPub or derived address list.

Required key: the BIP44 Account xPub at depth 3, `m/44'/8000'/0'`. Never provide a seed, mnemonic, xPrv, private key or wallet backup file.

The production allocator still derives unique `/0/index` addresses and stores only the address/index relationship and a one-way xPub fingerprint. The account xPub remains server-side because it can reveal the account's public address tree and transaction history.

## 5. NESS Pay and other payment paths

All existing payment intents and merchant invoices remain chain-genesis-bound. The explorer mode does not change their payment destination logic:

- Suite products use their own persisted per-intent treasury destination (xPub mode) or explicitly configured legacy destination.
- NESS Pay merchant invoices continue to use the merchant's own `pay_to_address`; the treasury xPub must never replace it.
- Transaction, inclusion block, head and genesis proof remain pinned to the same source origin.
- A pending intent created on another chain or without a genesis snapshot is rejected; it must be recreated rather than silently re-bound.

## 6. Qualification

### Python

```text
486 passed, 9 skipped, 79 subtests passed
```

Command:

```bash
PYTHONPATH=. pytest -q --disable-warnings --ignore=tests/test_burn_download_quota.py
```

The 9 skipped tests are:

- 7 Flask-dependent public API tests: Flask is not installed in this source-audit container.
- 2 browser smoke tests: managed Chromium blocks local test pages.

`tests/test_burn_download_quota.py` was excluded from collection because `werkzeug.test` is unavailable in this container. It is not counted as a pass. The user's working Flask/Werkzeug environment must run that module and the HTTP route suite.

### JavaScript and static checks

- 5/5 Node test files passed.
- `node --check static/js/burn.js` passed.
- `node --check static/js/ness-suite-runtime.js` passed.
- Python compileall passed.
- `.env.example` contract passed: no duplicate keys, exactly one blank `NCH_NODE_URL`, public explorer default configured.
- Added chain-inspector tests cover explorer mode without a daemon, optional direct-node mode, HTML endpoint rejection, identity mismatch, conflicting mirrors, configured genesis mismatch, duplicate dotenv keys, atomic private dotenv updates, and redirect refusal.
- Added xPub vector tests cover built-in references, complete dotenv override, partial-vector rejection and duplicate-vector rejection.

### Not claimed

This source delivery does not claim:

- A live HTTP 200 from the public Explorer API in the user's runtime.
- A verified genesis hash from the user's live endpoint.
- A derivation PASS against the user's actual Account xPub (the audit container lacks `bip_utils==2.9.3` and the user's `.env` is intentionally not included).
- A real NCH staging payment or production settlement.

## 7. Operator procedure

1. In `.env`, remove the duplicate node line and leave exactly `NCH_NODE_URL=`.
2. Set `NESS_EXPLORER_URLS=https://ness-explorer.magnetosphere.net`.
3. Run `python scripts/inspect_nch_chain.py --write-dotenv`; confirm the output says `public-explorer`, `privateness`, `NESS`, `NCH`, then confirm `NCH_CHAIN_GENESIS_HASH` was written.
4. Put only the depth-3 Account xPub into `NCH_ACCOUNT_XPUB` locally. Leave `NCH_XPUB_VECTOR_0..2` empty if using the original wallet references; otherwise provide the three matching `/0/0..2` receive addresses.
5. Run `python scripts/validate_nch_xpub.py` and require PASS.
6. Only then set `NCH_XPUB_ENABLED=1`, restart Flask, and run the actual HTTP route tests.
7. A controlled NCH staging payment is still required before any production sales activation.

**Release decision:** normal no-daemon explorer operation is now explicitly supported in code and configuration. Commercial payment activation remains blocked until the live Explorer, genesis, real xPub vectors and staging payment are verified in the user's environment.
