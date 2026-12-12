# NESS SUITE — M5.3.1.8-R1
## NESS Burn Developer API — Mobile UI/UX & Explicit Operator Configuration


> **Historical configuration notice (superseded from M5.3.1.57 onward):** this document records the original fixed-NCH launch design. Do not copy its `BURN_API_MONTH_PRICE_NCH` examples. The current commercial anchor is private server configuration (`BURN_API_MONTH_PRICE_USDT`); XBTS calculates the NCH amount and every customer pays NCH directly to a PrivateNess xPub-derived address. The current fail-closed readiness checklist is in `NESS_BURN_API_SALE_READINESS_M5_3_1_65.md` and the live `.env.example`.


**Base:** M5.3.1.8 — Paid Public Developer API Month  
**Date:** 2026-11-30  
**Scope:** NESS Burn developer portal, fail-closed sale activation, public catalog readiness diagnostics, OpenAPI synchronization, environment documentation.

## Executive result

M5.3.1.8-R1 corrects the developer portal presentation issues shown in the supplied Android screenshot and makes the operator activation/price settings explicit and fail-closed.

The source is delivered. This is not a production-sale authorization: API integration tests requiring Flask were skipped in this environment, the historical Burn quota test module could not be collected without `werkzeug.test`, and no real NCH payment or production server was exercised.

## 1. Screenshot-driven UI defects corrected

The screenshot showed an empty "API key — shown once" panel even before credentials had been issued. The root cause was the author stylesheet assigning `display:grid` to `.burn-api-result`, which overrode the browser's default `[hidden]` presentation.

Corrections:

- Added a scoped, high-priority hidden-state rule to the Developer API card: `.burn-api-card [hidden] { display: none !important; }`.
- Split the one-time credential UX into two independent panels:
  - **License recovery secret:** appears after a new license intent is created, before payment, because the secret cannot be recovered later.
  - **API bearer key:** appears only after a verified payment or explicit key rotation.
- Removed the empty bearer-key field from the pre-payment state.
- Kept the recovery secret masked in the management input; its one-time display is separate and has an explicit copy action.
- Disabled status, rotation and revocation actions until both License ID and recovery secret are entered.
- Key rotation remains disabled until the server confirms that the supplied license is active and its expiry timestamp is still in the future. Editing either credential invalidates that local confirmation and requires a fresh status check.
- Serialized status, rotation and revocation management requests; management inputs and actions are disabled while a request or destructive confirmation is in flight, preventing double-confirm dialogs, double rotation and response races.
- Cleared stale one-time credential displays before a new purchase flow, and before potentially state-changing rotation/revocation calls. Successful license revocation clears the credentials from the page.
- Replaced raw JSON status output with a compact human-readable license/expiry/usage summary.
- Moved key rotation and license revocation into a collapsed Advanced Actions disclosure. Revocation is clearly identified as permanent.
- Kept the payment address, exact NCH amount, transaction input and recovery acknowledgement in a separate settlement step.
- Added responsive price, quota metrics, capability explanations and two-column desktop / single-column mobile workspace layouts.
- Avoided newer `color-mix()` CSS dependencies in the new panel so the core styling remains compatible with older WebView engines.
- Bumped Burn asset cache versions to `burn.css?v=5` and `burn.js?v=6`.

## 2. Operator configuration — `.env.example`

The prior sample already contained API variables, but they were embedded in a broader configuration block and the default enable value was `1`. That made the operator's sales switch unclear and created an unsafe implicit opt-in.

The dedicated block is now named:

`NESS BURN — PAID DEVELOPER API MONTH (30 DAYS)`

It exposes:

```dotenv
# Safe default: sales closed until explicitly enabled.
BURN_API_ENABLED=0

# Public NCH price for one fixed 30-day Developer API Month.
BURN_API_MONTH_PRICE_NCH=5000
BURN_API_MONTH_DAYS=30

# Generate with: openssl rand -hex 32
# Set the generated value only in the private server .env / secret manager.
# BURN_API_KEY_PEPPER=replace-with-generated-64-hex-character-secret

BURN_API_REQUESTS_PER_MINUTE=60
BURN_API_MONTHLY_REQUESTS=30000
BURN_API_MONTHLY_DROPS=100
BURN_API_MONTHLY_BYTES_MB=102400
BURN_API_MAX_KEYS=5
BURN_API_MAX_FILES_PER_DROP=64
BURN_API_MAX_DROP_MB=1984
```

`BURN_API_MONTH_DAYS` is a fixed product contract and is not a configurable term. It remains 30 days; the production preflight rejects any other configured value.

`BURN_API_MONTH_PRICE_NCH` is the operator's integer NCH price. The value 5,000 NCH is an initial example, not a commercially approved final price.

The real pepper is deliberately not placed in `.env.example`. It must be generated and stored in the private deployment `.env` or secret manager. The pepper must be stable and backed up; changing or losing it invalidates existing API key and license-recovery-secret digests.

