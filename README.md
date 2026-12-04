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
| **NESS Voice** | Anonymous, key-addressed P2P voice calls; free by default, optional prepaid NCH model behind an explicit operator switch |

NESS SUITE UI/UX and NESS Voice call-manager refinements are documented in [the 24 November UI/UX update](docs/UPDATE_2026-11-24_UI_UX_CALL_MANAGER.md). The Home dashboard, shared theme/navigation controls and device settings have been polished; outgoing and incoming Voice sessions use a dedicated call manager.

NESS SUITE is presented through a shared installable application and one origin-wide Service Worker. The existing installed-app identity and `/voip` launch target are preserved; `/suite` is an additional dashboard. NESS Voice is free by default; `NESS_VOIP_PREPAID_REQUIRED=1` is a separate, explicit operator decision and does not bypass the purchase-binding safety gate. Push notifications are opt-in per device and service, generic by design, and only emitted after the corresponding server-side event commits. See [the PWA continuity and notification contract](docs/NESS_SUITE_PWA_CONTINUITY_AND_NOTIFICATIONS.md). **Installed display mode does not by itself prove that Android attributes Web Push to a separate NESS SUITE app.** The website permission remains browser/origin-scoped; some WebAPK installation paths can delegate system permission to the app shell, but the notification sender shown by the operating system is the reliable guide for which setting owns a particular alert. A pure PWA cannot read or change the operating system's app-level notification switch. See [the notification permission ownership guide](docs/NESS_SUITE_M5_3_1_33_NOTIFICATION_PERMISSION_OWNERSHIP_2026-12-04.md). Native Android FCM and ordinary iOS APNs service alerts use separate per-service consent and a shared signed device-registration contract; signed application-callback receipts are documented in [M5.3.1.4C](docs/NESS_SUITE_M5_3_1_4C_NATIVE_DELIVERY_RECEIPTS_2026-11-30.md). These receipts distinguish an app callback from a provider acceptance and do not claim that the operating system displayed an alert. M5.3.1.5 adds privacy-safe operator diagnostics and explicit backup-gated reconciliation; see [the Native Notification Intelligence runbook](docs/NESS_SUITE_M5_3_1_5_NATIVE_NOTIFICATION_INTELLIGENCE_2026-11-30.md).

Call history is independently scrollable and supports identity-scoped removal without deleting the append-only service audit record. Caller cancellation before media connection is recorded as `cancelled`, distinct from ending a connected call. The xPub intake and NCH payment release gate are documented in [the history and xPub audit](docs/NESS_VOICE_HISTORY_AND_XPUB_AUDIT_2026-11-24.md), [the payment-intent integration report](docs/NCH_XPUB_PAYMENT_INTENT_INTEGRATION_2026-11-24.md), and the [Fiber node / xPub operations guide](docs/NESS_SUITE_M5_3_1_13_FIBER_XPUB_OPERATIONS_2026-12-01.md).

NESS Voice keeps secondary guidance, wallet details, minute packages and the contact manager collapsed until requested. The wallet summary keeps server-reported available call time visible, and contact lists become independently scrollable when at least three entries match the active view. Presence uses expiring per-device leases, while the contact book displays coarse availability. Invitation creation and acceptance are idempotent, the database enforces one active call per identity, and call control is bound to the owning device/tab. Recovery reconciles server sessions, records append-only lifecycle events, settles only server-confirmed media time and releases unused reservations atomically; a browser reload does not claim to resume a destroyed WebRTC peer connection. See [the continuity invariants](docs/NESS_VOICE_CONTINUITY_ENGINE.md).

Paid activations settle **on-chain**. There is no simulated payment path in production.

---

## Design principles

