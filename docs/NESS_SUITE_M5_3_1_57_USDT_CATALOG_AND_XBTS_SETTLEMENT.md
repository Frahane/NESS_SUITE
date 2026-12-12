# NESS SUITE M5.3.1.57 — USDT Catalog / XBTS NCH Settlement

**Date:** 10 December 2026  
**Base:** M5.3.1.56 — XBTS Dynamic Economy & Monthly IP Privacy

## Commercial contract

All first-party service prices are catalogued in **USDT**. No service price is configured as a fixed NCH amount. At the moment a customer creates a new checkout, the backend asks the XBTS on-chain oracle for a fresh executable direct bid-book walk against `XBTSX.USDT` (`1.3.5589`) and computes the NCH amount due. The payment intent records an immutable quote snapshot, including catalog price, settlement asset and amount, execution buffer, route, market-risk policy, block metadata, quote expiry and book hash.

The web UI follows the same separation:

1. Service cards and plan selectors show the commercial USDT price.
2. When the user opens checkout, the server returns the exact NCH amount calculated from the current XBTS book.
3. The checkout shows both values: the USDT catalog anchor and the NCH amount to send.
4. The quote is frozen for the intent lifetime (default 600-second market quote, constrained by the shorter payment-intent expiry where applicable). A retry resumes the original intent and does not reprice it.
5. If the book is stale, empty, too shallow or cannot be identified safely, no new paid intent is created.

The engine does not use `last`, ticker midpoint, a static NCH rate, a synthetic floor or inverse ticker arithmetic. The NCH amount is rounded upward to the chain's supported settlement precision. The quoted amount is gross of third-party XBTS fees unless the quote says otherwise; the configured execution buffer is not represented as a fee guarantee.

## USDT catalog configuration

| Product | Environment variables |
|---|---|
| TempMail | `PRICE_FLASH_USDT`, `PRICE_SESSION_USDT`, `PRICE_DAY_USDT`, `PRICE_WEEK_USDT`, `PRICE_MONTH_USDT` |
| Storage | `STORAGE_PRICE_SPARK_USDT`, `STORAGE_PRICE_FLASH_USDT`, `STORAGE_PRICE_DAY_USDT`, `STORAGE_PRICE_WEEK_USDT`, `STORAGE_PRICE_MONTH_USDT` |
| Burn drops | `BURN_PRICE_FLASH_USDT`, `BURN_PRICE_SESSION_USDT`, `BURN_PRICE_DAY_USDT`, `BURN_PRICE_WEEK_USDT`, `BURN_PRICE_MONTH_USDT` |
| Burn Developer API | `BURN_API_MONTH_PRICE_USDT` |
| Wormhole | `WORMHOLE_DPO_PRICE_USDT`, `WORMHOLE_OFFLINE_PRICE_USDT` |
| EmerSSH | `SSH_PRICE_FLASH_USDT`, `SSH_PRICE_DAY_USDT`, `SSH_PRICE_WEEK_USDT`, `SSH_PRICE_MONTH_USDT` |
| Voice minute packages (optional) | `NESS_VOIP_PACKAGE_PRICES_USDT` JSON object |
| Voice IP Privacy | `NESS_VOIP_IP_MASKING_SUBSCRIPTION_PRICE_USDT` |
| Group owner subscription | `NESS_VOIP_GROUP_SUBSCRIPTION_PRICE_USDT` |

Compatibility fields named `price_nch` in public API payloads are always zero for catalog plans and must not be used as price inputs. `BURN_API_MONTH_PRICE_NCH` remains a zero-valued compatibility constant only. No `*_PRICE_NCH` dotenv override is read for a commercial product.

## Initial commercial anchors

The supplied Termux `.env` uses the following initial values. They are operator-editable commercial prices, not exchange-rate estimates:

| Product | USDT price |
|---|---:|
| TempMail Flash / Session / Day / Week / Month | 0.01 / 0.04 / 0.11 / 0.38 / 1.05 |
| Storage Spark / Flash / Day / Week / Month | 0.00 / 0.01 / 0.05 / 0.19 / 0.56 |
| Burn Flash / Session / Day / Week / Month | 0.01 / 0.04 / 0.12 / 0.41 / 1.17 |
| Burn Developer API Month | 0.59 |
| Wormhole DPO / Offline | 0.16 / 0.16 |
| EmerSSH Flash / Day / Week / Month | 0.01 / 0.02 / 0.06 / 0.14 |
| IP Privacy / 30 days | 1.50 |
| Groups owner / 30 days | 5.00 |

These are launch catalogue choices. They do not imply that one NCH has any fixed USDT value.

## Payment and continuity invariants

- A new checkout has one unique intent and one unique xPub-derived NCH receive address when xPub allocation is enabled.
- The market quote is stored with the intent. A repeated checkout key resumes that immutable record before querying XBTS.
- The NCH amount and destination cannot be changed by a browser retry.
- Verification is performed against the configured PrivateNess Fiber source and retains the canonical-block / transaction checks.
- Only explicit temporary not-found or indexing/confirmation states receive automatic bounded retry. Ambiguous settlement outcomes, mismatches and reused TXIDs are not retried.
- Free tiers have a zero USDT catalog price and do not create a paid settlement quote.

## Operational gates

XBTS read-only observation and launch bootstrap can be enabled with: `NESS_XBTS_ORACLE_ENABLED=1`, `NESS_XBTS_PRICING_ACTIVATION_CONFIRMED=1`, `NESS_XBTS_LAUNCH_BOOTSTRAP_ENABLED=1`, `NESS_XBTS_LAUNCH_MAX_CATALOG_USDT=20`, and `NESS_XBTS_LAUNCH_MAX_MAKER_SHARE_PERCENT=100`. Bootstrap allows a small quote against one identified maker; it marks that quote as concentrated and does not create liquidity. Empty or insufficient buyer depth still blocks checkout.

Direct 1:1 Voice calls remain free. IP Privacy is a separately priced 30-day USDT subscription; its sales switch must stay off until the public Coturn endpoint, relay IPs, shared secret, firewall, quotas and two-network relay tests are verified. Group Calls sales and media remain independently disabled until the self-hosted SFU, local LiveKit browser SDK and server-enforced participant removal/rejoin behavior are qualified.

The base `.env.example` is intentionally fail-closed for these infrastructure-dependent features. The user-specific Termux `.env` supplied separately preserves known xPub values and existing non-production integration settings. Do not copy it to production unchanged; run the production preflight, migrate data to private persistent paths, configure off-site encrypted backups and rotate the exposed secrets first.
