# NESS SUITE M5.3.1.56 — Production readiness and monthly IP privacy

Date: 10 December 2026  
Base: M5.3.1.55 XBTS Bootstrap & Payment Retry

## Executive result

This release advances the production path in four specific areas:

1. The standalone XBTS economic probe now loads the same project `.env` and app-private secrets as the application. Exported process variables retain precedence. This fixes the reported `launch_bootstrap_enabled=false` result that was caused by the probe bypassing dotenv loading.
2. The monthly 1:1 IP-privacy subscription is implemented as a separate entitlement. Direct calls remain free; privacy-relay calls require an active 30-day subscription owned by the caller. No per-minute Voice-credit debit is applied to the monthly path.
3. The TURN deployment auditor and production preflight now use the application's protected environment loader, including secrets stored in `NESS_PRIVATE_ENV_FILE`.
4. Database triggers preserve the subscription payment quote snapshot and append-only entitlement/event history. Same-intent/same-TXID verification is idempotent and uses the shared maximum-three-attempt client verification workflow for explicitly transient chain states.

This archive does not deploy infrastructure and does not claim that live IP masking is operational without a real Coturn VPS, public relay IP, DNS, firewall and device-level test.

## XBTS bootstrap policy

The user's 10 December probe observed:

- Chain ID: `4018d7844c78f6a6c41c6a552b898022310fc5dec06da467ee7905a8dad512c8`.
- Direct NCH / `XBTSX.USDT` buyer book.
- Dynamic quote for a 5.00 USDT catalogue item plus 250 bps buffer: 43,785 NCH.
- One identified maker at 100% of used depth.
- Fresh head block and a valid book hash.

The market-quality policy still records concentration as unqualified. The launch-bootstrap policy may permit a small catalog item (at or below 20 USDT) with one identified maker and a configurable concentration ceiling up to 100%. It does not invent a price: a current, fresh, complete direct bid walk and maker identity remain mandatory. The quote remains a market observation; no XBTS order is submitted and no sale is guaranteed. The current oracle reports gross proceeds and explicitly does not deduct fees.

`NESS_XBTS_LAUNCH_BOOTSTRAP_ENABLED=1` and related values are loaded from `.env` by the repaired standalone probe. If a shell-exported variable exists, it wins over the dotenv value. The probe itself forces the read-only oracle connection on, but it does not turn on pricing activation or mutate commercial state.

The current launch policy remains bounded by:

```dotenv
NESS_XBTS_ORACLE_ENABLED=1
NESS_XBTS_PRICING_ACTIVATION_CONFIRMED=1
NESS_XBTS_LAUNCH_BOOTSTRAP_ENABLED=1
NESS_XBTS_LAUNCH_MAX_CATALOG_USDT=20
NESS_XBTS_LAUNCH_MAX_MAKER_SHARE_PERCENT=100
NESS_XBTS_QUOTE_TTL_SECONDS=600
NESS_XBTS_MAX_BLOCK_AGE_SECONDS=90
NESS_XBTS_EXECUTION_BUFFER_BPS=250
```

These settings enable a small-product launch path, not unlimited treasury exposure. Larger catalogue items remain subject to normal market quality and risk controls. `NESS` product quotes use the configured NESS premium; they still require an actual direct bid quote.

## 1:1 call model

| Capability | Policy |
|---|---|
| Direct 1:1 call | Free |
| IP-masked/relay 1:1 call | Separate monthly subscription |
| Subscription price | 1.50 USDT catalogue price / 30 days |
| Payment asset | NCH, dynamically calculated from live direct XBTS bids |
| Billing during call | No per-minute Voice-credit deduction |
| Subscriber | Caller requesting relay mode |
| Call admission | Server verifies entitlement and snapshots subscription ID and expiry |

The price is a commercial catalogue value, not a fixed NCH rate. The actual NCH payment amount is obtained for each new intent using a live XBTS quote. The quote is bound to the resulting payment intent and its xPub-derived unique receiver. The xPub derivation implementation and allocation path are unchanged.

A monthly renewal while a subscription remains active extends from its current expiry. A payment is settled idempotently: the same transaction hash cannot create duplicate subscriptions or double-claim the intent. Append-only event records preserve purchases and renewals.

IP-masking terminology must stay user-facing: “Hide my IP address from the other caller” and “1.50 USDT / 30 days, paid in NCH at the live XBTS rate.” Technical Coturn/SFU/ICE details stay in operator diagnostics, not the customer interface. The privacy notice must not claim to hide metadata from network, VPS, relay or infrastructure providers.

## Why the IP privacy purchase is not available yet

The code supports the monthly purchase and call entitlement, but the current project environment still has no live relay configured. Before paid relay mode can be offered, the operator must deploy Coturn on a Linux VPS with:

