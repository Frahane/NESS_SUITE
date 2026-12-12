# NESS Suite

**PrivateNess Network · NESS Coin-Hours (NCH) · TempMail · Burn · Pay · Storage**

Single-process Python application that serves a modular product suite on a shared payment rail, SQLite database, and design system:

| Product | Role |
|---------|------|
| **NESS TempMail** | Ephemeral inboxes; inbound SMTP; paid capacity by TTL / quota |
| **NESS Burn** | One-time encrypted content drops (journalism, whistleblowing, handoff) |
| **NESS Pay** (Invoice) | Payment links: invoice, coffee, fundraising — NCH to *your* address |
| **NESS Wormhole** | Client-side DPO possession + offline sealed pair (no NCH rail) |
| **NESS Storage** | **Private** encrypted vault on this device — **not** for sharing (use Burn) |
| **EmerSSH (SSH Access)** | Manage SSH **public** keys; optional Emercoin NVS publish for EmerSSH hosts |
| **NESS Voice** | Anonymous, key-addressed P2P voice calls; direct 1:1 calls remain free, optional IP Privacy is a monthly USDT subscription settled in NCH from XBTS |

NESS SUITE UI/UX and NESS Voice call-manager refinements are documented in [the 24 November UI/UX update](docs/UPDATE_2026-11-24_UI_UX_CALL_MANAGER.md). The Home dashboard, shared theme/navigation controls and device settings have been polished; outgoing and incoming Voice sessions use a dedicated call manager.

NESS SUITE is presented through a shared installable application and one origin-wide Service Worker. The existing installed-app identity and `/voip` launch target are preserved; `/suite` is an additional dashboard. NESS Voice is free by default; `NESS_VOIP_PREPAID_REQUIRED=1` is a separate, explicit operator decision and does not bypass the purchase-binding safety gate. Push notifications are opt-in per device and service, generic by design, and only emitted after the corresponding server-side event commits. See [the PWA continuity and notification contract](docs/NESS_SUITE_PWA_CONTINUITY_AND_NOTIFICATIONS.md). **Installed display mode does not by itself prove that Android attributes Web Push to a separate NESS SUITE app.** The website permission remains browser/origin-scoped; some WebAPK installation paths can delegate system permission to the app shell, but the notification sender shown by the operating system is the reliable guide for which setting owns a particular alert. A pure PWA cannot read or change the operating system's app-level notification switch. See [the notification permission ownership guide](docs/NESS_SUITE_M5_3_1_33_NOTIFICATION_PERMISSION_OWNERSHIP_2026-12-04.md). Native Android FCM and ordinary iOS APNs service alerts use separate per-service consent and a shared signed device-registration contract; signed application-callback receipts are documented in [M5.3.1.4C](docs/NESS_SUITE_M5_3_1_4C_NATIVE_DELIVERY_RECEIPTS_2026-11-30.md). These receipts distinguish an app callback from a provider acceptance and do not claim that the operating system displayed an alert. M5.3.1.5 adds privacy-safe operator diagnostics and explicit backup-gated reconciliation; see [the Native Notification Intelligence runbook](docs/NESS_SUITE_M5_3_1_5_NATIVE_NOTIFICATION_INTELLIGENCE_2026-11-30.md).

Call history is independently scrollable and supports identity-scoped removal without deleting the append-only service audit record. Caller cancellation before media connection is recorded as `cancelled`, distinct from ending a connected call. The xPub intake and NCH payment release gate are documented in [the history and xPub audit](docs/NESS_VOICE_HISTORY_AND_XPUB_AUDIT_2026-11-24.md), [the payment-intent integration report](docs/NCH_XPUB_PAYMENT_INTENT_INTEGRATION_2026-11-24.md), and the [Fiber node / xPub operations guide](docs/NESS_SUITE_M5_3_1_13_FIBER_XPUB_OPERATIONS_2026-12-01.md).

Latest release: **M5.3.1.66 — Burn API Project-Dotenv Secret Loading**. See [the release report](NESS_SUITE_M5_3_1_66_RELEASE_REPORT.md), [the Burn API dotenv configuration guide](docs/NESS_BURN_API_SALE_READINESS_M5_3_1_65.md), and [the crossed-relay operations guide](deploy/privacy-relay/README.md).

All customer-facing NESS SUITE catalogue and checkout amounts are denominated and displayed **only in NCH**. Commercial anchors and XBTS market valuation data remain server-side configuration/diagnostics. XBTS provides the dynamic NCH reference; a valid partial bid book can still produce an indicative service amount when its depth cannot cover the whole target, but that does not claim an immediate market purchase is executable. The amount is rounded to a whole NCH payment unit and frozen into the payment intent. No fixed public NCH/USDT exchange rate, ticker fallback or synthetic price floor is used. If no valid positive market reference exists, the system does not invent a quote. See [the XBTS dynamic settlement model](docs/economics/NESS_XBTS_DYNAMIC_MARKET_VALUE_MODEL_2026-12-09.md) and the [NCH economic model reconciliation](docs/economics/NCH_ECONOMIC_MODEL_RECONCILIATION_2026-12-09.md).

NESS Voice keeps secondary guidance, wallet details, minute packages and the contact manager collapsed until requested. The wallet summary keeps server-reported available call time visible, and contact lists become independently scrollable when at least three entries match the active view. Presence uses expiring per-device leases, while the contact book displays coarse availability. Invitation creation and acceptance are idempotent, the database enforces one active call per identity, and call control is bound to the owning device/tab. Recovery reconciles server sessions, records append-only lifecycle events, settles only server-confirmed media time and releases unused reservations atomically; a browser reload does not claim to resume a destroyed WebRTC peer connection. See [the continuity invariants](docs/NESS_VOICE_CONTINUITY_ENGINE.md).

Paid activations settle **on-chain**. There is no simulated payment path in production.

---

## Design principles

1. **Sovereign reception** — inbound SMTP is in-process (`aiosmtpd`). Unregistered recipients are dropped with `250` (no bounce, no enumeration, no backscatter).
2. **Pay for capacity, not identity** — graduated plans; settlement in NCH on PrivateNess / Fiber.
3. **Opaque tokens** — APIs use high-entropy `public_token` values, never sequential IDs.
4. **Cross-product anti-replay** — every accepted `tx_hash` is claimed once in `used_transactions` via `_claim_tx`; reuse across products is rejected.
5. **Payment intents and checkout continuity** — before paying, the client persists a high-entropy checkout key and obtains a short-lived `intent_id`. The server permanently maps the hashed key plus product/owner to one immutable intent and address, so reloads and retries do not allocate a second address. When xPub mode is active, each suite intent receives a unique watch-only BIP44 receiving address; expired intents are verifiable only when their complete original xPub allocation remains provable. There is no silent static-address fallback. `NCH_XPUB_ENABLED=0` is an explicit legacy migration switch only. NESS Pay / Invoice remains merchant-address based and does not use the suite treasury xPub allocator.
6. **Source-bound Fiber settlement** — checkout does not require a static genesis/name/ticker match. The selected node/Explorer is authoritative for each transaction lookup; TXID, canonical inclusion block, chain head, confirmations, destination and configured asset field are verified against that same source. Cross-origin redirects are rejected and proof requests never mix sources. First-party service catalogues and checkout show NCH only; private commercial anchors are converted by XBTS when a new payment intent is created, then frozen with that intent. NESS Pay / Invoice remains a merchant-defined transfer flow rather than a NESS SUITE service-plan catalogue.
7. **Client-side vault** — drafts and Storage payloads are encrypted with **NessVault** (Web Crypto) before leaving the browser when applicable.
8. **Rate limits** — sensitive endpoints use **IP** buckets plus **global** service caps. Device ID is for **ownership**, not rate keys.
9. **NESS Voice** — anonymous key-addressed calling without phone numbers or signup; free by default. Direct 1:1 calls remain free. IP Privacy is a distinct 30-day NCH subscription in the customer UI; its private commercial anchor is evaluated by XBTS server-side. Crossed-relay sales remain hard-locked until two independent relay operators, Coturn peer restrictions, payment binding and real two-device media paths are independently qualified. See [docs/NESS_VOICE.md](docs/NESS_VOICE.md), [docs/NESS_VOICE_IDENTITY_AND_PURCHASE_SAFETY.md](docs/NESS_VOICE_IDENTITY_AND_PURCHASE_SAFETY.md) and [the crossed IP Privacy deployment guide](deploy/privacy-relay/README.md).
10. **Shared NESS SUITE runtime** — one root-scoped Service Worker, one installable shell, device-level Push preferences, and conservative protection against overwriting encrypted local records when vault metadata is missing.

---

## Deploy (VPS)

```bash
# No root (e.g. /home/debian):
bash scripts/deploy-user.sh

# With sudo/root:
sudo bash scripts/deploy-vps.sh
```

See [docs/DEPLOY.md](docs/DEPLOY.md).

Web Push operator provisioning and Termux/VPS key-isolation requirements are documented in [NESS Voice Push Operations](docs/NESS_VOICE_PUSH_OPERATIONS.md). M5.3.1.20 adds an Android app-private sandbox permission policy for Termux without weakening the strict `0600` VAPID-key requirement on VPS/Linux.

## Architecture

```text
  Browser / installed NESS SUITE PWA ──► HTTP (Flask)
                │
                ├── app.py          TempMail + shared helpers (claim, rates, explorers)
                ├── payment_intents.py  atomic intent + per-intent address reservation
                ├── nch_xpub.py    watch-only BIP32/Skycoin address derivation + allocator
                ├── burn.py         Burn routes (register)
                ├── burn_public_api.py paid, versioned developer API + license/usage ledger
                ├── invoice.py      Pay / Invoice routes (register)
                ├── storage.py      Private Storage routes (register)
                ├── wormhole.py     Wormhole access licenses (register)
                ├── ssh.py          EmerSSH / SSH Access routes (register)
                ├── voip.py         NESS Voice routes (register)
                ├── notifications.py shared Push subscriptions + transactional outbox
                └── config.py       dotenv only — no business logic

  SMTP thread ──► aiosmtpd ──► messages + TempMail notification outbox
  Product transactions ──► committed business event + outbox (same DB transaction)
  Push dispatcher ──► Web Push (VAPID) ──► shared root Service Worker
  Cleanup thread ──► purge expired mail / burn / invoice / storage / intents
  SQLite (WAL) ──► single DB_PATH
  Preferred PrivateNess Fiber API ──► NCH_NODE_URL (optional remote/local source)
              │ unavailable / incompatible
              ▼
  Public PrivateNess Explorer API ──► NESS_EXPLORER_URLS (fallback; no local daemon required)
```

### Frontend layout

```text
templates/     index.html | burn.html | invoice.html | storage.html | ssh.html | wormhole*.html | voip.html
static/css/    app.css + suite-nav.css (shared chrome) + product overrides
static/js/     theme.js → suite-nav.js → ness-suite-runtime.js → product.js
static/        manifest.webmanifest + service-worker.js (shared NESS SUITE shell)
```

