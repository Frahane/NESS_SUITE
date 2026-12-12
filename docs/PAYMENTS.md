# NESS Suite — NCH Payment Implementation Guide

This document describes how NESS Suite verifies plan payments across TempMail, Burn, Storage, SSH, Wormhole, Invoice and NESS Voice. Paid-suite checkout code is wired to allocate and verify an address per payment intent when BIP44 xPub mode is enabled. The default application configuration remains disabled until wallet vectors and PrivateNess runtime compatibility are verified.

Audience: engineers integrating or extending PrivateNess / Fiber / NCH settlement.

Language of the product and this document: **English**.

---

## 1. What is being paid

| Concept | Meaning in this system |
|--------|-------------------------|
| **Coin** | PrivateNess / Fiber family (Skycoin-compatible chain layout) |
| **NCH** | **Coin hours** (time-backed secondary unit), not the base coin balance |
| **Settlement** | User sends a transaction that credits **hours** to the address stored on that payment intent (derived xPub address when enabled; legacy static address only in explicit compatibility mode) |
| **Price** | Integer NCH amounts defined **only on the server** in `config.py` (`TIERS[*].price_nch`) |

The client never decides the amount. The API reads `plan` and looks up `TIERS[plan]["price_nch"]`.

Current default catalogue (overridable via env):

| Plan ID | Label | Price (NCH) |
|---------|--------|-------------|
| `flash` | Flash | 80 |
| `session` | Session | 350 |
| `day` | Day | 900 |
| `week` | Week | 3 200 |
| `month` | Month | 9 000 |

Free plan (`free` / Discovery) never hits the payment path.

---

## 2. Architecture (code-integrated, gated rollout)

```text
  Wallet (user)                    NESS TempMail                     Explorer API
       │                                 │                                 │
       │  1. Request paid intent         │                                 │
       │ ───────────────────────────────►│  Allocate unique /0/index      │
       │                                 │  (xPub mode)                    │
       │  2. Send NCH hours to the       │                                 │
       │     address returned by intent │                                 │
       │ ────────────────────────────────┼────────────────────────────────►│
       │                                 │                                 │
       │  3. Paste txid in UI            │                                 │
       │ ───────────────────────────────►│  3. GET /api/transaction?txid=  │
       │                                 │ ───────────────────────────────►│
       │                                 │ ◄──────────── JSON ─────────────│
       │                                 │  4. Validate hours → address    │
       │                                 │  5. Create/upgrade mailbox      │
       │ ◄──── token + address ──────────│  6. UNIQUE txid anti-replay     │
```

### 2.1 Per-intent receiving address

In xPub mode, `payment_intents.py` derives `/0/index` from the configured depth-3 Account xPub and atomically stores the result in `payment_intents.pay_address`. The verifier later reads that exact stored destination; it never re-derives an address from client input. Each allocated index is permanently consumed, including expired or abandoned intents.

`NCH_PAYMENT_ADDRESS` remains only as an explicit compatibility path when `NCH_XPUB_ENABLED=0`. The default `.env.example` enables xPub mode fail-closed: until the Account xPub derives all three reference addresses exactly and live PrivateNess behavior has been checked, new paid intents are refused.

### 2.2 Explorer list

```bash
NESS_EXPLORER_URLS=https://ness-explorer.magnetosphere.net
NCH_NODE_URL=
```

`NCH_NODE_URL` is an optional preferred PrivateNess Fiber API origin (remote or local; it does not mean a local daemon must be installed). When it is configured, runtime lookup tries its direct `/api/v1/*` contract first and falls back to `NESS_EXPLORER_URLS` if that source is unavailable or does not expose the expected direct API. When it is blank, public Explorers are the normal source. `NESS_EXPLORER_URLS` may contain multiple HTTPS JSON API origins in priority order. Each source must return the required Skycoin/Fiber JSON transaction, block and head contract. No static coin name, ticker or genesis match is required. Once a transaction is found, the verification sequence is pinned to that exact base for the transaction, canonical inclusion block and chain-head proof; it never combines a transaction from one server with a block or head from another. If the selected source cannot provide the required proof, settlement fails closed. **There is no simulated success.**

