# NESS SUITE — M5.3.1.8
## NESS Burn Developer API Month — Technical Report & Security Review


> **Historical configuration notice (superseded from M5.3.1.57 onward):** this document records the original fixed-NCH launch design. Do not copy its `BURN_API_MONTH_PRICE_NCH` examples. The current commercial anchor is private server configuration (`BURN_API_MONTH_PRICE_USDT`); XBTS calculates the NCH amount and every customer pays NCH directly to a PrivateNess xPub-derived address. The current fail-closed readiness checklist is in `NESS_BURN_API_SALE_READINESS_M5_3_1_65.md` and the live `.env.example`.


**Date:** 2026-11-30  
**Base:** M5.3.1.7 Production Runtime Hardening  
**Scope:** Paid, versioned, server-to-server public API for NESS Burn Month.

## Executive result

A dedicated NESS Burn Developer API Month product has been implemented. It is separate from the existing one-off Burn Month drop purchase. The new API has its own 30-day license, NCH payment intent and verification flow, recovery credential, revocable bearer keys, scopes, persisted usage quotas, API routes, OpenAPI 3.1 contract, reference SDK, and operational documentation.

The source and available offline test suites pass. **This is not yet a production approval.** Flask is not installed in this source-audit environment, so seven Flask-dependent API integration tests are skipped. No live NCH transaction, production explorer, HTTPS deployment, real upload/download against the deployed app, or multi-process load test was performed. The production operator must configure the dedicated API pepper and approve the commercial price before opening sales.

## Commercial model

- Product identifier: `burn_api`.
- Plan: fixed 30-day Developer Month entitlement.
- Default configurable launch price: **5,000 NCH / 30 days** (`BURN_API_MONTH_PRICE_NCH`). This is a proposed operational default, not a user-approved final price nor a price derived from market data.
- Separate from the existing one-off Burn product `burn`.
- No automatic renewal: renewal requires a new payment intent and on-chain verification.
- API subscription does not grant access to third-party drops, existing private drops, or private Storage.

## Main implementation

### Billing and ownership

- `POST /api/burn/api/intent` creates a short-lived payment intent for a new or existing Developer Month license.
- `POST /api/burn/api/verify` verifies the NCH transaction through the existing payment verification and shared transaction-claim controls.
- Product claim checks include `burn_api_payments` so the same transaction cannot be spent on another product/license.
- Renewals preserve active API keys. Replaying an already-committed payment verification is side-effect free: it does not revoke or silently rotate credentials. Credential recovery requires the explicit destructive `rotate` action.
- Recovery secret and API bearer keys are high entropy. Server-side records store keyed HMAC digests, not plaintext secrets. Credential-bearing responses use `Cache-Control: no-store`.

### Key management and authorization

- `POST /api/burn/api/status` returns license and usage state to the recovery-secret holder.
- `POST /api/burn/api/keys` supports `list`, `create`, `revoke`, `rotate`, and `revoke_license`.
- API keys support least-privilege scopes: `drops:read`, `drops:write`, `drops:delete`.
- Default limits: five active keys per license; 60 requests/minute/key; 30,000 requests per billing period; 100 drops per period; 100 GiB encrypted upload per period; 64 files/drop; 1,984 MiB per API drop.
- The API-specific maximum is below the theoretical Burn Month maximum to preserve multipart headroom under the default 2,048 MiB HTTP body ceiling.
- Key auth is accepted only in the `Authorization: Bearer` header. No query-string or cookie bearer authentication; no wildcard CORS.

### Versioned service endpoints

- `GET /api/v1/burn/health` — liveness only.
- `GET /api/v1/burn/catalog` — public price/availability/quota catalog.
- `GET /api/v1/burn/openapi.json` — OpenAPI 3.1 specification.
- `GET /api/v1/burn/status` — current licensed usage.
- `GET /api/v1/burn/drops` — list only drops owned by this license.
- `POST /api/v1/burn/drops` — upload a client-encrypted drop.
- `GET /api/v1/burn/drops/{token}` — metadata for an owned drop.
- `DELETE /api/v1/burn/drops/{token}` — destroy an owned drop.

There is deliberately no API download endpoint in v1. Recipients use the existing Burn share page. API credentials cannot enumerate or read other users' drops.

### Encrypted upload and idempotency

- The SDK encrypts content client-side using the existing Burn AES-256-GCM format before upload.
- API v1 accepts link-mode envelopes only. Password mode is rejected; the server does not receive the link key or decryption passphrase.
- The server validates envelope structure, size, policy flags and file count, computes ciphertext hashes, stages files privately and publishes atomically with its database metadata.
- Every upload requires an `Idempotency-Key` (16–128 allowed characters). The durable idempotency record binds the license to the exact ordered ciphertext hashes, filenames, MIME types, encryption envelope and drop policy.
- Repeating the same logical upload returns the original result and does not create a second drop or consume a second drop/byte quota. Reusing the key with different content or policy returns `409`.
- The SDK reuses the same encrypted payload and idempotency key across bounded transient retries.
- Security limitation: a server cannot prove that arbitrary bytes supplied by an untrusted client were genuinely encrypted before upload. The contract and SDK encrypt locally; this is not represented as cryptographic proof of client behavior.

