# NESS SUITE M5.3.1.57 — USDT Catalog & XBTS Dynamic NCH Settlement

Date: 2026-12-10

## Commercial pricing contract

All NESS SUITE service-plan prices are configured in USDT. No service-plan checkout reads a static `*_PRICE_NCH` value. At creation of a new payment intent, the backend requests a fresh quote from the XBTS on-chain buyer book for `XBTSX.USDT` (`1.3.5589`) and calculates the payable NCH amount. The quote and market evidence are persisted with the payment intent and remain immutable for that intent. The default quote validity is 600 seconds.

The service UI presents the catalogue price in USDT. At checkout it presents the exact NCH amount from the live XBTS quote, the payment address, and the expiration. The NCH amount is a settlement result, not a commercial price. An expired or invalidated quote requires a new checkout intent and new quote; an existing intent is resumed idempotently with its original amount.

## USDT catalog anchors in the supplied Termux configuration

| Product | Plan | USDT |
|---|---|---:|
| TempMail | Flash / Session / Day / Week / Month | 0.01 / 0.04 / 0.11 / 0.38 / 1.05 |
| Storage | Spark / Flash / Day / Week / Month | 0 / 0.01 / 0.05 / 0.19 / 0.56 |
| NESS Burn | Flash / Session / Day / Week / Month | 0.01 / 0.04 / 0.12 / 0.41 / 1.17 |
| Burn Developer API | Month | 0.59 |
| Wormhole | DPO / Offline | 0.16 / 0.16 |
| EmerSSH | Flash / Day / Week / Month | 0.01 / 0.02 / 0.06 / 0.14 |
| Voice IP Privacy | 30 days | 1.50 |
| Group owner subscription | 30 days | 5.00 |

These are configurable launch catalogue anchors, not a statement of NCH value. The quote engine uses the configured XBTS execution buffer and current order-book depth; it does not set a fixed exchange rate.

## XBTS identity and quote controls

- Network Chain ID is checked by the oracle.
- Settlement market is direct NCH / `XBTSX.USDT`.
- USDT asset ID is pinned to `1.3.5589`; generic USDT `1.3.1295` is not substituted.
- Quote side is the buyer side (bids), because the treasury receives NCH and values its executable sale into USDT.
- Quote TTL: 600 seconds.
- Execution buffer: 250 bps in the supplied configuration.
- Launch bootstrap is enabled in the supplied configuration for catalog values up to 20 USDT and a maximum top-maker share of 100%; concentrated liquidity remains explicitly marked as concentrated. The regular market-quality thresholds remain separately recorded.
- BTS routing remains disabled; no synthetic or non-atomic cross-market route is introduced.

## Checkout scope

The common USDT catalog and quote/snapshot integration cover TempMail, Storage, NESS Burn, Burn Developer API, EmerSSH, Wormhole, optional prepaid Voice packages, IP Privacy and Groups. Merchant-created invoices remain merchant-defined rather than fixed service-plan products.

Legacy `price_nch` fields, where retained for old response-schema compatibility, are zero and are not used as a price source. `NESS_VOIP_PACKAGE_PRICES_USDT` is the only accepted map for optional minute packages; the supplied configuration leaves it empty and keeps those sales disabled. Direct 1:1 calls remain free.

## Release gates — deliberately distinct from pricing

- XBTS oracle and pricing activation are enabled in the supplied Termux configuration.
- Burn Developer API is enabled, subject to production preflight and live XBTS availability.
- IP Privacy has a 1.50 USDT monthly price, but sales stay disabled until a public Coturn deployment is configured and independently qualified. A configured price does not claim that an unconfigured relay is available.
- Groups has a 5.00 USDT monthly owner price, but Group Calls and subscription sales remain disabled until the SFU/client SDK, transport and participant removal/revocation behavior are qualified.
- `NESS_ENV=development` is intentional for the supplied Termux/staging file. It is not a production server profile.

## xPub validation

The Account xPub and three user-provided reference addresses were not changed. `scripts/validate_nch_xpub.py --stdin` passed, confirming that `/0/0`, `/0/1` and `/0/2` derive the supplied reference addresses. This validates derivation only; it does not certify the live chain endpoint, confirmations, reorg handling or end-to-end production settlement.

## Validation

- Python: 854 passed, 12 skipped, 82 subtests passed.
- JavaScript: 49 passed.
- Native module: 118 passed.
- Targeted catalog/OpenAPI/frontend contracts: 39 passed, 10 skipped, 60 subtests passed.
- Python bytecode compilation and `node --check` passed for modified runtime modules.
- Full test module `tests/test_burn_download_quota.py` was excluded because `werkzeug.test` is not installed in the build environment; it is not counted as passed.
- Dotenv validation: 471 lines, 178 keys, no duplicate active keys, no legacy NCH pricing keys.

## Operational limits

No real payment, market order, blockchain transfer or live VPS deployment was performed during this build. Quote tests use test fixtures/mocks; runtime market availability must be verified from the deployment environment. Rotate all secrets supplied in chat before production. Keep the actual `.env` outside source control and outside the project source ZIP.
