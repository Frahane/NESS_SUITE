# NESS SUITE M5.3.1.63 — NCH Price Reference & IP Privacy UX Fix

**Base:** M5.3.1.62  
**Release date:** 2026-12-11

## 1. What changed

### 1.1 NCH price must not depend on immediate XBTS buying capacity

The shared commercial pricing path now separates three independent facts:

1. A positive NCH price can be calculated from a valid observed XBTS bid reference.
2. The available order-book depth may or may not cover the full catalogue notional.
3. The market may or may not meet execution-quality policy (maker diversity, concentration and bootstrap constraints).

Only the first fact determines whether an indicative NCH price exists. The second and third remain private market-risk diagnostics and no longer suppress the catalogue price. This is required because a customer may already hold NCH or receive it from NESS and settle directly on PrivateNess without buying NCH on XBTS.

When the visible order book cannot cover the full notional, the oracle uses the volume-weighted average rate of valid observed bids as an **indicative valuation reference**, rounds the resulting NCH amount conservatively, and records `market_capacity_sufficient=false`. It does not place an XBTS order and does not promise that the full amount can be bought on XBTS. If there are no valid positive bids at all, the oracle does not invent a rate or silently substitute a fixed price.

`catalog_pricing.py`, Voice IP Privacy and Groups pricing now accept a valid positive price reference independently of `production_eligible`. Checkout remains bound to the exact NCH amount and existing PrivateNess payment verification path.

### 1.2 NESS Burn Developer API — 20 USDT anchor regression

A regression test configures the private `BURN_API_MONTH_PRICE_USDT` anchor to `20` and verifies that the public catalogue returns an NCH quote when the test market reference is valid even though execution qualification is false. The fixture amount is test data, not a claim about the live XBTS rate.

No USDT amount is added to the customer-facing UI. USDT remains a private server-side pricing anchor.

### 1.3 NESS Voice IP Privacy UX

The previous verbose panel and hard-disabled checkbox have been replaced with a compact, touch-responsive control:

- Primary label: **Hide my IP address**.
- Monthly NCH price is displayed independently from relay readiness.
- The control is no longer inert. A tap reports the actual state and can start checkout only when server-side sales qualification is satisfied.
- States are concise: `Ready to activate`, `Relay setup pending`, `Payment setup pending`, or `Protected until …`.
- No claim of active IP protection is made until the entitlement and relay are both ready.

The server-side gate still requires a deployed TURN relay, configured relay IPs and secret, confirmed relay guardrails, the commercial/payment binding confirmations, a valid NCH quote, and the existing on-chain payment verification dependencies. This release does not bypass those controls.

### 1.4 XBTS banner visual correction

The shared XBTS route banner now follows NESS theme tokens for its surface, text, muted copy, borders, and success accent. This removes the fixed dark panel and low-contrast text seen in the supplied light-theme screenshots. The shared component is referenced by 10 service/hub templates.

### 1.5 Payment integrity retained

This release does not replace or redirect the established payment route. Customers still pay NCH directly to the PrivateNess payment address generated through the existing xPub flow. Transaction verification remains on the PrivateNess Network Explorer path. XBTS is a private valuation source, not the payment recipient.

## 2. Validation

| Validation | Result |
|---|---:|
| Python suite (excluding one module that cannot be collected) | 868 passed |
| Python skipped tests | 12 |
| Python subtests | 130 passed |
| Python warnings | 9 |
| Targeted Burn API / 20-USDT / catalogue / IP Privacy tests | 20 passed |
| Native Node test suite | 118/118 passed |
| JavaScript syntax (`node --check static/js/voip.js`) | Passed |
| Python compilation (`py_compile`) | Passed |
| Jinja template parse | 12/12 passed |
| Old verbose IP Privacy copy scan | No matches |
| XBTS banner stylesheet references | 10 templates use v2 |

The module `tests/test_burn_download_quota.py` was excluded because this build environment does not have `werkzeug.test`; it could not be collected. The full Python suite is therefore not described as fully collected or completely validated.

No live XBTS order, on-chain payment, Coturn relay session, two-network IP-leak test, or physical-device call was performed as part of this patch.

## 3. Security, infrastructure and privacy boundaries

The source `.env.example` keeps IP Privacy sales closed by default. Runtime activation remains fail-closed until a real TURN service is deployed and configured with pinned relay IPs, a strong secret, verified relay guardrails and confirmed payment binding. A visible NCH price does not mean the relay is live.

A single TURN relay prevents the remote caller from receiving the user's public IP through WebRTC ICE candidates when relay-only media routing is enforced. The TURN operator still necessarily processes the source IP and connection metadata. Therefore the stronger requirement that no single infrastructure operator can observe the user's IP/metadata requires a separately designed multi-hop relay with split ingress/egress trust and strict metadata/log minimization. M5.3.1.63 does not claim that stronger protection is deployed.

A fresh market-derived price still requires at least one valid positive observed bid reference. An entirely empty or invalid bid book produces no fresh price; the system does not invent an exchange rate.

## 4. Manual update

The ZIP contains the project under `NESS_SUITE/`. Replace project files manually using the normal process. The archive excludes private `.env` files, databases, runtime data, keys and caches. It does not include an automated deployment CLI and does not overwrite the user's environment or local database.
