# NESS SUITE M5.3.1.53 — XBTS Dynamic Market Valuation

**Release date:** 2026-12-09  
**Base:** M5.3.1.52 full project archive  
**Target runtime:** Termux / SmartIDE / Linux VPS  
**Delivery:** complete project ZIP

## Executive result

This release implements the intended direction: catalogue prices are denominated in USDT and payer-facing NCH is recalculated for each checkout from live XBTS on-chain **buyer bids**. It does not use `1,000,000 NCH ≈ 1 USDT` as a live rate, `0.005 USDT/NCH`, a ticker, a last trade, a midpoint or a synthetic floor.

For NESS Voice Groups, the historical **5,000,000 NCH / 30 days** setting is translated into the initial configurable catalogue anchor of **5.00 USDT / 30 days**. The amount due in NCH is no longer fixed: it is computed from the XBTS direct bid depth to cover the USDT target plus a configurable 2.5% execution buffer, then rounded upward to whole NCH coin-hours. If buyers cannot cover the target, no NCH amount is returned and no new checkout is created.

## What changed

- `xbts_economic_oracle.py`: read-only Graphene WebSocket oracle; pins XBTS Chain ID and NCH, NESS, BTS and USDT asset IDs; verifies on-chain symbol/precision and market pair identity; validates head-block freshness; walks bid depth with `Decimal`; calculates the exact token amount required for a USDT catalogue target; rounds NCH upward to whole payment units and refuses incomplete depth.
- USDT identity is fixed to `XBTSX.USDT` / `1.3.5589`, not the separate unprefixed `USDT` / `1.3.1295`.
- Direct NCH/USDT and NESS/USDT routes are preferred. BTS two-hop routes are diagnostic/non-atomic and are not eligible for Group checkout by default.
- Market-quality protection: at least two distinct maker accounts, with no single maker contributing more than 70% of the consumed amount by default. Indicative values remain visible but cannot open checkout when the book is too concentrated.
- RPC trust boundary is documented: the client pins chain/assets and validates the response, but is not a light client and does not cryptographically verify each order against a local block; the operator must review node diversity and trust during the 72-hour shadow window.
- `GET /api/economics/settlement-quote?asset=NCH&price_usdt=5.00` provides the reusable USDT-to-dynamic-token calculation for catalogue SKUs; `GET /api/economics/market-value` remains a reverse diagnostic endpoint.
- Groups status UI displays the USDT catalogue anchor and live NCH amount due. New Group checkout stores an immutable snapshot (USDT anchor/target, exact NCH amount, expected gross value, rate, asset ID, route, block, observation time, expiry, book SHA-256).
- Idempotent checkout recovery reuses the original amount/snapshot even if XBTS becomes temporarily unavailable; payment verification for an already reserved intent does not require a fresh orderbook.
- `.env.example` configures the Groups catalogue anchor as `NESS_VOIP_GROUP_SUBSCRIPTION_PRICE_USDT=5.00`; no static NCH price is used. Group Calls, sales, oracle and operator qualification switches remain disabled.
- Optional WebSocket dependency is isolated in `requirements-xbts-oracle.txt`; it is not added to the base application requirements.
- `scripts/xbts_economic_probe.py` and `scripts/xbts_economic_shadow_collect.sh` provide a read-only snapshot and a 72-hour observation loop. Aggregate records contain no raw order rows, account names or account IDs.

## Critical economic interpretation

The historical 5,000,000 NCH amount is no longer the checkout tariff. It informs the initial 5.00 USDT catalogue anchor only. Each fresh Group checkout solves for the NCH payment quantity from direct executable buyer bids. When demand pushes the bid higher, fewer NCH are due; when depth is absent or insufficient, no checkout is opened. The engine observes market liquidity; it does not manufacture it.

Other catalogue screens can use the same settlement-quote endpoint, but their USDT anchors and checkout integrations are not all migrated in this release. The Group checkout is the first end-to-end payment path to persist the dynamic amount and its market snapshot.

## Configuration

Relevant variables in `.env.example`:

```dotenv
NESS_VOIP_GROUP_SUBSCRIPTION_PRICE_USDT=5.00
NESS_XBTS_EXECUTION_BUFFER_BPS=250
NESS_XBTS_NESS_PREMIUM_BPS=1500
NESS_VOIP_GROUP_CALLS_ENABLED=0
NESS_VOIP_GROUP_SUBSCRIPTION_SALES_ENABLED=0
NESS_VOIP_GROUP_SUBSCRIPTION_PAYMENT_BINDING_CONFIRMED=0

NESS_XBTS_ORACLE_ENABLED=0
NESS_XBTS_PRICING_ACTIVATION_CONFIRMED=0
NESS_XBTS_NODE_URLS=wss://node.xbts.io/ws,wss://public.xbts.io/ws,wss://cloud.xbts.io/ws
NESS_XBTS_RPC_TIMEOUT_SECONDS=8
NESS_XBTS_MAX_BLOCK_AGE_SECONDS=90
NESS_XBTS_MARKET_CACHE_SECONDS=15
NESS_XBTS_QUOTE_TTL_SECONDS=600
NESS_XBTS_ALLOW_BTS_ROUTE=0
NESS_XBTS_MIN_MAKERS=2
NESS_XBTS_MAX_TOP_MAKER_SHARE_PERCENT=70
```

Do not set the activation or Group sales flags merely because the code is deployed. Complete the 72-hour shadow review and independent media/payment qualification first. Group Calls remain closed until those release gates pass.

## SmartIDE / Termux / VPS commands

From the project root:

```bash
python -m pip install -r requirements-xbts-oracle.txt
python -m py_compile xbts_economic_oracle.py voip_conferences.py scripts/xbts_economic_probe.py
python scripts/xbts_economic_probe.py --asset NCH --price-usdt 5.00 --buffer-bps 250 \
  --json reports/xbts_economic_probe.json
```

For a 72-hour shadow run at 15-minute intervals:

```bash
bash scripts/xbts_economic_shadow_collect.sh
```

The collector writes to `$HOME/.local/share/ness-suite/xbts-economic-shadow.jsonl`, outside the project tree. It ends automatically after 72 hours and can be stopped early with `Ctrl+C`. A VPS is recommended for uninterrupted collection because Android battery management can suspend Termux.

## Verification

- Python suite: **835 passed, 12 skipped, 82 subtests passed**, 9 warnings. Command: `python -m pytest -q --disable-warnings --ignore=tests/test_burn_download_quota.py`.
- `tests/test_burn_download_quota.py` was explicitly excluded because this build environment does not have the `werkzeug.test` test dependency (`ModuleNotFoundError: werkzeug`). It is not counted as passing.
- XBTS oracle + Group checkout targeted tests: **103 passed** across the focused oracle, Groups, payment-masking and UI-contract suites. Coverage includes bid-depth inversion, insufficient-depth rejection, exact XBTS USDT identity, bid arithmetic, maker concentration, non-atomic BTS-route rejection, USDT-to-token quote endpoint, immutable checkout snapshot and oracle-independent idempotent recovery.
- Root Node suite: **48 passed, 0 failed** (`node --test tests/*.mjs tests/*.js`).
- Native Node suite: **118 passed, 0 failed** (`cd native && npm test`).
- Python compilation: PASS for oracle, Group routes and probe.
- JavaScript syntax: PASS (`node --check static/js/voip-conferences.js`).
- Collector shell syntax: PASS (`bash -n scripts/xbts_economic_shadow_collect.sh`).
- Live XBTS market quote: **NOT VERIFIED in the build environment**. Public WebSocket host resolution failed in the build container; no current rate or USDT value is claimed. Run the included probe from the operator's SmartIDE/Termux/VPS network.

## Safety boundary

No order, transfer, wallet operation, market trade, live price mutation, Group-call enablement or Group-sales enablement is performed by this release. Existing `.env` files and secrets are not included in the ZIP. The proposed commercial Groups catalogue anchor is 5.00 USDT / 30 days, pending owner approval and infrastructure-cost validation. Its payer-facing NCH amount is dynamic per fresh XBTS bid quote. The other product checkouts still require their own catalogue migration before being called dynamic.
