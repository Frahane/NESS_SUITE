# NESS SUITE M5.3.1.52 — Full Project Release

**Release date:** 2026-12-09  
**Release type:** Full project archive — Termux / SmartIDE / VPS  
**Scope:** NCH/NESS economics reconciliation, XBTS v2 read-only market probe, 72-hour shadow collector.

## Executive result

This release adds an operator-grade, read-only XBTS market-data probe for the native `XBTSX.NCH_USDT` and `XBTSX.NESS_USDT` markets. It resolves the API v2 ticker orientation, validates the orderbook schema and per-level arithmetic, computes exact bid-side VWAP at 50 and 100 USDT using `Decimal`, captures trade recency and asset metadata, and can append observations to a separate append-only SQLite WAL database.

It also reconciles the two supplied pricing PDFs and provides copyable static NCH price-baseline and Voice Groups safe-staging `.env` fragments.

**This release does not activate a dynamic production pricing oracle or place exchange orders.** Live orderbook calls from the build environment could not resolve `cmc.xbts.io` (DNS failure). No current market price, spread, volume, or VWAP is claimed. The operator must execute the probe from SmartIDE/Termux or VPS; the 72-hour shadow collection precedes any checkout price conversion.

## Included changes

- `scripts/xbts_market_probe.py`: read-only XBTS API v2 diagnostic; supports JSON output and separate private SQLite shadow storage.
- `scripts/xbts_shadow_collect.sh`: 15-minute default collector for Termux/VPS; stores data below `$HOME/.local/share/ness-suite/` and logs network/schema failures without inventing observations.
- `tests/test_xbts_market_probe.py`: nine deterministic tests for ticker schema, base/quote direction, Decimal VWAP, partial depth, insufficient depth, bad API arithmetic, and append-only SQLite persistence.
- `docs/economics/NCH_ECONOMIC_MODEL_RECONCILIATION_2026-12-09.md`: reconciles the strategy and oracle PDFs, documents current `.env` mismatches and the live-media gates.
- `docs/economics/NESS_PRICING_STATIC_BASELINE_NCH_2026-12-09.env`: copyable NCH static-reference prices from the strategy PDF.
- `docs/economics/NESS_VOICE_GROUPS_SAFE_STAGING.env`: fail-closed Groups/SFU staging values.

## XBTS API contract

Official API documentation: `https://market-api-v2.xbts.io/`.

- Market `XBTSX.NCH_USDT` -> v2 ticker `USDT_NCH`.
- Market `XBTSX.NESS_USDT` -> v2 ticker `USDT_NESS`.
- API v2 orderbook reports `base=USDT`, `quote=NCH|NESS`; `price` is USDT per token and each level must satisfy `price * quote ~= base`.
- The probe tries the documented `https://cmc.xbts.io/v2` and `https://cmc.xbts.io/api/v2` roots.
- Endpoints read: `/tickers`, `/assets`, `/orderbook/{ticker}`, `/trades/{ticker}`.
- The probe places no orders, makes no transfers, changes no catalogue value, and does not touch the NESS application database.

## Pricing model reconciled from the supplied PDFs

The strategy PDF gives the initial catalogue anchors and explicit reference amounts:

- **Storage:** Flash 200,000 NCH; Short 1,000,000; Medium 3,500,000; Long 12,000,000.
- **Burn:** Flash 100,000; Session 350,000; Day 1,000,000; Week 3,000,000; Month 8,000,000; Developer API 15,000,000 NCH / 30 days.
- **TempMail:** Flash 100,000; Session 350,000; Day 1,000,000; Week 3,000,000; Month 7,500,000 NCH.
- Free Spark/Discovery tiers remain free.

The recalibration PDF defines USDT as the catalogue unit and NCH/NESS as dynamic settlement rails. Its intended calculation is:

`NCH_due = USDT_catalog_price * delta * 1.025 / NCH_bid_VWAP`

`NESS_due = USDT_catalog_price * 1.15 * 1.025 / NESS_bid_VWAP`

Use `delta=1.00` during neutral shadow calibration; the optional `0.95` NCH ecosystem discount is a separate commercial switch. Checkout quote TTL is 600 seconds; polling is 900 seconds; observe 50 and 100 USDT bid-side depth; filter abnormal moves versus the rolling two-hour median. Amounts must be calculated with `Decimal` or integer atomic units and rounded upward to the exact supported precision.