- stable public relay IP(s), DNS and matching `NESS_VOIP_TURN_RELAY_IPS`;
- `turn:` and preferably `turns:` URLs, with valid TLS certificate when using `turns:`;
- a 32-byte (or stronger) static-auth secret shared with the app through `NESS_PRIVATE_ENV_FILE`;
- relay UDP/TCP port firewall rules and the bounded range from `turnserver.conf.example`;
- peer-deny ranges, per-user/global quotas, bandwidth caps, monitoring and log rotation;
- real tests from different physical networks confirming selected ICE candidate pairs use `relay` in protected mode.

Only after the operator completes the actual server review and device tests may `NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED=1` be set. The application fails closed until the relay is configured and guardrails are confirmed. `deploy/coturn/README.md` contains the complete runbook.

## Group Calls: separate blocker

The Group Calls control plane exists, but production group audio remains disabled. Do not set `NESS_VOIP_GROUP_CALLS_ENABLED` or `NESS_VOIP_GROUP_SUBSCRIPTION_SALES_ENABLED` to `1` until an exact self-hosted SFU build, local browser SDK digest, transport configuration and effective post-removal/rejoin control have been independently qualified.

LiveKit's current published release and security/revocation documentation require an additional review before self-hosted production enablement. As of 10 December 2026, the latest tagged server release surfaced by its release page is v1.13.11. An upstream issue reports that its forked DTLS dependency had not yet incorporated the cited DTLS fix at that release; this needs a reviewed patched build rather than a guessed image digest ([release](https://github.com/livekit/livekit/releases), [issue #5303](https://github.com/livekit/livekit/issues/5303)). The current [token lifecycle documentation](https://docs.livekit.io/frontends/reference/tokens-grants/) states that token revocation after participant removal is a LiveKit Cloud capability; a self-hosted deployment must not assume removal invalidates an already issued token. In addition, the latest published server line in the referenced release notes has a dependency-security issue under discussion. NESS SUITE must not falsely attest the server image or set token-revocation-ready to 1. This is an intentional fail-closed production boundary, not a UI-only issue.

## Protected secret loading

`private_env.py` now permits the following values in the app-private secrets file:

- Web Push VAPID private key and subscription storage key;
- Coturn static-auth secret;
- LiveKit/SFU API key and secret;
- native push storage keys;
- database backup encryption key;
- Burn API HMAC/webhook/sandbox peppers.

A blank project `.env` value can be filled by the private file. An explicitly exported process environment variable retains top priority. On Termux, the private file must remain in the app-private `$HOME`, not Android shared storage, and must use private directory/file permissions.

## Preflight and diagnostic commands

Run from the project root:

```bash
# Verify the xPub watch-only account vectors. No wallet derivation changes are made.
python scripts/validate_nch_xpub.py

# Verify that the real .env launch-bootstrap values are loaded and request a live read-only quote.
python scripts/xbts_economic_probe.py \
  --asset NCH \
  --price-usdt 5.00 \
  --buffer-bps 250 \
  --json reports/xbts_economic_probe_m5_3_1_56.json

# After Coturn is installed/configured on the Linux VPS and its secret is in the app-private env file:
python scripts/check_voip_coturn_config.py \
  --env-file .env \
  --turnserver-conf /etc/turnserver.conf

# Static production configuration preflight; does not test live providers or devices.
python scripts/production_preflight.py
python scripts/production_preflight.py --json
```

The preflight distinguishes `BLOCKED`, `DEGRADED`, `PASS` and `SKIPPED`. `READY` is not a synonym for successful physical device, DNS, TLS, SMTP, payment-provider or media qualification; see its `scope` field.

## Full production checklist — external deployment still required

The application code cannot attest external resources that are not present in this build environment. Before changing `NESS_ENV=production`, complete these items on the actual Linux VPS:

| Area | Required production state | Why it matters |
|---|---|---|
| HTTP/TLS | WSGI binds to `127.0.0.1`; public reverse proxy terminates HTTPS; `NESS_PUBLIC_TLS_TERMINATED=1`; exact `PUBLIC_BASE_URL`; trusted proxy list restricted to the proxy | Prevents direct public access to the development WSGI listener and makes secure cookies, origin checks and HSTS meaningful |
| Runtime | Install and pin Flask, Waitress, python-dotenv, aiosmtpd, cryptography, the xPub crypto backend and enabled Web Push dependencies | The app's production process and payment/push subsystems must use the exact runtime stack |
| Mail ingress | Public MX records and TCP/25 delivery, or a documented external forwarding arrangement for the configured fallback port | SMTP bind success alone does not mean the Internet can deliver mail |
| Database/storage | Absolute persistent DB path; private writable directories (`0700`) and database/files (`0600`); app-private persistent Burn/Storage/console state | Prevents loss on redeploy and unintended local disclosure |
| Recovery | Encrypted backup key stored outside the app host, separate backup mount, daily scheduler and verified off-site rclone target/config | Backups must survive loss of the app/database volume; a configured remote string is not proof of a successful restore |
| NCH settlement | Account xPub vectors validate; configure a reachable source-bound Fiber node or real JSON explorer endpoints; verify a real small payment and idempotent replay | The xPub derivation is unchanged, but real settlement still depends on the configured source of chain data |
| XBTS pricing | Apply the launch-policy patch below, run the live probe, and retain the small-item cap. The current quote is gross of XBTS fees | A quote is not a completed sell order or net cash settlement |
| 1:1 IP privacy | Deploy Coturn on a public Linux VPS; configure `turn:`/`turns:` URL, actual public relay IP allowlist, 32-byte secret, firewall/media range, peer-deny and quotas; pass static audit and test real `relay` candidate pairs on two unrelated networks | The PWA must prove it is actually relaying through TURN, not silently falling back to direct peer-to-peer IP exposure |
| Group Calls | Attest a patched SFU image, local version-pinned browser SDK, transport limits, and server-enforced removal/rejoin behavior; pass PWA/device tests | Group audio is a separate SFU release and is not a prerequisite for free 1:1 calls or monthly 1:1 IP privacy |

