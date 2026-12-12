# NESS SUITE — utility-led XBTS launch and payment verification retry

**Release:** M5.3.1.55  
**Date:** 2026-12-10  
**Scope:** XBTS NCH/NESS quote qualification, customer payment verification and retry UX.

## 1. Commercial principle: utility creates the initial demand

NESS SUITE is intended to be a real use-case for NCH and NESS. The launch must
not depend on the exchange first having an institutional multi-maker book. A
new product purchase using NCH is itself an economic use-case and a reason for
users to acquire and hold NCH.

This does not permit a synthetic rate. Every payable NCH quote is still derived
from the current direct `NCH/XBTSX.USDT` bid book and must pass all mechanical
checks: correct chain and asset IDs, fresh head block, complete buyer depth for
the requested USDT amount plus execution buffer, correct precision and exact
payer-facing rounding. There is no ticker, last-trade, midpoint, fixed NCH rate,
or synthetic minimum price fallback.

## 2. Strict market mode and launch bootstrap mode

The strict multi-maker policy remains observable:

- at least two independent, identified bid makers;
- top-maker share no higher than the configured 70% threshold;
- market classification `standard` when those conditions pass.

A separate utility-led bootstrap policy can qualify a small catalog checkout
when the strict test fails because the book is concentrated. Defaults:

- `NESS_XBTS_LAUNCH_BOOTSTRAP_ENABLED=1`;
- `NESS_XBTS_LAUNCH_MAX_CATALOG_USDT=20`;
- `NESS_XBTS_LAUNCH_MAX_MAKER_SHARE_PERCENT=100`.

The bootstrap requires at least one identified maker and a complete direct bid
walk. It only permits catalog items at or below the configured per-intent USDT
cap. A single-maker quote is labelled `launch_bootstrap_single_maker` and
`market_risk=concentrated`; the strict market-quality result remains false.

The bootstrap does **not** permit a quote when the bid book is empty, identity
is missing, the block is stale, pair IDs are wrong, or available bids cannot
cover the full payer amount. Those states return no payable quote. The quote
is an executable-depth snapshot, not a promise that the book will remain
available or that treasury will immediately liquidate the received tokens.

The 72-hour shadow collector is ongoing monitoring and calibration, not a
precondition for creating the first product use-cases. The operator activation
switch and separate product/media release gates remain authoritative.

## 3. December 10 observed NCH quote (historical sample only)

The operator's read-only probe reported at 10:16 UTC on 2026-12-10:

- Catalog item: `5.00 XBTSX.USDT`;
- execution buffer: 250 bps; target: `5.125 USDT`;
- calculated payer amount: `43,785 NCH`;
- simulated gross bid proceeds: `5.125056 USDT`;
- direct market: `NCH/XBTSX.USDT`;
- chain: expected XBTS chain ID; block 116846019;
- one identified maker, 100% top-maker concentration.

This is a timestamped observation, not a permanent NCH price. The amount must
be recalculated on each new quote and locked immutably only after the payment
intent is created. The probe explicitly reported that market fees were not
deducted; checkout/UI wording must not represent this gross value as net
liquidation proceeds.

## 4. NESS valuation and payment-rail boundary

The XBTS oracle can calculate NESS valuation and a dynamic NESS token amount
from the direct `NESS/XBTSX.USDT` buyer book. NESS quotes use the strategy
surcharge configured by `NESS_XBTS_NESS_PREMIUM_BPS` (default 1500 bps).

However, M5.3.1.55 does not yet provide a generic NESS base-coin payment-intent
ledger and settlement receipt across every product. Therefore NESS remains
valuation-only until that rail is implemented and tested end-to-end. Do not
open NESS-denominated sales merely because an XBTS valuation is available.
NCH remains the supported product payment rail in the current settlement code.

## 5. Automatic verification retry

One user action can execute at most three verification attempts against the
same immutable `intent_id` and the same normalized transaction hash. The
browser waits approximately 1.2 seconds before attempt 2 and 2.4 seconds before
attempt 3.

Only these explicit pre-settlement chain states are retryable:

- `transaction_not_found`;
- `transaction_status_unavailable`;
- `transaction_unconfirmed`;
- `transaction_inclusion_pending`;
- `confirmations_pending`.

Address mismatch, amount mismatch, plan/owner conflict, transaction reuse,
expired intent, receipt recovery, ambiguous server failure and client/network
timeout are not automatically retried. A timeout can occur after a server has
committed a result but before the response reaches the browser; blindly
replaying it would be unsafe.

The canonical chain proof is unchanged. Each attempt still checks transaction
identity, source-chain identity, canonical inclusion, a stable same-source
chain-head snapshot and the inclusion block again. `PAYMENT_MIN_CONFIRMATIONS`
is unchanged. The browser retries indexer/confirmation readiness, not the
cryptographic or canonical proof.

The retry helper is used by small verification requests: Mail and renewal,
Voice packages, Group subscription, SSH, Wormhole and Invoice. Large multipart
Storage and Burn creation uploads are intentionally not replayed: repeating an
encrypted multi-megabyte upload would waste bandwidth and server resources. A
separate lightweight pre-verification endpoint is required before automatic
retries are enabled for those creation uploads. Storage and Burn renewals are
small requests and use the retry helper.

## 6. xPub compatibility

The existing xPub derivation flow and its reference vectors are unchanged in
this release. This work does not modify address derivation, account path,
wallet identity, allocation index or xPub configuration. The improvement is
limited to verification orchestration after the user submits the transaction
hash.

## 7. Release safety

- XBTS shadow oracle is read-only; it does not place orders or transfer assets.
- Quote expiry remains 600 seconds and payment-intent amount remains immutable.
- Two-hop BTS valuation remains non-atomic and is not used for payable quotes.
- Group media sales remain closed until the separate LiveKit client/SFU release
  qualification is completed.
- No claim is made that NESS settlement or every catalog product has already
  migrated to dynamic USDT pricing.
