# NESS SUITE — M5.3.1.4D

## Native Delivery Race & Token Lifecycle Hardening

**Base:** M5.3.1.4C — Native Service Notification Delivery Receipts  
**Date:** 2026-11-30  
**Scope:** Native Suite FCM/APNs outbox concurrency, revocation ordering, retry recovery, provider TTL, Android FCM token rotation.

---

## 1. Executive result

M5.3.1.4D fixes two lifecycle defects found by adversarial review of the M5.3.1.4C delivery path:

1. A late dispatcher worker could overwrite `suppressed` after a concurrent device/service revocation and incorrectly set the event back to `provider_accepted`.
2. Android's Firebase `onNewToken()` refreshed the NESS Voice registration but did not explicitly schedule the separate Native Suite registration. A rotated FCM token could therefore leave the ordinary product-alert registration bound to the old token until another unrelated registration trigger.

The native outbox now uses fenced lease tokens, performs a final authorization read immediately before provider submission, preserves revoke/expiry state against late completions, and bounds retries even when a worker crashes after claiming an event. Android token refresh schedules both independent registration paths. Provider TTLs no longer receive a 60-second minimum that could extend a nearly expired business event.

No notification is reported as OS-presented or human-read by these changes.

## 2. Critical race: revocation versus provider completion

### Previous failure mode

The dispatcher committed a `sending` claim, released the database lock, called FCM/APNs, and then updated the outbox using only `event_id`. A concurrent revoke could set the event to `suppressed`, but a late worker could subsequently overwrite that state with `provider_accepted`.

That was an unacceptable lifecycle race: a revoked event must not be resurrected by an older worker.

### Correction

The native outbox now has an additive `lease_token` column and index:

```sql
lease_token TEXT
```

Every claim receives a fresh, unpredictable token. State transitions by the dispatcher require the same event, `sending` state, and lease token. A worker whose lease was reclaimed, cleared by revocation, or expired cannot complete the newer owner's work.

Immediately before provider submission, the dispatcher re-reads the event, current registration, paired device, provider/platform binding, app identity, current service consent, event expiry, and lease ownership under a short SQLite write transaction. The external HTTP request remains outside the database transaction.

After the provider call, the result is recorded in the attempt journal. The outbox and registration are updated only while the worker still owns the same live lease and the registration/device remain active.

If the provider accepts a request but a revoke commits while that request is already in flight, the final state remains `suppressed`; the attempt journal records `accepted_after_suppressed`. A provider request already submitted cannot be recalled. The server does not misrepresent the event as deliverable after revocation.

The client-side consequence is platform-specific. Android uses data-only FCM for these Suite alerts, so its application callback can re-check local consent and expiry before creating a local notification. Ordinary iOS APNs alerts are different: when the app is backgrounded, iOS may present an alert directly without first running the application delegate. Therefore an APNs alert already accepted by Apple before a revoke can still be displayed after that revoke. This milestone does **not** claim immediate suppression of an already-submitted, OS-rendered iOS alert. Eliminating or narrowing that residual window requires a separate iOS notification-service-extension / presentation-policy design and physical-device qualification; changing to silent pushes would trade away guaranteed alert presentation and is not silently substituted here.

This is the strongest honest server-side boundary available without holding a database write lock across a provider network request. The in-flight provider window remains an explicitly documented delivery limitation, not a false security guarantee.

## 3. Crash recovery and bounded retries

Expired `sending` leases are now recovered with explicit terminal handling:

- Expired business event → `expired`.
- Abandoned lease at or beyond the retry budget → `dead`.
- Abandoned lease below the retry budget → `pending` with its lease token cleared.

This prevents a worker crash after claim from bypassing the configured retry ceiling indefinitely.

The existing retry policy remains bounded by `_NATIVE_SUITE_MAX_ATTEMPTS`; the finalizer is lease-fenced and clears both `lease_until` and `lease_token` on every terminal/retry transition.

A provider-declared invalid token invalidates only the matching active registration and suppresses other queued events for that installation. It cannot overwrite a concurrent revoke because registration updates are conditional on `state='active'` and outbox completion is fenced.

