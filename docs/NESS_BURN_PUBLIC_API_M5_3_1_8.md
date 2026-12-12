# NESS Burn Public API — Developer Month

> **Configuration update (M5.3.1.66):** The two Burn Developer API peppers are now loaded directly from the project `.env`; a separate `NESS_PRIVATE_ENV_FILE` is not required for Burn API. The historical private-file-only instructions below are superseded. Other Voice/Web Push/backup secrets remain app-private. See [the current Burn sale-readiness guide](NESS_BURN_API_SALE_READINESS_M5_3_1_65.md).


**Release:** M5.3.1.8  
**Surface:** `https://<NESS_SUITE-origin>/api/v1/burn/*`  
**OpenAPI:** `GET /api/v1/burn/openapi.json`

## Commercial model

NESS Burn Developer API is a separately purchased **30-day Month entitlement**, settled in NESS Coin-Hours (NCH). It is not included in a one-off Burn Month drop purchase. A purchaser obtains one developer license, then creates/revokes API keys under that license. The private operator catalogue uses `BURN_API_MONTH_PRICE_USDT` as its commercial anchor; XBTS calculates the current NCH price for display and checkout. The anchor is never shown to customers and customers never pay USDT.

Each API-created drop uses the existing Burn **Month** drop lifecycle and limits. The API subscription does not grant access to other users' drops, does not convert private Storage into shared storage, and does not authorize reading existing private drops. One-time Month drop pricing and developer API subscription pricing are separate products and separate payment intents (`burn` versus `burn_api`).

The subscription does not auto-renew. Renewal requires a new short-lived NCH payment intent. It extends the current expiration by 30 days when still active, or starts a new 30-day term when already expired. Month is a fixed 30-day product term.

## Initial defaults and quotas

| Limit | Default |
|---|---:|
| Developer API Month price | Dynamic NCH quote from the private commercial anchor |
| API requests per key | 60/minute |
| API requests per license period | 30,000 |
| Drops created per license period | 100 |
| Encrypted bytes uploaded per period | 100 GiB |
| Files per drop | 64 |
| Maximum per API drop | 1,984 MiB |
| Active API keys per license | 5 |
| Per-IP API protection | 180/minute (shared application rate limiter) |

The per-drop API cap is intentionally lower than the theoretical Burn Month tier maximum. The default app HTTP request ceiling is 2,048 MiB; the 1,984 MiB cap leaves room for multipart boundaries and metadata. If the operator raises `MAX_CONTENT_LENGTH_MB`, `BURN_API_MAX_DROP_MB` may be raised up to the Burn Month size limit and must still leave request overhead. Reverse-proxy upload limits must be configured to match. The API advertises its effective cap through `GET /burn` and `public_catalog()`.

The counters reset on the subscription's 30-day billing periods, anchored at the first successful activation. Failed or rejected uploads do not consume drop/byte quotas, but successful authenticated API operations consume a request unit. Per-minute rate limiting is independent from monthly usage quotas.

## Purchase and license lifecycle

### 1. Create a payment intent

`POST /api/burn/api/intent`

For a new license, send an empty JSON object:

```json
{}
```

The response includes `license_id`, a one-time `license_secret`, `intent_id`, `amount_nch`, a unique `pay_address`, and `expires_at`. Save the recovery secret before leaving the page. It is shown once at creation and is not stored in plaintext by the server.

For renewal, provide both existing license credentials:

```json
{
  "license_id": "...",
  "license_secret": "..."
}
```

The payment intent expires after 15 minutes. If it expires, create a new intent. Never pay an old or manually reused address. When xPub mode is enabled, the shared NCH payment-intent service allocates the unique receiving address. There is no fallback from a failed xPub derivation to a shared address.

### 2. Verify the NCH transaction

`POST /api/burn/api/verify`

```json
{
  "license_id": "...",
  "license_secret": "...",
  "intent_id": "...",
  "tx_hash": "<NCH transaction hash>"
}
```

Payment confirmation uses the existing pinned NCH explorer verifier and permanent shared transaction-claim ledger. A transaction cannot activate a second product or license. The verifier's normal confirmation policy applies; the API does not accept client-supplied confirmation counts.

A first activation with no active key returns one newly issued API key. A renewal preserves already active keys instead of silently consuming another key slot; if no active key exists, one default key is issued. The API key plaintext is returned only at issuance. The database stores an HMAC digest, not the bearer key. Responses containing credentials use `Cache-Control: no-store`.

If the payment was committed but the response was lost, the owner can repeat verification with the exact same intent and transaction hash. The replay is side-effect free: it confirms the payment was already processed and does not revoke or rotate any key. Because API key plaintext is never stored, the owner must use the explicit `action=rotate` operation to recover access; that operation revokes every active key and issues one replacement. This destructive step requires deliberate action and must be followed by an integration update.

### 3. Manage keys and license

Management endpoints use the separate `license_secret`, never an API bearer key:

- `POST /api/burn/api/status` — read license state and usage counters.
- `POST /api/burn/api/keys` with `action=list` — list metadata only (never plaintext keys).
- `action=create` — issue an additional key with a label and scopes.
- `action=revoke` — revoke one key by `key_id`.
- `action=rotate` — revoke every active key and issue one new key. Use this explicit operation if the one-time key response was lost; replaying payment verification never rotates keys.
- `action=revoke_license` — permanently revoke the license and every key.

The recovery secret is a root credential. Store it separately from API keys, preferably in an organizational secret manager plus a controlled offline recovery copy. Anyone possessing it can issue or revoke credentials.

## Versioned API

All versioned routes require `Authorization: Bearer <API_KEY>` except the liveness and OpenAPI routes. `POST /api/v1/burn/drops` additionally requires a unique `Idempotency-Key` header (16–128 characters from letters, digits, `.`, `_`, `:`, `-`). The key is scoped to the developer license and binds to the exact ordered ciphertext file hashes, filenames, MIME types, encryption envelope and drop policy. Repeating an identical request returns the original response and does not create or charge a second drop; the replay still consumes one monthly API request. Reusing a key with different content/policy returns `409`. Idempotency records are persisted in SQLite with the drop transaction.

| Method | Path | Scope | Purpose |
|---|---|---|---|
| GET | `/api/v1/burn/health` | Public | Liveness only; no provider details |
| GET | `/api/v1/burn/catalog` | Public | Current public API Month price, sale availability and quotas |
| GET | `/api/v1/burn/openapi.json` | Public | OpenAPI 3.1 contract |
| GET | `/api/v1/burn/status` | Any valid key | License and usage |
| GET | `/api/v1/burn/drops` | `drops:read` | List active drops belonging to this license |
| POST | `/api/v1/burn/drops` | `drops:write` | Create a client-encrypted Month drop (requires `Idempotency-Key`) |
| GET | `/api/v1/burn/drops/{token}` | `drops:read` | Read metadata for a drop owned by this license |
| DELETE | `/api/v1/burn/drops/{token}` | `drops:delete` | Destroy a drop owned by this license |

Default keys receive `drops:read`, `drops:write`, and `drops:delete`. Additional keys can be least-privilege scoped. Keys are independently revocable. API keys are accepted only in the Authorization header; query-string and cookie authentication are not supported.

There is intentionally no API file-download route in v1. Recipients use the normal Burn share page and its existing public access rules. API metadata responses never contain the link decryption key.

## Client-side encryption contract

The client encrypts each file before upload using AES-256-GCM. The binary object follows the existing Burn format:

```text
12-byte IV || AES-GCM ciphertext || 16-byte authentication tag
```

The `enc_meta` field must be a valid version-1 `AES-GCM-256` DEK-wrapping envelope. For link mode, the DEK is wrapped with a random 256-bit link key. The link key is appended to the recipient URL as a URL fragment (`#k=<base64url>`), so it is not sent in the HTTP request or in the HTTP Referer header. The client must never place the link key in `enc_meta`, a query parameter, API request body, or server-side logs.

The server validates the envelope structure, requires a 12-byte wrapping IV and a 48-byte AES-GCM wrapped 32-byte DEK (plus the passphrase-mode salt/iteration bounds), requires a minimum 29-byte file payload, stores the uploaded bytes, and computes SHA-256 over the stored ciphertext. **A server cannot prove from arbitrary bytes that a malicious client genuinely encrypted its plaintext.** The API contract and provided SDK perform encryption client-side; integrators must use the SDK or implement the same wire format correctly. Do not claim cryptographic enforcement of an untrusted client's local behavior.

The server never receives the DEK or link key. The API response provides a `share_path`; the client appends the locally retained link key only as a URL fragment. Treat the resulting share URL as a bearer secret.

API v1 accepts link mode only and rejects password-mode envelopes. That choice is deliberate: it prevents an API upload from transmitting a decryption passphrase to the server. Password-mode encryption remains available through the existing Burn web interface.

## Example client

A streaming example is provided at `examples/ness_burn_api_client.py`. It uses Python's verified TLS stack and `cryptography`, streams AES-GCM encryption to a temporary file, then streams a multipart upload without loading the entire ciphertext into memory. It creates a request idempotency key and retries transient network/5xx failures up to two times with the exact same encrypted payload, envelope and idempotency key. If all retries fail, the outcome may be uncertain: check the license drop list before starting another logical upload. A production integrator should persist its encrypted retry payload/envelope and idempotency key securely until the server response is confirmed.

```bash
python -m pip install cryptography
export NESS_BURN_API_KEY='nburn_live_…'
python examples/ness_burn_api_client.py --base-url https://burn.example.net status
python examples/ness_burn_api_client.py --base-url https://burn.example.net upload ./report.pdf
```

The API key must be set through a protected secret manager/environment injection in production. Do not embed it in code, shell history, browser JavaScript, URLs, source control or CI logs. The example prints the final share URL to stdout; avoid redirecting it into public logs.