---

## 3. Explorer reality check (historical observation; re-probe required)

The previous project audit recorded this live probe on 2026-10-31. It was **not repeated during the 2026-11-24 code-hardening pass**, so operators must re-probe before relying on either endpoint:

| Base URL | `/api/health` | Usable as JSON API for this app? |
|----------|---------------|----------------------------------|
| `https://ness-explorer.magnetosphere.net` | **200** application/json, blockchain head + fiber metadata | **Yes — primary** |
| `https://explorer.privateness.network` | **200** but **HTML** SPA shell (not JSON) | **No — not a working API fallback today** |

Implications:

- Failover across configured API origins is implemented, but the second URL **does not currently expose** the same `/api/*` JSON surface.
- If all compatible PrivateNess APIs are down, payment verification returns **503 / explorer is down**, not a fake confirmation.
- Do not put `explorer.privateness.network` in `NESS_EXPLORER_URLS` unless a live probe confirms that its API paths return the required Skycoin-compatible JSON. Its HTML web frontend is not an API failover endpoint.
- `python scripts/inspect_nch_chain.py` remains an optional operator metadata-inspection utility. Its coin labels and genesis output are not prerequisites for payment checkout or settlement. This does not require `NCH_NODE_URL` or a local daemon.

Primary health payload shape (relevant fields):

```json
{
  "blockchain": { "head": { "seq": 2515, "block_hash": "...", "timestamp": ... } },
  "fiber": { "name": "...", "coin_hours_ticker": "NCH" },
  "coin": "ness"
}
```

Transaction fetch used by verification:

```http
GET {explorer}/api/transaction?txid={hex}
Accept: application/json
```

---

## 4. Verification rules (authoritative)

The Skycoin/Fiber explorer schema separates `status.height` (reported confirmation depth) from `status.block_seq` (the inclusion block sequence). The verifier independently computes `head.seq - block_seq + 1` from the same node. Because a new block can be appended between API requests, the computed depth may be greater than `status.height`; a reported depth greater than the independently computed depth is rejected. The inclusion block is fetched twice and its hash/timestamp must remain identical. The chain head may advance, but it cannot move backwards or change hash without advancing sequence.

The TXID must be exactly 64 hexadecimal characters (32 bytes). The returned TXID must match; confirmation flags must be explicit and consistent; the TXID must actually appear in the verbose block body; and output addresses plus the selected asset amount must parse strictly. Missing flags, unknown status, malformed outputs, fractional coin-hours, invalid base-coin precision, or malformed block/head metadata fail closed. Chain identity is source-bound: no static genesis/name/ticker comparison is performed.

Implemented in `verify_fiber_asset_payment_on_chain()`; `verify_nch_payment_on_chain()` remains the legacy NCH wrapper:

