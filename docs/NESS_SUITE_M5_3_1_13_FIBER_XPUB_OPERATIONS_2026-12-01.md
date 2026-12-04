# NESS SUITE M5.3.1.13 — Fiber xPub and chain operations

## Scope

This release adds direct Skycoin/Fiber node selection, immutable chain identity on every new NCH payment intent, and a safer recovery-secret presentation in the NESS BURN Developer Platform.

It does **not** contain a wallet xPub, seed, private key, or any user credential. The deployment operator must configure the account-level xPub in the private `.env` file and validate it locally before opening payments.

## Payment architecture

Three independent values have separate jobs:

1. `NCH_ACCOUNT_XPUB` derives unique watch-only receiving addresses. It does not identify a blockchain and cannot spend funds.
2. With `NCH_NODE_URL` empty, `NESS_EXPLORER_URLS` selects the public PrivateNess Explorer JSON API. This is the normal deployment mode and requires no local daemon. `NCH_NODE_URL` is an optional advanced alternative when an operator actually has a reachable Fiber node.
3. `NCH_CHAIN_GENESIS_HASH` pins the selected source to the exact chain identity. It is the `block_hash` of sequence 0, not a ticker or a guessed constant.

Health metadata is checked against the expected coin name, ticker, and coin-hours ticker. The verifier reads the sequence-0 block, transaction, inclusion block and head from the same explorer/node origin. A transaction from one mirror is never combined with canonical block data from another source. Direct-node mode does not automatically fail over to explorers; leave `NCH_NODE_URL` empty to use the public Explorer API.

New payment intents and merchant invoices snapshot the configured genesis hash. Settlement checks the stored snapshot against the currently selected chain source. A request created on one Fiberchain cannot be silently settled against another. Legacy intents/invoices whose migration left the chain identity null fail closed and must be recreated.

## Normal operation: public PrivateNess Explorer API (no daemon required)

For deployments without a self-hosted PrivateNess node, leave `NCH_NODE_URL` empty and use the public Explorer JSON API configured by `NESS_EXPLORER_URLS`:

```dotenv
NCH_NODE_URL=
NESS_EXPLORER_URLS=https://ness-explorer.magnetosphere.net
NCH_CHAIN_GENESIS_HASH=
NCH_CHAIN_EXPECTED_COIN_NAME=privateness
NCH_CHAIN_EXPECTED_TICKER=NESS
NCH_CHAIN_EXPECTED_HOURS_TICKER=NCH
```

Discover and pin the actual genesis hash from the selected public explorer without installing or running a daemon:

```bash
python scripts/inspect_nch_chain.py --write-dotenv
```

The read-only inspector checks `/api/health` and `/api/block?seq=0&verbose=1`, confirms the expected PrivateNess / NESS / NCH identity, rejects HTML-only endpoints, cross-origin redirects and disagreeing mirrors, then atomically writes the exact sequence-0 `genesis_hash` into `.env`. It never queries a wallet or touches xPub material. Run it from the Termux device/server that will host Flask so it tests the same network path as the application.

`NESS_EXPLORER_URLS` can contain comma-separated HTTPS Explorer API origins. Add a second mirror only after the inspector confirms it exposes the same JSON API and exact same genesis. The known `explorer.privateness.network` browser frontend was previously observed returning HTML at `/api/health`; do not configure it as an API mirror until this is re-tested and corrected.

## Optional advanced mode: direct Fiber node

`NCH_NODE_URL` remains available for a future operator-controlled node. Set it to the exact node origin (no `/api/v1/...` suffix) only when that node is reachable from Flask. Direct node mode uses `/api/v1/health`, `/api/v1/transaction` and `/api/v1/block`, and is not required for normal operation. For production, use HTTPS. A local example (`http://127.0.0.1:6660`) is valid only if a daemon is actually running on the same device. When no node is operated, do not set this value.

If you change `NCH_NODE_URL` to a different Fiberchain, repeat the inspection and replace the expected metadata and genesis hash together. Pending intents/invoices bound to the previous genesis are intentionally not portable: let them expire or recreate them on the selected chain.

## Configure the watch-only account xPub

Production uses the **BIP44 Account xPub at depth 3**:

```text
m/44'/8000'/0'
```

The app derives receiving addresses from `/0/0`, `/0/1`, `/0/2`, and onwards. It does not accept a depth-4 branch xPub in place of the account xPub. It never needs a seed, mnemonic, xprv, private key, signing key, or wallet file.

Configure locally in `.env`:

```dotenv
NCH_XPUB_ENABLED=1
NCH_ACCOUNT_XPUB=PASTE_ACCOUNT_LEVEL_XPUB_LOCALLY
NCH_XPUB_WALLET_ID=privateness-treasury
```

Then validate from the terminal on the deployment device:

```bash
python scripts/validate_nch_xpub.py
```

The validator first loads `NCH_ACCOUNT_XPUB` from the private `.env` without displaying it. If the field is empty, it requests the Account xPub through a hidden prompt. It checks the three reference receive addresses and prints only PASS/FAIL, never the xPub or derived address list. The original three references are already stored in `nch_xpub_vectors.py`, so all three `NCH_XPUB_VECTOR_0..2` fields may remain empty. If migrating to a different wallet, set all three to that account's first three external receive addresses (/0/0, /0/1, /0/2); never mix them with addresses from another wallet. A mismatch must be resolved with the wallet derivation profile before enabling payments.

An xPub cannot spend funds, but it can reveal all addresses and transaction history associated with that derivation tree. Keep it on the server only. Do not put it in a screenshot, issue tracker, source code, chat, or log. The allocator stores only a SHA-256 fingerprint and the address/index mapping.

`NCH_XPUB_ENABLED=1` is the fail-closed default. If the xPub is absent, invalid, or does not derive the expected addresses, payment-intent creation fails. There is no silent fallback to a shared treasury address.

## Merchant invoices are intentionally different

NESS Pay merchant invoices continue to use the merchant's explicit `pay_to_address`. They must not be replaced by the platform treasury xPub: that would route merchant funds to the wrong owner. The invoice now records the configured chain genesis and verifies the invoice payment on that exact Fiberchain.

## Recovery secret UI

The NESS BURN Developer Platform now masks the license recovery secret in both the management input and the one-time issuance panel. Each location has an explicit Show/Hide control; the one-time panel has a dedicated copy action and guidance to store the secret offline. The value is cleared when a new operation starts or the license is revoked.

A recovery secret visible in a screenshot, screen recording, shared support ticket, or public message must be treated as compromised. Revoke the affected license and issue a replacement; do not reuse the exposed credential.

## Go-live gates

Do not enable sales until all of the following are true:

- `inspect_nch_chain.py --write-dotenv` reports the intended PrivateNess coin metadata and pins the sequence-0 hash from the public explorer (no daemon required).
- `NCH_CHAIN_GENESIS_HASH` matches the exact public explorer sequence-0 block hash.
- `validate_nch_xpub.py` passes against the real account xPub and the three wallet reference addresses.
- The Flask app starts with the deployed `.env`; run the project's actual HTTP route tests in that environment.
- A controlled staging payment is observed through the selected public Explorer API (or explicitly configured node), reaches the configured confirmation floor, and activates exactly one intent.
- A payment on another Fiberchain is rejected, as is an old/unbound intent.

This source delivery does not claim that the public explorer endpoint, discovered genesis hash, wallet xPub, or staging payment have been live-validated. Those checks must be run from the operator's actual Termux/server environment.
