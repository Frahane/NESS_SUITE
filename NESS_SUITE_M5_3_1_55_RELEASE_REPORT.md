# NESS SUITE M5.3.1.55 — XBTS Bootstrap & Payment Verification Reliability

**Release date:** 2026-12-10  
**Release scope:** XBTS launch/bootstrap quoting, customer-safe chain verification retries, cross-product checkout UX, regression contracts.

## Product and economic principle

NESS SUITE is the utility layer intended to create real demand for NCH and NESS. The exchange must not first reach institutional liquidity before a first small product use-case can be quoted. The release therefore separates the strict multi-maker quality classification from a bounded launch-bootstrap policy.

The bootstrap policy is not a synthetic price. A payable NCH amount still requires the direct NCH/XBTSX.USDT bid book, exact asset identity (`1.3.6181` and `1.3.5589`), the expected XBTS chain, a fresh head block, identified maker data, a complete bid walk for the entire catalog amount plus buffer, and settlement-precision rounding. A small checkout can qualify with one identified maker when the quote is within the configured launch cap; the quote is explicitly tagged `launch_bootstrap_single_maker` / `concentrated`. Empty books, incomplete depth, missing maker identity, stale blocks or invalid pair identity still fail closed.

Defaults in `.env.example`:

- `NESS_XBTS_LAUNCH_BOOTSTRAP_ENABLED=1`
- `NESS_XBTS_LAUNCH_MAX_CATALOG_USDT=20`
- `NESS_XBTS_LAUNCH_MAX_MAKER_SHARE_PERCENT=100`
- `NESS_XBTS_NESS_PREMIUM_BPS=1500`
- `NESS_XBTS_PRICING_ACTIVATION_CONFIRMED=0` (operator activation remains an independent gate)

The observed 2026-12-10 NCH quote supplied by the operator (5.00 USDT catalog price, 250 bps buffer, 43,785 NCH, 5.125056 gross USDT bids, one maker at 100%) is documented only as a timestamped sample, never as a fixed rate. Fees were not deducted from that sample.

NESS valuation uses a configurable premium, but this release does not implement generic NESS base-coin payment-intent settlement end-to-end. NESS remains valuation-only until that payment rail exists. The xPub derivation, wallet identity, path, allocator, index and reference vectors are not modified by this release.

## Transaction verification UX

A single user action now makes at most three read-only verification attempts for the same payment intent and same TXID, with delays of approximately 1.2 and 2.4 seconds. Retries are allowed only for these explicit pre-settlement states:

- `transaction_not_found`
- `transaction_status_unavailable`
- `transaction_unconfirmed`
- `transaction_inclusion_pending`
- `confirmations_pending`

Address/amount mismatch, transaction reuse, plan/owner conflicts, expiry, fulfilment recovery, unknown errors, and transport timeout are not automatically retried. This avoids replaying a payment operation whose commit status is ambiguous.

Retries are integrated into lightweight payment verification/renewal paths for Mail, Voice, Group subscription, SSH, Wormhole, Invoice, and Storage/Burn renewals. Large multipart Storage/Burn creation uploads remain single-shot until separate lightweight payment preflight endpoints are implemented; this avoids retransmitting large encrypted payloads for a chain-indexing delay.

The canonical chain verification itself is unchanged. The helper only automates retry of the explicitly transient discovery/confirmation states; it does not weaken source-chain identity, canonical inclusion, confirmation-depth or same-chain-head checks.

## Validation

- Python: **842 passed, 12 skipped, 82 subtests passed**; `tests/test_burn_download_quota.py` was excluded because `werkzeug.test` is unavailable in the build environment.
- Standalone JavaScript test programs: **9 test programs passed**.
- Native suite: **118 passed, 0 failed**.
- Syntax: modified JavaScript files passed `node --check`; modified Python modules passed `py_compile`.
- xPub: no derivation or allocator changes in this release.

## Deployment notes

1. Preserve the existing private `.env`; do not replace xPub fields or wallet secrets.
2. Add/update only the XBTS launch settings listed above. Keep pricing activation disabled while product checkout migrations and operational qualification continue.
3. Run the live `scripts/xbts_economic_probe.py` from Termux/SmartIDE/VPS against the actual XBTS WebSocket node. Confirm `launch_bootstrap_eligible=true` for a sufficient live bid book; the current rate must be recalculated for every new quote.
4. Group Call audio sales remain gated until the self-hosted SFU, locally served SDK, participant revocation and real multi-device media tests are qualified.

## Known remaining work

- Add a server-side, lightweight payment-preflight workflow for large Storage/Burn creation uploads, so verification retry can finish before the encrypted file is sent.
- Migrate remaining product catalogs and their payment-intent/settlement flows to the shared USDT catalogue + XBTS quote model. This release does not claim that legacy NCH prices for TempMail, Storage, Burn, Wormhole, EmerSSH and Voice minute packages have all been converted.
- Implement the generic NESS base-coin payment-intent and settlement ledger before enabling NESS-denominated checkouts.
- Complete LiveKit SFU + PWA SDK production qualification before opening Group Call audio sales.
