# NESS SUITE — NCH/NESS Economic Model Reconciliation

Date: 2026-12-09  
Scope: NCH / NESS settlement, XBTS public market-data integration, product price catalogue.

## 1. Source documents reviewed

1. `NESS_Suite_Strategie_et_Tarification.pdf` (4 pages).
2. `NESS_Pricing_Recalibration_NCH_Model.pdf` (7 pages, specification v2.0).

The documents establish a dual-anchor model: the service catalogue is denominated in USDT, while the settlement amount is calculated dynamically in NCH (and optionally NESS) from executable XBTS bid-side liquidity. Fixed NCH price tables are useful as a migration baseline, not as the final exchange-rate mechanism.

## 2. Reconciled catalogue price schedule

The strategy document's explicit table values are the source of truth for the initial catalogue proposal. Amounts below are NCH-equivalent reference figures under the document's approximate `1,000,000 NCH ~= 1 USDT` calibration. They must not be hard-coded as permanent exchange rates once the orderbook oracle is integrated.

### NESS Storage

| SKU | Capacity / term | USDT anchor | Reference NCH |
|---|---:|---:|---:|
| Spark | 100 MB / 24 h | 0.00 | Free |
| Flash | 5 GB / 7 d | 0.20 | 200,000 |
| Short | 20 GB / 30 d | 1.00 | 1,000,000 |
| Medium | 100 GB / 90 d | 3.50 | 3,500,000 |
| Long | 500 GB / 365 d | 12.00 | 12,000,000 |

### NESS Burn

| SKU | Capacity / term | USDT anchor | Reference NCH |
|---|---:|---:|---:|
| Spark | 20 MB / 15 min | 0.00 | Free |
| Flash | 100 MB / 1 h | 0.10 | 100,000 |
| Session | 500 MB / 6 h | 0.35 | 350,000 |
| Day | 2 GB / 24 h | 1.00 | 1,000,000 |
| Week | 10 GB / 7 d | 3.00 | 3,000,000 |
| Month | 50 GB / 30 d | 8.00 | 8,000,000 |
| Developer API | 30 d | 15.00 | 15,000,000 |

### NESS TempMail

| SKU | Capacity / term | USDT anchor | Reference NCH |
|---|---:|---:|---:|
| Discovery | 3 messages / 5 min | 0.00 | Free |
| Flash | 12 messages / 30 min | 0.10 | 100,000 |
| Session | 50 messages / 5 h | 0.35 | 350,000 |
| Day | 150 messages / 24 h | 1.00 | 1,000,000 |
| Week | 750 messages / 7 d | 3.00 | 3,000,000 |
| Month | 3,000 messages / 30 d | 7.50 | 7,500,000 |

The strategy PDF does not define new prices for EmerSSH or Wormhole. Do not invent or silently extrapolate their prices. NESS Voice prepaid minute-package prices are also not defined by these two documents.

## 3. NESS Voice Groups subscription

The operator's current `.env` contains a 5,000,000 NCH, 30-day owner subscription. Under the strategy PDF's approximate reference conversion, this is a USDT 5.00 catalogue anchor. The source PDFs do not independently prescribe the Group Calls SKU. The previous 5,000,000 NCH setting maps to an approximate USDT 5.00 historical anchor only under the old 1,000,000 NCH/USDT assumption. For launch planning, USDT 5.00 / 30 days is the proposed owner-subscription catalogue price: materially below common per-user video-conferencing list prices, while still requiring infrastructure and support-cost validation before final commercial approval.

Only the room owner pays. Invitees and moderators remain free. The service catalogue price is denominated in USDT; each new NCH checkout must calculate the required NCH amount from current executable XBTS buyer bids. The old 5,000,000 NCH amount is never retained as the live checkout tariff.

## 4. Dual settlement formulas

Let `P_NCH` be the executable NCH bid-side VWAP in USDT/NCH for the configured reference liquidation depth. Let `P_NESS` be the corresponding NESS bid-side VWAP in USDT/NESS.

- NCH settlement: `NCH_due = USDT_catalog_price * delta * beta / P_NCH`
- NESS settlement: `NESS_due = USDT_catalog_price * 1.15 * beta / P_NESS`

Parameters from the pricing specification:

- `beta = 1.025`: 2.5% execution / fee / volatility buffer.
- `delta = 1.00` for neutral initial shadow calibration. The optional 5% NCH loyalty discount (`delta = 0.95`) must remain a separately approved commercial switch; do not silently apply it while measuring margins.
- `1.15`: the +15% surcharge for direct NESS settlement proposed by the strategy document.

