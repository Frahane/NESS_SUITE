# NESS Burn Developer Platform — M5.3.1.9

This release extends the paid Burn Developer API Month with per-key analytics, signed outbound webhooks, and an isolated metadata-only sandbox.

## 1. Paid API and license boundaries

- `burn_api` is a separately paid NCH product with a 30-day license.
- It is not the ordinary Burn `month` plan and does not grant cross-user access.
- Production bearer keys use the `nburn_live_` prefix and the production API pepper.
- The recovery secret is used only for license/key/webhook management; it is not an API bearer credential.
- Production purchase remains disabled unless the operator explicitly enables it and every sale-readiness check passes.

### Payment activation transaction assurance (M5.3.1.12)

The NCH explorer check is performed before the write transaction, but its result is not trusted blindly after network I/O. The activation transaction acquires `BEGIN IMMEDIATE`, re-reads the pending payment, license and central payment intent, and compares the exact amount, receiving address, creation/expiry timestamps and plan against the values that were verified with the explorer. It also requires the Burn payment ledger amount to equal the central payment intent amount as a strict positive integer; fractional or non-numeric NCH amounts are rejected rather than truncated.

Only after those checks does the transaction claim the TXID in the suite-wide replay ledger, extend the 30-day entitlement, mark both payment records paid, issue a default key when needed, and enqueue webhook events. Every write commits or rolls back together. Concurrent verification of the same intent therefore cannot extend the license or issue multiple initial keys. A failed webhook outbox insert also rolls back the payment claim and entitlement, allowing a safe retry after the underlying database issue is fixed.

The response uses HTTP 409 for a TXID reuse or a payment snapshot/amount/state that changed between chain verification and the locked commit. Such a response is not permission to retry with a different amount or destination: create a new payment intent and investigate any ledger drift.

## 2. Runtime rate limiting and deployment boundary (M5.3.1.10)

Burn API request limits use an atomic SQLite token bucket rather than relying on the Flask process-local counters. Per-source-IP, per-production-key, sandbox-key and service-wide buckets are updated inside `BEGIN IMMEDIATE`, so separate WSGI processes sharing the same local database observe one quota. Token refill is continuous, so fixed-window boundary bursts are not multiplied by worker count. Backwards wall-clock adjustments do not mint tokens.

Bucket identifiers are HMAC-SHA256 digests keyed with a dedicated `BURN_API_RATE_LIMIT_PEPPER`; raw IP addresses, API key IDs and the original limiter keys are not persisted in the rate table. This secret must be at least 32 bytes and independent from the API key pepper, sandbox pepper and webhook encryption key. Old inactive buckets are removed in bounded batches. If the dedicated rate-limit pepper or SQLite limiter storage is unavailable, the limiter fails closed rather than silently disabling abuse controls. Provision it in the private server `.env` as described in `.env.example` before enabling API sales.

This is a **single-host, shared-local-SQLite** control. It is suitable for multiple local WSGI workers using the same writable SQLite file on local storage. It is not a multi-host/distributed rate limiter. Do not place the live SQLite database on an unsupported network filesystem or claim horizontal scaling from this feature. Before spreading the API across hosts, replace this backend with a shared Redis or equivalent atomic rate-limit service and qualify its failure, failover and consistency semantics. Changing `BURN_API_RATE_LIMIT_PEPPER` changes bucket digests and therefore resets transient rate-limit state; plan its rotation accordingly. API credential pepper rotation does not reset rate buckets.

## 3. Per-key analytics

`POST /api/burn/api/keys` with `action=list` returns key metadata and usage attributed to each credential:

- requests, drops created and encrypted bytes for the current billing period;
- daily usage for the most recent 14 days;
- operation mix (for example `status.read`, `drops.list`, `drops.create`, `drops.delete`);
- creation time, last use, scopes and revocation state.

These figures are attribution and diagnostics. The license-level limits remain the contractual enforcement boundary. Per-key attribution is incremented in the same SQLite transaction as the relevant request/drop operation, including the idempotent upload replay path. Avoid interpreting operation names as unique customers or end users.

## 4. Signed webhooks

### Operator configuration