## 4. Android FCM token rotation

`IncomingCallMessagingService.onNewToken()` now schedules both:

```java
NativePushRegistrar.schedule(getApplicationContext());
NativeSuiteNotificationRegistrar.schedule(getApplicationContext());
```

The two registrations remain separate server grants. Both use the shared durable `NativePushRegistrationJob`, which re-reads the current Firebase token rather than persisting the raw token in application preferences.

The Suite scheduler is opt-in: it returns without registering when `consented` is false and it still respects the Android notification permission. Token rotation therefore refreshes an existing Suite grant but does not silently enroll a user who never opted in.

A native contract test locks this behavior down.

## 5. Provider TTL alignment

The dispatcher passes the event's remaining TTL (minimum one second) to the provider adapter. FCM and APNs no longer clamp ordinary Suite alerts to at least 60 seconds.

For APNs, `apns-expiration` now reflects the requested remaining lifetime. For FCM, the relative TTL is bounded to 1 second through 7 days. The native receiver's independent `expires_at` check remains mandatory because relative provider TTL and network transit cannot create a cryptographically exact wall-clock guarantee.

## 6. Schema migration

The `lease_token` change is additive. `notifications.init_schema()` inspects the existing outbox columns and applies `ALTER TABLE` only when required. A duplicate-column race between application workers is handled narrowly; unrelated migration errors are not hidden.

The migration test starts from the M5.3.1.4C schema and proves the new column and lease index are created without rebuilding the database.

## 7. Git hygiene

The existing root and native `.gitignore` policies are retained. No local credentials, generated APK/AAB/IPA, Xcode output, Gradle cache, Python bytecode, pytest cache, database, release ZIP, or local signing configuration is part of the release archive.

The examples and reproducible project manifests remain trackable. The release was assembled from the file set accepted by `git add -A` in an isolated temporary repository; no `.git` directory or history was created or modified in the source project.

## 8. Qualification results

| Check | Result |
|---|---:|
| Python suite excluding unavailable Werkzeug test module | 314 passed, 2 skipped |
| Python subtests | 79 passed |
| Native Node.js suite | 77 passed, 0 failed |
| Focused notification/lifecycle Python suite | 41 passed |
| Swift frontend parsing | All Swift sources parsed |
| Additive SQLite migration | Passed |
| Revocation/provider-completion race regression | Passed |
| Stale lease / newer-worker fencing regression | Passed |
| Abandoned lease retry-budget regression | Passed |
| Android token-rotation contract | Passed |
| Short APNs TTL regression | Passed |
| ZIP integrity | Passed |
| Financial source preservation | Verified by SHA-256 comparison |
| Native WebRTC source preservation | Verified by SHA-256 comparison |

### Explicitly unqualified

- `tests/test_burn_download_quota.py` could not be collected because `werkzeug.test` is absent from this environment.
- Gradle and the Android SDK are unavailable; no APK/AAB was compiled.
- Xcode and Apple SDKs are unavailable; Swift frontend parsing is not an Xcode build or codesign qualification.
- No real FCM or APNs requests were sent.
- No Android 10 device or iPhone was available for physical verification.
- Provider acceptance, app callback receipt, OS presentation, and human reading remain distinct facts. In particular, an already-submitted APNs alert may still be rendered by iOS after a concurrent revoke; immediate OS-level cancellation is not guaranteed by this milestone.

## 9. Preservation controls

The following financial/security modules remain byte-identical to M5.3.1.4C:

```text
nch_xpub.py
payment_intents.py
payment_security.py
```

The Native WebRTC runtime remains behind the existing explicit opt-in and production authority gates. This milestone does not modify its media implementation or enable native media ownership.

## 10. Release gate

M5.3.1.4D is source-delivered and automatically qualified within the limits above. It is not a device-certified production release. The next gate must run on actual Android/iOS builds and verify token rotation, revocation while sends are in flight, offline recovery, provider acceptance, callbacks, and presentation permissions on physical devices.
