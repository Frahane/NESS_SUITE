# NESS SUITE — Device Settings & Service Notification Integrity Audit

**Release:** M5.3.1.3C  
**Date:** 2026-11-28  
**Baseline:** `NESS_SUITE_QR_Camera_Permission_Unblock_M5_3_1_3B_2026-11-28.zip`

## Executive decision

The Device Settings SVG distortion is corrected at the markup and layout levels. The browser/PWA product-notification path has been audited across event producers, owner binding, subscription preferences, transactional outbox, Web Push dispatch, Service Worker rendering, and notification-click navigation. Two concrete correctness defects were corrected in this increment:

1. Burn passed the persisted namespaced owner key (`burn:<device-id>`) to an outbox API that accepts only a bare device ID. The event was silently rejected. The producer now strips and validates the exact `burn:` namespace.
2. The internal test-alert endpoint was validated against one active endpoint, but the outbox previously did not retain that subscription identity and could fan out the test to every subscription sharing the same device ID. Test events now carry `target_subscription_id` and are delivered only to that exact subscription. Existing databases receive an additive, race-tolerant schema migration.

**The answer to “are notifications implemented at every level?” is NO.** Product notifications are implemented in source for supported HTTPS browsers and installed PWAs, but they are not implemented for the native Android/iOS shell. Native NESS Voice call alerts are a separate capability and must not be mistaken for general product alerts. This is an explicit release gate. WebRTC work must not advance to production integration or activation until the native service-notification bridge is implemented and physically qualified.

## 1. Device Settings SVG correction

The Home `Device settings` SVG now has:

- A fixed `24 × 24` viewBox and explicit `width` / `height`.
- `preserveAspectRatio="xMidYMid meet"`.
- A square `18 × 18` CSS box with fixed flex basis, min/max constraints, and `aspect-ratio: 1 / 1`.
- A symmetric radial geometry; the icon no longer inherits a flex-shrunk or stretched box.
- The same geometry in the dynamically-created drawer control.
- Updated stylesheet/runtime cache versions so clients do not continue using the prior layout assets.

A source contract test verifies the viewBox, aspect-ratio preservation, and fixed CSS geometry. This proves the layout contract, not a screenshot comparison on every device/browser combination.

## 2. Browser/PWA service-event catalogue

Only these six product services are selectable in Device Settings:

| Product | Event | Authoritative producer condition | Destination |
|---|---|---|---|
| NESS TempMail | `new_message` | SMTP message successfully inserted in the mailbox `messages` table | `/` |
| NESS Burn | `drop_accessed` | Download quota claim committed | `/burn` |
| NESS Pay | `payment_received` | Payment verified on-chain and invoice state committed as paid | `/invoice` |
| SSH Access | `key_activated` | Successful Emercoin NVS publish/update and local active state commit | `/ssh-access` |
| SSH Access | `license_activated` | Paid license insertion and payment-intent consumption committed | `/ssh-access` |
| NESS Storage | `object_created` | Backend upload succeeded and private object row/manifest committed | `/storage` |
| NESS Wormhole | `license_activated` | Paid tool-license insertion and payment-intent consumption committed | `/wormhole` |

`system:test` is an internal diagnostics event, not a seventh selectable service.

### Event semantics and limits

- Burn's `drop_accessed` means a recipient's download quota claim was authorized and committed. It does **not** claim that the full file transfer completed; network delivery can still fail after the quota claim.
- TempMail notifications are tied to the mailbox's browser product device ID. New mailboxes are bound at creation. A legacy mailbox with no device ID may be claimed once by its existing restored session; an already-bound mailbox cannot be transferred through this notification flow. Legacy sessions that are never restored on the intended profile cannot receive targeted TempMail notifications.
- NESS Pay alerts are emitted for the verified invoice-payment path described above. This is not a claim that every unrelated NCH transfer or every payment intent in the wider application generates an alert.

