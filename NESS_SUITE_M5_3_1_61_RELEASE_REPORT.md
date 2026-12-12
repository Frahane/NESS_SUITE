# NESS SUITE M5.3.1.61 — NCH-only catalogue display and exact checkout

**Release date:** 2026-12-11  
**Base:** M5.3.1.60 — NCH-only display / Groups UX  
**Release type:** full-project corrective release

## 1. Customer-facing pricing contract

M5.3.1.61 makes the currency shown to customers consistent across the service catalogues and every payment screen:

- Service cards and compact summaries show the dynamically quoted NCH amount. Thousands use uppercase `K` and millions use uppercase `M` (for example, `2.5K NCH` or `15M NCH`).
- Checkout, payment-intent, invoice and payment-detail views show the full integer amount with grouping separators (for example, `2,600 NCH` or `15,000,000 NCH`). No compact suffix is used when the customer is expected to pay.
- Each payment amount has a copy action. The clipboard receives the exact raw integer digits without grouping punctuation, so it can be compared or pasted without formatting ambiguity.
- A copy action refuses to copy a stale amount while a replacement checkout is loading or when the visible amount no longer matches the amount bound to that payment element.
- The phrases `at checkout` and `NCH at checkout` have been removed from customer templates and browser JavaScript.
- Large invoice amounts are formatted as strings to avoid JavaScript floating-point precision loss.

The shared browser checkout module provides the canonical exact and compact formatters. The service pages use a common NCH catalogue endpoint rather than maintaining separate client-side conversion logic.

## 2. Pricing and payment architecture

The configured commercial catalogue anchors remain server-side in the application's private environment/configuration. XBTS is used by the backend as the pricing oracle to calculate NCH display quotes and a fresh immutable NCH amount for each payment intent.

The browser-facing `/api/catalog/nch-prices` response exposes only NCH quote data (`asset: NCH`, plan status and `amount_nch`). It does not serialize the private catalogue anchor, XBTS order-book valuation, market rate or internal pricing snapshot. Public service serializers and the Burn Developer API catalogue were aligned to the same NCH-only contract. Public reverse-market diagnostic endpoints for USDT valuation/settlement were disabled with a `404`; internal quote snapshots remain server-side for payment audit and recovery.

**The settlement rail has not been changed:** payment intents still use the configured PrivateNess Network / Skycoin Fiber NCH payment flow, including the Account xPub-derived receiving address and the configured PrivateNess explorer/source-bound transaction verification. XBTS does not receive customer payments and is not the payment destination.

Catalogue amounts are short-lived indicative display quotes. Payment intent creation independently obtains and permanently binds the exact integer NCH amount, destination address and pricing snapshot. A card quote must never be treated as authorization to send a different amount.

## 3. Other UI continuity retained

- TempMail address blocks retain a constrained flex layout and wrap long generated addresses rather than overflowing horizontally.
- Groups keeps the invitation-first room flow introduced in M5.3.1.60: one primary create/share action, optional room settings, and an invitation URL that pre-fills the join flow for a single explicit join action. This release does not claim that the external SFU has been deployed or qualified.
- IP Privacy copy remains bounded to relay-only WebRTC protection: the peer does not receive the caller's public IP through ICE when relay-only routing is active. The relay operator may still process the source/network metadata required to carry the connection; this release does not claim anonymity from the relay operator.

## 4. Test evidence

The following suites were run against the release worktree on 2026-12-11:

| Validation | Result |
|---|---:|
| Focused catalogue, checkout, UI, Burn API, Groups, IP Privacy and regression Python suites | **224 passed, 10 skipped, 108 subtests passed** |
| NCH xPub, payment verification, explorer pinning, payment-source binding, ledger, idempotency, XBTS oracle and settlement-integrity Python suites | **130 passed** |
| Native Node test suite (`npm test` from `native/`) | **118 passed** |
| Project JavaScript runtime test scripts (`tests/*.js`) | **9 scripts passed**; payment checkout runtime reports 19 passing assertions |
| `node --check` on the shared checkout module and eight modified service scripts | **Passed** |
| Python `compileall` on the modified application modules | **Passed** |
| Customer UI source scan for `price_usdt`, public pricing snapshots and `at checkout` wording in `templates/` and `static/js/` | **No matches** |

### Full-suite limitation

The entire Python repository suite is **not** declared green. One test module cannot be collected in this build environment because `werkzeug.test` (Flask/Werkzeug) is not installed. Installing it was not possible from this network-restricted environment. The targeted suites above ran successfully; the missing module and the incomplete full integration sweep are not represented as passing.

No live on-chain payment, production database mutation, physical-device test, public TURN relay test, or real SFU audio session was performed for this release.

## 5. Existing XBTS market-quality warning

The supplied M5.3.1.60 QA report (`xbts-nch-qa.json`, observed 2026-12-10) records one maker, 100% top-maker concentration and `market_quality_qualified: false`, with a launch-bootstrap policy eligible under its configured bootstrap limits. This is a historical QA snapshot, not a live market assertion for this release. It must not be described as a diversified or fully qualified market. Operators must keep their market-quality policy and production activation gates intact; the UI does not override them.

## 6. Archive contents and handling

This is a complete project source ZIP with the `NESS_SUITE/` root directory. It includes the release report and SHA-256 file manifest. It intentionally excludes private `.env` files, QA override/staging environment files, databases, SQLite WAL/SHM files, runtime data directories, local caches and compiled Python caches. `.env.example` files are retained.

The ZIP is intended for the existing manual update process. It does not contain an auto-deploy CLI and does not require replacing the user's `.env` or local database.