Theme key is exactly **`ness_theme`** (`light` | `dark`) across all first-party products. The shared `theme.js` controller applies it before paint, owns every product toggle, synchronizes open same-origin tabs through `BroadcastChannel` with the `storage` event as fallback, and revalidates the preference when a page is restored. This synchronization is limited to the same browser profile and origin; it is not cross-device account sync.

---

## Products in brief

### TempMail

- Plans: Discovery (free) → Flash → Session → Day → Week → Month  
- Opaque mailbox token; message list + sandboxed reader; attachments gated by tier  
- **Renew** extends TTL: *time remaining + new plan duration*

### Burn

- Ephemeral **publish** of notes, files, voice (optional passphrase on higher tiers)  
- Limits: size, file count (`0` = unlimited), downloads, audio length  
- Public view/download; optional burn-after-download  
- Separate paid **Developer API Month** entitlement (NCH), with HMAC-protected bearer keys, scopes, shared SQLite token-bucket rate limits, monthly quotas, and license/key revocation  
- API clients encrypt files before upload; v1 manages only drops created by that API license and recipients use the existing Burn share page  
- **Not** a permanent archive — use Storage for private retention, Burn for handoff

The developer API is documented in [NESS Burn Public API](docs/NESS_BURN_PUBLIC_API_M5_3_1_8.md) and the expanded [NESS Burn Developer Platform guide](docs/NESS_BURN_DEVELOPER_PLATFORM_M5_3_1_9.md); its live OpenAPI 3.1 contract is served at `/api/v1/burn/openapi.json`. The platform includes per-key usage attribution, signed outbound webhooks with delivery/replay protections, and an isolated metadata-only sandbox. Webhooks and sandbox are independently **disabled by default** and must be configured with distinct secrets and exact webhook hostname allowlists; they never use the paid API bearer pepper. Sales are **closed by default**. `BURN_API_ENABLED=1` is the explicit sales request, not a bypass: the catalogue and checkout also require independent API/rate-limit peppers (at least 32 random bytes each), a positive private commercial anchor, explicit XBTS pricing activation, valid upload quotas, a configured PrivateNess Account xPub/wallet identifier and HTTPS Explorer origins. Put `BURN_API_KEY_PEPPER` and `BURN_API_RATE_LIMIT_PEPPER` directly in the existing project `.env`; Burn API does not require a second secrets file or `NESS_PRIVATE_ENV_FILE`. Preserve the original API pepper because changing it invalidates existing credentials. A `.env` under Android shared storage may be accessible to other apps with storage permission, so never share or archive the real file. Other high-sensitivity Voice/Web Push/backup secrets remain app-private. The private `BURN_API_MONTH_PRICE_USDT` value is only a server-side catalogue anchor. NESS calculates and displays the current NCH amount, and customers pay NCH directly to a PrivateNess xPub-derived address. The Burn page now lists every outstanding readiness blocker, and `scripts/ness_feature_audit.py` uses the same gate as checkout. Preserve the original API pepper backup because changing it invalidates existing license and API-key digests. Editing `.env.example` does not modify an already-running server. This price is separate from one-off Burn Month drop purchases. See [M5.3.1.9 technical report](docs/NESS_SUITE_M5_3_1_9_BURN_DEVELOPER_PLATFORM_2026-12-01.md) for the original platform delivery and [M5.3.1.10 runtime hardening report](docs/NESS_SUITE_M5_3_1_10_BURN_API_RUNTIME_HARDENING_2026-12-01.md) for shared rate limiting and updated qualification boundaries. See [M5.3.1.11 Developer Platform UX report](docs/NESS_SUITE_M5_3_1_11_BURN_API_DEVELOPER_UX_2026-12-01.md) for the collapsed workspace structure and current UI qualification results. See [M5.3.1.12 transactional assurance report](docs/NESS_SUITE_M5_3_1_12_BURN_API_TRANSACTIONAL_ASSURANCE_2026-12-01.md) for locked payment-snapshot revalidation, atomic entitlement commits and Burn-ledger backup/restore integrity checks.

### Pay (Invoice)

- Purposes: invoice, buy-me-coffee, fundraiser, other  
- Payee address is **the merchant’s** NESS address (not the suite treasury)  
- Manage token for cancel/rotate; unpaid caps per purpose on the server  
- Fiber has **no** payment memo field — do not expect on-chain memos

### Storage

- **Personal vault only** — ciphertext stored for the owning device; no share links  
- Client encrypts with NessVault before upload; server stores opaque blobs  
- Backend: `STORAGE_BACKEND=local` (default, destroy-on-expiry) or experimental `ipfs`  
- Free tier is **capped per device** (objects + cumulative bytes) even when plan `max_objects` is unlimited  
- Global disk hard cap: `STORAGE_HARD_DISK_CAP_MB`  
- **Renew** same rule as mail/burn: remaining + plan TTL  

---

## Plan tables (defaults — override via `.env`)

Amounts and limits are defined in `config.py` and are **environment-overridable**. Defaults below match the code at packaging time.


### Wormhole

- Client-side tools: **EmerDPO possession** and **Offline sealed pair**
- No server-side payload storage; optional **NCH access license** per tool + device
- Prices / TTL via dotenv: `WORMHOLE_DPO_PRICE_NCH`, `WORMHOLE_OFFLINE_PRICE_NCH`, `WORMHOLE_*_TTL_MIN` (0 NCH = free)
- Dedicated API: `GET /api/wormhole/access`, `POST /api/wormhole/intent`, `POST /api/wormhole/verify`
- Cross-product anti-replay via `_claim_tx` + `wormhole_licenses.tx_hash`


### TempMail (`TIERS`)

| Plan | NCH | Lifetime | Capacity (defaults) |
|------|-----|----------|---------------------|
| Discovery | 0 | 5 min | 3 messages |
| Flash | 80 | 30 min | 12 messages |
| Session | 350 | 5 h | 50 messages · attach ≤ 2 MB |
| Day | 900 | 1 day | 150 messages · attach ≤ 10 MB |
| Week | 3200 | 7 days | 750 messages · attach ≤ 25 MB |
| Month | 9000 | 30 days | 3000 messages · attach ≤ 50 MB |

### Burn (`BURN_TIERS`)

| Plan | NCH | Lifetime | Capacity (defaults) |
|------|-----|----------|---------------------|
| Spark | 0 | 15 min | 20 MB · 2 files · 1 download |
| Flash | 100 | 1 h | 100 MB · 5 files · 3 downloads |
| Session | 350 | 6 h | 500 MB · unlimited files · 15 downloads |
| Day | 1000 | 1 day | 2 GB · unlimited · 50 downloads |
| Week | 3500 | 7 days | 10 GB · unlimited · 200 downloads |
| Month | 10000 | 30 days | 50 GB · unlimited · 1000 downloads |

### Storage (`STORAGE_TIERS`)

| Plan | NCH | Lifetime | Capacity (defaults) |
|------|-----|----------|---------------------|
| Spark | 0 | 24 h | 100 MB (free device caps still apply) |
| Flash | 80 | 7 days | 5 GB |
| Short | 450 | 30 days | 20 GB |
| Medium | 1600 | 90 days | 100 GB |
| Long | 4800 | 365 days | 500 GB |

Free Storage additionally enforces per-device limits (`STORAGE_FREE_DEVICE_OBJECTS`, `STORAGE_FREE_DEVICE_MB`) to prevent disk abuse.

---

## Configuration

Copy `.env.example` → `.env`. Production paid-product checkout should use the watch-only BIP44 xPub allocator (`NCH_XPUB_ENABLED=1`) so every payment intent receives its own never-reused address. The Account xPub is public but privacy-sensitive: keep it in the server-side `.env` only, with mode `600`; never embed it in Git, a browser bundle, logs or support tickets. The receiving/change branch xPubs are optional supplemental checks; the Account xPub alone is sufficient when it derives all three wallet reference addresses exactly. NESS Pay invoice payees remain merchant-controlled and are not replaced by the suite treasury xPub.

Important variables:

| Variable | Role |
|----------|------|
| `NCH_XPUB_ENABLED` | Defaults to `1` (fail-closed unique-address allocation); `0` is an explicit legacy opt-out requiring `NCH_PAYMENT_ADDRESS` |
| `NCH_ACCOUNT_XPUB` | Depth-3 account xPub used by server-side BIP32 derivation |
| `NCH_XPUB_WALLET_ID` | Stable logical identifier for the allocator namespace |
| `NCH_PAYMENT_ADDRESS` | Legacy shared-address compatibility mode only (`NCH_XPUB_ENABLED=0`) |
| `NESS_EXPLORER_URLS` | Comma-separated HTTPS Explorer API origins; each must expose `/api/health`, `/api/transaction`, `/api/block` JSON |
| `NCH_NODE_URL` | Optional preferred remote PrivateNess/Skycoin-compatible Fiber API origin; public Explorer fallback remains enabled |
| `NCH_PAYMENT_CHAIN_IDENTITY_MODE` | `source-bound` by default; do not require a static genesis/name/ticker match for Fiber checkout |
| `NCH_CHAIN_GENESIS_HASH` | Legacy compatibility field; ignored by the enforced source-bound payment policy |
| `NCH_XPUB_ENABLED` | Set `1` only after the Account xPub validator reports PASS. If set to `0`, `NCH_PAYMENT_ADDRESS` is mandatory; without either receiving mode no payment intent can be created. |
| `NCH_XPUB_VECTOR_0..2` | Optional first three receive-address references for a different treasury wallet; blank uses original project references |

**Fiber source policy:** `source-bound` is enforced at runtime. Checkout does not query or pin genesis/name/ticker before issuing an intent. During settlement, the transaction, block inclusion, head and confirmation proof are fetched from one selected Fiber endpoint without switching sources mid-verification. Legacy `strict-genesis` dotenv overrides are ignored. The current commercial catalog remains denominated in coin-hours; base-coin (`coins`) checkout requires an explicit asset code and fixed-point price configuration and is never inferred from a ticker.
| `MAIL_DOMAIN` | Domain shown on generated addresses |
| `SMTP_PORT` / `SMTP_FALLBACK_PORT` | 25 then fallbacks (e.g. 2525 on non-root) |
| `DB_PATH` | SQLite file |
| `MAX_CONTENT_LENGTH_MB` | Flask body limit for a single request (default 2048 MB; not the same as tier quota) |
| `STORAGE_BACKEND` | `local` (recommended) or `ipfs` |
| `STORAGE_HARD_DISK_CAP_MB` | Global Storage disk ceiling |
| `STORAGE_PRICE_*` / `BURN_PRICE_*` / `STORAGE_MAX_MB_*` / TTLs | Plan economics |

See `.env.example` for the full list of plan price and capacity keys.

---

## Payment verification flow

1. Client selects a paid plan → `POST /api/payment/intent` with `product` + `plan`  
2. Server stores a pending **intent** (`intent_id`, catalog `amount_nch`, expiry)  
3. User sends **at least** that amount of NCH to the pay address  
4. Client submits `tx_hash` + session `intent_id` to the product verify/pay endpoint  
5. Server checks the live intent and its expiry → explorers / canonical block → `_tx_already_used` → **`_claim_tx`** → business insert  