1. **Txid format** — normalized lowercase hex; reject implausible lengths early.
2. **Fetch** — `fetch_transaction(txid)` via `_explorer_get`.
3. **Confirmed** — `confirmed=true`, `unconfirmed=false`, `unknown=false`; all three flags must be explicit.
4. **Canonical inclusion and confirmations (mandatory)** — TXID must be explicitly marked confirmed (`confirmed=true`, `unconfirmed=false`) and appear in the canonical verbose block at `status.block_seq`. The same source is queried for chain head before/mid/after verification and the inclusion block is fetched twice; any changing block identity, chain-head rollback or contradictory metadata fails closed. The calculated depth is `head.seq - block_seq + 1`. Default minimum is 1 canonical confirmation for the PrivateNess Skycoin/Fiber Obelisk rail; zero-confirmation/mempool settlement is forbidden. Operators may raise `PAYMENT_MIN_CONFIRMATIONS` to 2 or more for a stricter risk policy.
5. **Intent binding and freshness (mandatory)** — the inclusion block must expose a valid timestamp. That timestamp must be within `PAYMENT_TX_MAX_AGE_SEC` (30 minutes in the supplied example/deployment configuration) and must not precede the server-created payment intent; invoices use their own server-created invoice timestamp. A previously mined transaction cannot be attached to a newly created intent.
6. **Outputs** — parse the intent's explicitly selected Fiber asset field: `hours` for coin-hours or `coins` for base coin, where `dst` equals the server-selected payment address.
7. **Amount** — compare integer atomic units only. Coin-hours are whole integer hours; base coins use six decimal places. The current product catalogue and intents remain NCH/coin-hours-only until an asset code and fixed-point price are persisted on each intent.
8. **Anti-replay and atomic entitlement** — bind each TXID permanently in `used_transactions` to one allowed product and a mandatory payment-intent ID. Claims require a valid block hash, positive inclusion sequence, positive confirmation depth and positive NCH amount. The TXID claim and the entitlement write are committed together in SQLite. A narrow `provisioning_failed` → `provisioning` compare-and-set exists for Storage recovery; a second concurrent retry cannot claim it.
9. **Intent lifetime and immutable late-payment recovery** — every intent must have valid creation/expiry timestamps and a consistent address source. A live `pending` intent can be verified normally. An expired intent may be verified only when the permanent record proves the same intent's complete, unique xPub allocation (wallet, receiving branch, derivation index, address and original product/plan/amount). Under the enforced `source-bound` Fiber policy, an empty `chain_genesis_hash` is intentional and valid only when both the operational intent and permanent ledger are empty; the verifier then pins the TX, canonical block, repeated block reads and chain-head checks to the same configured/allow-listed source. If a genesis hash is present in either record, both records must contain the same valid 64-hex value. One-sided, malformed or conflicting values fail closed. Static/shared, legacy, incomplete or conflicting allocation records remain closed. Expiration never changes the destination, amount, product or plan and never permits a new transfer to an old address. Missing, malformed or inverted timestamps fail closed.
10. **Durability** — SQLite connections use WAL with `synchronous=FULL` so a committed payment claim and entitlement are not traded for the lower write latency of `NORMAL` durability.

Failure modes returned to the client:

| Situation | HTTP | Notes |
|-----------|------|--------|
| Bad plan / free plan | 400 | |
| Malformed txid | 400 | |
| Rate limit | 429 | Composite IP + Device-ID |
| Address taken (custom full) before chain | 409 | Pre-check — user not charged |
| Explorer all down / non-JSON | 503 | `explorer_ok: false` |
| Tx not found | 404 | After all mirrors |
| Insufficient hours / wrong address / unconfirmed | 402/400 | On-chain reject |
| Replay | 409 | |
| Paid but mailbox allocation failed | 500 | Logged `[PAY] CRITICAL` + txid |

### 4.1 Pre-chain guards (commercial safety)

Before calling the explorer:

- Reject if the TXID already exists in the permanent suite-wide `used_transactions` ledger or a legacy product entitlement table.
- If creating a **new** mailbox with **full** custom local-part, reject if address already exists (**409**).

After a successful on-chain result:

- Retry address allocation up to 5 times on `IntegrityError`.
- On persistent failure → **500** with txid for manual recovery (not silent loss without a log).

### 4.2 Upgrades

If the client sends an existing mailbox `token`:

- Load mailbox by **public_token** (opaque).
- **Refuse downgrade** if the paid plan’s `price_nch` is lower than the current plan’s price.
- Else update `plan`, `expires_at`, `max_messages`.

---

## 5. Database tables involved

