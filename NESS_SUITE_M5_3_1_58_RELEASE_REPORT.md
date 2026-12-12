# NESS SUITE M5.3.1.58 — Cross-device QA activation and feature readiness audit

**Date:** 2026-12-10  
**Release class:** QA / integration increment (not a production certification)

## Executive result

M5.3.1.58 separates the group-conference governance plane from the live-audio media plane. This makes the room and moderation workflow testable with two authenticated devices even while the SFU/browser SDK is not yet deployed and qualified. It also adds a read-only readiness audit and an explicit QA override profile.

The release does **not** claim that real group audio or relay-based IP privacy is operational. Those functions require external infrastructure that is not present in the build environment.

## Implemented changes

1. `voip_conferences.py` exposes `control_plane_available`, `group_calls_requested`, `group_sales_requested`, `sales_available` and `media_release_ready` as separate subscription status fields. Room governance no longer inherits the audio-ready state.
2. `static/js/voip-conferences.js` keeps room create/join/invite/admission/moderation available when the governance control plane is enabled. Audio connect and paid checkout remain bound to the actual release/payment gates.
3. `tests/test_voip_conference_moderation.py` covers room creation, invitation, waiting-room admission and the fail-closed audio-start response when SFU is not ready.
4. `scripts/ness_feature_audit.py` performs a local, read-only readiness audit. It avoids printing secrets, xPub values, addresses, transaction IDs and protected secret paths.
5. `NESS_SUITE_M5_3_1_58_QA_FEATURE_OVERRIDES.env` opens safe QA surfaces and requests Group/IP Privacy sales while leaving the actual TURN/SFU evidence flags at zero.
6. `docs/NESS_SUITE_M5_3_1_58_QA_CROSS_DEVICE_READINESS.md` documents the two-device test sequence and remaining external prerequisites.
7. `.env.example` points operators to the QA profile and warns against fabricating provider attestations.

## Static configuration audit

The audit was run against the complete M5.3.1.57-derived QA environment file, preserving the user's xPub and protected secret configuration. Results:

| Feature | Audit status | Meaning |
|---|---|---|
| USDT commercial catalogue | `READY` | All catalogue price keys exist and are valid non-negative USDT values. |
| XBTS oracle | `CONFIGURED` | Oracle activation and WebSocket nodes are configured; a live probe must confirm current data. |
| NCH xPub allocator | `READY` | Configured reference vectors validate. |
| NCH payment verification | `CONFIGURED_WITH_EXPLORER_FALLBACK` | Source-bound explorer fallback is configured; a real transaction still needs end-to-end verification. |
| PWA Web Push | `UNVERIFIED_PRIVATE_ENV` | The Termux/VPS private secret file cannot be inspected from the build container. Run the audit on the actual host. This is not a claim that Web Push is broken. |
| 1:1 IP Privacy | `WAITING_FOR_TURN` | Monthly USDT offer is configured; public Coturn endpoint, relay IP allowlist, protected secret, guardrails and relay qualification are absent here. |
| Group room governance | `READY_FOR_DEVICE_QA` | Create/join/invite/admission/moderation may be tested between authenticated devices. |
| Group live audio and sales | `WAITING_FOR_SFU` | Browser SDK artifact is absent; there is no deployed/attested SFU endpoint or verified token-revocation behavior. |
| Burn Developer API | `READY` | API switch and independent peppers are configured. |
| Native FCM/APNs | `OPTIONAL_CONFIG_REQUIRED` | Native provider credentials were not supplied; this does not block PWA tests. |

Audit summary: `cross_device_qa_ready=true`, 5 features ready/configured/testable, 2 provider-dependent features waiting. The PWA Web Push and optional native push states are reported separately from these blockers.

The local audit is not a network audit. It does not prove public DNS, firewall reachability, blockchain settlement, relay/ICE candidate use, actual audio, browser background behavior or physical-device interoperability.

## Test results

- Python: **856 passed, 12 skipped, 82 subtests passed** (`python -m pytest -q --ignore=tests/test_burn_download_quota.py`).
- JavaScript contract suite: **49 passed** (`node --test tests/*.js tests/*.mjs`).
- Native Node suite: **118 passed** (`cd native && npm test`).
- Python collection limitation: `tests/test_burn_download_quota.py` imports `werkzeug.test`, which is unavailable in this environment; the module was explicitly excluded and is not counted as passed.
- Syntax checks: `python -m py_compile scripts/ness_feature_audit.py voip_conferences.py`; `node --check static/js/voip-conferences.js`.

These are automated software tests. No actual device-to-device room session, real wallet transfer, live payment settlement, external Coturn relay, live SFU audio or production database migration was executed in the build environment.

## QA activation instructions

1. Keep the existing private `.env` and append `NESS_SUITE_M5_3_1_58_QA_FEATURE_OVERRIDES.env` to its end.
2. Do not change the xPub, reference vectors, payment secrets or protected secrets file.
3. Restart the NESS SUITE process so it reloads the environment.
4. Run `python scripts/ness_feature_audit.py --env-file .env --json reports/feature-readiness.json` on Termux.
5. Run `python scripts/validate_nch_xpub.py` and `python scripts/xbts_economic_probe.py --asset NCH --price-usdt 5.00 --buffer-bps 250 --json reports/xbts-nch-quote.json`.
6. Use two separate NESS identities on two devices and follow the cross-device procedure in `docs/NESS_SUITE_M5_3_1_58_QA_CROSS_DEVICE_READINESS.md`.

## Activation boundaries

- Direct 1:1 audio remains free and can be tested without paid IP Privacy.
- IP Privacy remains unusable in relay mode until Coturn is publicly deployed and qualified. The subscription checkout must not charge while the relay service is unavailable.
- Group room governance is open for QA; live group audio and its paid plan remain behind the SFU/SDK/revocation/payment gates.
- Web Push must be verified from the real Termux/VPS private environment because this build environment cannot inspect its protected key file.
- Native FCM/APNs require their own provider credentials and signed app identity. They are optional for testing the browser/PWA product.

## Security and release integrity

No media attestation or TURN guardrail was changed to `1` without evidence. The QA profile requests user-facing feature availability while retaining the actual server release checks. No live media service or payment path is falsely described as production-ready.