The final on-chain amount must be rounded upward to the exact supported atomic precision, never rounded downward. Calculations must use `Decimal` or integer atomic units, never binary float.

## 5. XBTS market/API identification

XBTS lists the native assets NCH and NESS and links their spot markets:

- Market UI: `https://ex.xbts.io/market/XBTSX.NCH_USDT`
- Market UI: `https://ex.xbts.io/market/XBTSX.NESS_USDT`

The XBTS v2 public API uses a reversed ticker key compared with the market UI pair label. The documented example `USDT_BTC` corresponds to the market `BTC_USDT`. Therefore:

- `NCH/USDT` market -> v2 API ticker `USDT_NCH`.
- `NESS/USDT` market -> v2 API ticker `USDT_NESS`.

Documented v2 resources:

- `/tickers`
- `/assets`
- `/orderbook/{ticker}?depth=100`
- `/trades/{ticker}?limit=100`

The API documentation has shown both `https://cmc.xbts.io/v2` endpoint examples and `https://cmc.xbts.io/api/v2/` as an API base. The read-only probe tries both forms and accepts only a valid v2 ticker schema. If XBTS changes its routing, the operator can supply `--api-root` explicitly.

For a ticker `USDT_NCH`, the v2 orderbook must report `base=USDT` and `quote=NCH`; `price` is USDT per NCH, `base` is USDT notional, and `quote` is NCH quantity. Each level should satisfy `price * quote ~= base`. The probe checks this identity and orderbook sorting before it calculates VWAP.

## 6. Oracle design from the pricing specification

- Refresh interval: 900 seconds (15 minutes).
- Reference liquidation depth: 50 USDT; also observe 100 USDT to test scale sensitivity.
- Use bid-side depth, not asks, midpoint, last price, or a dust trade. This models the treasury selling received tokens to realize USDT.
- Immutable checkout quote TTL: 600 seconds (10 minutes).
- Abnormal movement: reject a new sample if it deviates more than 15% from the rolling 2-hour median; alert an operator.
- Stale cache: at most 7,200 seconds (2 hours), with a separately reported +2% stale safety buffer; after that, NCH/NESS checkout must pause.
- Persist raw observations, pair identity, timestamp, depth, VWAP, spread, top of book, and source response digest in SQLite WAL.
- Never use the last price as the sole pricing input.

### Hard-floor conflict — unresolved deliberately

The recalibration PDF gives `0.005 USDT/NCH` as an example hard floor. The strategy PDF and the user's XBTS screenshot indicate a price region around `0.000001` to `0.000002 USDT/NCH`. The proposed 0.005 floor is roughly 2,500x to 5,000x higher and would disable NCH settlement continuously if the screenshot's scale is confirmed. The screenshot also renders some bid prices as `0`, which may be UI rounding rather than a true zero; only raw API values can decide this.

Do not set the 0.005 example as a production floor. Do not invent a replacement floor from the screenshot. Record at least 72 hours of raw orderbook observations, inspect the 50/100 USDT bid-depth coverage and executable VWAP, then choose a treasury floor below/around observed executable conditions with explicit owner approval.

## 7. Current deployment `.env` audit (as supplied by operator)

The current configuration has several pricing generations mixed together:

- Storage: `80 / 450 / 1,600 / 4,800 NCH` remains on the old catalogue, rather than the strategy document's reference amounts.
- TempMail: the `PRICE_*` overrides are absent, so the old config defaults remain active.
- Burn plan overrides are absent, so the old config defaults remain active.
- Burn Developer API is set to 1,000,000 NCH, whereas the strategy document explicitly sets 15,000,000 NCH / 30 days.
- NESS Voice Groups is configured at 5,000,000 NCH / 30 days, consistent with the operator's approximate $5 reference but not yet dynamically quoted.
- `NESS_VOIP_PACKAGE_PRICES_NCH={}` and `NESS_VOIP_ENABLE_SALES=0` keep prepaid minute-package sales closed.

These discrepancies should be resolved by switching the catalogue to USDT anchors and applying an oracle quote at checkout. Simply multiplying every old NCH value by 1,000 is not sufficient; the PDF's explicit schedules are not a uniform multiplier.

## 8. Live media/payment activation gates

The operator's supplied `.env` requests Group Calls and SFU enablement, but it does not include `NESS_VOIP_SFU_URL`, API URL, API key or API secret. It also leaves the SFU guardrail attestation, exact image digest/attestation and token-revocation readiness at zero/blank. Therefore the current `NESS_VOIP_SFU_ENABLED=1`, `NESS_VOIP_GROUP_CALLS_ENABLED=1`, and sales flags do not mean the service is release-ready. The server gate must remain closed until the exact SFU host and token-revocation behavior are qualified.