Overpayment is accepted (`>=` required amount). Payment claims require an intent ID and verified block evidence; the suite-wide TXID ledger is permanent. Expired intents are retained operationally for 90 days and mirrored into the permanent `payment_intent_ledger` before pruning; `scripts/inspect_payment_intent_snapshot.py` can inspect restored historical SQLite snapshots read-only for manual payment reconciliation. Legacy allocator-only records are marked incomplete; their original product/plan/amount are never guessed. Complete expired xPub intents can be retried against their original immutable address only when the permanent ledger proves the full allocation and commercial binding; static, legacy or incomplete records still fail closed and require explicit recovery review. SQLite uses WAL with `synchronous=FULL` for committed payment/entitlement durability. Explorer failures distinguish **offline** (no network) vs **explorer_down** when possible.

Detailed notes: [`docs/PAYMENTS.md`](docs/PAYMENTS.md).

---

## Security (implemented)

- Opaque tokens; no sequential IDOR on mail/burn/storage/invoice  
- `_claim_tx` + `used_transactions` cross-product  
- Payment **intent_id** anti front-running  
- Six-confirmation default; canonical inclusion re-check and positive chain evidence required for every claim
- Fail-closed intent expiry validation across paid products
- SQLite WAL + `synchronous=FULL` for settlement durability
- IP + global rate limits; unlock lockout (Burn)  
- CSP / nosniff / frame deny / referrer policy on responses  
- HTML sanitization for Burn notes (tags, `on*`, `javascript:`, `data:text/html`)  
- Passwords never in URL query strings (Burn: view_token after unlock)  
- Device ID header for ownership; anon fails closed on create/list where required  
- Storage free-tier and disk caps; cleanup of expired objects and stale intents  

---

## Run (development)

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
# Only when NCH_XPUB_ENABLED=1 (default):
python -m pip install -r requirements-xpub.txt
# Only when browser Web Push/VAPID is configured:
# python -m pip install -r requirements-webpush.txt
cp .env.example .env        # paid checkout fails closed until a valid Account xPub is configured
python app.py
```

UI: `http://127.0.0.1:5000/` · Burn `/burn` · Pay `/invoice` · Storage `/storage`

SMTP on non-root hosts typically binds **2525** (see startup logs). Internet MX still expects port **25** on a real VPS with DNS MX records.

### Local mail inject (paid/active address only)

```python
import smtplib
from email.mime.text import MIMEText

RECIPIENT = "your-active-address@yourdomain.com"
msg = MIMEText("Body")
msg["Subject"] = "Local test"
msg["From"] = "tester@example.org"
msg["To"] = RECIPIENT

with smtplib.SMTP("127.0.0.1", 2525, timeout=10) as s:
    s.sendmail(msg["From"], [RECIPIENT], msg.as_string())
```

---

## Dependencies

```text
flask>=3.0.0
aiosmtpd>=1.4.0
python-dotenv>=1.0.0
```

No frontend framework. Optional: xPub cryptography and browser Web Push are installed separately only when enabled; explorer connectivity uses outbound HTTPS.

---

## Production checklist

- [ ] `NCH_XPUB_ENABLED=1` and successful `scripts/validate_nch_xpub.py` run against the Account xPub and all three wallet receive-address vectors  
- [ ] `NCH_PAYMENT_ADDRESS` is required only when deliberately operating the legacy shared-address mode  
- [ ] `MAIL_DOMAIN` + DNS **MX** / A for SMTP on port 25 (or 25→app reverse forward)  
- [ ] `FLASK_DEBUG` unset or false  
- [ ] Reverse proxy body size aligned with `MAX_CONTENT_LENGTH_MB`  
- [ ] Disk monitoring if Storage is enabled (`STORAGE_HARD_DISK_CAP_MB`)  
- [ ] Prefer `STORAGE_BACKEND=local` unless IPFS unpin/GC is operated deliberately  
- [ ] Backup policy for `DB_PATH` (tokens, invoices, audit)  

---

## Repository layout

```text
app.py              Orchestration, TempMail, shared payment/rate/explorer helpers
burn.py             Burn product
invoice.py          Pay / Invoice product
storage.py          Private Storage product
config.py           dotenv-backed settings and tier tables
templates/          HTML shells
static/css|js/      Design system + product scripts
docs/PAYMENTS.md    Payment integration notes
.env.example        Environment template
requirements.txt
```

---

## What this is not

- Not a full Skycoin node or wallet — verification is via public explorers  
- Not a shared cloud drive — **Storage is private to the device vault**; sharing is **Burn**  
- Not KYC’d virtual numbers or identity services  

NESS Suite is built to stay small, auditable, and honest about cryptography and chain settlement.

**Powered by PrivateNess Network**


---

## EmerSSH (SSH Access)

**UI path:** `/ssh-access`  
**Menu label:** EmerSSH (SSH Access)  
**Module:** `ssh.py` · **UI:** `templates/ssh.html`, `static/js/ssh.js`, `static/css/ssh.css`

### What it is

A suite page to **register SSH public keys**, activate them for authorization, and revoke them.  
Private keys are generated **in the browser** (Web Crypto) or supplied by the user; they are **never uploaded** to NESS Suite.

When Emercoin JSON-RPC is configured on the **server**, activation publishes the public key into **Emercoin NVS** under a name of the form:

```text
ssh:ness:<username>:<token>
```

SSH hosts that run **EmerSSH** (`emcssh` as `AuthorizedKeysCommand`) can authorize logins from those NVS records. Configuring the coin daemon and `emcssh` is an **operator** task (dotenv + server packages), not an end-user chore in the UI.

### Commercial model

- **Spark (free):** capped keys (`SSH_MAX_KEYS_FREE`, default 1) — no NCH.
- **Flash / Day / Week / Month:** NCH to suite treasury via **payment intent** + on-chain verify + `_claim_tx` (product `ssh`), same anti-replay rail as mail/burn/storage/wormhole.
- Paid license raises how many **public keys you may register** (`max_keys`) until `expires_at`; renew stacks remaining time.
- Browser **Generate** is unlimited; only **Add public key** (server register) consumes a slot.
- Exceeding the free cap without a license returns **402** with `need_upgrade`.

### User flow (no ops jargon)

1. Open **EmerSSH (SSH Access)**.
2. **Generate keypair** (Ed25519, ECDSA P-256/P-384, RSA 2048/4096) *or* paste / upload a `.pub` file.
3. Download and safeguard the **private** key (shown once).
4. **Register** the public key (status `pending`), then **Activate**.
5. Optionally set **Server host** (domain or IP) and **Use in command** to copy `ssh user@host`.
6. **Revoke** when access must end.

Device identity (`X-Device-Id` / NessVault) owns the key rows. Anonymous browsers cannot create keys.

### Operator configuration (`.env`)

| Variable | Required | Description |
|----------|----------|-------------|
| `EMERCOIN_RPC_URL` | For on-chain activate | JSON-RPC endpoint, e.g. `http://127.0.0.1:6662` |
| `EMERCOIN_RPC_USER` | With URL | RPC username |
| `EMERCOIN_RPC_PASS` | With URL | RPC password |
| `EMERCOIN_NVS_DAYS` | No (default `365`) | NVS lease days for `name_new` / `name_update` |
| `SSH_MAX_KEYS_PER_DEVICE` | No (default `20`) | Cap of non-revoked keys per device owner |
| `SSH_ALLOW_LOCAL_ACTIVATE` | No (default off) | `1` / `true` — lab only: mark keys `active` **without** NVS publish |
| `SSH_MAX_KEYS_FREE` / `SSH_PRICE_*_NCH` / `SSH_MAX_KEYS_*` / `SSH_TTL_*_MIN` | No | Commercial tiers (Spark free → Flash/Day/Week/Month) |

RPC credentials are read from the process environment on **each** RPC call (supports updating env without editing code). Prefer reloading the app process after changing secrets.

**Without** `EMERCOIN_RPC_URL`:

- Users can still **save** public keys (`pending`).
- **Activate** returns a temporary failure (user-facing, no `.env` leakage), unless `SSH_ALLOW_LOCAL_ACTIVATE=1`.

### API (summary)

| Method | Path | Notes |
|--------|------|--------|
| `GET` | `/ssh-access` | Page |
| `GET` | `/api/ssh/status` | `{ rpc_configured, max_keys, … }` |
| `GET` | `/api/ssh/keys` | List current device keys |
| `POST` | `/api/ssh/keys` | Body JSON `{ username, public_key }` |
| `POST` | `/api/ssh/keys/<id>/activate` | NVS publish or gated local |
| `DELETE` | `/api/ssh/keys/<id>` | Revoke (best-effort `name_delete`) |

Rate limits: per-IP via `_rate_key` + `_rate_global` on list/add/activate/revoke.

### SSH server (operator only)

On hosts that should honor NVS-backed keys:

```text
AuthorizedKeysCommand /usr/local/bin/emcssh
AuthorizedKeysCommandUser root
```

Install and configure **emcssh** according to EmerSSH / Emercoin documentation. Leave classic `authorized_keys` management empty if NVS is the sole source of truth.

### Security properties

- Public keys only in SQLite (`ssh_keys`); fingerprints SHA256 (OpenSSH-style).
- Username: `^[a-z][a-z0-9_-]{0,31}$`.
- Public key max length 8 KiB; format `ssh-ed25519` / `ssh-rsa` / `ecdsa-sha2-nistp*`.
- Ownership: `creator_key` from device id; `anon` cannot mutate.
- Revoke is idempotent; NVS delete failures still mark local `revoked`.
- Generated private material is wiped from the DOM after register/close.
- **Ed25519** private keys are emitted in native **OpenSSH** format (`-----BEGIN OPENSSH PRIVATE KEY-----`, filename `id_ed25519`) for direct `ssh -i id_ed25519`.
- **ECDSA / RSA** private keys are PKCS#8 PEM. If a client rejects them, convert:
  `ssh-keygen -p -N "" -m PEM -f key.pem` (or import via your agent).
- `SSH_ALLOW_LOCAL_ACTIVATE=1` is **lab-only** (marks `active` without NVS); default is off.
- Paid **license expiry** only removes the higher key **quota**; existing registered keys stay until revoked. `cleanup_ssh_expired` marks licenses `expired`.
- On **Activate**, NVS `days` is capped to the **remaining paid license** window when shorter than `EMERCOIN_NVS_DAYS`.
- Connect helper accepts `host:port` and emits `ssh -p PORT user@host` (OpenSSH syntax).

### Database

Table `ssh_keys` (created on register):  
`id`, `creator_key`, `username`, `public_key`, `fingerprint`, `key_type`, `status` (`pending`|`active`|`revoked`), `nvs_name`, `created_at`, `activated_at`, `revoked_at`.

### Typography (suite)

- **Inter** — UI chrome and body (clean, modern, high legibility on mobile).
- **JetBrains Mono** — fingerprints, keys, commands, SSH snippets.
- **Newsreader** — reserved for long-form reading surfaces (e.g. Burn notes), not the EmerSSH control panel.



## Native Suite notification operations

