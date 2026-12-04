# NESS SUITE — M5.3.1.13

## NESS BURN Recovery UX, xPub Activation Path & Fiber Chain Identity Hardening

**Date:** 2026-12-01  
**Baseline:** M5.3.1.12 — Transactional & Runtime Assurance  
**Release status:** Source delivered; live wallet/node qualification still required.  
**Production:** Not authorized by this release.

---

## 1. Executive result

M5.3.1.13 does not replace the existing watch-only xPub allocator. It closes the operational gaps around it:

- The app can query a selected Skycoin/Fiber node directly through its versioned API.
- Each new payment intent and merchant invoice is permanently bound to the exact genesis block hash of the selected chain.
- A chain switch cannot silently redirect an already-created payment request to another Fiberchain.
- Cross-origin, path-changing, and query-changing redirects from a pinned chain endpoint are rejected.
- Production preflight now requires the expected coin name, coin ticker, coin-hours ticker, HTTPS node/explorer origin, and exact genesis pin.
- The NESS BURN license recovery secret is masked by default in both its input and one-time issuance panel, with explicit Show/Hide and Copy controls.

The application still needs the operator's actual Account xPub and a reachable node URL/genesis pin. No wallet credential or live node detail was fabricated for this source delivery.

## 2. Fiber node selection and identity

### Direct node mode

New dotenv settings:

```dotenv
NCH_NODE_URL=
NCH_CHAIN_GENESIS_HASH=
NCH_CHAIN_EXPECTED_COIN_NAME=privateness
NCH_CHAIN_EXPECTED_TICKER=NESS
NCH_CHAIN_EXPECTED_HOURS_TICKER=NCH
```

`NCH_NODE_URL` accepts an HTTP(S) **origin only**; user-info, path, query, and fragment are rejected. In direct mode, the app maps its internal explorer contract to:

- `/api/v1/health`
- `/api/v1/transaction`
- `/api/v1/block`

No mirror failover occurs in direct-node mode. If the selected node is down or returns an unexpected response, settlement fails closed.

A controlled local development node may use `http://127.0.0.1:6660` when it is reachable from the Flask runtime. Production preflight requires HTTPS; use a properly configured HTTPS reverse proxy for a remote node and do not expose an unauthenticated node API directly.

### Chain identity check

Before a payment can settle, the verifier:

1. Requires an exact 64-character lowercase hexadecimal `NCH_CHAIN_GENESIS_HASH`.
2. Checks that the payment intent's stored genesis snapshot is present and equals the currently configured hash. A missing or different snapshot returns a conflict; it does not inherit the new node's identity.
3. Reads `/api/v1/health` from the same source origin and validates coin name/display name, ticker, and coin-hours ticker against the expected dotenv values.
4. Reads sequence 0 from that same node and requires the returned block hash to equal the configured genesis hash.
5. Continues transaction, inclusion-block, and head verification against that pinned node.
6. Rejects a redirect that changes the origin, endpoint path, or query string.

The operator can inspect a node using:

```bash
python scripts/inspect_nch_node.py
```

This script is read-only: it inspects health metadata and the genesis block only. It never reads wallet files, xPubs, seeds, or private keys.

## 3. xPub activation and address allocation

The existing allocator remains watch-only and account-level. The production input is the BIP44 Account xPub at depth 3:

```text
m/44'/8000'/0'
```

The allocator derives `/0/0`, `/0/1`, `/0/2`, and subsequent receiving addresses. It persists the wallet identifier, derivation path/index, assigned address, and an xPub fingerprint; it does not persist the xPub itself. If xPub mode is enabled and key material is missing, invalid, or inconsistent with the wallet registry, payment-intent creation fails. There is no silent shared-address fallback.

Configure on the server only:

```dotenv
NCH_XPUB_ENABLED=1
NCH_ACCOUNT_XPUB=
NCH_XPUB_WALLET_ID=privateness-treasury
```

Validate the key locally with the hidden interactive prompt:

```bash
python scripts/validate_nch_xpub.py
```

The validation tool checks the account xPub against the three known receive-address vectors in `nch_xpub_vectors.py`. It does not print the xPub or derived addresses. An xPub cannot spend funds, but it can disclose address and transaction history; it must remain server-side and must not be sent in screenshots, chat, issue trackers, or logs.