## Configuration and launch blockers

The operator must inject a dedicated stable `BURN_API_KEY_PEPPER` (at least 32 bytes) through a secret manager. It must not be committed or shared in chat. The pepper should be generated randomly (for example `openssl rand -hex 32`), backed up separately, and treated as long-lived key material. Losing/changing it invalidates existing key and recovery-secret digests; it must not be casually rotated.

`BURN_API_ENABLED=1` is not sufficient to sell: the public catalog remains unavailable unless the API pepper and other runtime checks are healthy. Keep the feature disabled until the operator has configured secrets, approved the 5,000 NCH default or changed the configured price, and qualified NCH xPub, explorers, HTTPS, reverse-proxy request limits, private storage permissions, database backups and production rate limiting.

The current per-minute API/global limiter is process-local. Horizontal scaling across multiple application processes is prohibited until a shared atomic limiter (for example Redis) is deployed and qualified. Persistent billing/usage/idempotency state uses SQLite in the current integration; the database deployment and concurrency model must be validated against the actual production topology.

## Files added/updated

- `burn_public_api.py` — isolated API billing, license/key lifecycle, scopes, quotas, upload handling, idempotency and routes.
- `config.py`, `.env.example` — explicit API configuration and fail-closed readiness checks.
- `burn.py`, `templates/burn.html`, `static/js/burn.js`, `static/css/burn.css` — Month purchase/management UX and API entry point on the Burn page (not on recipient download pages).
- `docs/NESS_BURN_PUBLIC_API_M5_3_1_8.md` — operator and integrator documentation.
- `docs/NESS_BURN_PUBLIC_API_OPENAPI_3_1.json` — generated OpenAPI 3.1 contract.
- `examples/ness_burn_api_client.py` — streaming Python client with local AES-GCM and bounded idempotent retries.
- `tests/test_burn_public_api.py` — unit/contract/idempotency/encryption/SDK tests and Flask integration tests.
- `tests/test_frontend_contracts.py` — corrected stale cache-version expectation to match the current assets.
- `scripts/production_preflight.py` — production API prerequisites.
- `README.md` — API entry and documentation pointers.

## Validation performed in this environment

| Check | Result |
|---|---:|
| Python suite excluding non-collectable `tests/test_burn_download_quota.py` | 390 passed, 9 skipped, 79 subtests passed |
| Targeted API test module | 11 passed, 7 skipped (Flask absent) |
| JavaScript `.mjs` TAP tests | 29 passed |
| Standalone JavaScript runtime scripts | 5 successful script executions |
| `node --check static/js/burn.js` | PASS |
| Python `py_compile` for changed Python modules/scripts | PASS |
| OpenAPI JSON parse and local `$ref` integrity | PASS; 10 paths, 12 schemas |
| Jinja template syntax and strict render for main Burn/recipient pages | PASS |
| Temporary Git repository `.gitignore` behavior test | PASS; secret/runtime fixtures ignored, source/docs/SDK/tests/examples retained |
| Packaging script secret scan and ZIP integrity | PASS; 332 entries, no duplicate paths, no removed base files |
| Comparison with M5.3.1.7 archive | 11 modified, 7 added, 0 removed; 332 final files |
| Local production preflight | BLOCKED; 24 blockers and 6 degraded checks, including missing API pepper and NCH production configuration |

### Explicitly not validated

- Seven Flask-dependent API integration tests were skipped because Flask is not installed in this runtime. `requirements.txt` declares Flask, but the dependency could not be made available in this isolated environment.
- `tests/test_burn_download_quota.py` remains excluded from collection because `werkzeug.test` is not installed.
- No live NCH payment, real explorer verification, actual payment replay against production, or xPub receiving-address test. The local production preflight returned `BLOCKED` with 24 blockers and 6 degraded checks; the dedicated `BURN_API_KEY_PEPPER` and production NCH configuration are absent.
- No deployed HTTPS/reverse-proxy test, real multipart upload/download, production storage test, or horizontal load/rate-limit test.
- No Android/iOS native build or physical-device test was part of this Burn API change.

## Release decision

**SOURCE VALIDATION: PASS WITH EXPLICIT INTEGRATION-TEST LIMITATION.**  
**PRODUCTION SALES: BLOCKED.**

Do not announce availability or accept paid API subscriptions until the stable pepper is configured, commercial price is approved, Flask integration tests run in the deployment-equivalent environment, and the real NCH purchase, upload/idempotency, quota, key rotation/revocation, expiry and recovery paths pass on the actual deployment.