Do not set `NESS_ENV=production` merely to silence the preflight. Run `python scripts/production_preflight.py --json` after provisioning the host; fix every `BLOCKED` item and decide explicitly which `DEGRADED` optional service is acceptable for the first production rollout. The preflight is static: it cannot prove public DNS, SMTP delivery, live chain responses, relay candidate selection or physical-device call quality.

### Apply the XBTS and 1:1 privacy settings to the real `.env`

Do not overwrite the existing `.env` with `.env.example`, because it can contain deployment-specific values. Add/update the following keys and remove duplicate older declarations so each appears only once:

```dotenv
NESS_XBTS_ORACLE_ENABLED=1
NESS_XBTS_PRICING_ACTIVATION_CONFIRMED=1
NESS_XBTS_EXECUTION_BUFFER_BPS=250
NESS_XBTS_QUOTE_TTL_SECONDS=600
NESS_XBTS_LAUNCH_BOOTSTRAP_ENABLED=1
NESS_XBTS_LAUNCH_MAX_CATALOG_USDT=20
NESS_XBTS_LAUNCH_MAX_MAKER_SHARE_PERCENT=100

NESS_VOIP_PREPAID_REQUIRED=0
NESS_VOIP_IP_MASKING_ENABLED=1
NESS_VOIP_IP_MASKING_SUBSCRIPTION_PRICE_USDT=1.50
NESS_VOIP_IP_MASKING_SUBSCRIPTION_DAYS=30
NESS_VOIP_IP_MASKING_SUBSCRIPTION_SALES_ENABLED=1
NESS_VOIP_IP_MASKING_SUBSCRIPTION_PAYMENT_BINDING_CONFIRMED=1
NESS_VOIP_IP_MASKING_CREDIT_SECONDS_PER_MINUTE=0

NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED=0
NESS_VOIP_GROUP_CALLS_ENABLED=0
NESS_VOIP_GROUP_SUBSCRIPTION_SALES_ENABLED=0
NESS_VOIP_GROUP_SUBSCRIPTION_PAYMENT_BINDING_CONFIRMED=0
NESS_VOIP_SFU_ENABLED=0
```

If `printenv NESS_XBTS_LAUNCH_BOOTSTRAP_ENABLED` returns `0`, the shell has a higher-priority override than `.env`. Remove that stale export before restarting:

```bash
unset NESS_XBTS_LAUNCH_BOOTSTRAP_ENABLED
```

Then rerun the read-only probe. Expected output on a book matching the user's last observed conditions is `launch_bootstrap_enabled=true`, `launch_bootstrap_eligible=true`, `pricing_policy=launch_bootstrap_single_maker`, `market_risk=concentrated`; if the live book changes, no such result is guaranteed.

## Explicitly not claimed as complete

- Coturn has not been installed on the user's VPS from this build environment.
- No DNS, firewall, UDP reachability, NAT or TLS handshake test has been performed against the user's server.
- No real NCH payment has been submitted for the new monthly privacy plan from this build environment.
- No Group Calls SFU is enabled; the self-hosted security and participant-revocation boundary remains open.
- TempMail, Storage, Burn, Wormhole and EmerSSH do not become USDT/XBTS-priced merely by adding the oracle variables. Each product checkout requires migration to the common dynamic settlement path before a suite-wide USDT catalog can be claimed.

## Validation in this release

The actual test run for this source tree completed as follows:

- Python: **850 passed, 12 skipped, 82 subtests passed**, using `python -m pytest -q --ignore=tests/test_burn_download_quota.py`.
- `tests/test_burn_download_quota.py` could not be collected because `werkzeug.test` is unavailable in this environment; it is not counted as passing.
- JavaScript: **49 passed, 0 failed** (`node --test tests/*.mjs tests/*.js`).
- Native module: **118 passed, 0 failed** (`cd native && npm test`).
- Latest targeted privacy/payment tests: **64 passed**.
- Python compilation and JavaScript syntax checks passed.

These results validate automated code paths, not the external production infrastructure or live-device acceptance tests. See the release report for full scope.
