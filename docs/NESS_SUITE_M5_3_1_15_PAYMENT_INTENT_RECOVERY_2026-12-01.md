# NESS SUITE — M5.3.1.15
## Payment Intent Recovery & PrivateNess Chain Source Resilience

**Release date:** 2026-12-01  
**Baseline:** M5.3.1.14 Public Explorer xPub Configuration  
**Status:** Source delivered; runtime validation on the operator's Termux environment is still required. Production sales are not globally approved by this release.

## 1. Incident summary

The shared payment-intent creation path required `NCH_CHAIN_GENESIS_HASH` to be populated before creating any intent. In the supplied operator configuration this value was blank. Although a public PrivateNess Explorer was configured, the previous code did not discover and persist the sequence-0 genesis automatically at payment-intent creation time. Because multiple products share `payment_intents.py`, the failure affected several checkout surfaces at once.

The source-selection logic also treated a non-empty `NCH_NODE_URL` as exclusive. If that preferred PrivateNess endpoint was unavailable or did not expose the direct `/api/v1/*` Fiber API, the runtime did not attempt the public Explorer API. Global rate-limit responses were also mislabeled as HTTP 503 service-busy responses, obscuring the real reason for rejection.

## 2. Payment-intent recovery

### 2.1 Automatic immutable chain pin

`payment_intents.resolve_chain_genesis_hash()` now:

1. Reads an existing `nch_chain_identity` singleton pin from SQLite.
2. Rejects malformed pins and any conflict with an explicitly configured `.env` genesis.
3. When no database pin and no `.env` genesis exist, inspects the configured PrivateNess chain source using the strict chain inspector.
4. Validates coin name, NESS ticker, NCH coin-hours ticker, sequence-0 height and canonical genesis hash.
5. Persists the result in SQLite as the immutable deployment chain identity.
6. Binds every new payment intent to that genesis snapshot.

The first lookup is performed before the address-allocation write transaction. A network request is never made while holding the SQLite writer lock. Concurrent first requests serialize the one-time schema/pin initialization and may only persist the same genesis identity. If sources disagree, discovery fails closed and no payment intent is created.

A manual `inspect_nch_chain.py --write-dotenv` run is optional, not a prerequisite. The normal application flow can discover and store the pin automatically.

### 2.2 Source priority and public Explorer fallback

`NCH_NODE_URL` is an optional preferred PrivateNess Fiber API origin. It may be remote; it does not imply that a local daemon must be installed or operated.

When configured, runtime lookup tries the preferred endpoint using `/api/v1/health`, `/api/v1/transaction` and `/api/v1/block`. If it is unavailable or does not expose that direct API contract, the runtime falls back to the HTTPS JSON API origins in `NESS_EXPLORER_URLS`, which use `/api/health`, `/api/transaction` and `/api/block`.

When `NCH_NODE_URL` is blank, public Explorer mirrors are the normal path. The default remains `https://ness-explorer.magnetosphere.net`.

A responding source that reports a different coin identity or genesis is a hard security failure; it does not trigger silent fallback. Once a TXID is obtained from a source, all subsequent health, genesis, transaction, canonical block and head checks are pinned to that exact origin. A single settlement never combines a transaction from one server with inclusion data from another.

### 2.3 Duplicate dotenv keys

Runtime chain discovery now rejects duplicate critical `.env` entries rather than depending on dotenv parser precedence. This includes `NCH_NODE_URL`, `NESS_EXPLORER_URLS`, genesis and expected coin metadata settings.

## 3. SQLite contention and schema work

- SQLite connection timeout and `busy_timeout` for the core DB are raised to 15 seconds.
- One-time `nch_chain_identity` schema creation is serialized under `BEGIN IMMEDIATE`, with a second table-existence read after obtaining the lock.
- Payment-intent compatibility DDL runs only when columns/indexes are actually missing.
- The common payment-intent hot path no longer executes repeated `CREATE TABLE IF NOT EXISTS` for the chain pin on every request.
- Invoice schema migration follows the same read-first principle and uses a bounded 15-second busy timeout.
- xPub allocator schema checks remain read-first; address allocation and intent binding remain atomic.

These changes reduce avoidable SQLite schema-lock contention. They do not remove SQLite's single-writer architecture or claim multi-host distributed locking.

## 4. Error classification and UI diagnostics

Global request-rate exhaustion is now reported as HTTP 429 with an explicit rate-limit message instead of HTTP 503 `Service busy`. HTTP 503 remains reserved for actual service/configuration/Explorer failures.

TempMail and NESS BURN checkout UI preserve the server's structured error body instead of replacing every 503 with a generic busy notification. This makes missing treasury configuration, xPub derivation failure, chain-discovery failure, Explorer downtime and true rate limiting distinguishable.

The read-only diagnostic tool `scripts/diagnose_payments.py` reports:

- xPub mode and whether the required Account xPub structure is present (without printing it), or legacy address mode and whether `NCH_PAYMENT_ADDRESS` is present;
- preferred PrivateNess source and public Explorer fallback availability in configuration;
- genesis pin state (hash withheld);
- core payment-intent table availability and counts of total/expired pending intents;
- optional live chain-source inspection with `--live`.

It never prints xPub values, payment addresses, private keys, secrets or transaction IDs.

## 5. Operator configuration

### 5.1 Public Explorer only — no local daemon

```dotenv
NCH_NODE_URL=
NESS_EXPLORER_URLS=https://ness-explorer.magnetosphere.net
NCH_CHAIN_GENESIS_HASH=
NCH_CHAIN_EXPECTED_COIN_NAME=privateness
NCH_CHAIN_EXPECTED_TICKER=NESS
NCH_CHAIN_EXPECTED_HOURS_TICKER=NCH
```

### 5.2 Optional preferred remote PrivateNess Fiber API with Explorer fallback

```dotenv
NCH_NODE_URL=https://<your-reachable-privateness-fiber-api-origin>
NESS_EXPLORER_URLS=https://ness-explorer.magnetosphere.net
```

Do not set `NCH_NODE_URL` to `127.0.0.1:6660` unless a daemon is actually listening on the same device as Flask. Do not put a browser-only HTML explorer URL in `NESS_EXPLORER_URLS`; it must implement the documented JSON API paths.

### 5.3 Treasury address mode is still mandatory

The shared intent engine still requires a receiving destination:

- With `NCH_XPUB_ENABLED=1`, `NCH_ACCOUNT_XPUB` must be a valid depth-3 Account xPub and address derivation must succeed. No shared-address fallback occurs.
- With `NCH_XPUB_ENABLED=0`, `NCH_PAYMENT_ADDRESS` must contain the intended PrivateNess receiving address. Merely disabling xPub does not create a treasury address.

The operator's previously supplied `.env` explicitly set `NCH_XPUB_ENABLED=0`; therefore `NCH_PAYMENT_ADDRESS` must be checked. If it is blank, intents correctly refuse creation rather than issuing an unpayable request.

NESS Pay merchant invoices continue to use the merchant-specified destination address; they are chain-pinned but are not redirected to the Suite treasury xPub.

## 6. Product-scope notes

The shared payment-intent engine is used by Mail, BURN, Storage, SSH, Wormhole and the NESS Voice payment-intent adapter. The chain-pin recovery applies to common intent creation and NESS Pay invoice creation.

NESS Voice paid package sales remain intentionally hard-disabled by the separate `_voip_purchase_binding_ready()` release gate. This is not a regression in the shared intent engine and must not be bypassed by changing `.env`; the gate exists until wallet vectors, endpoint behavior, late-payment/reorg reconciliation and Voice-specific adversarial acceptance are qualified.

Other independent product sales gates and price/catalog settings remain in force.

## 7. Backup integrity

Encrypted backup verification and restore now check the `nch_chain_identity` schema and singleton constraint, validate all stored genesis hashes, and reject `payment_intents` or `invoices` snapshots bound to a different genesis than the durable DB pin. Legacy rows with NULL chain snapshots remain readable for historical compatibility; they cannot be used for new settlement.

## 8. Qualification

- Python: **498 passed, 9 skipped, 79 subtests passed**.
- Node.js: **5/5 test files passed**.
- Python compileall: PASS for changed runtime modules and scripts.
- Focused chain fallback, payment-intent, concurrency and backup tests: PASS.

Qualification limitations:

- `tests/test_burn_download_quota.py` was excluded from collection because `werkzeug.test` is unavailable in this audit environment.
- Nine tests were skipped by suite conditions; skipped tests are not counted as passed.
- Flask/Werkzeug route tests were not all executed in this audit environment. The operator should run the complete test set on the actual Flask environment.
- The public Explorer endpoints were not live-verified from this build environment. Run `python scripts/diagnose_payments.py --live` on the device/server where NESS Suite runs.
- No live NCH payment or production wallet settlement was performed.

## 9. Operator acceptance procedure

From the project root on the actual Termux / Flask installation:

```bash
python scripts/diagnose_payments.py --live
```

Expected prerequisites before attempting a payment:

- `treasury_xpub` PASS when xPub mode is enabled, or `legacy_treasury_address` PASS when xPub mode is disabled.
- `chain_source` PASS.
- `chain_genesis` PASS or WARN with the explicit first-request auto-discovery path.
- `payment_intent_schema` PASS.
- `live_chain.status` PASS when `--live` is used.

Then restart Flask so it loads the single, corrected `.env` configuration and test one low-value NCH payment in a controlled staging flow. Do not open commercial sales merely because an intent was created; settlement still requires canonical inclusion, the configured confirmation floor, exact destination/amount, replay protection and chain-genesis agreement.
