# NESS SUITE M5.3.1.22 — Fiber Source-Bound Payments & Web Push Diagnostics

**Release date:** 2026-12-02  
**Baseline:** M5.3.1.21 — External Project, Private Secrets  
**Scope:** NESS BURN checkout / shared Fiber payment verification / Web Push operator setup / Device Settings / NESS Voice

## Executive summary

M5.3.1.22 removes static chain metadata recognition from the production payment path. The configured remote Fiber node or public Explorer is authoritative for the transaction lookup. Payment settlement remains strict about the transaction itself: TXID, explicit confirmation status, inclusion block, stable canonical block, chain head, confirmation depth, server-selected receiving address, asset field, amount and payment-intent time window.

The project remains at its existing external/shared-storage path. Only Web Push secrets remain in the private Termux app sandbox, referenced from the project `.env` by `NESS_PRIVATE_ENV_FILE`. No code change is required to move the same application from Termux to VPS; only deployment-specific paths and environment values differ.

## 1. Chain identity policy retired

`config.py` now enforces `NCH_PAYMENT_CHAIN_IDENTITY_MODE=source-bound`. A legacy `.env` value of `strict-genesis` is ignored with an operator log notice and cannot reactivate static chain identity rejection.

Consequences:

- Payment intent creation does not call a chain inspector and does not require genesis, coin name, coin ticker or coin-hours ticker.
- Legacy `NCH_CHAIN_GENESIS_HASH` and `NCH_CHAIN_EXPECTED_*` values remain in the configuration schema for migration/diagnostic compatibility only; they do not reject a compatible Fiber source.
- The selected source is chosen from `NCH_NODE_URL` first, followed by `NESS_EXPLORER_URLS`.
- Once `fetch_transaction()` selects a source, transaction, block and head proofs stay pinned to that exact origin. Failover is permitted only while selecting a source, never halfway through one payment proof.
- Static chain identity mismatch is therefore not a prerequisite for checkout or settlement.

Recommended `.env` policy:

```dotenv
NCH_PAYMENT_CHAIN_IDENTITY_MODE=source-bound
NCH_NODE_URL=https://your-remote-privateness-fiber-api-origin
NESS_EXPLORER_URLS=https://ness-explorer.magnetosphere.net
NCH_CHAIN_GENESIS_HASH=
NCH_CHAIN_EXPECTED_COIN_NAME=
NCH_CHAIN_EXPECTED_TICKER=
NCH_CHAIN_EXPECTED_HOURS_TICKER=
```

`NCH_NODE_URL` is an optional remote API origin; no local daemon is required. Leave it empty to use public Explorer endpoints only. Do not include API paths in the origin; the client maps direct Fiber API calls to `/api/v1/*` and Explorer calls to `/api/*`.

## 2. Settlement guarantees retained

The source-bound mode does **not** accept an arbitrary TXID. It still requires:

1. A plausible 64-hex TXID and an exact TXID match in the returned transaction.
2. Explicit `confirmed`, `unconfirmed` and `unknown` state flags.
3. A valid positive inclusion block sequence.
4. Inclusion of the TXID in the verbose canonical block body.
5. Re-reading the inclusion block and confirming the hash/timestamp did not change.
6. Reading the chain head before, during and after proof from the same selected origin; the head cannot move backwards or change hash without sequence advance.
7. At least six confirmations, calculated from the canonical head and inclusion sequence.
8. Inclusion time not older than `PAYMENT_TX_MAX_AGE_SEC`, not materially in the future, and not before the server-created payment intent.
9. Output destination and selected asset amount parsed from the exact Fiber output field.
10. Existing suite-wide TXID anti-replay and transactional entitlement protections.

The legacy `chain_genesis_hash` database column and `nch_chain_identity` table remain for schema compatibility/history. They are not consulted by the enforced source-bound runtime.

## 3. Shared Fiber asset parser and verifier foundation

Added `fiber_payment_assets.py` with explicit asset specifications:

| Internal code | Fiber output | Precision | Smallest unit |
|---|---|---:|---|
| `FIBER_COIN_HOURS` (legacy alias `NCH`) | `outputs[].hours` | 0 decimals | 1 coin-hour |
| `FIBER_BASE_COIN` (generic base-coin rail) | `outputs[].coins` | 6 decimals | 0.000001 base coin |

