# NESS SUITE — M5.3.1.10
## NESS BURN API Runtime Qualification & Production Hardening

**Baseline:** M5.3.1.9 — Burn Developer Platform (2026-12-01)  
**Release date:** 2026-12-01  
**Status:** Source hardening delivered; production activation remains blocked pending staging qualification.

## Executive decision

M5.3.1.10 closes one concrete multi-worker defect in the previous platform baseline: Burn API throttling depended on the process-local `_rate_ok` buckets. A multi-worker WSGI deployment could therefore enforce independent per-process counters for the same source/key. The API now uses an atomic SQLite token-bucket backend shared by local workers using the same database file. The change improves correctness on one host; it does **not** establish multi-host scaling or production readiness.

## Implementation delivered

1. **Atomic shared token buckets.** `burn_api_rate_buckets` stores token balance, capacity and timestamps under a HMAC-derived bucket identifier. Updates execute inside `BEGIN IMMEDIATE`, serializing concurrent writers across independent processes connected to the same SQLite database.
2. **No raw limiter identities persisted.** Source IPs, production key IDs and other rate keys are transformed with HMAC-SHA256 using a domain-separated `ness-burn-rate-limit-v1` input and a dedicated `BURN_API_RATE_LIMIT_PEPPER`. Only the digest is stored.
3. **Smooth refill and bounded recovery.** Token refill is continuous (`limit / window` tokens per second), avoiding fixed-window boundary multiplication. A backwards wall-clock adjustment is clamped and cannot create a free refill. Lowering a configured capacity takes effect immediately.
4. **Fail-closed behavior.** Invalid limits, a missing/weak/reused rate-limit pepper, unavailable SQLite storage or a database error reject the limiter decision. API handlers do not fall back to process-local counters when the shared backend fails.
5. **Bounded retention.** A randomized cleanup pass removes up to 256 inactive bucket rows older than 24 hours, amortizing cleanup work instead of performing an unbounded delete on every request.
6. **Webhook URL normalization.** An allowlisted HTTPS origin with no explicit path is correctly normalized to `/`; the strict HTTPS/443, hostname allowlist and public-DNS rules remain in force.
7. **Pre-auth throttling.** Service-wide and source-IP buckets are charged before bearer parsing or database credential lookup, so malformed/invalid key attempts cannot bypass abuse controls by failing authentication early. Per-key throttling remains after successful credential validation.
8. **Documentation.** Runtime architecture boundaries and the multi-host requirement are documented in the developer platform guide, `.env.example` and project README.

## Rate-limit semantics

- Per-source-IP buckets protect public and sandbox routes.
- Per-production-key buckets prevent source-IP rotation from multiplying a key's configured request budget.
- Per-sandbox-key buckets remain separate from production credentials.
- Service-wide buckets bound aggregate endpoint activity on the host.
- Bucket keys are namespaced and HMACed; the token balance and capacity are not exposed by public routes.
- `BURN_API_RATE_LIMIT_PEPPER` must be at least 32 bytes and independent from the API key pepper, sandbox pepper and webhook encryption key. Its rotation changes bucket digests and resets ephemeral limiter state. A rotation must be coordinated with traffic. Rotating the production API credential pepper does not reset the rate buckets.

## Architecture boundary — do not overclaim

This implementation coordinates **multiple local processes on one host** that share the same writable SQLite database on local storage. SQLite serializes writers, so it is not a high-throughput distributed limiter and it must not be treated as one. A multi-host deployment must move rate buckets to Redis or another shared atomic service and test failover, time semantics, outage behavior and consistency. The Burn webhook outbox remains SQLite-backed and subject to its documented single-database deployment boundary as well.

A rate-limit storage outage fails closed. Some existing handlers map a failed per-client bucket to HTTP 429 while global-bucket failures map to HTTP 503; this is safe but can make backend failures look like client throttling. A future response-contract refinement should distinguish `rate_limited` from `rate_limit_backend_unavailable` without weakening fail-closed behavior.

## Verification performed

| Check | Result |
|---|---:|
| `py_compile` for modified Python sources and production preflight | PASS |
| Full collectable Python suite (excluding only `test_burn_download_quota.py`, which needs missing Werkzeug) | 430 passed, 9 skipped, 79 subtests passed |
| Node `.mjs` test suite | 29 passed |
| Five standalone Node regression scripts | PASS |
| Checked-in OpenAPI 3.1 vs generated source contract | PASS |
| Focused Burn API / platform / UI tests | 48 passed, 7 skipped |
| Independent-thread SQLite concurrency | PASS — 40 permits from 160 attempts |
| Independent-process SQLite concurrency | PASS — 20 permits from 100 attempts across 8 workers |
| Continuous refill and clock rollback tests | PASS |
| Missing/reused dedicated limiter pepper and unavailable DB fail-closed tests | PASS |
| Invalid bearer throttled before credential DB lookup | PASS |
| HMAC bucket identity privacy assertion | PASS |
| Bare allowlisted HTTPS origin normalization | PASS |

Seven of the nine skipped tests require Flask/Werkzeug route integration. Flask and Werkzeug are absent from this audit runtime, so HTTP route-level behavior could not be requalified here. The other two skipped tests are Chromium-dependent browser checks unavailable under this managed runtime policy. In addition, `tests/test_burn_download_quota.py` could not be collected because `werkzeug.test` is missing; that module was explicitly excluded from the full pytest command and is not represented as passing. None of these cases is counted as a pass. NCH settlement, a real HTTPS webhook receiver, production DNS/TLS, multi-host Redis, external load, backup/restore and live deployment were not performed.

## Files changed

- `burn_public_api.py` — schema migration, shared token bucket, pre-auth IP throttling, API wiring and webhook root-path normalization.
- `config.py` — dedicated rate-limit pepper configuration.
- `scripts/production_preflight.py` — required secret length and independence checks for all enabled Burn API capabilities.
- `templates/burn.html` — actionable operator guidance for the new readiness blocker.
- `tests/test_burn_public_api_platform_security.py` — atomicity, process concurrency, refill, clock rollback, fail-closed, identity-hashing and pre-auth throttling tests.
- `tests/test_burn_api_configuration_ui.py` and `tests/test_production_runtime.py` — UI/preflight regression checks.
- `.env.example` — explicit single-host shared limiter deployment guidance.
- `docs/NESS_BURN_DEVELOPER_PLATFORM_M5_3_1_9.md` — runtime semantics and boundaries.
- `README.md` — updated API architecture and report links.
- `docs/NESS_SUITE_M5_3_1_10_BURN_API_RUNTIME_HARDENING_2026-12-01.json` — machine-readable release manifest and source-file SHA-256 inventory.

## Release gate

**Source hardening: delivered. Production sales, webhooks and sandbox: not approved by this source-only qualification.** Keep `BURN_API_ENABLED=0`, `BURN_API_WEBHOOKS_ENABLED=0` and `BURN_API_SANDBOX_ENABLED=0` until the real Flask runtime, NCH settlement, secrets, webhook receiver, backup/restore and operational monitoring pass staging qualification. Multi-host deployment remains blocked until a distributed rate-limit backend and shared transactional outbox/database are engineered and tested.