The ordinary Android FCM and iOS APNs service-notification control plane has a read-only operator diagnostic and a conservative reconciliation command. From the repository root, run `python scripts/native_suite_ops.py diagnose` for a privacy-safe health report or `python scripts/native_suite_ops.py reconcile` for a no-write repair plan. Applying a repair requires `reconcile --apply --backup /secure/new-backup.sqlite3`; the tool takes `BEGIN IMMEDIATE`, creates and verifies an exclusive mode-0600 SQLite backup under that lock, then applies repairs in the same transaction. It never sends provider requests, invents consent or reactivates a registration. `python scripts/native_suite_repo_audit.py --root .` audits the current Git index and representative `.gitignore` rules; it does not scan Git history. The operational boundary and finding codes are documented in [M5.3.1.5](docs/NESS_SUITE_M5_3_1_5_NATIVE_NOTIFICATION_INTELLIGENCE_2026-11-30.md).

## NESS SUITE shared Push notifications

NESS SUITE uses one root-scoped Service Worker for NESS Voice incoming-call wake-ups and generic business-event notifications from TempMail, Burn, NESS Pay, and SSH Access. The installed app retains its `/voip` launch target and exposes `/suite` as an additional dashboard; each product page loads the same runtime and notification settings. Push is opt-in independently for each device and service. No notification permission is requested on page load, and no separate notification SaaS is required.

Business notifications are emitted only after the corresponding server-side operation reaches its committed state. Push payloads contain an opaque event identifier, an allow-listed service/event classification and expiry, not message subjects, payment amounts, invoice details, private keys, or document names. Push is best-effort delivery, never durable inbox storage and never proof that a user saw an event. The Service Worker independently allow-lists each event and derives its copy and destination locally; the destination page must fetch authoritative state.

### Operator configuration

Install the optional browser delivery dependency and run `python scripts/setup_webpush.py --interactive` as the operator. The wizard keeps the project and its `.env` in place, stores only the Web Push private PEM and subscription-encryption key in a separate app-private secrets file pointed to by `NESS_PRIVATE_ENV_FILE`, and leaves public VAPID configuration in the project `.env`. This works when the project is under Android shared storage as well as on VPS/Linux; only the private secrets path differs. It validates the keypair and refuses silent rotation. Back up the protected secrets file, VAPID PEM and notification database together; serve the application over HTTPS (localhost is suitable for local development, but not remote-device testing). See [M5.3.1.21 external project/private secrets](docs/NESS_SUITE_M5_3_1_21_EXTERNAL_PROJECT_PRIVATE_SECRETS.md).

The dispatcher only sends to HTTPS endpoints on recognized browser Push service host suffixes. This hostname policy is not a substitute for network egress controls: production hosts MUST block loopback, private, link-local, metadata-service and other internal destinations at the firewall, and restrict outbound HTTPS to the browser Push services actually required. Do not expose an open proxy.

See [docs/NESS_SUITE_PWA_CONTINUITY_AND_NOTIFICATIONS.md](docs/NESS_SUITE_PWA_CONTINUITY_AND_NOTIFICATIONS.md) for the event contract, storage guarantees and limits, free-calling switch, deployment checks, and xPub release gate.

Push registration is opt-in and occurs only after an explicit user action. Disabling NESS SUITE business-event alerts revokes that server-side service association while preserving the browser Push subscription, because the same transport may still be used independently for NESS Voice incoming-call alerts. Expired or canceled invitations are rechecked before dispatch; notifications expire quickly and never carry caller names, wallet identifiers, balances, SDP, ICE candidates or media.

Delivery cannot be guaranteed when the OS force-stops the browser, the user revokes permission, the push service delays delivery, network connectivity is absent, or vendor policy suppresses background work. The foreground call flow remains available without Push.


## NESS SUITE Platform Bridge — 2026-11-26

NESS SUITE now has a versioned browser/native capability boundary in `static/js/ness-platform-bridge.js`. It detects real browser APIs, treats OS identification as a hint, rejects incomplete native-host handshakes, and preserves the current PWA path when no native adapter is present. The Voice settings panel reports the runtime actually detected. Boot never prompts for permissions or starts a native alert.

The native host contract is recorded in [platform/bridge/CONTRACT_V1.md](platform/bridge/CONTRACT_V1.md), with the current implementation boundary in [docs/NESS_SUITE_PLATFORM_BRIDGE_IMPLEMENTATION_2026-11-26.md](docs/NESS_SUITE_PLATFORM_BRIDGE_IMPLEMENTATION_2026-11-26.md). This checkpoint does **not** include an Android/iOS native build, native push registration, keystore pairing or native ringtone service. A future native target must be an integrated NESS SUITE distribution—not a separately required NESS Voice companion—and must pass its pairing, push, receipt and physical-device release gates before native alert support is advertised.

## UI and call-control audit refinements — 2026-11-24

The Home page now has a single Home mark and a top-right theme action; the shared navigation uses centered SVG icon tiles and a working drawer appearance control. Device settings and installation actions have persistent shared styling. Notification controls reflect the actual server registration state and expose only the applicable enable/disable action, with an update action only when preferences have changed. Disabling NESS SUITE service-event alerts does not destroy the shared browser Push subscription used independently by NESS Voice.

The live-call panel exposes microphone mute, remote-audio mute and playback-volume controls only after call acceptance and successful local media preparation. Browser APIs do not provide a portable Android speakerphone-route selector; the playback slider controls the remote audio element's volume. The P-256 identity implementation remains classical and is not post-quantum; the internal caveat paragraph was removed from the rendered Voice page, not replaced with a PQ implementation. Technical details and validation limits are recorded in [docs/UPDATE_2026-11-24_UI_AUDIT_REFINEMENTS.md](docs/UPDATE_2026-11-24_UI_AUDIT_REFINEMENTS.md).


## Shared UI runtime assets

- `static/css/ness-suite-runtime.css`: CSP-safe Device Control Center and shared runtime UI.
- `static/css/suite-home.css`: Home page layout and theme controls.
- Runtime-generated `<style>` blocks are prohibited; keep styling in same-origin external CSS.

### NCH xPub engine foundation (2026-11-24)

The watch-only BIP32/Skycoin address derivation and SQLite allocator are connected to payment-intent creation and intent-bound verification for TempMail, Burn, Storage, SSH, Wormhole and NESS Voice. `NCH_XPUB_ENABLED=1` is fail-closed by default. The Account xPub is kept only in protected `.env` memory at runtime; the database stores a SHA-256 fingerprint and immutable address allocations, never the xPub itself. The BIP32 public-child engine uses Python standard-library secp256k1 operations; the derivation is checked against the published BIP32 vector suite. Actual wallet `/0/0..2` references and live PrivateNess settlement must still pass on the operator's own environment before activating paid xPub allocations. See `docs/NCH_XPUB_PAYMENT_INTENT_INTEGRATION_2026-11-24.md`.


## NESS Suite Console (merged from Jeff build)

- Open `http://127.0.0.1:5000/console` for the OSI-layer dashboard.
- Local probes are read-only and private by default (`CONSOLE_PUBLIC_PROBES=0`).
- Controls are **disabled by default**, including for existing installations that have no setting (`CONSOLE_CONTROL=0` is the safe default). Explicitly set `CONSOLE_CONTROL=1` only after a separate security review. The current integration intentionally does not enable control operations.
- The entropy analyzer and console assets are included from Jeff’s archive.

### Android drawer border correction (2026-11-25)

The shared drawer now removes decorative borders from repeated links, drawer controls and badges while preserving rounded corners, focus outlines, icon-tile borders and the outer drawer frame. Background tints replace the removed hairlines. See `docs/ANDROID_DRAWER_BORDER_DIAGNOSIS_2026-11-25.md` for the diagnostic evidence, scope and limitations. The temporary diagnostic helper is archived under `docs/diagnostics/` and is not loaded by the application.


### xPub on Android / Termux

NESS watch-only BIP32 derivation uses the built-in Python implementation. It does not require `bip_utils`, `coincurve` or `ecdsa`; no pip installation is needed for xPub:

```bash
python scripts/configure_xpub_backend.py --check-only
python scripts/validate_nch_xpub.py
```

### NESS Suite and NESS Voice browser Web Push

**Termux / Android ARM64** (one command installs the optional transport and opens the operator provisioning wizard):

```bash
bash scripts/install_webpush_termux.sh
```

**VPS / Linux** (same application code; install the general Web Push extra and provision the same environment contract):

```bash
sudo /opt/ness-suite/.venv/bin/python -m pip install -r /opt/ness-suite/requirements-webpush.txt
sudo install -d -o ness -g ness -m 700 /opt/ness-suite/data/secrets/webpush
sudo -u ness -H /opt/ness-suite/.venv/bin/python /opt/ness-suite/scripts/setup_webpush.py \
  --dotenv /opt/ness-suite/.env \
  --subject mailto:ops@your-domain.example \
  --private-key-dir /opt/ness-suite/data/secrets/webpush
sudo -u ness -H /opt/ness-suite/.venv/bin/python /opt/ness-suite/scripts/check_webpush_runtime.py
sudo systemctl restart ness-suite
```

The setup wizard creates or migrates the VAPID P-256 pair and 32-byte subscription-encryption key, enables the shared transport with `NESS_VOIP_WEB_PUSH_ENABLED=1`, and refuses silent key rotation. The project and its `.env` may stay in `/storage/emulated/0/NESS_SUITE`: only `NESS_VOIP_VAPID_PRIVATE_KEY` and `NESS_VOIP_PUSH_STORAGE_KEY` are placed in a separate protected file referenced by `NESS_PRIVATE_ENV_FILE`. On VPS, point that same setting to the service-owned `/opt/ness-suite/data/secrets/webpush` directory, outside `/root` and `/home` because systemd uses `ProtectHome=true`. The wizard validates and reuses existing material rather than silently rotating it. Restart the application after setup. Once the server reports ready, Device Settings allows per-service selection; NESS Voice call alerts are opted into separately in the Voice interface. Both transports reuse the same VAPID credentials but retain independent subscriptions and consent.

For a database migration, preserve the project `.env`, the file referenced by `NESS_PRIVATE_ENV_FILE`, its VAPID private PEM and the database as one protected set. Generating new VAPID or storage keys requires browser resubscription. Web Push is a wake-up alert; it does not carry WebRTC audio or replace STUN/TURN media connectivity.

### NESS Voice background call alert and cancel recovery (M5.3.1.26)

An unanswered call now produces one initial Web Push plus up to four reminder pushes, six seconds apart by default. The SQLite outbox persists the sequence, retries a transient provider failure without consuming a reminder slot, and stops when the authoritative call state leaves `ringing` or the invitation expires. This code path is shared by Termux and VPS.

The Service Worker deduplicates stale/duplicate alert sequences, closes the previous notification card for that event, and creates a fresh notification identity for each reminder. This avoids relying solely on an in-place same-tag replacement, which some browser/Android combinations may coalesce. `NESS_VOIP_PUSH_REMINDER_INTERVAL_SECONDS` accepts 6..15 seconds (default `6`); `NESS_VOIP_PUSH_REMINDER_MAX` accepts 0..4 reminders (default `4`).

The outgoing caller can cancel its own `ringing` or `accepted` invitation from another authenticated tab/device. The request has a bounded client timeout, authoritative-state reconciliation and one safe retry. The cancel control is reset on every call teardown path; this prevents a late status poll from leaving a shared button disabled. Connected media termination and signaling remain bound to the owning device/tab.

