# NESS SUITE M5.3.1.62 — XBTS capacity-independent pricing & Group Call UX

**Release date:** 2026-12-11  
**Base release:** M5.3.1.61  
**Release type:** Full-project manual update ZIP

## 1. Economic pricing correction

The XBTS order-book walk and the existence of a customer-facing service price are no longer treated as the same state.

When the NCH/XBTSX.USDT bid book contains valid, validated bid levels but those levels do not cover the full catalogue target, the pricing oracle uses the VWAP of the complete observed bid set as an indicative valuation reference. It computes the integer NCH service amount using ceiling rounding to the Fiber payment precision and returns:

- `pricing_available: true`
- `market_capacity_sufficient: false`
- `pricing_reference: visible_book_vwap_insufficient_depth`

The capacity flag is diagnostic only. It is not used to suppress a valid catalogue amount. The quoted amount is intended for users who already hold NCH in their PrivateNess wallet; it does not represent an executable XBTS market order and does not promise that the entire amount could be acquired from the currently visible order book.

Market maker diversity/concentration qualification and the explicitly configured launch-bootstrap policy remain in force. A missing or invalid bid reference, disabled oracle, invalid quote, or market that fails the configured quality/bootstrap policy remains fail-closed. No synthetic price is invented. The private payment snapshot retains the capacity and pricing-reference diagnostics. Customer-facing catalogue responses continue to return NCH amounts only.

## 2. Burn Developer API price

The NCH monthly price shown by NESS Burn Developer API now uses the same success-green visual treatment as the other NCH payment amounts.

## 3. XBTS brand and market access

The official project XBTS logo asset (`/static/img/logos/xbts.png`) is reused in a shared responsive component. Each service page now has a direct link to the NCH market (`https://ex.xbts.io/market/XBTSX.NCH_USDT`) and copy explaining that a customer who already has NCH can pay directly from their PrivateNess wallet.

Integrated pages: TempMail, Burn, Storage, SSH, Wormhole, Wormhole DPO, Wormhole Offline, NESS Voice, NESS Pay and the Suite home. The partial is stored under `templates/partials/` so it is not treated as an independent page/template by repository-wide page audits.

## 4. Group Call room creation and invitations

- Room capacity is now a primary, required visual choice: 3–8 people, including the host, with 4 selected by default.
- Room name is the only optional setting.
- The primary action creates the room and its unique invitation URL in one flow.
- The initial invitation's maximum use count is set by the server to `max_participants - 1`; the host already consumes one seat. A room configured for six people can therefore issue one shareable link for up to five guests.
- The server still enforces invitation use counts, actual room capacity, expiration, revocation and admission policy. Idempotent creation recovery revokes the prior token and issues a replacement with the same remaining-capacity limit.
- Invite links prefill the join state and present a one-tap Join action.
- The participant-report interface, its JavaScript handlers and its CSS have been removed from the Group Call workspace. Admission, moderation, locking, participant controls and audit facilities remain.

The change is a control-plane/UX release. It does not assert that the media plane is deployed or qualified. The server continues to report media as unavailable until the SFU readiness gate is satisfied.

## 5. Validation

| Validation | Result |
|---|---:|
| Python suite excluding `tests/test_burn_download_quota.py` | 866 passed |
| Python skipped tests | 12 |
| Python subtests | 130 |
| Python warnings | 9 |
| Native Node test suite (`npm test` in `native/`) | 118 passed, 0 failed |
| Group Call JavaScript syntax (`node --check`) | Passed |
| Modified Python modules (`py_compile`) | Passed |
| Service/hub pages plus shared partial (Jinja parse) | 11 passed |
| Targeted XBTS/catalogue/Group Call contracts | 86 passed in the latest targeted run |

The full Python suite could not be collected because `tests/test_burn_download_quota.py` imports `werkzeug.test`, which is absent in this build environment. The file was excluded for the 866-test run; its result is not inferred or claimed. No dependency was silently installed or skipped inside the project.

## 6. Boundaries and outstanding qualification

- A valid NCH price reference is still required. If the order book has no valid bid levels, no reliable reference exists and the system does not fabricate one.
- Market-quality qualification and launch-bootstrap limits are not disabled by this change. A thin book can be priceable, but market-maker concentration remains a separate risk gate.
- No real XBTS order or market acquisition was performed.
- No real PrivateNess on-chain payment was submitted or verified during this release test.
- No physical multi-device acceptance test was performed.
- Group Call audio remains gated pending deployment and release qualification of a server-enforcing SFU.
- Pre-assigned moderator invitations for existing NESS identities are not part of this release. That feature requires identity-bound invitation authorization and server-side wallet matching; a generic bearer URL must not grant moderator privilege.

## 7. Manual update safety

This is a full-project ZIP that preserves the `NESS_SUITE/` root directory. It excludes private `.env` files, runtime databases, WAL/SHM files, runtime user data, Python caches, pytest caches and Node dependencies. `.env.example` files are retained. No automatic deployment CLI is included.
