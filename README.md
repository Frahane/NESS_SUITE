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

NESS SUITE is presented through a shared installable application and one origin-wide Service Worker. The existing installed-app identity and `/voip` launch target are preserved; `/suite` is an additional dashboard. NESS Voice is free by default; `NESS_VOIP_PREPAID_REQUIRED=1` is a separate, explicit operator decision and does not bypass the purchase-binding safety gate. Push notifications are opt-in per device and service, generic by design, and only emitted after the corresponding server-side event commits. See [the PWA continuity and notification contract](docs/NESS_SUITE_PWA_CONTINUITY_AND_NOTIFICATIONS.md).

Call history is independently scrollable and supports identity-scoped removal without deleting the append-only service audit record. Caller cancellation before media connection is recorded as `cancelled`, distinct from ending a connected call. The xPub intake and NCH payment release gate are documented in [the history and xPub audit](docs/NESS_VOICE_HISTORY_AND_XPUB_AUDIT_2026-11-24.md) and [the payment-intent integration report](docs/NCH_XPUB_PAYMENT_INTENT_INTEGRATION_2026-11-24.md).

NESS Voice keeps secondary guidance, wallet details, minute packages and the contact manager collapsed until requested. The wallet summary keeps server-reported available call time visible, and contact lists become independently scrollable when at least three entries match the active view. Presence uses expiring per-device leases, while the contact book displays coarse availability. Invitation creation and acceptance are idempotent, the database enforces one active call per identity, and call control is bound to the owning device/tab. Recovery reconciles server sessions, records append-only lifecycle events, settles only server-confirmed media time and releases unused reservations atomically; a browser reload does not claim to resume a destroyed WebRTC peer connection. See [the continuity invariants](docs/NESS_VOICE_CONTINUITY_ENGINE.md).

Paid activations settle **on-chain**. There is no simulated payment path in production.

---

## Design principles

1. **Sovereign reception** — inbound SMTP is in-process (`aiosmtpd`). Unregistered recipients are dropped with `250` (no bounce, no enumeration, no backscatter).
2. **Pay for capacity, not identity** — graduated plans; settlement in NCH on PrivateNess / Fiber.
3. **Opaque tokens** — APIs use high-entropy `public_token` values, never sequential IDs.
4. **Cross-product anti-replay** — every accepted `tx_hash` is claimed once in `used_transactions` via `_claim_tx`; reuse across products is rejected.
5. **Payment intents** — before paying, the client obtains a short-lived `intent_id`. When `NCH_XPUB_ENABLED=1`, the server atomically reserves a unique watch-only BIP44 receiving address and binds it to that intent; verification uses only the stored intent address. If xPub mode is disabled, the explicitly marked legacy static-address path remains in use. An intent ID alone is not treated as cryptographic buyer binding.
6. **Fail closed on explorers** — if explorers are unreachable, verification returns an explicit offline / explorer-down error. Confirmations are never invented.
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

## Architecture

```text
  Browser / installed NESS SUITE PWA ──► HTTP (Flask)
                │
                ├── app.py          TempMail + shared helpers (claim, rates, explorers)
                ├── payment_intents.py  atomic intent + per-intent address reservation
                ├── nch_xpub.py    watch-only BIP32/Skycoin address derivation + allocator
                ├── burn.py         Burn routes (register)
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
  Explorers ──► NESS_EXPLORER_URLS (failover, cached probe)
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
- **Not** a permanent archive — use Storage for private retention, Burn for handoff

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
| `NESS_EXPLORER_URLS` | Comma-separated explorer bases (failover) |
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
bip_utils==2.9.3
```

No frontend framework. Optional: explorer connectivity only (HTTPS outbound).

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



## NESS SUITE shared Push notifications

NESS SUITE uses one root-scoped Service Worker for NESS Voice incoming-call wake-ups and generic business-event notifications from TempMail, Burn, NESS Pay, and SSH Access. The installed app retains its `/voip` launch target and exposes `/suite` as an additional dashboard; each product page loads the same runtime and notification settings. Push is opt-in independently for each device and service. No notification permission is requested on page load, and no separate notification SaaS is required.

Business notifications are emitted only after the corresponding server-side operation reaches its committed state. Push payloads contain an opaque event identifier, an allow-listed service/event classification and expiry, not message subjects, payment amounts, invoice details, private keys, or document names. Push is best-effort delivery, never durable inbox storage and never proof that a user saw an event. The Service Worker independently allow-lists each event and derives its copy and destination locally; the destination page must fetch authoritative state.

### Operator configuration

Install dependencies from `requirements.txt`, run `python scripts/generate-voice-push-keys.py` in a protected operator directory, and configure `NESS_VOIP_VAPID_PUBLIC_KEY`, `NESS_VOIP_VAPID_PRIVATE_KEY` (protected filesystem path to the generated PEM private key), and `NESS_VOIP_VAPID_SUBJECT` (`mailto:` operator contact), and `NESS_VOIP_PUSH_STORAGE_KEY` (32-byte base64url key used to encrypt stored subscription auth secrets). Keep all private keys outside source control and back them up securely. Serve the application over HTTPS (localhost is suitable for local development, but not remote-device testing).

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

The watch-only BIP32/Skycoin address derivation and SQLite allocator are connected to payment-intent creation and intent-bound verification for TempMail, Burn, Storage, SSH, Wormhole and NESS Voice. `NCH_XPUB_ENABLED=1` is the fail-closed default. The Account xPub was re-supplied on 2026-11-25 and passed structural Base58Check/extended-key checks in-session; no xPub string is embedded in this archive. The deployment `.env` must still be configured, and the real BIP32 `/0/0..2` derivation-vector run plus live PrivateNess acceptance remain pending because the pinned `bip_utils` runtime was unavailable in the audit environment. Receiving/change branch xPubs remain optional supplemental checks. See `docs/NCH_XPUB_PAYMENT_INTENT_INTEGRATION_2026-11-24.md`.


## NESS Suite Console (merged from Jeff build)

- Open `http://127.0.0.1:5000/console` for the OSI-layer dashboard.
- Local probes are read-only and private by default (`CONSOLE_PUBLIC_PROBES=0`).
- Controls are **disabled by default**, including for existing installations that have no setting (`CONSOLE_CONTROL=0` is the safe default). Explicitly set `CONSOLE_CONTROL=1` only after a separate security review. The current integration intentionally does not enable control operations.
- The entropy analyzer and console assets are included from Jeff’s archive.

### Android drawer border correction (2026-11-25)

The shared drawer now removes decorative borders from repeated links, drawer controls and badges while preserving rounded corners, focus outlines, icon-tile borders and the outer drawer frame. Background tints replace the removed hairlines. See `docs/ANDROID_DRAWER_BORDER_DIAGNOSIS_2026-11-25.md` for the diagnostic evidence, scope and limitations. The temporary diagnostic helper is archived under `docs/diagnostics/` and is not loaded by the application.