**Platform limit:** Web Push can request a new audible system notification for every reminder, but the Web Notifications API does not expose a portable custom sound file or a continuous background audio session. Audible output still depends on the browser's notification channel, Android/iOS settings, volume, DND and OS notification cooldown policies. Android 15 and later may reduce the alert intensity of rapid successive notifications. A fully suspended Service Worker cannot synthesize a guaranteed repeating `beep-beep`. See [M5.3.1.26 Web Push alert and cancel recovery](docs/NESS_SUITE_M5_3_1_26_WEBPUSH_ALERT_RETRY_CALL_CANCEL_RECOVERY_2026-12-02.md).

### NESS Voice PWA call readiness and background handoff (M5.3.1.27)

The incoming inbox now returns the recipient-scoped opaque Push event ID with each pending call. If a call was already discovered by foreground polling when the user locks the screen, the page explicitly transfers that invitation to the Service Worker for a system-notification handoff before Android freezes the page. Server Push remains the path for calls arriving after the page is hidden. Both paths share event/sequence validation and notification deduplication.

The Service Worker now records bounded, non-authoritative receipts for Push received, notification posted/failed, duplicate suppression and page handoff. These receipts distinguish provider acceptance from browser worker execution. A `notification_posted` receipt is not proof of screen presentation, audible output, vibration or user awareness. `python scripts/diagnose_webpush.py` reports aggregate receipt counts for the previous 24 hours without exposing event IDs, endpoints, tokens or identities.


No silent-audio keepalive is shipped. A silent loop is not a supported guarantee of background JavaScript execution, a partial wake lock, Push receipt or boot persistence, and can waste battery or interfere with audio focus. The PWA continues to rely on Web Push in the background; custom continuous ringtone playback while suspended in Doze remains outside the Web platform contract. See [M5.3.1.27 PWA call readiness and Push handoff](docs/NESS_SUITE_M5_3_1_27_PWA_CALL_READINESS_AND_PUSH_HANDOFF_2026-12-03.md).


### M5.3.1.27 — PWA call readiness and foreground-to-system alert handoff

This release closes a silent foreground edge case: when an incoming invitation is found by page polling but the Web Audio ringtone cannot start or is later suspended, the page now asks its Service Worker to post the system notification fallback. A known incoming invitation is also handed to the Service Worker on `visibilitychange`, `pagehide`, and Chromium `freeze`. Push and page-handoff alerts share event/sequence deduplication. Minimal client receipts separate provider acceptance, Service Worker receipt, and `showNotification()` success; those receipts do not prove that Android displayed or sounded the alert.

The Screen Wake Lock option introduced in M5.3.1.27 has been removed in M5.3.1.29 at the product owner's direction. NESS Voice does not ask users to keep the display awake. Background call alerting remains Web Push-based, and the interface exposes only settings that are available in the current runtime. The earlier M5.3.1.27 document is retained as historical release evidence, not as current product behavior.


### NESS Voice three-second background ring alerts (M5.3.1.28)

The PWA background alert sequence now posts one initial Web Push and up to fourteen new reminders at three-second intervals, bounded by the existing 45-second ringing lease. Each alert closes the previous notification card for that call, uses a distinct event/sequence tag, requests `silent: false`, and requests the same vibration pattern `[300, 110, 300, 110, 480]`. The notification drawer therefore keeps one current call card instead of accumulating a stack of stale reminders.

The durable SQLite dispatcher polls at most one second apart, claims reminders transactionally, fans out to registered devices concurrently, retries transient provider failures without consuming a sequence, and stops when the authoritative call leaves `ringing` or the invitation expires. Termux and VPS share the same path. Environment defaults are `NESS_VOIP_PUSH_POLL_INTERVAL_SECONDS=1`, `NESS_VOIP_PUSH_REMINDER_INTERVAL_SECONDS=3`, and `NESS_VOIP_PUSH_REMINDER_MAX=14`; update existing `.env` values left by M5.3.1.26 if they explicitly contain `2.5`, `6`, or `4`.

The migration widens the diagnostic receipt sequence constraint from `0..4` to `0..14` while preserving existing rows. The Service Worker fallback no longer drops the vibration option when optional notification decoration fails.

**Platform boundary:** every Web Push asks the browser/OS to make a notification and vibrate, but neither the sender nor Service Worker can confirm physical vibration or speaker output. Android 15+ notification cooldown can reduce the sound/vibration intensity of rapid repetitive notifications; a PWA cannot mark its notification as the native critical-call category or override channel settings, mute, DND, or OEM policy. Push provider delivery can also be delayed, so three seconds is the server-side schedule, not a guaranteed device-arrival interval. The PWA path requires no Firebase, APNs, native APK, screen-on mode, or silent-audio keepalive.

See [M5.3.1.28 Three-second Web Push ring alerts](docs/NESS_SUITE_M5_3_1_28_THREE_SECOND_WEBPUSH_RING_ALERTS_2026-12-03.md).

### NESS Voice UI bootstrap repair (M5.3.1.29)

M5.3.1.29 fixes a startup-blocking JavaScript scope error that prevented the PWA push controls from initializing, moves Android-only notification-settings handling into its native-only scope, and removes the rejected Screen Wake Lock feature completely. See [M5.3.1.29 UI bootstrap repair and no-screen-lock policy](docs/NESS_SUITE_M5_3_1_29_UI_BOOTSTRAP_AND_NO_SCREEN_WAKE_LOCK_2026-12-03.md).

### NESS SUITE device settings, durable alert status and call-ring state (M5.3.1.32)

M5.3.1.32 refines the shared Device Settings panel and NESS Voice alert lifecycle. The settings panel keeps its title and close control visible while only the content area scrolls, including on short mobile viewports. The storage-retention action now communicates its actual purpose without implying encryption or backup: it asks the device not to automatically remove saved NESS SUITE information when storage space is low, shows an in-progress state, and reports whether the preference was accepted. User-facing messages no longer expose internal provider names or delivery plumbing.

NESS Voice restores the most recent background-alert test from the authenticated server record scoped to the current identity and exact device subscription after reload. Unresolved results may be checked again on focus without sending a duplicate alert. Incoming call UI reports **ALERT RINGING** only after the device notification service confirms that it accepted presentation or the foreground audio pipeline confirms that playback started; this is not proof that the person physically heard the alert or felt vibration.

The shared runtime asset is cache-busted to `v=20`. No new native build, Firebase/APNs setup, Screen Wake Lock, silent-audio keepalive, or change to the three-second call reminder policy is introduced. Termux and VPS continue to use the same server-side state and delivery path.

Validation in the development environment: 599 Python tests passed, 10 skipped, 79 subtests passed; 42 Node.js tests passed; JavaScript syntax checks and Python bytecode compilation passed. `tests/test_burn_download_quota.py` was excluded from collection because `werkzeug.test` is unavailable in this environment. Physical sound/vibration and live provider delivery still require device verification.

### NESS Voice device-adaptive notification settings and installed-PWA UX (M5.3.1.30)

M5.3.1.30 replaces static Android-only PWA notification instructions with an OS/browser-adaptive guide for Android, iOS/iPadOS, macOS, Windows, ChromeOS and Linux. The guide recommends enabling sound, vibration, banners and lock-screen presentation where offered, and selecting a distinctive longer notification tone when the operating system exposes that choice. The neutral test action asks the active Service Worker to post a test alert; its success does not claim physical speaker or haptic output.

In standalone/installed mode, NESS Voice hides installation and browser-recovery copy and explicitly tells the user to continue in the installed app. On Android Chrome, it explains that the "Tap to copy URL for this app" notification is a Chrome-generated utility notice, not a NESS call alert; opening the browser is an optional action. Where Android exposes the utility channel, the user may disable only that Chrome category while keeping NESS/site call notifications enabled. The PWA cannot programmatically suppress another app's system notification or open OS settings on every platform.

No Screen Wake Lock, keep-screen-on mode, silent-audio keepalive, VAPID rotation, native compilation or server-side Web Push change is introduced. See [M5.3.1.30 device-adaptive notification guidance](docs/NESS_SUITE_M5_3_1_30_DEVICE_NOTIFICATION_GUIDANCE_2026-12-03.md).

### NESS Voice background/foreground alert coordination (M5.3.1.34)

M5.3.1.34 links recipient-side alert evidence to the caller's live call status and prevents background Web Push reminders from competing with an active NESS Voice incoming-call screen. A short, device- and tab-bound foreground lease is renewed by the visible Voice page; the SQLite dispatcher defers initial Push and reminder attempts while that lease is live, without consuming reminder slots. The Service Worker also asks a visible matching `/voip` page to take presentation ownership before posting an OS notification. It suppresses the Push only after the page confirms the exact invitation and the server accepts the lease; otherwise the OS notification remains the fail-safe. When the page is hidden or frozen, the page hands off to Web Push and releases the lease; an expired lease restores background delivery if explicit release cannot run.

The caller's status now distinguishes `DEVICE ALERTED`, `RECIPIENT IN NESS VOICE`, and `RINGING · NESS VOICE` using separate notification, foreground-presence and Web Audio receipts. A notification-post receipt does not prove that the sound was audible or that a person heard it. The latest receipt's timestamp and sequence are read from the same row to avoid inconsistent diagnostics when reminders arrive out of order. The schema migration preserves existing subscriptions, call records and push receipts. Termux and VPS use the same implementation. See [M5.3.1.34 background/foreground alert coordination](docs/NESS_SUITE_M5_3_1_34_VOIP_BACKGROUND_FOREGROUND_HANDOFF_2026-12-05.md).

M5.3.1.34 also serializes Service Worker notification posts and foreground-close operations so a close request cannot run ahead of an in-flight `showNotification()` and leave a late competing alert visible. A short-lived Service Worker foreground-owner marker mirrors the nine-second server lease, is renewed by the page heartbeat and expires automatically after a frozen/terminated page. An explicit handoff releases the marker before showing the system alert. The marker is bounded to the lease window and cannot silently suppress the remainder of the call.

### NCH payment verification and QR recovery (M5.3.1.35)

M5.3.1.35 corrects the Fiber transaction-status request shape: the verifier now requests standard transaction and block payloads, avoiding unnecessary verbose responses whose documented status metadata omits `status.unknown`. The parser accepts either documented response form only when the state flags are unambiguous, and retains strict canonical block inclusion, same-source pinning, computed confirmation depth, destination/amount validation and permanent transaction replay protection. Customer-facing 5xx responses no longer expose raw explorer metadata; they return a retry reference and explicitly tell the user to keep the same transaction hash rather than sending again. The payment intent remains pending until successful settlement.

The payment QR is rendered locally as validated inline SVG with a local Canvas fallback. No remote QR provider is used. The Show/Hide action is directly bound, stale-render races remain guarded, and application asset cache keys are advanced to `app.js?v=10` and `app.css?v=5`. See [the M5.3.1.35 payment verification and QR recovery report](docs/NESS_SUITE_M5_3_1_35_PAYMENT_VERIFICATION_QR_RECOVERY_2026-12-05.md). A read-only Termux/VPS transaction diagnostic is available at `scripts/diagnose_payment_tx.py`.


