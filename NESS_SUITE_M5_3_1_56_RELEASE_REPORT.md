# NESS SUITE M5.3.1.56 — Production Activation & IP Privacy

**Date:** 10 December 2026  
**Base:** M5.3.1.55 XBTS Bootstrap & Payment Retry

## Delivered

- Fixed the XBTS probe so standalone diagnostic loads the project's `.env` and app-private secrets using the same loader as the application. Explicit process environment has priority.
- Added protected secret entries for Coturn, SFU, native push, backup and Burn API credentials. Blank dotenv secret entries can now be populated by the private secrets file without overriding an explicitly exported process variable.
- Updated Coturn auditor and production preflight to use the same protected environment loading path.
- Added a monthly 1:1 IP privacy subscription: 1.50 USDT / 30 days catalogue, paid once in a dynamically quoted NCH amount from the direct XBTS buyer book.
- Preserved direct 1:1 calling as free and removed per-minute Voice-credit consumption from the new monthly relay path.
- Added server-side subscription status, intent and verification endpoints, intent-bound market snapshots, unique payment intent receiver, immutable payment snapshot, append-only subscription/events, idempotent TX settlement and call-level entitlement snapshot.
- Kept the paid privacy feature fail-closed until the actual TURN relay is configured and guardrails are operator-confirmed.
- Added a full Linux VPS Coturn runbook, including network/firewall, secret storage, static audit and device qualification.
- Kept Group Calls audio disabled until exact SFU image, SDK digest, transport and participant removal/rejoin semantics can be proven.

## XBTS policy

The launch bootstrap supports small catalogue items up to 20 USDT with one identified market maker and a configurable concentration cap up to 100%. It does not synthesize a price. Every new payment intent still requires a fresh complete direct bid walk against the exact `XBTSX.USDT` asset `1.3.5589`. The quote is gross of XBTS trading/network/gateway charges; the 250 bps buffer is applied but this build does not claim an exact post-fee executed liquidation.

## Security notes

- xPub derivation and allocator are unchanged.
- Payment verification retains same-intent/same-TXID idempotency and shared max-three-attempt retry policy for explicitly temporary chain indexing/confirmation states only.
- Network timeouts, invalid hashes, wrong amounts/addresses, consumed TXs, conflicts and `recovery_required` responses are not retried automatically.
- A TURN static-auth credential is a short-lived bearer credential; it is not instantly revocable by Flask. TTL is bounded, and the operator must not claim immediate credential revocation.
- A TURN relay may hide participant IP candidates from the other participant, but not from network, server, relay or infrastructure providers.

## Production boundary

This release does not create or modify any DNS record, VPS firewall, TURN listener, TLS certificate, database mount or payment chain configuration. The full production preflight also requires a loopback WSGI bind behind trusted HTTPS termination, the real SMTP ingress route, persistent private data paths, and verified separate/off-site backups. The supplied environment cannot access the user's VPS or create those external resources. Set `NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED=1` only after following `deploy/coturn/README.md` and completing live device qualification.

Group Calls audio remains disabled. Do not set Group media/sales gates until an independently reviewed self-hosted SFU and participant token rejoin controls are qualified. This is separate from direct 1:1 calls and monthly IP privacy.

## Validation

Validation completed for this source tree on 10 December 2026:

- Python: **850 passed, 12 skipped, 82 subtests passed**, using `python -m pytest -q --ignore=tests/test_burn_download_quota.py`.
- `tests/test_burn_download_quota.py` could not be collected because `werkzeug.test` is unavailable in the build environment. It is not counted as passed.
- JavaScript: **49 passed, 0 failed**, using `node --test tests/*.mjs tests/*.js`.
- Native module: **118 passed, 0 failed**, using `(cd native && npm test)`.
- Latest targeted privacy/payment tests: **64 passed**.
- Python `py_compile` and JavaScript `node --check` passed for the modified runtime and diagnostic files.

The tests validate code and simulated payment/entitlement behavior. They do not replace deployment of Coturn, real blockchain payment qualification, public DNS/firewall checks or physical-device media tests.