| Table | Role |
|-------|------|
| `mailboxes` | Address, plan, expiry, `public_token`, capacity |
| `subscriptions` | One row per successful payment; **UNIQUE** `transaction_hash` |
| `payment_intents` | Operational server-side intent (15-minute payment window); expired rows are retained for 90 days |
| `payment_intent_ledger` | Permanent financial-intent history: receiving address, product/plan/amount binding, lifecycle state and xPub derivation; survives operational pruning |
| `used_transactions` | Permanent TXID replay ledger, with product/intent binding and chain inclusion metadata |

Mailbox public API uses `public_token` only — never sequential integer IDs.

---

## 6. Client flow (UI)

1. User selects a paid plan → the server creates an intent and the modal displays the exact `pay_address` returned for that intent plus the server-calculated NCH amount.
2. User pays from any compatible wallet (PrivateNess Network / Fiber).
3. User pastes **transaction hash** → `POST /api/payment/verify` with `plan`, `tx_hash`, optional `token`, optional `custom_local`, and `X-Device-Id`.
4. On success, UI stores `token` + address in `localStorage` and starts inbox polling.

QR and copy helpers are UX only; they do not change verification rules.

---

## 7. Unique payment addresses (xPub) — integrated, gated rollout

### 7.1 Runtime contract

`payment_intents.py` is now the single service for creating paid product intents. In xPub mode it starts `BEGIN IMMEDIATE`, allocates the next external address from the depth-3 Account xPub, inserts the allocator row, and persists the same address plus wallet/branch/index metadata in `payment_intents`. The allocator reservation and intent are one SQLite transaction. An allocated address is never recycled.

Integrated creation and verification paths:

| Product | Intent creation | Verified destination |
|---|---|---|
| TempMail | `POST /api/payment/intent` | stored `payment_intents.pay_address` |
| Burn | `POST /api/payment/intent` | stored `payment_intents.pay_address` |
| Storage | `POST /api/payment/intent` | stored `payment_intents.pay_address` |
| SSH Access | `POST /api/ssh/intent` | stored `payment_intents.pay_address` |
| Wormhole | `POST /api/wormhole/intent` | stored `payment_intents.pay_address` |
| NESS Voice | `POST /api/voip/payment-intent` | stored `payment_intents.pay_address` |

The checkout UI obtains its destination only from the matching intent response. It does not fall back to a global static address if intent creation fails. Discovery/status APIs do not advertise the shared destination as a valid new checkout destination.

NESS Pay merchant invoices are deliberately separate: `invoice.py` verifies against the merchant's `pay_to_address`, never the suite treasury xPub.

### 7.2 Configuration and modes

```dotenv
NCH_XPUB_ENABLED=1
NCH_ACCOUNT_XPUB=<depth-3 account xpub>
NCH_XPUB_WALLET_ID=privateness-treasury
```

The project archive contains no user xPub. The Account xPub is supplied via the deployment `.env` and is privacy-sensitive even though it cannot spend. No seed, mnemonic or xprv belongs on the application server.

- `NCH_XPUB_ENABLED=1`: every newly created intent must receive a derived address. Missing/invalid key, missing `bip_utils`, allocation failure or DB constraint failure blocks the intent. There is **no** fallback to `NCH_PAYMENT_ADDRESS`.
- `NCH_XPUB_ENABLED=0`: an explicitly marked `address_source='legacy'` intent uses the old static address for staged rollout/compatibility. This is not unique-address settlement. Existing intents continue to be verified against their stored `pay_address`.

### 7.3 Key-intake and validation blocker

The Account xPub string re-pasted in the 2026-11-24 conversation failed Base58Check and must be re-exported/copied. The receiving-branch candidate decoded to 83 bytes and the change branch could not be linked to the invalid Account candidate; those branch xPubs are optional supplemental inputs, not production requirements. An earlier audit note claiming a valid linked tree is withdrawn. No key string was written to source or tests.

The actual `/0/0`, `/0/1`, `/0/2` derivation against the three wallet-address vectors is also pending because `bip_utils==2.9.3` could not be installed in the offline build environment. The pinned library remains the production derivation dependency; no curve arithmetic has been added to the application.