```dotenv
BURN_API_WEBHOOKS_ENABLED=0
# Generate a separate 32-byte key: openssl rand -hex 32
# BURN_API_WEBHOOK_ENCRYPTION_KEY=<64 hex characters>
# Exact hostnames only, comma separated:
# BURN_API_WEBHOOK_ALLOWED_HOSTS=hooks.example.com,events.example.net
BURN_API_MAX_WEBHOOKS=10
BURN_API_WEBHOOK_TIMEOUT_SEC=5
BURN_API_WEBHOOK_MAX_ATTEMPTS=8
```

The encryption key must be independent of `BURN_API_KEY_PEPPER`, NCH/xPub secrets, Voice keys and the sandbox pepper. Back it up in a secret manager. Losing it makes existing webhook secrets undecryptable; changing it requires a controlled secret migration or recreation of endpoints.

The allowlist uses exact DNS hostnames; no wildcard matching. Only `https://` on port 443 is accepted. Userinfo, query strings and fragments are rejected. DNS answers are checked and all returned addresses must be globally routable; the dispatcher resolves again and connects to a pinned public IP while TLS SNI and certificate verification still use the allowlisted hostname. Redirects are never followed. Configure the receiver to return a 2xx only after it has durably accepted the delivery.

### Event names

- `drop.created`
- `drop.deleted`
- `license.renewed`
- `license.revoked`
- `key.created`
- `key.revoked`

The internal `ping` event is used only by the operator-triggered endpoint test and cannot be subscribed to as a business event.

### Signature contract v1

The raw request body is the exact UTF-8 JSON byte sequence sent by NESS Burn. The sender computes:

```text
message = timestamp + "." + delivery_id + "." + event_type + "." + endpoint_id + "." + raw_body
signature = hex(HMAC-SHA256(signing_secret_utf8, message_bytes))
```

Headers:

```http
X-Ness-Webhook-Endpoint: <endpoint_id>
X-Ness-Webhook-Event: <event_type>
X-Ness-Webhook-Delivery: <delivery_id>
X-Ness-Webhook-Timestamp: <unix_seconds>
X-Ness-Webhook-Signature: v1=<64 lowercase hex chars>
Idempotency-Key: <delivery_id>
```

The signature binds the timestamp, delivery ID, event type, endpoint ID and exact body. A receiver must:

1. Enforce a small body-size limit before reading the body.
2. Verify timestamp freshness (reference implementation: ±300 seconds).
3. Verify HMAC using constant-time comparison.
4. Verify the event/type and endpoint in the JSON body match the headers.
5. Insert the delivery ID into a durable unique replay ledger.
6. Perform the associated business side effect in the same DB transaction as the ledger insert (or use an equivalent transactional inbox/outbox design).
7. Return 2xx only after durable acceptance.

A repeated identical delivery ID/body is an expected retry and should be acknowledged without repeating side effects. Reusing the ID with a different body, endpoint or event must be rejected. See `examples/ness_burn_webhook_receiver.py`.

### Delivery semantics and operations

- Outbox insertion is transactional with source events where the business transaction allows it.
- The dispatcher uses bounded fenced leases and a bounded attempt count.
- 2xx is success; 408, 425, 429, 5xx and transport/DNS failures are retried with exponential backoff.
- Other 4xx are terminal failures.
- Disabling an endpoint cancels queued/sending rows and clears their leases. A request already on the network cannot be recalled; the remote receiver may still see an in-flight request. Worker finalization is fenced so a late response cannot mark a cancelled row delivered or retry it.
- Delivered/dead outbox rows are retained for 30 days, then pruned. Active endpoints are separate from delivery history.
- A dispatcher tick also expires sandbox metadata and prunes old sandbox counters even when outbound webhooks are disabled.

The dispatcher runs from the application's cleanup worker. Multi-process WSGI deployments may run the dispatcher in more than one worker; SQLite `BEGIN IMMEDIATE` plus lease tokens serialize claims. For large throughput, move the outbox/leases to a shared transactional database/queue before increasing worker counts.

## 5. Isolated sandbox

### Operator configuration

```dotenv
BURN_API_SANDBOX_ENABLED=0
# Generate independently: openssl rand -hex 32
# BURN_API_SANDBOX_PEPPER=<separate secret>
BURN_API_SANDBOX_REQUESTS_PER_MINUTE=20
BURN_API_SANDBOX_DROPS_PER_DAY=10
BURN_API_SANDBOX_TTL_HOURS=24
```