All producer inserts happen inside the same SQLite transaction as the corresponding business-state change. A rollback therefore rolls back the outbox event as well. The event payload intentionally contains no message subject/body, payment amount, invoice title, file name, SSH key, token, or other private service content.

## 3. Owner binding integrity

Product records use namespaced owner keys, while the shared notification outbox accepts only a bare validated browser device ID. The new `device_id_from_owner_key(owner_key, namespace)` helper requires an exact prefix and validates the extracted identifier against the device-ID grammar.

It is now used for:

- Burn: `burn:<device-id>`
- NESS Pay invoice: `inv:<device-id>`
- SSH Access: `ssh:<device-id>`
- NESS Storage: `stg:<device-id>`

TempMail and Wormhole already provide the bare device ID. Wrong namespaces, malformed suffixes, or a bare identifier passed where a namespaced key is expected fail closed.

## 4. Browser subscription and consent lifecycle

The browser/PWA path provides:

- An explicit, per-service opt-in. All product toggles start off for a new subscription.
- No notification permission prompt on initial page load. The prompt is requested only after an explicit “Enable selected alerts” action.
- Subscription setup only in a secure context with Service Worker, PushManager, and Notification support.
- An operator configuration gate. The server advertises support only when the VAPID public/private pair is consistent, a real `mailto:` subject and the 32-byte storage key are valid, `cryptography` is available, and `pywebpush` can be imported.
- Protected storage of the Web Push `auth` secret using AES-GCM. The storage key must remain outside source control and must be backed up securely; rotating it without a resubscription/migration plan makes existing stored auth secrets undecryptable.
- At most eight active subscriptions per browser product device.
- Server-side preference checks both when queuing and again immediately before dispatch.
- Product-level opt-out that revokes only the NESS SUITE server association. It deliberately does not call `PushSubscription.unsubscribe()` because the browser transport can be shared with the separate NESS Voice alert path.
- A test alert that targets the exact active subscription endpoint selected by the caller. It cannot fan out to another subscription on the same device ID.

The server returns HTTP 202 for the test alert once it is queued. **HTTP 202 is not evidence that the provider accepted it, that Android/iOS displayed a banner, or that a sound played.**

## 5. Outbox and provider dispatch

The browser/PWA sender uses a transactional SQLite outbox with:

- Unique deduplication keys.
- Opaque event IDs and minimal payloads.
- One event leased per dispatcher pass.
- Up to eight concurrent endpoint requests for that event.
- A 10-second provider request timeout and a 60-second event lease.
- A maximum of four delivery attempts for failed endpoints with bounded backoff.
- No resend to endpoints already recorded as successful when another endpoint failed.
- Subscription revocation on provider HTTP 404/410.
- Business-event TTL defaulting to 72 hours and clamped to seven days; test events expire after five minutes.
- Terminal event/attempt retention up to 14 days and revoked-subscription retention up to 30 days.

Delivery is at-least-once, not exactly-once. A process crash after provider acceptance but before the outcome commit can cause a duplicate provider request. Notification tags reduce duplicate UI entries where the platform honors them. The notification is a wake-up hint, not a durable event record or authorization to access a resource; the application must fetch authoritative state after opening.

The sender only accepts HTTPS Push endpoint hostnames from the supported provider suffix allow-list. That hostname validation is not, by itself, a DNS-rebinding/SSRF defense. The deployment must also firewall outbound access to deny private, loopback, link-local, and cloud metadata IP ranges.

## 6. Service Worker behavior

The root-scoped Service Worker independently allow-lists the service/event combination and derives the title, generic body, icon, tag, and destination from local code. It ignores caller-supplied title/body/path fields. Unknown service/event pairs and expired payloads are rejected.

On click, a service alert focuses an existing same-origin window already showing the target service, or opens a new target window. It does not navigate an unrelated existing window, because that window could contain an active NESS Voice call or an unsaved form. Voice invitation navigation remains on its separate `/voip` path.