Likewise, `NCH_XPUB_ENABLED=1` is not payment qualification by itself. Run `python scripts/validate_nch_xpub.py` and ensure the account xPub matches all three configured/reference receive-address vectors. Confirm the pinned BIP32 dependency works in the actual Termux/VPS runtime before enabling additional product sales.

## 9. Shadow probe procedure

The first deployment artifact is the read-only `scripts/xbts_market_probe.py`. It:

- uses Python standard library only;
- detects the working documented API root;
- fetches NCH, NESS and USDT asset metadata;
- fetches both pair tickers, orderbooks and recent trades;
- validates orientation and per-level arithmetic;
- calculates bid-side VWAP for 50 and 100 USDT;
- writes an optional JSON report;
- can append one row per market to a separate, append-only SQLite WAL database (`--db`), including exact SHA-256 digests of the raw orderbook and trade responses;
- never places an order, changes a price, touches NESS payment state, or writes the application database.

Run a single diagnostic from the SmartIDE project root:

```bash
python scripts/xbts_market_probe.py \
  --timeout 15 \
  --db "$HOME/.local/share/ness-suite/xbts-pricing-shadow.sqlite3" \
  --json reports/xbts_market_probe_$(date -u +%Y%m%dT%H%M%SZ).json
```

For the 72-hour shadow phase, start the portable Termux/VPS collector in a foreground terminal:

```bash
bash scripts/xbts_shadow_collect.sh
```

The collector polls every 900 seconds (15 minutes) by default, stores data under `$HOME/.local/share/ness-suite/`, and can be stopped with `Ctrl+C`. Set `NESS_XBTS_SHADOW_INTERVAL_SECONDS` to override the interval (60–3600 seconds), or `NESS_XBTS_SHADOW_DB` / `NESS_XBTS_SHADOW_LOG` to change paths. On Android, keep SmartIDE/Termux from being battery-optimised for this foreground collection; for uninterrupted 72-hour capture, a VPS process is preferable.

Inspect the collected row count and database integrity with:

```bash
python - <<'PY'
import sqlite3, os
p = os.path.expanduser('~/.local/share/ness-suite/xbts-pricing-shadow.sqlite3')
with sqlite3.connect(p) as db:
    print('quick_check:', db.execute('PRAGMA quick_check').fetchone()[0])
    print('observations:', db.execute('SELECT COUNT(*) FROM xbts_market_observations').fetchone()[0])
    print('markets:', db.execute('SELECT market, COUNT(*), MIN(checked_at), MAX(checked_at) FROM xbts_market_observations GROUP BY market').fetchall())
PY
```

Exit codes: `0` means both pairs have at least 50 USDT of valid bid depth; `2` means network/API/schema failure; `3` means the APIs responded but at least one pair lacks the full 50 USDT bid depth. Exit code 0 does not itself authorize production pricing; the 72-hour shadow period and payment/xPub review remain mandatory.

## 10. Operator configuration fragments

Two copyable fragments accompany this reconciliation:

- `NESS_PRICING_LEGACY_REFERENCE_ONLY_2026-12-09.txt` preserves the historic static-NCH proposal for audit only; do not source it or use it as a production price schedule. The production model is a USDT catalogue with dynamic NCH/NESS settlement from executable XBTS bids. EmerSSH, Wormhole and Voice minute-package anchors still require explicit commercial approval where the strategy source does not define them.
- `NESS_VOICE_GROUPS_SAFE_STAGING.env` is the fail-closed configuration while the PWA SDK is present but no audited, remotely reachable SFU, exact server digest, and token-revocation proof have been supplied. The Groups tab remains visible; purchase and media stay blocked.

## 11. Current external verification limitation

The official XBTS v2 documentation was reachable and confirms the ticker, asset, orderbook, and trade-history schemas. Live JSON API calls from the build environment failed at DNS resolution for `cmc.xbts.io`; no live market price, spread, or depth is claimed in this release. The operator must run the included probe from SmartIDE/Termux or VPS and return the JSON/SQLite output. The public XBTS asset page currently labels native NCH and NESS as Online, while its ERC-20 USDT gateway entry is labelled Maintenance. This is not enough to infer the status of the exact BitShares quote asset used by the pair; the v2 `/assets` response must be checked before relying on a USDT withdrawal route.