**Uncompleted external proof:** the runtime used for this source audit does not contain `bip_utils`; network installation was unavailable. Consequently, the actual wallet xPub could not be compared with the stored wallet address vectors here. The project's `requirements.txt` pins `bip_utils==2.9.3`; the operator must run the validator in the working Termux/server environment before opening payment creation.

## 4. Cross-product chain binding

All payment-intent settlement paths now pass the intent's stored genesis snapshot into the common verifier:

- NESS TempMail and shared suite payment routes
- NESS Burn
- NESS Burn Developer API
- NESS Storage
- EmerSSH / SSH Access
- NESS Wormhole
- NESS Voice
- NESS Pay merchant invoices

Merchant invoices intentionally keep the merchant's own `pay_to_address`; they are not redirected to the platform treasury xPub. They now also store the chain genesis snapshot and verify against that snapshot.

Existing pending rows migrated from earlier versions may contain `chain_genesis_hash = NULL`. Those rows fail closed and must be recreated on the selected network; automatically assigning the current genesis would weaken the chain-switch barrier.

Payment amount parsing in payment-intent and invoice creation was also tightened to reject booleans, floats, and lossy integer coercions.

## 5. Recovery-secret UX

The BURN Developer Platform now:

- Masks the license recovery secret by default in the management form.
- Masks the one-time issued secret in the recovery panel.
- Provides explicit Show/Hide controls with `aria-controls` and `aria-pressed` state.
- Provides a dedicated Copy action and offline-storage guidance.
- Resets visibility when sensitive values are cleared and clears one-time values when starting a new operation or revoking the license.

A secret displayed in a screenshot must be treated as compromised. The credential shown in the user's supplied screenshot should be revoked/replaced; it must not be reused.

## 6. Qualification results

### Python

```text
467 passed, 9 skipped, 79 subtests passed
```

Command:

```bash
python -m pytest -q --ignore=tests/test_burn_download_quota.py
```

The full unfiltered pytest collection cannot start in this audit container because `tests/test_burn_download_quota.py` imports `werkzeug.test`, while Werkzeug is absent from this container. This is an environment limitation of this audit run, not a claim about the user's Termux installation. That one module remains unqualified here and should be run in the user's environment where Flask/Werkzeug are installed.

Eight multiprocessing `fork()` deprecation warnings were emitted by the existing cross-process rate-limiter tests; they did not fail tests and are not related to xPub/chain verification.

### JavaScript / syntax

- All 10 existing `.mjs` / `.js` test scripts exited successfully.
- 29 `node:test` subtests passed across the TAP-based suites.
- `node --check static/js/burn.js` passed.
- `py_compile` passed for all modified Python modules and operator scripts.

### Not claimed as completed

This release does **not** claim:

- A successful comparison against the user's real account xPub.
- A live connection to the user's PrivateNess node.
- Confirmation of the real PrivateNess genesis hash from the user's node.
- A real NCH staging payment, webhook delivery, or production settlement.
- A full Flask/Werkzeug route run in this audit container.

## 7. Operator activation sequence

1. Set `NCH_NODE_URL` to the exact PrivateNess node origin reachable from the Flask process. For a node running on the same device, the documented local origin is `http://127.0.0.1:6660`; for a remote production node, configure HTTPS.
2. Run `python scripts/inspect_nch_node.py` and confirm the returned coin metadata is Privateness / NESS / NCH.
3. Copy the returned sequence-0 `genesis_hash` exactly into `NCH_CHAIN_GENESIS_HASH`.
4. Set `NCH_CHAIN_EXPECTED_COIN_NAME=privateness`, `NCH_CHAIN_EXPECTED_TICKER=NESS`, and `NCH_CHAIN_EXPECTED_HOURS_TICKER=NCH`.
5. Set `NCH_XPUB_ENABLED=1`, enter the depth-3 Account xPub in the private `.env`, and run `python scripts/validate_nch_xpub.py` locally.
6. Restart the Flask app and run the HTTP/integration test suite in that environment.
7. Make a controlled staging payment on the selected chain and verify that it activates exactly one intent. Confirm a payment on a different Fiberchain and an old/null-genesis intent are rejected.
8. Keep all sale switches disabled until the above checks and backup/recovery checks pass.

Never send a seed, mnemonic, xprv, private key, full wallet file, or recovery secret to the development conversation. The account xPub should also remain local because it is privacy-sensitive.