## 7. Native Android/iOS parity — NOT IMPLEMENTED

The API explicitly advertises:

```json
{
  "transport": "web-push",
  "scope": "browser-pwa",
  "native_service_notifications": false,
  "native_call_alerts": "managed-separately-in-ness-voice"
}
```

The current native shell does not receive TempMail, Burn, Pay, SSH, Storage, or Wormhole notifications:

- Android's existing FCM registration is cryptographically paired to an `nd_…` native device identity and its receiver handles only Voice `incoming_call` / `call_stopped` messages.
- That native identity is not yet bound by a separately consented, signed association to the browser `X-Device-Id` used by product event producers.
- The existing iOS registrar handles a PushKit VoIP token only. It does not register an ordinary APNs alert token for product notifications.
- PushKit must remain reserved for genuine incoming VoIP calls. It must not be reused for service/business notifications.
- Native per-service preferences, revocation, generic event presentation, and end-to-end delivery receipts are not available for product notifications.

### Mandatory gate before WebRTC progression

A dedicated Native Suite Service Notification Bridge must be implemented and qualified before resuming the WebRTC production gate. Its minimum scope is:

1. An explicit user-consented, server-challenged, native-key-signed association between the paired native device and the current product device identity; no User-Agent, copied ID, or pairing-only shortcut.
2. Per-service preferences bound to that native association, with atomic updates, revocation, and no silent default opt-in.
3. Android FCM handling for allow-listed product events, local title/body/path derivation, permission/channel handling, expiry checks, and no token or event-PII exposure to JavaScript/logs.
4. A separate ordinary APNs alert-token permission/registration/delivery path on iOS. PushKit remains Voice-call-only.
5. Shared transactional event sourcing or a rigorously deduplicated native delivery outbox, provider-specific retries, stale-token revocation, and provider/device/presentation receipts with honest semantics.
6. Physical Android 10+ and supported iOS tests covering foreground/background/terminated states, notification permission denial/revocation, stale token, duplicate, expiry, user tap, and service opt-out.

The current runtime UI intentionally disables general service notifications in the native shell and tells the user why. Do not remove that restriction until the bridge is actually built and qualified.

## 8. Environment and operational qualification

The source code can be tested here, but this environment does not have Flask, `pywebpush`, Gradle, the Android SDK, ADB, or Xcode/iOS SDK. Consequently this increment does not claim:

- A live Flask route test against a running production-like server.
- A real VAPID/Push-provider request.
- A real OS notification banner or sound.
- Android APK/AAB or iOS IPA compilation.
- Physical Android/iOS notification delivery.
- Native product-notification parity.

Before production enablement, the operator must install the declared runtime dependencies, configure matching VAPID credentials and storage key, deploy over HTTPS, apply egress firewall rules, restart workers after environment changes, and perform the service-by-service staging smoke test documented in `NESS_SUITE_PWA_CONTINUITY_AND_NOTIFICATIONS.md`.

## 9. Regression and test results

Baseline comparison is against the immediately preceding M5.3.1.3B archive. No baseline file is removed. The temporary local `tempmail.db`, caches, bytecode, test artifacts, and node_modules are excluded from the release ZIP.

Observed checks in this environment:

- Python suite excluding only `tests/test_burn_download_quota.py`: **294 passed, 2 skipped, 68 subtests passed**.
- Native Node contract suite: **58/58 passed**.
- Python bytecode compilation for `app.py`, `notifications.py`, and all notification producer modules: passed.
- `node --check` for `static/js/ness-suite-runtime.js` and `static/service-worker.js`: passed.
- SVG geometry contract test: passed as part of the Python suite.
- The ignored Burn quota test file requires `werkzeug.test`, which is unavailable in this environment.
- Flask/pywebpush runtime route and external-provider tests could not run in this environment.

These are source-level regression results, not platform/device certification.