The oracle PDF's example `0.005 USDT/NCH` hard floor conflicts by roughly 2,500–5,000x with the strategy PDF and the supplied screenshot's displayed price range around `0.000001–0.000002`. It is deliberately **not** configured. The screenshot's zero-rendered bid values are ambiguous without raw API JSON.

## Operator `.env` findings

The supplied configuration mixes old prices with the newer strategy table:

- Current Storage overrides (80 / 450 / 1,600 / 4,800 NCH) differ from the strategy PDF.
- TempMail has no `PRICE_*_NCH` overrides, so the legacy code defaults still apply.
- Burn has no `BURN_PRICE_*_NCH` overrides, so the legacy code defaults still apply.
- `BURN_API_MONTH_PRICE_NCH=1,000,000` is 15x below the strategy PDF's 15,000,000 NCH / 30-day Developer API price.
- The current Groups owner price 5,000,000 NCH / 30 days is treated as the operator's existing approximately 5 USDT anchor; neither supplied PDF defines that SKU.
- EmerSSH and Wormhole prices are not changed because the source PDFs do not specify new amounts.
- 1:1 minute package sale flags and package prices remain unchanged.

The static baseline fragment is a migration reference for the present static-NCH code. It is not a replacement for the future live orderbook oracle.

## Safety / rollout

- The 72-hour shadow run is required before price conversion is enabled.
- The `0.005` example floor must not be set until it is calibrated against real 50/100 USDT bid-depth observations and explicitly approved.
- Public XBTS asset listing currently labels native NCH and NESS as Online; the displayed ERC-20 USDT gateway entry is Maintenance. The exact v2 `/assets` object and USDT settlement/withdrawal route must be checked before relying on a USDT fallback.
- `NCH_XPUB_ENABLED=1` is not a proof of correctness. Run `python scripts/validate_nch_xpub.py`; it validates three receiving-address vectors and does not require or accept a seed/private key.
- Voice Groups/SFU must remain fail-closed until SFU URL/API credentials, exact server image digest/attestation, token revocation, ICE/TURN and real browser-to-browser media tests pass. The supplied `.env` has no SFU endpoint or credentials even though enable flags are set to `1`.
- The already-built local LiveKit JavaScript bundle in the operator's SmartIDE workspace is not part of this project archive; extracting over the workspace does not delete it.
- Secrets pasted into the development conversation should be rotated before public exposure. The release contains no `.env`, private environment file, database, wallet key, or runtime cache.

## Verification

- Python: **817 passed, 12 skipped, 82 subtests passed**, with 9 warnings. `tests/test_burn_download_quota.py` remains uncollected in this environment because `werkzeug.test` is unavailable; it is not counted as passing.
- Node: **118/118 passed**.
- `python -m py_compile scripts/xbts_market_probe.py`: PASS.
- `bash -n scripts/xbts_shadow_collect.sh`: PASS.
- Targeted XBTS probe unit tests: **9/9 passed**.
- Live XBTS JSON API request from the build environment: NOT VERIFIED; DNS could not resolve `cmc.xbts.io`. Run the probe from the operator's Termux/VPS.

## SmartIDE / Termux commands

Single snapshot:

```bash
cd /storage/emulated/0/NESS_SUITE
python scripts/xbts_market_probe.py --timeout 15 \
  --db "$HOME/.local/share/ness-suite/xbts-pricing-shadow.sqlite3" \
  --json "reports/xbts_market_probe_$(date -u +%Y%m%dT%H%M%SZ).json"
```

Start 72-hour observation loop (15 minutes per sample):

```bash
cd /storage/emulated/0/NESS_SUITE
bash scripts/xbts_shadow_collect.sh
```

The loop runs in the foreground and stops with `Ctrl+C`. On Android, battery optimisation may suspend a long-running terminal process; use a VPS for uninterrupted 72-hour observations.

Validate the watch-only receiving xPub independently:

```bash
cd /storage/emulated/0/NESS_SUITE
python scripts/validate_nch_xpub.py
```

Do not enable Group/SFU sales flags as a substitute for completing the media and payment release gates.
