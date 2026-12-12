# NESS SUITE — XBTS Dynamic USDT Catalogue Settlement

**Implementation:** M5.3.1.53  
**Runtime:** Termux / SmartIDE / Linux VPS  
**Market source:** XBTS BitShares on-chain `database_api.get_order_book`  
**Activation:** fail-closed; all production switches default to `0`.

## 1. Economic rule — correct direction of conversion

The commercial catalogue is denominated in **USDT**. The amount payable in NCH (and, when a product/payment rail supports it, NESS) is recalculated for each new checkout from the live XBTS buyer order book.

The system does **not** preserve a static `5,000,000 NCH` payment amount. That previous Groups amount is used only as historical context for the initial `5.00 USDT / 30-day` catalogue anchor (the old documents used an approximate 1,000,000 NCH per USDT conversion). The old exchange-rate approximation is not used by the new engine.

For the Groups owner subscription:

- Catalogue anchor: **5.00 XBTSX.USDT per 30 days** (`NESS_VOIP_GROUP_SUBSCRIPTION_PRICE_USDT`).
- Default execution/volatility buffer: **250 bps (2.5%)**; configurable in `.env`.
- Initial USDT target for the order-book simulation: **5.125 USDT**.
- NCH due: calculated from the amount of NCH that must be sold into current direct XBTS buyer bids to reach that target, rounded upward to the whole NCH coin-hour payment unit.
- If there is no buyer depth, if depth is insufficient, or if the book is not qualified, there is no payable NCH amount and no new checkout is created.

This creates no synthetic liquidity and no price floor. When real NCH demand strengthens the bids, fewer NCH are required for the same USDT catalogue price. When bids weaken or disappear, more NCH are required or a quote becomes unavailable.