### NCH checkout 402 diagnostics and transaction-hash UX (M5.3.1.36)

M5.3.1.36 fixes the checkout error classifier so a real HTTP response always takes precedence over `navigator.onLine`. This prevents Android/browser offline heuristics from disguising an application-level HTTP 402 as a generic network error. Payment verification responses now carry stable codes and customer-safe messages for unknown/unconfirmed transactions, pending canonical inclusion, insufficient confirmation depth, destination mismatch and insufficient/mismatched amount. Confirmation-depth responses include current and required depth when available. Payment failures remain uncredited and the same transaction hash is retained for safe retry; address/amount mismatches are not advertised as blindly retryable.

The checkout now requests exactly the 64-character hexadecimal transaction hash emitted by the wallet. Its customer-facing instructions no longer mention transaction explorers or optional `0x` prefixes; the backend keeps existing normalization compatibility for other integrations. The primary checkout script is cache-busted to `app.js?v=12`. The payment QR behavior and strict on-chain settlement rules are unchanged.


### NCH payment checkout continuity and cross-service recovery (M5.3.1.38)

M5.3.1.38 closes the reload/reopen gap across TempMail, Storage, BURN, SSH and Wormhole. A Web-Crypto-generated checkout key is persisted before the first intent request and permanently mapped by the backend to one product, owner, plan, amount and intent. Reopening the same operation returns the original intent and address instead of allocating a new xPub index. The raw checkout key is hashed before server-side persistence; damaged/unavailable browser storage fails closed. Browser recovery records are independently keyed by service, plan and exact resource context, so switching between two mailboxes or resources cannot overwrite the first checkout pointer. Exact fulfillment receipts permit the same TXID to recover the original result after a lost verification response.

The audit also fixes BURN's payment-claim order so file/password/E2E-envelope validation precedes the atomic TXID claim, intent-paid transition and drop creation. The BURN client-side link key is stored only encrypted in NESS Vault before upload; missing legacy keys disable sharing rather than generating unusable links. Existing checkout replay no longer depends on live explorer discovery. Complete expired xPub intents may be retried only against their original immutable allocation and still pass all chain/amount/confirmation/anti-replay rules. NESS Pay / Invoice remains a separate merchant-address flow and is not switched to the treasury xPub allocator. NESS Voice sales remain hard-locked.

Validation: 643 broad-suite tests passed (12 skipped, 80 subtests passed), 61 focused payment tests passed (9 skipped), 9 modified JavaScript files passed syntax validation and 10 Python modules compiled. The BURN download quota test module was excluded because `werkzeug.test` is unavailable. No live transaction, Android process-death or production explorer test is claimed. See [the M5.3.1.38 payment checkout continuity report](docs/NESS_SUITE_M5_3_1_38_PAYMENT_CHECKOUT_CONTINUITY_2026-12-06.md) and [the payment implementation guide](docs/PAYMENTS.md).

### Fast-finality NCH payment verification and intent-bound diagnostics (M5.3.1.39)

M5.3.1.39 removes the hard-coded six-confirmation floor that rejected a canonical, explorer-confirmed PrivateNess Fiber transaction at depth 1. The default is now one **canonical** confirmation, not zero-confirmation/mempool acceptance: the verifier still checks the source-bound chain identity, explicit confirmed flags, exact block inclusion, repeated block identity, chain-head stability, payment-intent creation time, exact address, NCH amount and permanent TXID anti-replay. Operators may raise `PAYMENT_MIN_CONFIRMATIONS` to 2 or more; values below 1 are clamped to 1. The new `--intent-id` mode in `scripts/diagnose_payment_tx.py` compares transaction outputs to one exact permanent ledger row and reports a manually supplied address mismatch separately. The TempMail payment UI cache key advances to `app.js?v=15`, and dynamic HTML is no-store to prevent stale WebView error handling.

Validation: see [the M5.3.1.39 fast-finality payment report](docs/NESS_SUITE_M5_3_1_39_FAST_FINALITY_PAYMENT_RECOVERY_2026-12-06.md). This release does not claim a successful live settlement; the original TXID must be retried against the original intent after deployment, without sending another transfer.



### Source-bound late xPub recovery integrity fix (M5.3.1.41)

M5.3.1.41 fixes a policy contradiction introduced in M5.3.1.40: production already enforces `source-bound` Fiber verification and therefore intentionally creates intents with empty `chain_genesis_hash` snapshots, while the late-xPub recovery predicate incorrectly required a 64-hex genesis pin. Late recovery now accepts an empty genesis only when both the operational intent and permanent ledger are empty under the enforced source-bound mode. One-sided, malformed or conflicting pins remain blocked. The actual TX, canonical block, repeated block reads and chain-head checks remain pinned to one configured allow-listed source. The release also packages `scripts/audit_payment_intent_binding.py`, whose read-only diagnostic now reflects that policy and still checks the exact xPub allocator and wallet binding.

Validation: 664 Python tests passed, 12 skipped and 80 subtests passed (the BURN quota module remains uncollected because `werkzeug.test` is unavailable); native Node suite 98/98 passed; focused payment suite 68 passed. No live settlement or production DB mutation is claimed. See [the M5.3.1.41 source-bound late recovery report](docs/NESS_SUITE_M5_3_1_41_SOURCE_BOUND_LATE_XPUB_RECOVERY_2026-12-07.md).

### Post-settlement payment diagnostic correction (M5.3.1.42)

M5.3.1.42 corrects a false negative in `scripts/diagnose_payment_tx.py` observed after the TempMail Flash recovery had actually succeeded. The diagnostic previously ran the pending/expired late-xPub eligibility predicate against an already-paid intent; that predicate correctly returns false for a terminal paid state, but the diagnostic incorrectly treated that expected result as a payment failure. Paid intents are now evaluated through a separate terminal-settlement path: the operational row and permanent intent snapshot must both be `paid`, their immutable fields must agree, and both must carry the exact supplied TXID. The append-only `payment_address_credits` receipt must then match the exact intent, product/plan, destination, address source, wallet derivation, expected and actual amount, Fiber asset, normalized on-chain outputs, genesis snapshot, canonical block sequence/hash/timestamp and a valid confirmation observation. Pending/expired intents continue to use the unchanged strict production recovery predicate. The diagnostic remains read-only. The same release removes a duplicate canonical-block lookup in the diagnostic, avoiding unnecessary repeated explorer calls.

Validation: **670 Python tests passed, 12 skipped and 80 subtests passed** when running the suite with `tests/test_burn_download_quota.py` explicitly excluded because `werkzeug.test` is unavailable in the build environment; the excluded module was not collected and is not represented as passed. Native Node tests: **98/98 passed**. Focused payment tests and the paid-terminal receipt-binding regressions are detailed in the M5.3.1.42 report. No new payment was sent, no production database was changed, and no blockchain credit was performed by this build environment. This release changes diagnostic classification only; it does not alter settlement, receipt persistence or service activation behavior.


## M5.3.1.43 — Payment & Fulfillment Resilience Audit

M5.3.1.43 strengthens settlement replay across TempMail, Storage, BURN, SSH, Wormhole, Voice and merchant invoices. Service fulfillment records now require a matching permanent address-credit receipt before they can be committed, and fulfillment replay revalidates the exact receipt, permanent intent ledger, xPub allocation/wallet profile where applicable, and global anti-replay claim. Voice and BURN Developer API paid replays fail closed unless their financial and product-ledger evidence agrees. Paid merchant invoices are retained for financial history. Backup validation now covers address-credit receipts and fulfillment records. Storage operations resolve each object through its persisted backend rather than mutable global configuration; expired objects are unreadable even before cleanup, and the system no longer silently falls back between IPFS and local storage. Stale local BURN/Storage staging paths are cleaned only after a 24-hour grace period. IPFS pin garbage collection remains operator-managed until durable CID ownership/reference counting exists. See [the M5.3.1.43 resilience audit](docs/NESS_SUITE_M5_3_1_43_PAYMENT_FULFILLMENT_RESILIENCE_2026-12-07.md).

## M5.3.1.47 — Group SFU Control Plane & Owner-Paid Subscription (2026-12-08)

This release adds the server-side LiveKit SFU control adapter, durable media-control retries, and a 30-day monthly group-call subscription paid only by the conference initiator. Participants and moderators joining through the owner's shared invitation link are free; they are not checked for prepaid Voice balances and are not billed per minute. Renewal extends an active owner entitlement, while its expiry closes the entire room and revokes invitations.

**Important release boundary:** this is the SFU server integration and subscription/control-plane increment, not a qualified live-audio launch. The LiveKit browser/native client SDK integration and self-hosted token-revocation behavior are not yet qualified. `NESS_VOIP_SFU_CLIENT_SDK_READY`, `NESS_VOIP_SFU_TOKEN_REVOCATION_READY`, `NESS_VOIP_SFU_ENABLED` and `NESS_VOIP_GROUP_CALLS_ENABLED` remain `0` by default. The exact security-fixed LiveKit image must be confirmed before production deployment. Termux runs the same NESS backend; a stable public SFU should run on a Linux/VPS media host.

See [M5.3.1.47 release report](NESS_SUITE_M5_3_1_47_RELEASE_REPORT.md), [technical implementation notes](docs/NESS_SUITE_M5_3_1_47_GROUP_SFU_OWNER_SUBSCRIPTION.md), and [LiveKit deployment and release gates](deploy/livekit/README.md).


## M5.3.1.48 — SFU Authorization Race Hardening (2026-12-08)

This increment hardens the staged LiveKit control plane: bootstrap participant JWTs carry no publish, subscribe or data-channel grants; media authorization is granted only after a connected participant is reconciled against the latest NESS membership/lease/subscription state and LiveKit permissions are read back; moderation grant retries re-evaluate current authority; expired leases are removed; and independent SFU reconciliation mutations run in a bounded parallel batch while SQLite serialization prevents stale grants. The CLI reports a distinct image-digest attestation gate.

**Group audio remains disabled.** The browser SDK bundle and native Android LiveKit client are still not packaged or qualified. The exact server image and self-hosted token-revocation/generation strategy also remain unqualified. Do not deploy the official LiveKit v1.13.11 image: LiveKit issue #5303 documents confirmed Pion fork exposure to CVE-2026-135388 and GHSA-9pr8-85xc-qhv7. Termux and VPS continue to share the same NESS backend; production media belongs on a separately secured Linux/VPS SFU host.

See [M5.3.1.48 technical hardening record](docs/NESS_SUITE_M5_3_1_48_SFU_AUTHORIZATION_RACE_HARDENING.md), [conference operations](docs/NESS_VOICE_CONFERENCES_TERMUX_VPS.md), [LiveKit deployment hold](deploy/livekit/README.md), and the release report delivered with this archive.


## M5.3.1.49 — Live Audio Client Lifecycle & Android Media Ordering (2026-12-08)

M5.3.1.49 completes additional client lifecycle controls for the staged LiveKit path. The PWA now exposes an explicit speaker-playback gesture for browsers that block autoplay, while the microphone remains a separate server-authorized action. A failed conference heartbeat immediately disconnects media; recovery is permitted only after a fresh NESS room-state check. Invalid identity/session responses reset the room session instead of retaining stale audio. The Android microphone path now requests OS/WebView permission while the Activity is foregrounded, starts and confirms the private foreground media service, and only then asks LiveKit to create/publish the microphone track. Native lease expiry still cuts the track and tears down the foreground service.

