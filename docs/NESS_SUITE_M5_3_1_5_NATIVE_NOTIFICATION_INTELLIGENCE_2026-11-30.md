# NESS SUITE — M5.3.1.5

## Native Notification Intelligence & Operational Reliability

**Parent:** M5.3.1.4D — Native Delivery Race & Token Lifecycle Hardening  
**Scope:** Native Suite notifications only; no change to NCH/xPub/payment authority or Native WebRTC media ownership.

## Executive result

M5.3.1.5 closes three lifecycle defects found during the D-line audit and adds a privacy-safe, operator-invoked diagnostics and reconciliation toolchain.

The implementation is intentionally conservative: it does not send test pushes, call FCM/APNs, invent consent, reactivate registrations, or mutate a token registration when decryption fails ambiguously. Reconciliation is dry-run by default. Applying changes requires an explicit flag and a verified SQLite backup.

## 1. Audit findings and corrections

### 1.1 Consent could be withdrawn and then re-enabled before the dispatcher observed the withdrawal

Previously, dispatch-time consent checks only examined the latest active service list. A queued event could remain `pending` while a user disabled a service, then become eligible again if the service was re-enabled before the dispatcher ran.

Correction:

- Registration updates now compare the prior active consent set with the newly signed set inside the same `BEGIN IMMEDIATE` transaction.
- Every `pending` or `sending` event for a removed service is permanently moved to `suppressed`.
- The lease token and lease deadline are cleared so an old worker cannot finalize the event.
- Re-enabling a service later cannot resurrect events queued before withdrawal.
- A fresh registration after revocation/invalidity suppresses any stale pending events left by an older grant. Only events enqueued after the fresh grant remain eligible.
- A malformed prior consent document fails closed and causes pre-existing queued service events to be suppressed.

A provider request already submitted before consent withdrawal cannot be recalled. The database state remains suppressed and a late provider acceptance remains an operational race, not proof that the alert was recalled.

### 1.2 `opened` was implicitly recorded as `received`

The acknowledgement route populated `received_at` for both acknowledgement types. That fabricated an application `received` callback when only an `opened` callback was supplied.

Correction:

- `received` sets only `received_at`.
- `opened` sets only `opened_at`.
- The upsert preserves either timestamp independently.
- No OS-presentation or human-attention claim is introduced.

### 1.3 Expired events could be extended to a one-second provider message

The dispatch path used `max(1, remaining_ttl)`. If an event expired between the preflight gate and the TTL calculation, the provider request could still be sent with a one-second TTL.

Correction:

- Remaining TTL is floored to whole seconds.
- A remaining TTL of zero prevents provider submission and records the event as expired.
- The native client still independently enforces `expires_at`; provider TTL is not the authorization boundary.

## 2. Operational diagnostics

New module:

```text
native_suite_operations.py
```

It evaluates server-side observable facts without exposing raw identifiers or secret material.

### Registration checks

- Paired-device existence and active state.
- Wallet, platform, app identifier and provider coherence.
- Service-consent JSON integrity and allowlist membership.
- Token envelope decryptability when the configured key is available.
- Provider token syntax and SHA-256 hash agreement after successful decryption.
- Provider acceptance recency.
- Runtime readiness for FCM and APNs when the CLI is run.

A decryption failure is reported as ambiguous because it can indicate either ciphertext corruption or an operator deploying the wrong storage key. It is never auto-revoked by reconciliation. A hash/format mismatch is reported only after successful decryption and can be quarantined safely.

### Outbox checks

- Expired but unsettled events.
- Missing or expired sending leases.
- Queue entries without an active paired device/registration.
- Events whose service is no longer selected.
- Event types outside the server allowlist.
- Dead-letter volume and pending backlog older than 15 minutes.

### Receipt checks

- Orphan receipts are detected.
- The existing outbox retention is 14 days while receipts are retained for 30 days. Because native events have a maximum seven-day TTL, a receipt older than seven days can legitimately outlive its event row after the 14-day outbox cleanup. Such a receipt is classified as expected retention, not a data-integrity incident.
- Recent orphan receipts remain warnings for operator investigation.

### Privacy properties

The report contains only short SHA-256 fingerprints, service/provider classifications, state counts and fixed finding codes. It does not emit device IDs, wallet IDs, tokens, ciphertext, APNs topics, IP addresses or raw exception messages.

The diagnostics do not claim that the server can observe device battery state, OS notification presentation or human attention. No native device heartbeat currently proves those conditions.

## 3. Explicit reconciliation

The reconciler can plan or apply only deterministic corrections:

- Revoke/quarantine a registration whose paired device is missing/inactive or whose wallet/platform/app/provider binding disagrees.
- Mark a registration invalid when its consent document is malformed.
- Mark a registration invalid when a successfully decrypted token has invalid provider syntax or a SHA-256 mismatch.
- Suppress queued events when registration/device authorization is absent or the service consent is no longer present.
- Mark expired events `expired`.
- Recover an abandoned sending lease to `pending` if attempts remain, otherwise `dead`.
- Dead-letter a `pending` event that has already exhausted the retry budget, rather than allowing it to remain stranded or be picked up again.
- Clear stale lease metadata attached to `pending` rows without inventing another attempt.
- Clear obsolete lease metadata during these state transitions.

It does **not**:

- Re-enable a registration.
- Add a service to consent.
- Change a wallet/device pairing.
- Retry a provider call directly.
- Re-encrypt tokens under a newly generated key.
- Revoke on ambiguous token decryption failure.

Every applied action is written to `ness_native_suite_ops_audit` with a random operation ID, a hashed resource fingerprint, fixed finding codes and non-sensitive state/count metadata. Audit retention is 90 days.

## 4. Operator commands

From the project root:

```bash
python scripts/native_suite_ops.py diagnose
python scripts/native_suite_ops.py reconcile
```

The second command is a read-only dry run. Applying repairs requires a new backup destination:

```bash
python scripts/native_suite_ops.py reconcile --apply \
  --backup /secure/ness-before-native-suite-reconcile.sqlite3
```

The script opens the live database and acquires `BEGIN IMMEDIATE` before reading repair candidates. While that write lock is held, it creates an exclusive mode-0600 backup through SQLite's online backup API and verifies `PRAGMA integrity_check`. Only after the backup succeeds does it calculate and apply repairs in the same transaction. This prevents a concurrent writer from changing consent or lease state between the rollback snapshot and the repair. Any backup/verification failure rolls the live transaction back.

Repository hygiene audit:

```bash
python scripts/native_suite_repo_audit.py --root .
```

This checks the current Git index for sensitive paths and complete-line PEM private-key boundaries and tests representative ignore/preserve contracts. Inline source-code marker strings are not treated as leaked key material. It does not scan prior Git commits, and it never rewrites the repository. If a secret was committed historically, rotate it and use a separately reviewed history-rewrite procedure.

## 5. Git hygiene

Updated:

```text
.gitignore
native/.gitignore
```

Additional exclusions cover local token/credential JSON, APNs AuthKey naming, Firebase debug logs, local secret/credential directories, Android signing/build artifacts, Apple generated outputs and compiler coverage/profiling outputs.

Examples and reproducible source inputs remain trackable, including `.env.example`, requirements/lock files, native manifests/project files, source, tests, reports and documentation.

Important: `.gitignore` does not untrack previously committed files. The new repository audit inspects the current index when run inside a real Git worktree. This delivery archive has no `.git` directory, so the actual historic/current user repository index cannot be inspected from this archive.

## 6. Schema change

Additive table created by the existing notification schema initialization:

```text
ness_native_suite_ops_audit
```

Columns:

```text
audit_id
operation_id
action
finding_code
resource_fingerprint
occurred_at
metadata_json
```

No existing financial, identity or notification tables are rebuilt. There is no destructive migration.

## 7. Verification

- Python suite, excluding the one non-collectable Burn quota module: **339 passed, 2 skipped, 79 subtests passed**.
- Node native suite: **51 passed, 0 failed**.
- Focused Native Suite operations, CLI, repository-audit and notification-hardening tests: **25 passed** (included in the Python total above).
- Python syntax compilation: passed for modified modules and new scripts/tests.
- Git-index audit in a temporary repository after `git add -A`: **302 tracked files, zero findings**; 19 sensitive/generated paths ignored and 8 required source/example paths preserved.
- ZIP integrity and SHA-256: checked after packaging.

The complete Python collection still stops at `tests/test_burn_download_quota.py` because `werkzeug.test` is absent from this environment. The successful Python run explicitly excludes only that module; it is not represented as a complete unqualified run.

## 8. Qualification boundary

Not performed in this environment:

- Android Gradle build or Android 10 device install.
- iOS Xcode build/signing or physical iPhone qualification.
- Real FCM/APNs provider sends.
- Real Android Keystore/Apple Keychain signature round-trips.
- OS notification presentation verification.

The diagnostics and reconciliation code is server-side source and automated-test qualified here. It is not a substitute for physical FCM/APNs qualification.

## 9. Preservation invariants

The following remain unchanged:

```text
nch_xpub.py
payment_intents.py
payment_security.py
```

Native WebRTC remains intentionally disabled for production media ownership:

```javascript
nativeWebRTCMedia = false;
```

```text
engine=native -> HTTP 403
```

PushKit remains exclusive to genuine NESS Voice calls. Native Suite iOS service alerts remain ordinary APNs alerts.