### 7.4 Expiration and late-payment evidence

- A 15-minute payment window controls whether an intent can be settled automatically. It does not authorize deletion of the address/price/product evidence.
- Cleanup now changes expired `pending` intents to `expired` and retains the operational row for 90 days. The permanent `payment_intent_ledger` mirrors inserts and updates via SQLite triggers and retains the complete snapshot after the operational row is pruned.
- The ledger is backfilled from existing `payment_intents` rows. For legacy xPub allocator entries whose operational intent was already deleted by earlier cleanup, it creates a `legacy_incomplete` record containing only the allocator facts (wallet, branch, index, address, intent ID and allocation time). Product, plan and price are deliberately left unknown; they must not be inferred from the received amount.
- A complete expired xPub intent can be reloaded by its original intent ID and verified against its original immutable address and price. This is a verification retry, not automatic crediting: all normal canonical-chain, destination, amount, six-confirmation, intent-age and TXID anti-replay controls still apply. Static/shared, legacy, `legacy_incomplete`, malformed or conflicting historical records remain ineligible and require explicit operator reconciliation.
- The xPub allocator remains permanent and never recycles an index. A chain output to a previously allocated address is not, by itself, sufficient to select a product or activate a service.
- `scripts/inspect_payment_intent_snapshot.py` can inspect a verified, restored SQLite backup read-only by intent ID or receiving address. Restore encrypted backups to a new isolated path; never overwrite the live DB. Recovered metadata is evidence for manual reconciliation only and is not automatically imported or credited.
- Startup reconciliation repairs missing ledger mirrors from existing operational/allocator rows. If an existing ledger binding conflicts with the immutable xPub allocator address/path, startup fails closed rather than silently changing financial evidence.

### 7.5 Remaining production gates

- Corrected Account xPub; `/0/0`, `/0/1` and `/0/2` must match all three wallet vectors exactly. Optional branch hierarchy checks may be run separately.
- Install and run the pinned BIP32 dependency in a controlled environment.
- Live validate PrivateNess transaction, block, head and output schemas.
- Build persistent late-payment/reorg monitoring and reconciliation; verification-time block rechecks are not a persistent watcher.
- Define and test treasury sweeping/key custody for the many derived deposit addresses.
- Add an independent node/quorum strategy and durable reconciliation for Storage external backend side effects.
- Keep NESS Voice package sales hard-locked until its specific end-to-end acceptance review.

The application and `.env.example` default is `NCH_XPUB_ENABLED=1`; an empty/invalid key blocks paid-intent creation. Deployment scripts validate the Account xPub against all three wallet reference addresses before writing the protected configuration. This code integration is not yet production-activated. See `docs/NCH_XPUB_PAYMENT_INTENT_INTEGRATION_2026-11-24.md` for implementation and test details.


### 7.5 Canonical confirmation policy for PrivateNess Fiber

The default `PAYMENT_MIN_CONFIRMATIONS=1` requires a confirmed transaction in a canonical block; it does not accept a mempool-only transaction. Before settlement the verifier binds the transaction to one chain source, checks the exact TXID in the inclusion block, fetches that block twice, checks the chain head before/mid/after, rejects inconsistent metadata or a changing block, and verifies the exact intent destination and amount. Operators can raise the depth to `2` or more. `0` is never accepted. This setting is specific to the PrivateNess Skycoin/Fiber rail and must not be copied to unrelated chains without a chain-specific finality review.

### 7.6 Checkout continuity across reloads and application restarts

M5.3.1.38 adds an explicit checkout identity that is created and persisted by the browser **before** the first intent request. The identity is 256-bit random material generated by Web Crypto. It is stored with its product, operation scope and resource context in `localStorage`; the resource context is part of the storage key, so separate mailboxes, storage objects, BURN drops and Wormhole tools cannot overwrite one another’s recovery pointers even when they use the same plan. The TXID is saved as the user enters it. A storage failure or corrupted record blocks checkout instead of silently generating a replacement key.