**Activation boundary:** the conference lifecycle/control plane is enabled, but group audio remains deliberately disabled in `.env.example`. The locally served `livekit-client@2.26.2` bundle is not present because this build environment cannot reach the npm registry; its pinned build command is `cd native && npm run build:sfu-sdk`. No Android APK was compiled because Gradle/Android SDK/ADB are unavailable in this environment. No physical Android, Termux-to-public-SFU, or VPS end-to-end audio test was run. The official self-hosted LiveKit server build reviewed on this date is also blocked by upstream Pion DTLS/WebRTC advisories; do not deploy it until a fixed build is released, audited and pinned. Therefore `NESS_VOIP_SFU_ENABLED`, `NESS_VOIP_GROUP_CALLS_ENABLED`, all media attestations and token-revocation readiness remain `0`.

Validation: **803 Python tests passed, 12 skipped and 82 subtests passed** (the BURN quota test module remains uncollected because `werkzeug.test` is unavailable); **112/112 native Node tests passed**. These are software-contract tests, not a claim of successful real-world audio transport. See [the M5.3.1.49 release report](docs/NESS_SUITE_M5_3_1_49_RELEASE_REPORT.md) and [LiveKit deployment gates](deploy/livekit/README.md).

## NESS Voice Groups workspace — M5.3.1.51

The conference and owner-paid 30-day NCH subscription interface is available in the first-level **Groups** tab inside NESS Voice. Its visibility does not depend on `.env`. Group audio and NCH checkout remain fail-closed until the exact SFU, browser SDK, participant-token revocation, network guardrails and payment binding have been qualified. See `docs/NESS_SUITE_M5_3_1_51_RELEASE_REPORT.md` before changing any `NESS_VOIP_GROUP_*` or `NESS_VOIP_SFU_*` production setting.

## NESS Voice Group Calls — M5.3.1.54 repair and audit

M5.3.1.54 fixes the NESS Voice identity-readiness race that kept Groups stuck on “Initializing…”, adds retry/recovery, removes internal SFU/SDK/security-gate language from the customer interface and keeps create/join/purchase controls unavailable until group audio is genuinely qualified. Existing room governance and moderation are preserved. The full architecture map, confirmed root cause, shipped changes, validation and remaining media qualification steps are in [`docs/NESS_SUITE_M5_3_1_54_GROUP_CALL_REPAIR_AND_PROJECT_AUDIT.md`](docs/NESS_SUITE_M5_3_1_54_GROUP_CALL_REPAIR_AND_PROJECT_AUDIT.md). Live audio is not claimed as production-ready: a local browser SDK bundle, an audited server image, public VPS transport and exact-image revocation/device tests remain outstanding. See [`NESS_SUITE_M5_3_1_54_RELEASE_REPORT.md`](NESS_SUITE_M5_3_1_54_RELEASE_REPORT.md).

## M5.3.1.56 production readiness and IP privacy

- 1:1 voice calling remains free. Optional IP privacy is a separate 30-day subscription catalogued at 1.50 USDT and paid in a dynamically quoted NCH amount from XBTS buyer bids. No per-minute Voice-credit charge is applied to this subscription.
- Paid relay mode stays unavailable until a public Coturn VPS, exact relay-IP allowlist, matching protected TURN secret, firewall quotas and real-device relay tests are complete. See [`deploy/coturn/README.md`](deploy/coturn/README.md).
- The XBTS standalone probe now loads the same `.env` and protected secrets as the application.
- Group conference audio remains fail-closed until the exact self-hosted SFU and participant token/rejoin controls are independently qualified.
- Full release notes: [`NESS_SUITE_M5_3_1_56_RELEASE_REPORT.md`](NESS_SUITE_M5_3_1_56_RELEASE_REPORT.md) and [`docs/NESS_SUITE_M5_3_1_56_PRODUCTION_READINESS_AND_IP_PRIVACY.md`](docs/NESS_SUITE_M5_3_1_56_PRODUCTION_READINESS_AND_IP_PRIVACY.md).


## M5.3.1.58 — Cross-device QA activation and feature readiness audit (2026-12-10)

M5.3.1.58 opens the NESS Voice conference **governance/control plane** for authenticated multi-device QA independently of live group audio. When `NESS_VOIP_CONFERENCES_ENABLED=1`, the PWA can create a room, share one-use invitations, request/admit participants, change roles, moderate, lock/reopen, and inspect reports/audit history. The UI no longer hides room creation/join merely because the live-audio provider is not ready. Group audio controls and paid Group checkout remain governed by the exact media/payment release checks; requesting a feature does not falsely attest that its external provider is deployed.

A separate `NESS_SUITE_M5_3_1_58_QA_FEATURE_OVERRIDES.env` profile requests the cross-device test surfaces, XBTS bootstrap, monthly IP Privacy and Group subscriptions, Web Push and Burn API. Append it to the existing private `.env` for QA; do not replace xPub values or protected secrets. It deliberately leaves TURN/SFU infrastructure attestations at `0`. Direct 1:1 calls remain free. IP Privacy displays its separate USDT monthly catalogue option, but relay selection and checkout remain unavailable until a public Coturn relay, pinned public relay IPs, protected shared secret, guardrails and two-network relay verification are complete.

The new read-only audit is `scripts/ness_feature_audit.py`. Run it from the project root with `python scripts/ness_feature_audit.py --env-file .env --json reports/feature-readiness.json`. It checks the USDT catalogue, XBTS configuration, xPub reference vectors, payment source configuration, Web Push runtime, TURN configuration, conference governance, local browser SDK artifact, SFU release gate and optional native push providers. It never outputs secret values or wallet material. It is a local configuration/artifact audit—not a live network, transaction, DNS, media transport or physical device certification. Run it on the actual Termux/VPS host because protected private environment files are intentionally not available to this build environment.

For the two-device test procedure and external release prerequisites, see [`docs/NESS_SUITE_M5_3_1_58_QA_CROSS_DEVICE_READINESS.md`](docs/NESS_SUITE_M5_3_1_58_QA_CROSS_DEVICE_READINESS.md) and [`NESS_SUITE_M5_3_1_58_RELEASE_REPORT.md`](NESS_SUITE_M5_3_1_58_RELEASE_REPORT.md). The base `.env.example` remains conservative; use the dedicated QA override file rather than turning evidence/attestation flags on by hand.


## M5.3.1.59 — Termux dotenv dependency hotfix (2026-12-10)

The XBTS/QA runtime requirements now include `python-dotenv`, which is used by
the shared project `.env` and protected-secret loader. This closes an installation
gap where installing only `requirements-xbts-oracle.txt` installed `websockets`
but left the feature audit and XBTS probe unable to load `.env`. Missing dependency
errors are now actionable; the application keeps fail-closed configuration
loading and does not silently start without `.env`. See `NESS_SUITE_M5_3_1_59_RELEASE_REPORT.md`.

## M5.3.1.60 — NCH-only customer UI and invitation-first Groups (2026-12-11)

- Customer-facing service screens no longer display USDT prices or USDT labels. Commercial reference prices remain private server configuration; XBTS is used only by the server-side pricing oracle to calculate the exact NCH amount at checkout.
- Payment settlement remains PrivateNess Network / Skycoin Fiber: per-intent Account xPub-derived NCH addresses, transaction lookup through the configured PrivateNess explorer/node, canonical inclusion checks and the configured confirmation policy. This release does not replace or redirect NCH payments to XBTS/USDT.
- Added compact NCH amount formatting (`k` and `M`) to checkout, receipt and payment surfaces.
- TempMail address layout now constrains the address text within its flex container and wraps long addresses without horizontal overflow.
- Groups creation is invitation-first: one primary create-and-share action, with room title/capacity tucked into optional settings. Invitation links carry their room/token payload in the URL fragment; the join form is prefilled and requires one explicit tap. The server does not receive the fragment in the HTTP request.
- IP Privacy customer copy describes relay-only protection without promising that relay infrastructure operators cannot process transport metadata. Existing server-side relay-only ICE enforcement remains in place.
- No changes were made to xPub derivation, PrivateNess Fiber transaction verification, payment intent binding, or the NCH explorer selection.

Validation: 144 Python tests passed across xPub, Fiber payment verification, payment source binding, XBTS oracle, and VoIP/SFU/Coturn policy suites. 16 Node tests passed across checkout, payment retry/UI, voice identity/QR and push notification flows. Modified JavaScript files pass `node --check`; modified Python files pass `py_compile`.

Limitations: plan cards state that payment is in NCH and disclose the exact NCH amount when the payment intent is created. This release does not add a separate per-card live quote API. Group live audio remains dependent on the configured, qualified SFU deployment; this UI simplification does not claim to deploy media infrastructure.

## M5.3.1.64 — crossed IP Privacy relay hardening (2026-12-11)

- Implements NESS Voice's two-operator crossed TURN-over-TLS topology: raw TCP ingress forwards the browser's encrypted TURN TLS stream unchanged through an independently authenticated mTLS bridge to the remote Coturn. The public TURN certificate remains on the remote Coturn operator's host; its DNS alias is controlled by that operator and resolves to the other operator's ingress.
- TURN credentials are random opaque per-participant leases, bounded by the paid entitlement, rotated before expiration, and renewed independently by both participants. The callee's renewal request is signed and generation-bound; the designated caller renegotiates ICE. Any renewal or relay-verification failure ends the protected call without direct-media fallback.
- Coturn uses TURN TLS over TCP for browser allocation and UDP-only media relay. Independent STUN access and TCP relay allocations are disabled. Peer destinations are **full IPv4 and IPv6 deny by default**, with exact `allowed-peer-ip` exceptions only for the partner Coturn's globally routable relay IP literals.
- Keeps all IP Privacy sale/qualification flags closed. Local nested TLS/mTLS tests, static deployment audits and public DNS/TLS probes cannot prove the user's DNS, firewalls, installed Coturn behavior, operator independence or real two-device media flow. Production qualification still requires both independent VPS operators, public TURN Allocate/permission tests, firewall and packet-capture checks, and real devices on separate networks.
- Documents the privacy boundary accurately: the call peer sees relay candidates rather than the subscriber's public host/srflx candidates; the ingress operator sees its entering subscriber's IP; the other Coturn sees the partner ingress IP. ISPs, the NESS HTTPS edge and colluding relay operators can still correlate metadata. This is not anonymity from the access network or a global observer.

Validation: targeted privacy/deployment Python tests **63 passed**; additional Voice/browser contract tests **43 passed, 1 skipped, 10 subtests**; WebPush/XBTS/xPub regression tests **52 passed**; project JavaScript **54 passed**; native module **118 passed**; 12 Jinja templates parsed; Python compilation and Voice JavaScript syntax checks passed. The complete Python suite collected 905 tests with the unavailable legacy Burn test module excluded, but exceeded the 180-second execution limit at approximately 90% and produced no final summary. No complete-suite pass is claimed. No public Coturn process, public DNS, production VPS firewall or physical-device IP masking is claimed as tested in this environment.

