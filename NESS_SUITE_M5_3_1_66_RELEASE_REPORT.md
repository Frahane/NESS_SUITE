# NESS SUITE M5.3.1.66 — Burn API Project-Dotenv Secret Loading

**Date:** 2026-12-11  
**Base:** M5.3.1.65 — Burn Developer API Sale Readiness Fix  
**Scope:** Direct project `.env` loading for Burn Developer API HMAC peppers; removal of unrelated private-environment coupling; UI, audit and OpenAPI alignment.

## Executive summary

The M5.3.1.65 Burn purchase panel still told the operator that `BURN_API_KEY_PEPPER` and `BURN_API_RATE_LIMIT_PEPPER` had to be present in an app-private secrets file. The loader intentionally discarded both values when they were placed in the existing project `.env`, which contradicted the operator's Termux/SmartIDE workflow.

M5.3.1.66 changes that contract. The two core Burn API peppers are now read directly from the project's existing `.env`. Burn Developer API does not require `NESS_PRIVATE_ENV_FILE` or a second secrets file for these two values. The Burn page and JavaScript errors now explain the actual `.env` source.

## Environment precedence

The merged runtime configuration follows this precedence:

1. Non-empty process environment values remain the explicit highest-priority override.
2. The project `.env` provides ordinary settings and the two Burn API peppers.
3. The app-private dotenv file remains available for all other protected secrets, and as a backwards-compatible fallback for Burn peppers absent from the project `.env`.
4. Blank process placeholders do not shadow non-empty project `.env` values.

When a non-empty Burn pepper exists in the project `.env`, it takes precedence over the legacy private-file copy. This matches the operator's explicit configuration source.

## Sale-readiness correction

The global `NESS_PRIVATE_ENV_ERROR` flag is no longer a Burn sale blocker. That flag describes the protected-secret subsystem used by unrelated Voice, Web Push and backup features. Burn readiness now evaluates its own required values directly:

- API HMAC pepper: at least 32 bytes.
- Rate-limit HMAC pepper: at least 32 bytes and distinct from the API pepper and any configured sandbox/webhook secrets.
- Existing pricing, XBTS, fixed 30-day term, upload quota/headroom, xPub/treasury and HTTPS Explorer requirements remain unchanged.

This does not bypass the commercial readiness gate. It removes only the unnecessary dependency on a second secret file and errors belonging to unrelated subsystems.

## UI and API contract

- The `/burn` page identifies the project `.env` as the source of both peppers.
- The UI no longer asks the operator to create or repair `NESS_PRIVATE_ENV_FILE` for Burn.
- The generic `api_not_configured` response points to `BURN_API_KEY_PEPPER` in the project `.env`.
- The public OpenAPI `availability_reasons` enum no longer contains `private_env_unavailable` as a Burn blocker.
- Other Voice/Web Push/backup private values remain protected and are not accepted from shared project storage.
- Burn cache key advanced to `burn.js?v=12`.

## Security and credential continuity

The operator requested the simpler project-dotenv path. On Termux, if the project is located under `/storage/emulated/0`, its `.env` may be readable by other applications that have relevant shared-storage permission. Do not share, upload, screenshot, or include the real `.env` in an archive. The release ZIP contains `.env.example` only and excludes the real `.env`.

Preserve the existing `BURN_API_KEY_PEPPER` exactly. Its HMAC-derived digests are used for existing API credentials and recovery secrets; changing it invalidates credentials that were issued using the former value. The rate-limit pepper should also remain stable during normal operation because rotating it changes the pseudonymous rate-bucket identities.

No secret value was obtained from the user's Termux device. The existing values in the user's `.env` are not modified by this release.

## Validation

- **122 tests passed**, **9 skipped**, **8 warnings** across Burn API readiness/configuration, public API/security, settlement integrity, transactional assurance, private-environment loading, Termux dotenv dependency contract and production preflight.
- `config.py` was imported in a clean subprocess against a temporary project `.env`; both Burn peppers were present in the config module without `NESS_PRIVATE_ENV_FILE`.
- The sale-readiness evaluator returned ready with both dotenv peppers and an intentionally invalid unrelated private-env pointer, confirming that the unrelated error no longer pauses Burn.
- `python -m py_compile` passed for changed Python modules.
- `node --check static/js/burn.js` passed.
- The checked-in OpenAPI JSON was equality-tested against the live contract.

### Explicit validation limitations

The environment does not have Flask or Werkzeug installed. Consequently, the existing `tests/test_burn_download_quota.py` module, which imports `werkzeug.test`, was not run. This delivery does not claim a full repository test pass, a live Termux restart, a real NCH payment or a production license issuance.

## Manual update

The ZIP retains the project root `NESS_SUITE/`. Replace the files manually using the operator's normal archive-update workflow. Do not replace the user's real `.env`, database or runtime data with anything from the archive.

The user already placed both peppers in the project `.env`; **do not generate new peppers and do not change the existing values**. After the file update, restart the existing NESS SUITE process so `config.py` reloads the `.env`. The purchase panel should no longer ask for a protected secrets file for Burn. If it remains paused, the remaining blocker codes will concern actual values/policy such as length/distinctness, price/XBTS approval, quotas, xPub/treasury or the explorer—not a requirement to configure a second secrets file.
