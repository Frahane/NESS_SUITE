# NESS SUITE M5.3.1.37 — Permanent Payment Intent Ledger

Date: 2026-12-06

## Root cause

The xPub allocator intentionally retained receiving-address allocations permanently, but the operational cleanup routine deleted `pending` payment intents one hour after expiry. This contradicted the documented 90-day audit retention and removed the product, plan, amount, checkout timestamps and intent-to-address binding while leaving only the allocator's address/index/intent ID.

The confirmed transaction supplied during this investigation was found at:

- TXID: `263e19ca330e021e6fd6c381f54771381f313567597724439265f3e45ea1ac28`
- PrivateNess explorer: `https://ness-explorer.magnetosphere.net`
- Output destination: `gipSjSMW5RKbLzMVJd7N3JnWQNyp8fHTnZ`
- Output amount: 950 NCH
- xPub wallet: `privateness-treasury`, branch 0, index 7
- Allocated intent ID: `A3Q3r1esYu5GczfjcmvmSbN6`

The checkout screenshot instead displayed `2FJrE3eFnKoTKSSpSZyTCyLjwfdDYRn9nor`, which the allocator maps to branch 0, index 8, intent ID `3Qw4LOi_W60y_LkSanoNAL3u`. These are two distinct allocated addresses and two distinct intents. The submitted transaction therefore does **not** satisfy the screenshot's address binding. At the time of the chain audit, the transaction also had one confirmation while the configured minimum was six.

The old intent rows had already been deleted. The allocator cannot reconstruct their product, plan, price or expiry. The new migration preserves these old rows as `legacy_incomplete`; it deliberately does not guess missing commercial metadata.

## Changes

- Added `payment_intent_ledger`, a durable financial-intent evidence store independent of operational row retention.
- Backfilled complete live intent rows and marked allocator-only historical records `legacy_incomplete`.
- Added SQLite triggers to synchronize inserts/updates and record operational purges.
- Expired pending intents are marked `expired` and retained operationally for 90 days; only older terminal records may be pruned after their durable ledger snapshot exists.
- Every product's old-intent lookup uses a consistent, non-disclosing recovery response; incomplete/expired histories fail closed and do not auto-activate.
- Database backup integrity checks enforce ledger completeness, operational parity and allocator/address/path parity.
- Startup reconciliation detects missing ledger entries and blocks on conflicting allocator-to-ledger bindings instead of silently rewriting financial evidence.
- Added `scripts/inspect_payment_intent_snapshot.py` for read-only examination of an older restored SQLite snapshot using intent IDs or receiving addresses.
- Improved `scripts/diagnose_payment_tx.py` to cross-reference outputs with the permanent ledger and to label a manually supplied comparison address accurately.

## Historical recovery

If an encrypted backup or pre-cleanup SQLite copy exists, restore it to a new isolated path (never overwrite the live database) and inspect it:

```bash
mkdir -p "$HOME/ness-recovery"
chmod 700 "$HOME/ness-recovery"
python scripts/backup_database.py restore /private/path/to/backup.nessbak \
  --output "$HOME/ness-recovery/tempmail-before-cleanup.db"

python scripts/inspect_payment_intent_snapshot.py \
  --database "$HOME/ness-recovery/tempmail-before-cleanup.db" \
  --intent-id A3Q3r1esYu5GczfjcmvmSbN6 \
  --intent-id 3Qw4LOi_W60y_LkSanoNAL3u
```

The restore command authenticates the AES-256-GCM backup and its database checksum. The snapshot inspector is read-only. Recovered metadata is evidence for a separate manual reconciliation; it is not automatically imported, credited or activated.

If no pre-cleanup backup exists, the missing product/plan/amount details for these two old intents cannot be reconstructed from the allocator alone. Do not infer them from the 950 NCH output, and do not ask the payer to send another payment. Preserve the TXID and receiving address for manual treasury reconciliation.

## Verification

- Python test suite and Node.js tests are run for this release; see the attached technical report and manifest.
- Unit tests cover retention, trigger synchronization, explicit legacy-incomplete treatment, allocator conflict blocking, backup-integrity checks, and read-only snapshot inspection.
- The actual PrivateNess transaction was previously retrieved by the user's Termux environment. This build environment did not have reliable DNS/network access to independently re-query the live explorer; no live settlement or credit is claimed.

## Financial safety

A chain output to an xPub-owned address proves control/ownership of that allocated address, not which product/plan the payer intended. The payment verifier must continue to require the exact intent-bound address, amount and confirmation evidence. Late or incomplete historical payments require controlled manual reconciliation. No automatic credit or refund is implemented by this change.