See [`NESS_SUITE_M5_3_1_64_RELEASE_REPORT.md`](NESS_SUITE_M5_3_1_64_RELEASE_REPORT.md) and [`deploy/privacy-relay/README.md`](deploy/privacy-relay/README.md).

## M5.3.1.63 — NCH price references and IP Privacy interaction (2026-12-11)

- Separated **service price availability** from **XBTS execution qualification** across the shared catalogue-pricing path, NESS Voice IP Privacy and Groups monthly quotes. A valid positive bid reference now yields an NCH service amount even when order-book depth is insufficient, maker concentration is outside production qualification, or the commercial anchor exceeds the launch-bootstrap cap. These market conditions remain private risk diagnostics; they do not make a direct NCH settlement price disappear.
- The oracle uses the weighted-average price of observed valid bid depth as an indicative reference when the requested target cannot be fully covered. It records `market_capacity_sufficient=false` and retains qualification diagnostics. No XBTS order is placed. If no valid positive bid reference exists at all, no synthetic or fabricated price is created.
- Added/updated regression coverage for the NESS Burn Developer API configured at a **20 USDT private anchor**, proving that the public catalogue can still return its NCH amount while execution qualification is false. A fixture amount in the test is not a live market quote.
- Reworked the NESS Voice IP Privacy control into a responsive, compact control with a clear NCH monthly price and concise state. The control responds to touch; subscription purchase and relay activation still require server-side TURN, payment binding, pricing and relay guardrails to pass. No infrastructure gate is bypassed.
- Replaced the previous verbose IP Privacy copy with a short protection label and a minimal status. The active-state privacy notice states the remaining provider metadata boundary.
- Re-themed the shared XBTS banner to use NESS surface, text, border and success tokens, correcting the low-contrast dark background visible in the supplied light-theme screenshots. The component is shared by 10 service/hub templates.
- Preserved NCH-only public prices, direct PrivateNess settlement, xPub-derived payment addresses, and PrivateNess Explorer verification. USDT anchors and market valuation details remain server-side/internal.

Validation:

- Python: **868 passed**, **12 skipped**, **130 subtests passed**, **9 warnings** using `pytest --ignore=tests/test_burn_download_quota.py`.
- The only excluded module, `tests/test_burn_download_quota.py`, cannot be collected in this environment because `werkzeug.test` is not installed. The full Python suite is therefore not claimed as fully collected.
- Targeted Burn API / 20-USDT oracle / catalogue / IP Privacy regression tests: **20 passed**.
- Native Node suite: **118/118 passed**.
- `node --check static/js/voip.js`, Python `py_compile` for modified modules, and parsing of all **12 Jinja templates** passed.
- No live XBTS order, on-chain payment, Coturn relay session, or physical-device IP-leak test is claimed.

Operational and privacy limitations:

- The provided installation profile still does not qualify IP Privacy sales until a real TURN relay is deployed and configured with relay IP allowlisting, strong secret, confirmed guardrails, and payment binding. This release deliberately keeps the server-side fail-closed gate. A working price display is not proof that the privacy service is operational.
- A single TURN relay hides the caller's public IP from the other call participant, but the relay operator can still process the caller's source IP and connection metadata. The stronger requirement that no single infrastructure operator can observe that metadata requires a separately designed and deployed multi-hop relay/metadata-minimization architecture; this release does not claim to deliver that stronger guarantee.
- The oracle still requires at least one valid, positive, observed market reference. An entirely empty or invalid bid book cannot support a fresh market-derived NCH price; no arbitrary fixed rate is substituted.

See [`NESS_SUITE_M5_3_1_63_RELEASE_REPORT.md`](NESS_SUITE_M5_3_1_63_RELEASE_REPORT.md).

## M5.3.1.62 — XBTS capacity-independent pricing and Group Call UX (2026-12-11)

- Catalogue pricing now separates **the existence of a valid NCH price reference** from **the market's visible execution capacity**. When the order book has a valid bid reference but cannot cover the full catalogue target, the oracle derives the indicative whole-NCH service amount from the VWAP of the observed bid book and records `market_capacity_sufficient=false`. This is a valuation for customers who already hold NCH; it does not claim that the full quantity can be bought immediately on XBTS and does not place an order there.
- A thin order book alone no longer causes the catalogue price to disappear. Existing market-quality qualification and the explicitly configured launch-bootstrap policy remain enforced. A missing/invalid bid reference or a market that fails the qualification policy remains fail-closed; the system never invents a rate. The capacity diagnostic and pricing reference are retained in the private payment snapshot, while customer catalogues expose only NCH amounts.
- NESS Burn Developer API's displayed NCH price now uses the shared positive/success green treatment.
- Added the XBTS brand mark and an NCH-market link across TempMail, Burn, Storage, SSH, Wormhole (including its sub-pages), Voice, NESS Pay and the Suite home. The copy explicitly distinguishes acquiring NCH on XBTS from paying directly with NCH already held in a PrivateNess wallet.
- Group Call room creation now presents room capacity as a required primary choice (3–8 people, host included; default 4). The room title is the only optional setting. One create action generates a unique invitation URL; that URL can be shared with all remaining guest slots (`capacity - 1`), and the server enforces both the use count and room capacity. A replayed create request rotates the invitation without creating another room. Recipients arriving through the URL see a prefilled one-tap Join action.
- Removed the participant-report interface and its client-side handlers/styles from the Group Call workspace. Core admission, moderation, locking, audit and room controls remain.

Validation: the Python suite excluding the one collection-blocked module passed **866 tests**, with **12 skipped**, **130 subtests**, and 9 runtime warnings. The excluded `tests/test_burn_download_quota.py` cannot be collected in this environment because `werkzeug.test` is not installed; the full suite is therefore not claimed as complete. The native Node test suite passed **118/118**. The changed Group Call JavaScript passed `node --check`; the modified Python modules passed `py_compile`; all 10 service/hub templates and the shared XBTS partial parsed through Jinja.

Limitations: a displayed indicative NCH price still requires a valid observed market reference and a qualified market or explicitly enabled launch-bootstrap policy. Insufficient depth alone is not a pricing failure. This release does not claim an actual XBTS order, on-chain payment, physical-device session or live Group Call audio test. Group Call control-plane rooms and invitations remain separate from audio release readiness; group audio remains gated until a server-enforcing SFU is deployed and release-qualified. Moderator pre-assignment by existing NESS identity is not included in this change; it requires identity-bound invitation authorization rather than a bearer URL with an elevated role. See [`NESS_SUITE_M5_3_1_62_RELEASE_REPORT.md`](NESS_SUITE_M5_3_1_62_RELEASE_REPORT.md).

## M5.3.1.61 — NCH-only catalogue display and exact checkout (2026-12-11)

M5.3.1.61 corrects the M5.3.1.60 pricing presentation across TempMail, Burn, Burn Developer API, Storage, SSH, Wormhole, Voice, IP Privacy, Groups and invoices. Catalogue cards show short NCH quotes using uppercase `K`/`M`; payment-intent and checkout views show the complete grouped integer NCH amount and provide a copy action that copies the exact ungrouped digits. Stale amount copy is rejected while a new intent is loading, and invoice formatting avoids floating-point precision loss. The customer UI no longer uses `at checkout` wording.

Private commercial anchors remain in server configuration. The browser-facing catalogue endpoint returns NCH-only quotes; public serializers and Burn Developer API no longer expose USDT anchors or market snapshots. XBTS remains the backend pricing oracle only. The settlement rail remains Skycoin Fiber / PrivateNess Network with per-intent Account xPub-derived NCH addresses and the configured PrivateNess explorer/source-bound verification. Public reverse-market diagnostic endpoints are closed; internal pricing snapshots remain available for audit and idempotent payment recovery.

Validation: 224 focused Python tests passed (10 skipped, 108 subtests), 130 xPub/payment/Explorer/XBTS tests passed, 118 native Node tests passed, nine project JavaScript runtime scripts passed, changed JS syntax checks passed and modified Python modules compiled. The full Python suite is not claimed as complete because `werkzeug.test` is unavailable in this build environment. No live payment, physical-device, TURN or SFU test is claimed. The supplied M5.3.1.60 XBTS QA snapshot still reported a one-maker concentrated book with `market_quality_qualified: false`; this release does not override that market-quality gate. See [`NESS_SUITE_M5_3_1_61_RELEASE_REPORT.md`](NESS_SUITE_M5_3_1_61_RELEASE_REPORT.md).


## M5.3.1.65 — Burn Developer API sale-readiness (2026-12-11)

This release’s app-private-only instructions for the two Burn peppers are superseded by M5.3.1.66, which reads them from the project `.env`.

The Burn Developer API now uses one fail-closed readiness evaluator across the public catalogue, payment-intent route, local feature audit and production preflight. `BURN_API_ENABLED=1` is an explicit sales request, not a bypass. The mobile Burn page expands the blocker list automatically and explains the actual missing operator prerequisites without exposing secret values. A NCH quote remains visible independently of sale readiness; price discovery and the ability to sell/issue a license are distinct states. The public catalogue/OpenAPI contract lists every safe reason code. The private `BURN_API_MONTH_PRICE_USDT` anchor is never emitted in customer HTML or JavaScript: customers see NCH and settle NCH through a PrivateNess xPub-derived address. The current requirements are documented in [NESS Burn API Sale Readiness](docs/NESS_BURN_API_SALE_READINESS_M5_3_1_65.md).


## M5.3.1.66 — Burn API project-dotenv secret loading (2026-12-11)

The two core NESS Burn Developer API peppers, `BURN_API_KEY_PEPPER` and `BURN_API_RATE_LIMIT_PEPPER`, are now read directly from the existing project `.env`. Burn API no longer requires `NESS_PRIVATE_ENV_FILE` or a second secrets file for these two values. Non-empty process environment values take precedence over `.env`; project dotenv values take precedence over a legacy app-private copy; an app-private copy remains a backwards-compatible fallback only when a value is absent from `.env`. Blank exported placeholders do not shadow valid dotenv values.

The global private-environment error from unrelated Web Push/Voice/backup secret loading no longer pauses Burn API checkout when its own two peppers are valid. Those other secrets remain restricted to the app-private file. The Burn page now tells the operator to put the peppers in the project `.env` and restart the app. The live OpenAPI availability-reason contract no longer advertises `private_env_unavailable` as a Burn blocker.

Security note: the project may live under Android shared storage. An `.env` there can be readable by other apps with relevant storage permissions. Keep the real `.env` out of screenshots, support uploads, cloud shares and ZIP deliveries. Preserve the existing API pepper exactly; changing it invalidates already-issued API keys and recovery-secret digests.

Validation: 122 Burn/API/readiness/private-env/production tests passed, 9 skipped, 8 warnings. Actual `config.py` import from a temporary project `.env` loaded both Burn peppers without `NESS_PRIVATE_ENV_FILE`; the readiness gate passed even with an unrelated invalid private-env pointer. Python compilation and Burn JavaScript syntax checks passed. The older `tests/test_burn_download_quota.py` remains uncollectable in this environment because Flask/Werkzeug is not installed; no live on-device Termux checkout or NCH payment is claimed.