The server binds `product + checkout owner + SHA-256(checkout key)` to exactly one intent, plan and server-priced amount in `payment_checkout_keys`. The raw browser key is not stored in that table. The mapping is permanent and transactional with the original intent/address allocation. Repeating the request with the same key returns the same intent/address/status; a changed plan or amount is a 409 binding conflict. A new intent requires a genuinely new commercial operation and a new checkout key. Replaying an existing checkout bypasses current treasury/explorer discovery because it must retrieve the original decision, not allocate a new address.

The browser uses the shared `NessPaymentCheckout` runtime across TempMail, NESS Storage, NESS BURN, NESS SSH, Wormhole and the NESS BURN Developer API. Fulfillment receipts bind the exact intent, product, owner, resource and TXID so a lost verification response can be retried without a second entitlement or an alternate TXID. NESS Voice has the continuity client/runtime wired, but package sales remain hard-locked and are not an enabled production checkout.

| Surface | Continuity / address policy |
|---|---|
| TempMail | Stable intent and unique xPub address per checkout; same TXID can be retried after reload |
| NESS Storage | Stable purchase/renewal intent; replayed successful fulfillment returns the same resource receipt without uploading again |
| NESS BURN | Stable publish/renewal intent; paid replay returns the exact drop; E2E link key stays client-side and is stored only encrypted in NESS Vault |
| NESS SSH | Stable per-device plan intent; same TXID/receipt replay, no replacement address on reload |
| Wormhole | Stable per-tool intent; exact license result replay |
| BURN Developer API | Stable per-device/license subscription intent; pending license recovery secret is encrypted at rest and destroyed on activation |
| NESS Voice | Shared checkout continuity code is prepared, but sales are disabled; no production purchase claim |
| NESS Pay / Invoice | Separate merchant-created invoice flow. The merchant's configured pay-to address remains authoritative; this flow does not use the suite treasury xPub allocator |

The browser key is a recovery handle, not proof of payment or authorization to change ownership. The server still validates the device/owner binding, intent, original plan/amount/address, TXID, chain proof and configured non-zero canonical confirmation threshold (one by default for the PrivateNess Fiber rail). Clearing browser data, changing browser profile/device identity, or losing the encrypted NESS Vault can remove client-side recovery material; support must not guess an intent from a similar amount or another service's address.

For BURN in link-encryption mode, the share key is generated and saved encrypted in NESS Vault before the paid upload. It is never sent to the server. A pre-existing paid link-mode drop created before this safeguard may not have a recoverable client share key; the UI now disables sharing and states the limitation rather than producing a dead link.

## 8. Local development notes

- Verification always hits **real** explorers. There is **no** `DEV_BYPASS_PAYMENT` in this tree.
- To test activation you must send **real NCH** (or use a test treasury you control) and a real txid.
- SMTP reception testing is independent of payment (direct `smtplib` to the local port).

Environment variables (payment-related):

```bash
# Required only when NCH_XPUB_ENABLED=0 (legacy mode)
NCH_PAYMENT_ADDRESS=...
NESS_EXPLORER_URLS=https://ness-explorer.magnetosphere.net
PAYMENT_TX_MAX_AGE_SEC=1800
PAYMENT_MIN_CONFIRMATIONS=1
EXPLORER_TIMEOUT_SEC=12
PRICE_FLASH_NCH=80
PRICE_SESSION_NCH=350
PRICE_DAY_NCH=900
PRICE_WEEK_NCH=3200
PRICE_MONTH_NCH=9000
```

---

## 9. Security properties (payment path)

