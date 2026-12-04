# NESS SUITE — M5.3.1.9
## Burn Developer Platform: Per-key Analytics, Signed Webhooks & Isolated Sandbox

**Source baseline:** M5.3.1.8-R1 (335 packaged files)  
**Release date:** 2026-12-01  
**Status:** Source implementation delivered; production qualification remains blocked.

## Scope delivered

1. Per-key usage attribution and dashboard: billing-period totals, recent daily activity, operation mix, last use, scopes and revocation state. License-level quotas remain the contract enforcement boundary; per-key data is attribution and diagnostics.
2. Signed outbound webhooks: encrypted endpoint secrets, exact operator allowlist of HTTPS hostnames, public DNS resolution validation, pinned IP connections with hostname TLS verification, no redirects, signed body and routing headers, bounded retries, fenced leases, endpoint disable and replay-safe reference receiver.
3. Isolated sandbox: separate `nburn_test_` bearer format, a separate pepper, synthetic metadata-only drops, independent quotas/expiry, no NCH settlement, no paid license, no real file upload or production Burn storage.
4. Developer portal additions: key-level metrics, webhook endpoint management, operator feature state, one-time secret presentation, sandbox key issue and immediate revocation controls.
5. `.env.example`, OpenAPI 3.1 contract, standard-library examples, production preflight checks, docs and tests synchronized.

## Security properties and boundaries

- Webhooks and sandbox are independently disabled by default (`BURN_API_WEBHOOKS_ENABLED=0`, `BURN_API_SANDBOX_ENABLED=0`).
- Webhook encryption material and sandbox pepper are distinct from each other and from the paid API key pepper.
- Webhook destinations require HTTPS on port 443, exact allowlisted DNS hostnames and globally routable DNS answers. The sender pins a validated destination IP, verifies TLS for the original hostname and never follows redirects.
- HMAC signatures bind timestamp, delivery ID, event type, endpoint ID and the exact raw request body.
- The reference receiver validates freshness, HMAC, body/header binding and durable delivery deduplication. It is a local development example, not a production deployment.
- Sandbox data is synthetic metadata only. Its endpoints never write production Burn drops or file storage and never accept file bytes.
- `DELETE /api/v1/burn/sandbox/session` revokes the presented sandbox credential and marks its active synthetic drops deleted in one `BEGIN IMMEDIATE` transaction. Repeating the operation is idempotent. Only this revoke endpoint accepts a matching already-revoked/expired token so that a client can safely retry the revocation; other sandbox routes reject it.
- Cleanup is bounded: webhook delivered/dead rows after 30 days; sandbox keys after a 7-day expiry/revocation grace, with dependent rows removed first; sandbox daily usage after 30 days; per-key daily and operation attribution after 90 days; period attribution after 400 days.
- Recovery secrets and API/webhook/sandbox credentials are never saved to browser localStorage/sessionStorage. Sensitive issuance responses are no-store.

## Configuration

The `.env.example` contains the explicit switches and operator-only values:

```dotenv
BURN_API_WEBHOOKS_ENABLED=0
# BURN_API_WEBHOOK_ENCRYPTION_KEY=<64 hex chars from openssl rand -hex 32>
# BURN_API_WEBHOOK_ALLOWED_HOSTS=hooks.example.com,events.example.net
BURN_API_MAX_WEBHOOKS=10
BURN_API_WEBHOOK_TIMEOUT_SEC=5
BURN_API_WEBHOOK_MAX_ATTEMPTS=8

BURN_API_SANDBOX_ENABLED=0
# BURN_API_SANDBOX_PEPPER=<separate secret, at least 32 bytes>
BURN_API_SANDBOX_REQUESTS_PER_MINUTE=20
BURN_API_SANDBOX_DROPS_PER_DAY=10
BURN_API_SANDBOX_TTL_HOURS=24
```

The webhook key and sandbox pepper must be independent of the paid API pepper, NCH/xPub keys, and Voice secrets. Generate and store them in the production secret manager. Do not commit real values.

## Important operational limitations

- Flask is not installed in the source-audit environment. Seven Flask-dependent route integration tests are therefore skipped; the HTTP route wiring and response behavior still require qualification in the real Flask runtime.
- `tests/test_burn_download_quota.py` cannot be collected because `werkzeug.test` is missing. The broad Python test run deliberately excludes only that module; this is not a claim that all repository test modules ran.
- Two Chromium-dependent browser tests are skipped by the managed browser policy.
- No real public webhook was contacted; DNS allowlist, TLS, receiving service, and dispatch retry behavior need staging qualification.
- No NCH transaction, production sandbox session, multi-process Redis/global rate-limit deployment, live server deployment, or production load test was performed.
- The sandbox is for protocol and metadata lifecycle testing only; it does not prove the client-side encryption or actual file transfer pipeline.
- Full suite production readiness is not asserted. The local production preflight returned `BLOCKED` with 23 blockers and 6 degradations in this environment.

## Automated qualification

| Check | Result |
|---|---:|
| Python tests (`pytest`, excluding only non-collectable `test_burn_download_quota.py`) | 425 passed |
| Python skipped tests | 9 |
| Python subtests | 79 passed |
| Node test files | 5 passed, 0 failed |
| Focused developer-platform/config/preflight tests | 47 passed |
| Python syntax compilation | Passed |
| JavaScript syntax check | Passed |
| OpenAPI checked-in contract vs live source | Passed |
| Webhook receiver HMAC/replay/body-binding checks | Passed |
| Sandbox revocation/idempotence/isolation checks | Passed |
| Package secret scan and ZIP integrity | Passed |

## Release decision

**Source release: delivered. Production sales and production webhook/sandbox activation: not approved by this qualification.** Keep paid sales, webhooks and sandbox disabled until the real Flask runtime, production secret provisioning, NCH settlement, HTTPS webhook receiver and operational monitoring have been validated in staging.