The 5.00 USDT Groups anchor is a commercial catalogue choice, not an XBTS exchange rate. It is configurable. It is positioned below public per-user list pricing: Zoom Workplace Pro is USD 14.16/user/month with annual billing or USD 16.99/user/month with monthly billing; Google Workspace Business Starter is USD 7/user/month with an annual commitment (USD 8.40 on the flexible monthly plan). These suites are not identical to a four-person NESS Voice Groups room, and regional taxes, currency and included capabilities differ. Treat USD 5.00 as a proposed owner-only launch price, subject to infrastructure-cost validation and owner approval. The comparison is a competitive reference, not a margin guarantee. Sources: [Zoom official pricing](https://zoom.us/pricing) and [Google Workspace plan billing](https://knowledge.workspace.google.com/admin/billing/compare-flexible-and-annual-fixed-term-payment-plans). [Zoom official pricing](https://zoom.us/pricing).

## 2. XBTS asset identity

The oracle never resolves USDT by ticker alone. It pins the chain and all four exact on-chain assets:

| Asset | Graphene ID | Symbol | Market precision |
|---|---|---|---:|
| NCH | `1.3.6181` | `XBTSX.NCH` | 3 |
| NESS | `1.3.6041` | `XBTSX.NESS` | 6 |
| BTS | `1.3.0` | `BTS` | 5 |
| USDT | `1.3.5589` | `XBTSX.USDT` | 6 |

The separate unprefixed `USDT` asset `1.3.1295` is not accepted. The node Chain ID, asset IDs/symbols/precision, returned market-pair IDs, head block freshness and bid-level price/amount arithmetic are verified.

## 3. Order-book-to-token calculation

The engine uses the direct `NCH/XBTSX.USDT` or `NESS/XBTSX.USDT` market and the **bid** side, because the treasury must be able to sell received token into real buyers to realize the USDT catalogue amount.

For a catalogue price `P`, execution buffer `b`, and optional asset premium `s`:

`USDT_target = P × (1 + s) × (1 + b)`

The quote engine walks bids from the highest effective USDT-per-token rate down, calculating the token quantity needed to cover the entire target. It uses `Decimal`, exact order `base`/`quote` amounts and the configured on-chain precisions. It rounds the payer-facing quantity upward and then re-walks the book with that exact amount to ensure it really covers the target.

**Payment-unit rule:** the current NCH payment verifier settles whole Fiber coin-hours (integer NCH). XBTSX.NCH itself has three decimals. The payer amount is therefore rounded upward to whole NCH, not to fractional XBTS milli-units. A separate payment rail must be qualified before using NESS as an actual checkout settlement asset.

No last trade, ticker, midpoint, stale cache, extrapolated partial depth, static conversion factor or synthetic floor is allowed. Reverse market valuation is an internal server diagnostic only. Public diagnostic endpoints are disabled; customer-facing surfaces receive NCH-only quotes.

### Market-quality guard

A complete bid book is not automatically production-qualified. The actual amount consumed must include at least two distinct maker accounts, and no single maker may provide more than 70% of the consumed token quantity by default. Missing maker identity, inadequate diversity or excessive concentration leaves the quote indicative only and blocks checkout.

- `NESS_XBTS_MIN_MAKERS=2`
- `NESS_XBTS_MAX_TOP_MAKER_SHARE_PERCENT=70`

### Direct vs BTS route

The direct pair is required for production checkout. The `NCH/BTS -> BTS/XBTS.USDT` and `NESS/BTS -> BTS/XBTS.USDT` paths remain diagnostic only because two independent transactions cannot be treated as an atomic conversion. The optional BTS route does not silently replace a missing direct bid book.

## 4. Quote snapshot and payment integrity

Each new Group checkout captures an immutable snapshot in the same database transaction as its payment intent:

- USDT catalogue price and USDT target including buffer;
- integer NCH amount due;
- market rate/VWAP and simulated gross USDT proceeds;
- exact quote asset ID, route, block number/time, checked time and expiry;
- SHA-256 digest of the complete captured order-book data.

The payment intent reserves one address and one exact integer NCH amount. Checkout idempotency returns that original intent and amount even if the live market later changes. Verification of an already-created intent does not require another order-book lookup; an XBTS outage cannot change an existing payable amount or strand its payment verification.

The market quote TTL defaults to 600 seconds. New checkout requires a fresh head block (default maximum age 90 seconds), direct route, complete depth, market-quality pass, operator pricing activation, media release readiness and existing payment binding safeguards.

## 5. API surface

- `GET /api/economics/settlement-quote` — disabled for public callers. The conversion function runs server-side only; no public response exposes the private USDT catalogue anchor or valuation snapshot.
- `GET /api/economics/market-value` — disabled for public callers. Reverse market valuation remains an internal server diagnostic.
- `GET /api/catalog/nch-prices?product=...` — exposes short-lived customer-safe catalogue display quotes in NCH only.
- Product payment-intent endpoints — capture a separate, fresh immutable NCH amount and bind it to a unique xPub-derived receiving address.
- `POST /api/voip/group-subscription/status` — returns NCH price availability and the current NCH amount only.
- `POST /api/voip/group-subscription/intent` — creates an immutable, qualified NCH checkout.

All customer catalogue screens use NCH-only display quotes; public USDT diagnostic endpoints remain disabled. XBTS remains a read-only conversion oracle, not a payment network.

## 6. Configuration

Relevant `.env.example` values:

```dotenv
NESS_VOIP_GROUP_SUBSCRIPTION_PRICE_USDT=5.00
NESS_XBTS_EXECUTION_BUFFER_BPS=250
NESS_XBTS_NESS_PREMIUM_BPS=1500
NESS_XBTS_ORACLE_ENABLED=0
NESS_XBTS_PRICING_ACTIVATION_CONFIRMED=0
NESS_VOIP_GROUP_CALLS_ENABLED=0
NESS_VOIP_GROUP_SUBSCRIPTION_SALES_ENABLED=0
NESS_VOIP_GROUP_SUBSCRIPTION_PAYMENT_BINDING_CONFIRMED=0
```

The legacy `NESS_VOIP_GROUP_SUBSCRIPTION_PRICE_NCH` setting is no longer used. Do not copy it back into the active `.env`. New sales remain closed until operator qualification, real payment verification and media release gates all pass.

## 7. Shadow procedure — Termux / SmartIDE / VPS

From the project root:

```bash
python -m pip install -r requirements-xbts-oracle.txt
# Installs websockets plus python-dotenv (shared .env/private-secret loader).
python scripts/xbts_economic_probe.py --asset NCH --price-usdt 5.00 --buffer-bps 250 \
  --json reports/xbts_economic_probe.json
```

For 72 hours at 15-minute intervals:

```bash
bash scripts/xbts_economic_shadow_collect.sh
```

Default output is outside the project tree:

`$HOME/.local/share/ness-suite/xbts-economic-shadow.jsonl`

The file contains derived aggregates and book hashes, not raw rows, account names or account IDs. A VPS is recommended for uninterrupted collection; Android battery management can suspend Termux.

## 8. RPC trust boundary and limitations

The oracle reads public Graphene RPC responses over TLS and checks Chain ID, pinned asset objects, pair IDs, arithmetic and block freshness. It is not a standalone BitShares light client and does not cryptographically prove every limit order against a locally validated block. It currently selects the first healthy configured node rather than a multi-node quorum. Operator review of node diversity and trust is required during the shadow window; Chain ID agreement alone is not cryptographic proof of an honest order book.

The build environment could not resolve public XBTS WebSocket hosts. Therefore no live NCH amount or current exchange rate is asserted in this release. The operator must run the probe from SmartIDE/Termux/VPS. All sales flags remain disabled in the example configuration.