- Server-side prices only
- Opaque mailbox tokens (no IDOR via sequential ids)
- Permanent suite-wide TXID anti-replay with product + intent binding
- Payment claims refuse missing or malformed chain evidence and require a mandatory intent binding
- Same-explorer canonical block inclusion and stable inclusion-block recheck
- Confirmation depth independently calculated from chain head and block sequence
- Inclusion-block timestamp bounded by freshness policy and payment-intent creation time
- Strict payment-intent lifetime enforcement across mail, Burn, Storage, SSH, Wormhole and Voice
- SQLite WAL with `synchronous=FULL` durability
- Payment claim and database entitlement updates are committed in one SQLite transaction
- Rate limit on verify: IP + Device-ID
- No trust in client-supplied “amount received”
- Explorer failure → hard fail (503), never soft-success
- Downgrade of an active higher plan via a cheaper payment is rejected

Remaining product/ops risks:

- Legacy shared-address deployments reduce invoice-level privacy and complicate support matching without txid; newly created xPub-mode intents use unique addresses.
- A single working JSON explorer remains an availability and trust concentration risk; a second independent node is not a substitute for consensus and is not yet wired as an independent verifier.
- Storage backends can have external side effects outside SQLite; the local database claim is atomic, but external backend reconciliation/orphan cleanup remains an operations task.
- Reorg safety here is a verification-time double-read, not a persistent background reorg monitor or rollback workflow. A deeper reorg after activation is not automatically reversed.
- Per-intent xPub address allocation and destination verification are wired into the six paid-suite checkout families, but remain disabled by default until wallet-vector and live-network gates pass. NESS Voice sales are separately hard-locked.

---

## 10. File map

| File | Payment-related responsibility |
|------|--------------------------------|
| `config.py` | `NCH_PAYMENT_ADDRESS`, explorer URLs, tier prices |
| `app.py` | explorer pinning, block/head verification, confirmation and timestamp policy, permanent TXID ledger, `/api/payment/verify`, durable SQLite connection setup |
| `payment_security.py` | fail-closed payment-intent timestamp and expiry validation |
| `nch_xpub.py` | watch-only BIP32/Skycoin derivation, wallet hierarchy validation and transactional address allocator |
| `static/js/app.js` | Pay modal, copy/QR, submit tx hash |
| `templates/index.html` | Bootstrap injects plan catalog; the checkout destination comes from the created payment intent |

---

## 11. Summary for implementers

**Code path:** paid-suite checkout intent creation and verification are wired to per-intent addresses for TempMail, Burn, Storage, SSH, Wormhole and the locked Voice purchase flow. With `NCH_XPUB_ENABLED=1`, each new intent receives a unique, monotonically allocated `/0/index` address and verification uses that intent's stored destination. With the default `NCH_XPUB_ENABLED=1`, new intents require a derived address; the legacy shared treasury address is reachable only after an explicit `NCH_XPUB_ENABLED=0` opt-out and a configured `NCH_PAYMENT_ADDRESS`.

**Activation:** remains blocked. The xPub strings re-pasted in the 2026-11-24 session failed strict structural validation; the pinned BIP32 derivation package was unavailable in the offline build environment, and actual wallet-vector derivation and live PrivateNess endpoint validation remain pending. No payment simulation is used.

**Fallback explorer URL:** listed for resilience; **as of the last probe it serves HTML only** and does not participate usefully in verification.

---

*Document aligned with the NESS Suite multi-file tree. If code and this guide diverge, trust the code paths named above and update this file in the same change set.*


### Customer-facing verification outcomes

The checkout treats an HTTP response as an application result, never as a network outage. Only a request that receives no HTTP response (`status 0`) is presented as a connectivity failure. Business rejections use stable response codes so the UI can distinguish a transaction that is not yet confirmed, a confirmation-depth delay, an address mismatch and an insufficient amount. These outcomes never activate the service or consume the payment intent. A retryable confirmation delay must reuse the same transaction hash; the customer must not submit another transfer.

The primary checkout accepts exactly 64 hexadecimal characters from the wallet. It does not ask customers to add or interpret serialization prefixes. The server retains normalization compatibility for existing integrations, but that detail is not part of the customer workflow.