## Security and operational requirements

Required operator configuration:

```dotenv
BURN_API_ENABLED=1
BURN_API_MONTH_PRICE_USDT=0.59  # private server-side anchor; never shown in the UI
BURN_API_MONTH_DAYS=30  # fixed 30-day Month term
NESS_XBTS_ORACLE_ENABLED=1
NESS_XBTS_PRICING_ACTIVATION_CONFIRMED=1  # explicit operator approval
BURN_API_REQUESTS_PER_MINUTE=60
BURN_API_MONTHLY_REQUESTS=30000
BURN_API_MONTHLY_DROPS=100
BURN_API_MONTHLY_BYTES_MB=102400
BURN_API_MAX_KEYS=5
BURN_API_MAX_FILES_PER_DROP=64
BURN_API_MAX_DROP_MB=1984
```

Generate `BURN_API_KEY_PEPPER` and `BURN_API_RATE_LIMIT_PEPPER` independently (for example, `python -c "import secrets; print(secrets.token_hex(32))"`) and store both only in the app-private file referenced by `NESS_PRIVATE_ENV_FILE`. The project `.env` intentionally ignores these secret keys because it may live on Android shared storage. Back up the API pepper securely, separately from the database. **Losing or changing the API pepper invalidates all API key and recovery-secret digests.** It is not a routine rotation setting. Do not rotate it without a versioned migration/dual-verify procedure and an explicit recovery plan. Checkout readiness also requires the PrivateNess Account xPub, stable wallet identifier, HTTPS Explorer origin, coherent upload caps and monthly quota. `/burn` lists all current blockers, and the feature audit shares the same readiness evaluator.

The API is server-to-server by default. No wildcard CORS headers are emitted. A browser application hosted on a different origin must use its own trusted backend as a proxy; do not publish a developer bearer key in frontend code. Monthly quotas and upload idempotency records are database-backed. Per-minute and global rate buckets currently use the suite's process-local limiter, with the API-key bucket shared across source IPs within that process. Do not horizontally scale multiple application processes until that limiter is moved to a shared atomic store (for example, Redis). TLS termination, request-body limits, database backups and private `BURN_STORAGE_DIR` permissions must be production-qualified.

`BURN_API_ENABLED=0` fails closed for purchases and bearer API calls. License/key revocation remains available to the recovery-secret holder so the operator can shut down credentials while the public API is disabled.

## Error behavior

Common HTTP results:

| Status | Meaning |
|---|---|
| 400 | Invalid request or encryption envelope |
| 401 | Missing/invalid/revoked bearer key or authorization changed during operation |
| 402 | API Month inactive/expired or monthly quota exhausted (quota routes may use 429) |
| 403 | Invalid recovery credentials or insufficient scope |
| 404 | Drop/license-bound resource not found |
| 409 | Transaction already consumed, payment state changed, or key cap reached |
| 410 | Payment intent or drop expired |
| 413 | Request/drop exceeds upload ceiling |
| 429 | Per-minute or monthly quota limit |
| 503 | API disabled, secret configuration missing, or explorer unavailable |

The health route is a liveness probe only. It is not a readiness signal and does not disclose database, NCH explorer, FCM, APNs or secret configuration details.

## Production gate

Source tests and local syntax checks do not qualify a payment or API service for production. Before sale, the operator must configure the stable pepper, xPub NCH receiving wallet and explorers, secure storage paths, HTTPS/proxy body limits and production rate-limit persistence. Then test a real NCH purchase, duplicate/replayed transaction rejection, a real encrypted upload/download through the Burn recipient page, quota exhaustion, key rotation, license revocation, expiry and recovery on the actual deployment. Do not advertise availability until these tests pass.


## Operator configuration (M5.3.1.8-R1)

The paid Developer API is **fail-closed by default**. `BURN_API_ENABLED=1` requests sales but does not bypass other readiness checks. The private `BURN_API_MONTH_PRICE_USDT` anchor is converted through the XBTS oracle into the NCH amount shown to customers; checkout binds the exact NCH amount to a PrivateNess Account xPub-derived receiving address. Customers never pay USDT and the public UI never displays the USDT anchor. Provision `BURN_API_KEY_PEPPER` and the independent `BURN_API_RATE_LIMIT_PEPPER` with at least 32 random bytes each in the app-private file referenced by `NESS_PRIVATE_ENV_FILE`; the project `.env` intentionally ignores secret keys. Keep the original API pepper backup because changing it invalidates existing license and API-key digests. The public catalogue and checkout expose safe readiness reason codes; the Burn page displays the full current blocker list, and the feature audit shares the same readiness evaluator.

The HTML developer portal keeps the recovery-secret panel separate from the bearer-key panel. A new license shows its recovery secret immediately after intent creation (before payment, because it cannot be recovered); the API bearer key remains hidden until on-chain payment is verified. Both panels stay hidden until their corresponding secret exists.