1. **Sovereign reception** — inbound SMTP is in-process (`aiosmtpd`). Unregistered recipients are dropped with `250` (no bounce, no enumeration, no backscatter).
2. **Pay for capacity, not identity** — graduated plans; settlement in NCH on PrivateNess / Fiber.
3. **Opaque tokens** — APIs use high-entropy `public_token` values, never sequential IDs.
4. **Cross-product anti-replay** — every accepted `tx_hash` is claimed once in `used_transactions` via `_claim_tx`; reuse across products is rejected.
5. **Payment intents** — before paying, the client obtains a short-lived `intent_id`. With the safe default `NCH_XPUB_ENABLED=1`, the server atomically reserves a unique watch-only BIP44 receiving address and binds it to that intent; there is no silent static-address fallback. `NCH_XPUB_ENABLED=0` is an explicit legacy migration switch only. An intent ID alone is not treated as cryptographic buyer binding.
6. **Source-bound Fiber settlement** — checkout does not require a static genesis/name/ticker match. The selected node/Explorer is authoritative for each transaction lookup; TXID, canonical inclusion block, chain head, confirmations, destination and configured asset field are verified against that same source. Cross-origin redirects are rejected and proof requests never mix sources. The current catalog remains denominated in coin-hours; base-coin payments require an explicit asset/price rail.
7. **Client-side vault** — drafts and Storage payloads are encrypted with **NessVault** (Web Crypto) before leaving the browser when applicable.
8. **Rate limits** — sensitive endpoints use **IP** buckets plus **global** service caps. Device ID is for **ownership**, not rate keys.
9. **NESS Voice** — anonymous key-addressed calling without phone numbers or signup; free by default. Optional prepaid NCH billing is disabled unless the operator explicitly enables it. Sales remain hard-locked until unique per-intent NESS deposit addresses are independently validated and implemented. See [docs/NESS_VOICE.md](docs/NESS_VOICE.md) and [docs/NESS_VOICE_IDENTITY_AND_PURCHASE_SAFETY.md](docs/NESS_VOICE_IDENTITY_AND_PURCHASE_SAFETY.md).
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

The developer API is documented in [NESS Burn Public API](docs/NESS_BURN_PUBLIC_API_M5_3_1_8.md) and the expanded [NESS Burn Developer Platform guide](docs/NESS_BURN_DEVELOPER_PLATFORM_M5_3_1_9.md); its live OpenAPI 3.1 contract is served at `/api/v1/burn/openapi.json`. The platform includes per-key usage attribution, signed outbound webhooks with delivery/replay protections, and an isolated metadata-only sandbox. Webhooks and sandbox are independently **disabled by default** and must be configured with distinct secrets and exact webhook hostname allowlists; they never use the paid API bearer pepper. Sales are **closed by default**: set `BURN_API_ENABLED=1` in the private server `.env` to open them, and set `BURN_API_MONTH_PRICE_NCH` to the approved integer NCH price (example: `5000` for 5,000 NCH / 30 days). Provision `BURN_API_KEY_PEPPER` and the independent `BURN_API_RATE_LIMIT_PEPPER` with at least 32 random bytes each before enabling sales. The exact block is named `NESS BURN — PAID DEVELOPER API MONTH (30 DAYS)` in `.env.example`; copy approved values into the private `.env`, provision the pepper, then restart NESS SUITE. Editing `.env.example` does not modify an already-running server. This price is separate from one-off Burn Month drop purchases. See [M5.3.1.9 technical report](docs/NESS_SUITE_M5_3_1_9_BURN_DEVELOPER_PLATFORM_2026-12-01.md) for the original platform delivery and [M5.3.1.10 runtime hardening report](docs/NESS_SUITE_M5_3_1_10_BURN_API_RUNTIME_HARDENING_2026-12-01.md) for shared rate limiting and updated qualification boundaries. See [M5.3.1.11 Developer Platform UX report](docs/NESS_SUITE_M5_3_1_11_BURN_API_DEVELOPER_UX_2026-12-01.md) for the collapsed workspace structure and current UI qualification results. See [M5.3.1.12 transactional assurance report](docs/NESS_SUITE_M5_3_1_12_BURN_API_TRANSACTIONAL_ASSURANCE_2026-12-01.md) for locked payment-snapshot revalidation, atomic entitlement commits and Burn-ledger backup/restore integrity checks.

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

Overpayment is accepted (`>=` required amount). Payment claims require an intent ID and verified block evidence; the suite-wide TXID ledger is permanent. Malformed/expired intents fail closed. SQLite uses WAL with `synchronous=FULL` for committed payment/entitlement durability. Explorer failures distinguish **offline** (no network) vs **explorer_down** when possible.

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