Sandbox is independently disabled by default. Its key digest uses `BURN_API_SANDBOX_PEPPER`, not the paid API pepper. A sandbox bearer key uses the `nburn_test_` prefix and expires automatically.

Routes:

- `POST /api/v1/burn/sandbox/session` — issue a short-lived sandbox key (rate-limited by source address).
- `DELETE /api/v1/burn/sandbox/session` — revoke the presented sandbox key immediately and invalidate its synthetic drops. This operation is idempotent and does not touch production Burn data.
- `GET /api/v1/burn/sandbox/status` — expiry and sandbox counters.
- `GET|POST /api/v1/burn/sandbox/drops` — list/create synthetic metadata records.
- `GET|DELETE /api/v1/burn/sandbox/drops/{drop_id}` — inspect/delete a synthetic record.

The sandbox accepts only `filename`, `size_bytes` and `content_type` for synthetic drops. It never accepts file bytes, writes to the production Burn storage directory, creates real Burn rows, creates paid licenses, issues production bearer keys or submits NCH payment intents. It validates metadata and quota behaviour only. It is not a substitute for testing client encryption, large-file upload, production webhook receiver security or NCH settlement.

Reference client: `examples/ness_burn_sandbox_client.py` (`new-session`, `status`, `create-drop`, `list-drops`, and `revoke`). A revoked/expired sandbox credential cannot access status or drops; the revoke endpoint accepts a matching expired/revoked token only to make the revocation operation safely idempotent. The sandbox key remains non-production and is never accepted by paid API routes.

## 6. Portal

The Burn Developer Platform UI contains:

- Per-key usage for the current period and recent daily activity.
- Operation mix and last-used information.
- Endpoint registration, event subscriptions, test deliveries and disable actions.
- One-time display of webhook signing secrets.
- A separate sandbox key issue panel, explicit metadata-only warning and immediate revoke action. Revocation invalidates the key and marks all of its active synthetic drops deleted.
- Explicit operator status for webhook delivery; endpoint listing and disable remain available while delivery is switched off.

Management uses the license ID and recovery secret. Never embed these or production bearer keys into browser applications, mobile apps, source repositories or client-side JavaScript. The portal deliberately does not persist secrets in localStorage/sessionStorage.

## 7. Recommended production rollout

1. Keep webhooks and sandbox disabled while configuring secrets.
2. Provision a dedicated 32-byte webhook encryption key and separate sandbox pepper.
3. Back up these secrets securely and validate restoration procedures.
4. Populate exact webhook host allowlist entries; use a dedicated receiver hostname.
5. Enable sandbox in staging only, create a test session, validate quotas/expiry/isolation, exercise immediate revocation, then disable it if not needed.
6. Validate HMAC/replay behaviour with the reference receiver and a test endpoint.
7. Test delivery retries, endpoint disable during an in-flight request, process restart and SQLite backup/restore.
8. Run `python scripts/backup_database.py verify <backup-file>` on the actual encrypted backup and perform a controlled restore to a new, isolated path. The verifier checks SQLite page integrity, foreign keys, Burn payment/intention amount and status parity, TXID replay-ledger claims, revoked-key state and webhook outbox lease consistency. This is an integrity gate, not a substitute for a documented recovery drill.
9. Only then enable paid API sales and decide whether webhook/sandbox features are enabled in production.

Do not put real secrets in `.env.example`, Git, tickets, chat messages, screenshots or client bundles.

## 8. Retention and revocation

- Sandbox keys and their synthetic drops are removed after the expiry/revocation grace window (7 days). Daily sandbox usage rows are deleted before their parent keys to preserve foreign-key integrity.
- Sandbox revocation is transactional (`BEGIN IMMEDIATE`): the key is marked revoked and all active synthetic drops for that key are marked deleted in the same transaction. Repeating the request is safe and returns `already_revoked`.
- Per-key daily usage and operation attribution are retained for 90 days; billing-period attribution is retained for up to 400 days. Webhook delivered/dead outbox rows are pruned after 30 days.
- The sandbox revoke path accepts only the exact sandbox credential presented in the bearer header. Allowing an expired/revoked token on this one endpoint does not grant access to any other sandbox route; it exists solely to make the revocation call idempotent.
