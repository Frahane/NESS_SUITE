# NESS Burn Developer API — Sale Readiness (M5.3.1.65)

## What `BURN_API_ENABLED=1` means

`BURN_API_ENABLED=1` is the operator's request to expose paid Developer API purchasing. It is not an override of security and settlement checks. The public page reports **Purchasing paused** whenever at least one required condition is missing. A NCH price can still be displayed: catalogue price discovery and commercial sale authorization are separate operations.

The customer-facing page displays NCH only. The `BURN_API_MONTH_PRICE_USDT` value is a private server-side commercial anchor used by the XBTS oracle; it must never be rendered into HTML, JavaScript, public JSON or customer receipts. Checkout obtains a fresh quote, binds the exact integer NCH amount to a unique PrivateNess Account xPub-derived payment address, and verifies the payment using the configured PrivateNess Explorer/Fiber source.

## Required configuration

### Project `.env` — non-secret settings

```dotenv
BURN_API_ENABLED=1
BURN_API_MONTH_PRICE_USDT=0.59
BURN_API_MONTH_DAYS=30
NESS_XBTS_ORACLE_ENABLED=1
NESS_XBTS_PRICING_ACTIVATION_CONFIRMED=1
NCH_XPUB_ENABLED=1
NCH_XPUB_WALLET_ID=privateness-treasury
NESS_EXPLORER_URLS=https://ness-explorer.magnetosphere.net
BURN_API_MAX_DROP_MB=1984
BURN_API_MONTHLY_BYTES_MB=102400
MAX_CONTENT_LENGTH_MB=2048
```

The price anchor above is an example only; use the approved private commercial setting. The month term is fixed at 30 days. `NESS_XBTS_PRICING_ACTIVATION_CONFIRMED=1` is an explicit operator approval and must not be enabled before the XBTS pricing policy is accepted. `NCH_ACCOUNT_XPUB` must contain the PrivateNess Account xPub; `NCH_XPUB_WALLET_ID` must identify the stable treasury wallet. Keep all three xPub reference-vector values consistent with that account, or leave all three unset to use the built-in project reference vectors. `NESS_EXPLORER_URLS` must contain valid HTTPS origins without a path, query or fragment.

The per-drop cap must not exceed the Burn Month plan cap and must leave at least 1 MB of multipart headroom below `MAX_CONTENT_LENGTH_MB`. The monthly byte quota must be greater than or equal to the per-drop cap. Reverse-proxy body limits must be at least as large as the application limit.

### Project `.env` — Burn API peppers

For NESS Burn Developer API, both required peppers are read directly from the existing project `.env`. **No separate private file and no `NESS_PRIVATE_ENV_FILE` setting are required for these two values.** Put these entries in the real `.env` (not `.env.example`):

```dotenv
BURN_API_KEY_PEPPER=your-existing-64-hex-character-value
BURN_API_RATE_LIMIT_PEPPER=your-independent-64-hex-character-value
```

Each value must contain at least 32 random bytes (64 hex characters is recommended); the two values must differ and must not be reused for sandbox or webhook secrets. Existing values must be preserved. Changing `BURN_API_KEY_PEPPER` invalidates previously issued API keys and recovery-secret digests.

**Termux security note:** if the project `.env` is located under `/storage/emulated/0`, Android shared-storage access can expose it to other apps that have the relevant access. Do not share, upload, screenshot, or include the real `.env` in a project archive. This is the requested simpler Burn configuration path; other secrets such as Web Push private keys, TURN shared secrets and backup encryption material remain in the app-private file and are not loaded from the shared project `.env`.

**Do not replace an existing `BURN_API_KEY_PEPPER` on an installation with issued licenses or API keys.** The pepper is used to derive stored HMAC digests. Changing it invalidates existing recovery secrets and bearer-key checks; restore the original backup instead.

## Readiness reason codes

The Burn page opens the requirements list automatically and displays all current blockers, without showing secret values. The public API returns the same safe `availability_reasons` list. The local feature audit and production preflight use the same evaluator as the page and checkout.

| Reason | Meaning / action |
|---|---|
| `sales_disabled` | Set `BURN_API_ENABLED=1` only after provisioning and approval. |
| `key_pepper_missing` | `BURN_API_KEY_PEPPER` is absent or shorter than 32 bytes. |
| `rate_limit_pepper_missing_or_reused` | The rate-limit pepper is missing, too short or reused. |
| `price_not_positive` | The private commercial anchor is not a valid positive value. |
| `pricing_oracle_disabled` | `NESS_XBTS_ORACLE_ENABLED` is not enabled. |
| `pricing_activation_unconfirmed` | The explicit XBTS pricing approval is not enabled. |
| `subscription_term_invalid` | Developer API Month must be exactly 30 days. |
| `upload_limit_mismatch` | Per-drop, Burn Month and HTTP body caps do not agree. |
| `monthly_quota_below_drop_limit` | The monthly transfer quota is below the per-drop cap. |
| `treasury_xpub_missing` | Account xPub is missing while xPub mode is enabled. |
| `treasury_xpub_wallet_id_missing` | Stable treasury wallet identifier is missing. |
| `treasury_address_missing` | Neither xPub mode nor a configured NCH receiving address is available. |
| `chain_explorer_https_invalid` | No valid HTTPS PrivateNess Explorer origin is configured. |
| `nch_price_unavailable` | XBTS currently has no valid positive NCH price reference. Retry after it recovers; no amount is fabricated. |

Insufficient XBTS book depth is **not** a reason to hide the catalogue price or reject a customer who already holds NCH. The market-capacity diagnostic remains separate from the amount due. A fresh positive price reference is still required before a new payment intent can be created.

## Verification after a manual update

From the existing project directory, run the read-only feature audit:

```sh
python scripts/ness_feature_audit.py --env-file .env --json reports/feature-readiness.json
```

Inspect the `Burn Developer API` entry, specifically `status`, `detail` and `availability_reasons`. The report never prints peppers, xPubs, payment addresses or private values. The production preflight is a separate deployment check; a static `READY` result does not replace a live XBTS probe, a real NCH payment test or an HTTPS production test.

After correcting non-secret `.env` values or the private secrets file, restart NESS SUITE so the process reloads its environment. Explicitly exported shell values take precedence over `.env` and can override its values.

## Operational truth

A `quoted` NCH catalogue amount does not mean sales are open; it means the oracle can derive a customer amount. `available=true` means the static sale-readiness gate passes and a current NCH quote exists. It does not claim that a live transaction has already been verified or that the production server has passed an operational acceptance test. Every actual payment intent obtains and stores its own exact NCH quote, receiving address and expiry.