`verify_fiber_asset_payment_on_chain()` reuses the same source-bound Fiber TX/block/head proof for either asset. Base-coin parsing accepts only decimal strings at the documented six-place precision and rejects floats, exponent notation and silent rounding. `verify_nch_payment_on_chain()` remains a compatibility wrapper for the current NCH catalogue.

**Important rollout boundary:** current commercial payment intents and product pricing remain denominated in NCH coin-hours. The base-coin verification rail is a tested foundation, not an enabled product checkout. Before enabling SKY/base-coin payments, each payment intent must persist an immutable asset code and integer atomic price, and each product must receive an explicit price schedule. No implicit conversion, ticker inference or FX rate is introduced.

## 4. Web Push / Termux / browser context fixes

- `scripts/setup_webpush.py` now inserts the project root into `sys.path` before importing `private_env`, so it works when invoked by absolute path from outside the project directory.
- The project and `.env` remain where the operator placed them. The PEM and subscription-encryption secret remain in the private Termux app sandbox through `NESS_PRIVATE_ENV_FILE`.
- Device Settings and NESS Voice now explain that HTTPS is required on non-loopback network addresses; `http://127.0.0.1` and `http://localhost` are secure development contexts only when accessed on the same device.
- `scripts/diagnose_webpush.py` is read-only. It checks server sender readiness and reports subscription/outbox/attempt counts without printing VAPID material, endpoints, device IDs or encrypted secrets.
- The diagnostic does not claim to know browser permission or registration state; those must be read from the actual browser.

Run from the external project directory:

```bash
python scripts/diagnose_webpush.py --origin http://127.0.0.1:5000
```

Use `https://your-public-hostname` if the browser opens the app through a LAN address, public IP or domain. The same project served over plain HTTP on a network interface is not a secure browser context.

## 5. Understanding notification evidence

These events are distinct and must not be confused:

- `GET /service-worker.js 200`: server returned the worker file; it does not prove browser registration or push delivery.
- Service Worker registration ready: browser has installed/activated the worker for this origin.
- Notification permission `granted`: OS/browser permits display.
- `PushManager.getSubscription()` returns a subscription: browser push endpoint exists.
- Server registration confirmed: subscription is linked to the relevant NESS device or Voice identity.
- API test returns `202 queued`: server accepted an outbox event; it is not a provider-delivery receipt.
- Provider attempt HTTP 2xx: push provider accepted the message; Android may still delay presentation because of browser/OS policy, battery restrictions or device state.

NESS Suite service-event notifications and NESS Voice incoming-call notifications have separate consent/identity registration paths, even though they share the same root Service Worker and VAPID transport. Enable both where required.

For a real background test, register the browser subscription, set notification permission to Allow, enable the service/Voice preference, background the browser/PWA, and trigger a test event from another session/device. A local `showNotification()` test only verifies the browser display API; it does not test remote Web Push dispatch.

## 6. Skycoin / PrivateNess wallet portability

The wallet derivation format and the queried Fiber network are separate concerns. The BIP44 wallet supplies compatible receiving addresses; `NCH_NODE_URL` or `NESS_EXPLORER_URLS` selects the Fiber API source used to find and prove a transaction. This release no longer requires the operator to match a static PrivateNess genesis hash or metadata string before payment.

The payment method remains the explicitly selected asset field. A transaction output can carry both base coins (`coins`) and coin-hours (`hours`); receiving one is not proof that the other was paid. Future SKY/base-coin and coin-hours rails must persist the intended asset and price on the intent.

## 7. Validation results

- Python: **555 passed, 9 skipped, 79 subtests passed**.
- The `tests/test_burn_download_quota.py` module was excluded from this audit run because `werkzeug.test` is unavailable in the audit environment. It is not counted as passed.
- Node: **98/98 passed**.
- Python compileall: PASS for modified runtime modules and scripts.
- Node syntax: PASS for `static/js/ness-suite-runtime.js`, `static/js/voip.js`, `static/service-worker.js`.
- `scripts/setup_webpush.py --help` from `/tmp` via absolute path: PASS (bootstrap import tested).
- `scripts/diagnose_webpush.py --help` and `scripts/diagnose_payments.py --help`: PASS.

No live blockchain payment was submitted, and no real Android/browser push was delivered from this audit environment. The runtime diagnostics and real-device tests remain required before commercial production activation.

## 8. Security and packaging

The delivery archive excludes the operator `.env`, private env file, VAPID PEM, database files, logs, caches, `__pycache__`, bytecode and local test artifacts. The existing project location is preserved; do not move the project to Termux Home.