The application and production preflight now both default `BURN_API_ENABLED` to `False`. Sales require the explicit `BURN_API_ENABLED=1` opt-in.

## 3. Public catalog readiness diagnostics

`burn_public_api.py` now returns a sanitized `availability_reasons` array from `public_catalog()`.

Reason codes:

- `sales_disabled`
- `key_pepper_missing`
- `price_not_positive`
- `upload_limit_mismatch`
- `monthly_quota_below_drop_limit`
- `invalid_commercial_configuration`

No secret value or pepper material is returned. The public portal translates these reason codes into direct operator actions, including the exact variable names to configure.

`available` is true only when the feature switch, pepper length, positive price, Burn Month cap, HTTP upload ceiling and monthly transfer quota all agree. The purchase button remains disabled when any requirement fails.

## 4. Contract and documentation synchronization

- Added a `BurnApiCatalog` schema to the live OpenAPI 3.1 contract, including `availability_reasons`.
- Updated the `/api/v1/burn/catalog` response schema to describe the live envelope.
- Regenerated `docs/NESS_BURN_PUBLIC_API_OPENAPI_3_1.json` from `_openapi_document()` and verified strict JSON equality.
- Updated the developer API documentation and README with the fail-closed activation steps, price control, secret handling and restart requirement.

## 5. Files changed

Modified:

- `.env.example`
- `README.md`
- `burn_public_api.py`
- `config.py`
- `docs/NESS_BURN_PUBLIC_API_M5_3_1_8.md`
- `docs/NESS_BURN_PUBLIC_API_OPENAPI_3_1.json`
- `scripts/production_preflight.py`
- `static/css/burn.css`
- `static/js/burn.js`
- `templates/burn.html`
- `tests/test_frontend_contracts.py`

New:

- `tests/test_burn_api_configuration_ui.py`
- `docs/NESS_SUITE_M5_3_1_8_R1_BURN_API_UI_ENV_CONFIGURATION_2026-11-30.md`
- `reports/NESS_SUITE_M5_3_1_8_R1_QUALIFICATION_2026-11-30.json`

No source files were deleted. Financial primitives, NCH/xPub payment verification and Native WebRTC authority files were not edited in this R1 scope.

## 6. Qualification results

| Check | Result |
|---|---:|
| Python suite (excluding uncollectable `test_burn_download_quota.py`) | **403 passed** |
| Python skipped tests | 9 |
| Python subtests | 79 passed |
| Node tests | **98 passed, 0 failed** |
| Python syntax compilation (`config.py`, `burn_public_api.py`, production preflight) | PASS |
| JavaScript syntax (`static/js/burn.js`) | PASS |
| Jinja `StrictUndefined` render | PASS |
| HTML ID uniqueness audit | PASS — 113 unique IDs |
| CSS parser/tokenization | PASS — 202 top-level rules |
| `.env.example` duplicate assignment audit | PASS |
| Live/static OpenAPI equality | PASS |
| Active-license gating for rotation | PASS |
| Management-action serialization and stale-secret clearing | PASS |
| Archive packaging / secret scan | PASS (see qualification JSON) |

### Skips and limits

- Seven Flask integration tests in `tests/test_burn_public_api.py` were skipped because Flask is not installed in the source-audit environment.
- Two browser smoke tests were skipped because the managed Chromium policy blocks local test pages.
- `tests/test_burn_download_quota.py` was excluded from collection because `werkzeug.test` is not installed.
- A direct Playwright visual screenshot attempt was blocked by the same managed browser policy. The Jinja, HTML, CSS and JS static/runtime contracts were still checked, but this is not a substitute for a real Android 10 WebView visual pass.
- No real NCH transaction, payment confirmation, public production request, rate-limit stress test, or horizontally scaled deployment was exercised.

## 7. Operator activation procedure

1. Copy `.env.example` to the private deployment `.env` (do not replace an existing production `.env` blindly).
2. Set `BURN_API_ENABLED=1` only after the offer is approved.
3. Set `BURN_API_MONTH_PRICE_NCH` to the approved integer price.
4. Generate a unique pepper with `openssl rand -hex 32` and store it as `BURN_API_KEY_PEPPER` in the secret manager/private `.env`.
5. Confirm `BURN_API_MAX_DROP_MB + 1 <= MAX_CONTENT_LENGTH_MB` and `BURN_API_MONTHLY_BYTES_MB >= BURN_API_MAX_DROP_MB`.
6. Confirm the Burn Month plan capacity is at least the per-drop API cap and NCH xPub/explorer payment infrastructure is operational.
7. Restart NESS SUITE to load the environment.
8. Read `GET /api/v1/burn/catalog`. Sales are ready only when `product.available` is `true` and `product.availability_reasons` is empty.
9. Complete a controlled NCH payment and API integration qualification on the actual preproduction deployment before opening sales publicly.

**Release verdict:** SOURCE PASS. Production sales remain closed by default. Do not advertise the API for paid production use until Flask integration, real NCH payment and deployment-level qualification have passed.
