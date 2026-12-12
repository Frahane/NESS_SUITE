# NESS SUITE M5.3.1.65 — Burn Developer API Sale Readiness Fix

**Date:** 2026-12-11  
**Base:** M5.3.1.64 — Crossed IP Privacy Relay Hardening  
**Scope:** NESS Burn Developer API purchase readiness, NCH price display, private-secret loading, audit parity and OpenAPI contract.

## Executive summary

The `/burn` screenshot showed a valid NCH catalogue quote (`205.4K NCH`) while Developer API purchasing was marked `paused`. These states were not contradictory: the NCH quote was produced by the XBTS price path, while a separate fail-closed operator-readiness gate blocked the license purchase. The prior UI displayed only a generic warning, and the previous feature audit could report `READY` without checking every condition used by checkout.

M5.3.1.65 makes the catalogue, purchase-intent route, feature audit and production preflight use the same readiness evaluator. The page opens the complete safe blocker list automatically. No secret values are emitted. The API intent route returns `api_sale_not_ready` with the same reason codes if a stale page submits after the server becomes blocked.

The screenshot does not identify which private setting is missing on the user's running Termux instance. The real `.env` and private secrets file were not available to this source audit and must not be uploaded. The new UI and read-only audit now expose the exact blocker codes without revealing the associated values.

## Main corrections

### 1. One fail-closed readiness contract

Added `burn_api_readiness.py` as the shared, pure evaluator used by:

- `burn_public_api.public_catalog()`;
- `POST /api/burn/api/intent`;
- `scripts/ness_feature_audit.py`;
- `scripts/production_preflight.py`.

`BURN_API_ENABLED=1` is the operator's sales request, not a bypass. Readiness also checks the private environment load state, both independent peppers, a positive commercial anchor, XBTS oracle enablement and explicit pricing activation, the fixed 30-day term, upload limits and headroom, monthly quota, PrivateNess xPub/wallet or configured receiving address, and HTTPS Explorer origins.

Safe blocker codes are:

- `sales_disabled`
- `private_env_unavailable`
- `key_pepper_missing`
- `rate_limit_pepper_missing_or_reused`
- `price_not_positive`
- `pricing_oracle_disabled`
- `pricing_activation_unconfirmed`
- `subscription_term_invalid`
- `upload_limit_mismatch`
- `monthly_quota_below_drop_limit`
- `treasury_xpub_missing`
- `treasury_xpub_wallet_id_missing`
- `treasury_address_missing`
- `chain_explorer_https_invalid`
- `nch_price_unavailable`

The checker reports all blockers together so the operator can resolve them in one pass.

### 2. Price display is independent of sales authorization

A valid customer NCH quote remains present in the public catalog even when the API peppers or another static purchase prerequisite are missing. The catalogue price and the `available` flag are deliberately separate.

Insufficient XBTS order-book depth is not used as a reason to hide the price or reject a customer who already holds NCH. A fresh positive NCH price reference is still required to create a new immutable payment intent. The actual payment amount is captured from a fresh quote and is paid directly in NCH to the PrivateNess receiving address derived through the Account xPub.

The customer HTML and JavaScript do not contain the private `BURN_API_MONTH_PRICE_USDT` anchor. Public price display remains NCH-only.

### 3. Protected secret loading

`BURN_API_KEY_PEPPER` and `BURN_API_RATE_LIMIT_PEPPER` remain in the app-private dotenv file referenced by `NESS_PRIVATE_ENV_FILE`. `private_env.py` deliberately ignores secret keys from the project `.env`, which may be on Android shared storage.

A blank exported environment variable previously counted as an explicit process override and could shadow a valid protected value. The loader now allows a protected secret to replace an empty process placeholder, while a non-empty process value retains precedence. A regression test covers both cases.

The API pepper must not be regenerated on a live system with issued licenses or API keys. Existing HMAC digests depend on it; losing or replacing it invalidates those credentials.

### 4. Operator UI and API contract

- The setup-requirements disclosure is open automatically when purchasing is paused.
- Each blocker has a direct and actionable explanation.
- The commercial USDT anchor variable has been removed from customer-facing template copy.
- Burn JavaScript cache version advanced to `burn.js?v=11`.
- OpenAPI 3.1 now describes every readiness reason code and the `api_sale_not_ready` 503 response.
- The checked-in OpenAPI JSON was regenerated from the live contract and is equality-tested.
- The older M5.3.1.8 notes now carry a visible historical notice where their fixed-NCH examples are superseded.

## Operator configuration summary

Non-secret project `.env` values include:

```dotenv
BURN_API_ENABLED=1
BURN_API_MONTH_DAYS=30
NESS_XBTS_ORACLE_ENABLED=1
NESS_XBTS_PRICING_ACTIVATION_CONFIRMED=1
NCH_XPUB_ENABLED=1
NCH_XPUB_WALLET_ID=privateness-treasury
NESS_EXPLORER_URLS=https://ness-explorer.magnetosphere.net
BURN_API_MAX_DROP_MB=1984
BURN_API_MONTHLY_BYTES_MB=102400
MAX_CONTENT_LENGTH_MB=2048
```

`BURN_API_MONTH_PRICE_USDT` remains a private server-side catalogue anchor; the release uses no fixed NCH price setting. The Account xPub must be configured separately. The two Burn peppers must be independently generated and stored only in the app-private file referenced by `NESS_PRIVATE_ENV_FILE`.

The full operator guide is `docs/NESS_BURN_API_SALE_READINESS_M5_3_1_65.md`.

## Validation

- **177 tests passed** across Burn configuration, settlement integrity, API readiness, transactional assurance, public API security, feature audit, production preflight, xPub/payment allocation, private-env loading and frontend contracts.
- **10 tests skipped** by their test environment/optional integration conditions.
- **108 subtests passed.**
- Python compilation passed for all changed runtime/audit modules.
- `node --check static/js/burn.js` passed.
- Live OpenAPI contract equality test passed.
- NCH quote visibility while sales are independently blocked is covered by regression test.
- Empty process-secret placeholders no longer suppress valid app-private secrets; non-empty process secrets still take precedence.

### Explicit validation limitations

`tests/test_burn_download_quota.py` could not be collected because `werkzeug.test` is not installed in this environment. Flask-dependent live route integration tests were skipped because Flask is unavailable. A full repository run excluding that module reached approximately 96% before the execution time limit and did not return a final summary. Therefore, this delivery does **not** claim that the entire repository test suite is green, nor does it claim a live payment on the user's Termux server.

No user `.env`, protected secret file, database, live wallet, or operator key was read or modified. No NCH transaction was sent.

## Manual update and next verification

The ZIP has the project root `NESS_SUITE/`. Replace the project files using the user's usual manual archive update. The package excludes `.env`, the private secrets file, databases and runtime data.

After updating, restart NESS SUITE and inspect the automatically expanded **View setup requirements** panel on `/burn`. Alternatively, run the read-only audit from the current project directory:

```sh
python scripts/ness_feature_audit.py --env-file .env --json reports/feature-readiness.json
```

Only the `Burn Developer API` status, detail and `availability_reasons` are needed for further diagnosis. Do not send `.env`, pepper values, xPub text, or the protected secrets file.

A static readiness pass still does not replace the final production acceptance: live XBTS block freshness, creation and verification of a real NCH payment, HTTPS reverse-proxy upload limits, and backup/restore checks must be qualified on the actual server.
