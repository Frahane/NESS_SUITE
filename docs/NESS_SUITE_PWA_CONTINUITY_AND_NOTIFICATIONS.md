# NESS SUITE PWA Continuity and Notifications

## Scope

The existing installed-app identity is preserved (`id: /voip`), while the launch target is now the universal Home (`start_url: /suite`). The manifest scope remains `/`. NESS Voice remains available at `/voip` and incoming-call notifications continue to deep-link there.

All first-party service pages link to the same manifest and load the shared runtime. A single origin-wide Service Worker at `/service-worker.js` handles both NESS Voice incoming-call wake-ups and allow-listed NESS SUITE business-event notifications.

The Service Worker does not navigate an unrelated open page when a service notification is clicked; it focuses an existing page for that service or opens the service in a new window. This prevents a TempMail/Burn/Pay/SSH notification from navigating away from an active Voice call or an unsaved form. It does not cache authenticated application pages or private service data. This change does **not** claim offline functionality.

## Push event contract

The server is the source of truth. Push is a generic wake-up hint only. The payload contains an opaque event ID, service ID, event type and expiry. It does not contain email subjects, message content, payment amounts, invoice titles, SSH key material, tokens, or private context.

Allowed event sources:

| Product | Event | Trigger |
|---|---|---|
| TempMail | `new_message` | SMTP message successfully inserted in the messages table |
| Burn | `drop_accessed` | A download quota claim is committed |
| NESS Pay | `payment_received` | Invoice payment is verified on-chain and the paid state is committed |
| SSH Access | `key_activated` | A successful Emercoin NVS publish/update and local active state commit |
| SSH Access | `license_activated` | Paid license insert and payment-intent consume commit |
| NESS Storage | `object_created` | Private object metadata/manifest row and notification outbox commit together after backend upload succeeds |
| NESS Wormhole | `license_activated` | Paid tool-license insert and payment-intent consume commit |

Burn owner records use the `burn:<device-id>` namespace. The notification producer must strip and validate that exact namespace before inserting an outbox event; passing the full owner key is rejected by the outbox's bare-device-ID contract. Invoice, SSH and Storage owner namespaces are handled the same way (`inv:`, `ssh:` and `stg:`). TempMail and Wormhole already hold the bare browser device ID. A producer inserts its event inside the same SQLite business transaction; if the transaction rolls back, the notification event rolls back with it.

Notifications are opt-in per device, with all service toggles off until explicitly selected. NESS Voice incoming-call notifications retain their separate identity-bound controls. Both use the same browser PushSubscription, so disabling one product revokes only that product association and never unsubscribes the shared browser transport. The browser permission prompt is never shown on page load. The operator must configure the existing VAPID settings and the 256-bit `NESS_VOIP_PUSH_STORAGE_KEY`. That key must be kept outside source control and backed up securely. Changing it invalidates the ability to decrypt already stored Push `auth` secrets; rotate only with an explicit re-subscription/migration plan.

**Platform boundary:** these six product-event alerts are implemented over Web Push for supported HTTPS browsers and installed PWAs. `native_service_notifications` is deliberately `false`; the native Android/iOS shell does not yet receive TempMail, Burn, Pay, SSH, Storage or Wormhole events. The native FCM/PushKit registration belongs to NESS Voice and is paired to an `nd_…` native device identity, not cryptographically linked to the browser `X-Device-Id` used by these product records. Android currently handles only Voice `incoming_call`/`call_stopped` messages. iOS currently registers a PushKit VoIP token, not an ordinary APNs alert token. PushKit must remain reserved for genuine incoming VoIP calls and must not be repurposed for product notifications. A separate signed native-device ↔ product-device association, explicit service preferences, Android FCM product-event presentation, and a normal APNs alert-token path are mandatory before claiming native product-notification parity.

The sender allow-lists HTTPS Push service endpoints and the Service Worker independently allow-lists the service/event pair and derives the displayed copy and destination locally. A deployment firewall must additionally deny private, loopback, link-local and metadata-service egress; hostname suffix validation alone is not a DNS-rebinding defense.

The dispatcher uses a transactional outbox with deduplication, bounded retries, leases and stale endpoint revocation. Product events expire after a bounded TTL (72 hours by default, clamped to seven days); a test event expires after five minutes. One event is leased per dispatcher pass; up to eight endpoints for that device are sent concurrently, each with a ten-second provider request timeout and a 60-second lease. A failed endpoint is retried at most four attempts, while successfully accepted endpoints are not resent when another endpoint fails. Provider 404/410 responses revoke stale subscriptions. Terminal outbox/attempt records are retained for up to 14 days and revoked subscription rows for up to 30 days. Delivery semantics are at-least-once: a process crash after provider acceptance but before the outcome commit can cause a duplicate attempt, so the worker uses stable notification tags where possible; it does not claim exactly-once delivery. A sent Push notification is not a durable event record and does not prove that a user saw it. Applications must fetch authoritative state after opening.

## Storage continuity guarantees and limits

Browser storage is origin-scoped (scheme, host and port) and may additionally be isolated by browser profile or platform-specific web-app container. A PWA manifest and Service Worker do not merge storage across origins or browser profiles.

For the same origin and browser profile, `localStorage` and IndexedDB are shared by the browser tab and installed web app. This application does not move or delete those stores during PWA installation. If the browser and installed app report different NESS device IDs, the user is likely in a different storage context, profile, origin, or has cleared site data. The new device diagnostics expose the current origin, display mode, device ID fingerprint and NessVault mode.

The Settings panel can request `navigator.storage.persist()`. This may reduce automatic quota eviction; it is **not** a backup, cross-device synchronization mechanism, or protection against the user clearing site data. The shared install control does not claim that browser profiles or distinct origins can share storage. A verified vault export/import flow remains future work.

Encrypted local records require their associated NessVault metadata and device wrapping secret. Copying only the encrypted record, or opening a separate storage container, is not sufficient to decrypt it. The affected TempMail, Burn, Storage and NESS Pay restore paths now warn and preserve inaccessible encrypted records rather than silently clearing them. The shared runtime performs an early localStorage preflight before page boot and blocks automatic encrypted writes if it finds known encrypted service records without vault metadata; SSH boot also avoids creating a replacement vault in that state. Do not reset or clear a vault to work around a missing record. Recovery across an isolated storage container requires a supported, verified encrypted export/import flow; this release does not claim to provide that cross-container migration.

Payment-intent handles and some invoice management capabilities remain tab-scoped in `sessionStorage` by design. This is not equivalent to durable user data. Do not close the originating tab before completing an in-progress payment or management action.

## NESS Voice prepaid switch

`NESS_VOIP_PREPAID_REQUIRED` defaults to `0` (free calling). When false, outgoing-call creation and call connection do not require an NCH balance, and billing ticks do not accrue, reserve, or consume wallet seconds. Identity proof, recipient authorization, busy-state controls, anti-replay checks, signaling, media connectivity and call lifecycle controls remain active.

Set `NESS_VOIP_PREPAID_REQUIRED=1` only when the operator deliberately enables a defensible paid model and the payment-binding release gate has been completed. This switch does not enable package sales by itself. `NESS_VOIP_ENABLE_SALES` and the hard purchase-binding gate remain separate controls.

## Wallet derivation gate

The NCH xPub allocator is connected to payment-intent creation and server-side destination verification for TempMail, Burn, Storage, SSH, Wormhole and NESS Voice. The application defaults to fail-closed xPub mode (`NCH_XPUB_ENABLED=1`); the Account xPub most recently re-supplied by the user passed structural Base58Check and extended-key metadata checks. However, actual BIP32 derivation against the three wallet address vectors and live PrivateNess endpoint compatibility remain separate release gates. The receive/change branch xPubs are optional supplemental validation inputs, not production requirements. In xPub mode there is no fallback to the shared address. NESS Voice purchase binding remains fail-closed pending its full release review. See `docs/NCH_XPUB_PAYMENT_INTENT_INTEGRATION_2026-11-24.md`.

## Deployment checks

1. Back up the SQLite database and deployment `.env` before updating.
2. Deploy the updated Python modules, templates and static assets together; do not mix versions of the Service Worker and notification routes.
3. Confirm `pywebpush` and `cryptography` are installed.
4. Configure valid VAPID public/private keys, a real `mailto:` subject and a random 32-byte base64url `NESS_VOIP_PUSH_STORAGE_KEY`.
5. Keep `NESS_VOIP_PREPAID_REQUIRED=0` unless paid calling is deliberately activated after release review.
6. Confirm the site is served over HTTPS and configure firewall egress restrictions for Push dispatch.
7. Create a new TempMail mailbox after deployment to bind it to its device ID. Existing legacy mailboxes with `device_id IS NULL` cannot be targeted for Push without a safe owner-binding flow.
8. Verify each event source in staging and confirm the notification appears only on subscribed devices/services.
9. Verify that notification click opens the corresponding NESS service, then that the page fetches authoritative state.
10. Test browser and installed-app storage using the same origin/profile on real Android hardware. Separately test the different-profile case and ensure no encrypted data is overwritten.
11. Keep the fail-closed xPub setting at `NCH_XPUB_ENABLED=1`; do not opt out to legacy mode. Paid checkout becomes available only after the corrected Account xPub passes all three vectors and live PrivateNess integration is accepted.

## Known operational constraints

- Web Push delivery depends on the browser vendor's Push transport and network reachability.
- Android may suppress notifications due to OS permission, battery management, or browser settings.
- Some browsers do not support Web Push or PWA installation with equivalent capabilities.
- No push notification can guarantee delivery, ordering, or user visibility.
- This Service Worker is a notification coordinator, not an offline application cache.


Current launch contract (2026-11-25): the installed NESS SUITE opens `/suite` (Home). The stable manifest `id` remains `/voip`; incoming-call notifications still deep-link to `/voip` and are not redirected to Home.


## M5.3.1.3C notification audit and operator smoke test (2026-11-28)

The current browser/PWA event catalogue is six services: TempMail `new_message`, Burn `drop_accessed`, NESS Pay `payment_received`, SSH `key_activated`/`license_activated`, Storage `object_created`, and Wormhole `license_activated`. The internal `system:test` event is not a selectable service. The browser Device Settings screen exposes only these six products.

The Device Settings “Send test alert” event is now bound to the exact active `subscription_id` whose endpoint was submitted; it does not fan out to other subscriptions which happen to share the same product device ID. Before enabling production delivery, verify that the runtime has `pywebpush` and `cryptography`, that the four VAPID/storage variables are valid, that the VAPID public key matches the P-256 private key, that the app is served over HTTPS, and that outbound firewall egress denies private/loopback/link-local/metadata targets while allowing the required push-provider hosts. Restart the application after environment changes. On one test browser profile, explicitly enable one service, send a test alert, and verify the endpoint path in the device notification tray. Then create one staging event for each selected product and check that only the matching device/service receives a generic notification. A HTTP 202 response means queued, not displayed or sounded.

For TempMail, new mailboxes are device-bound at creation. A legacy mailbox with no device ID is bound once when its existing session is restored; an already-bound mailbox cannot be transferred by this notification flow. If its owner never restores the session on the intended browser profile, no TempMail push association exists. For Burn, the owner-key namespace conversion is now strict and validated before enqueue; this closes a producer defect discovered during the M5.3.1.3C audit.

This audit does not qualify native product push, provider credentials, Android notification presentation, iOS notification presentation, or physical-device delivery. Those remain explicit release gates. No WebRTC media implementation or media ownership state is changed by M5.3.1.3C.

## M5.3.1.3C final integrity review (2026-11-28)

The final source review also corrected a Burn owner-key mismatch: Burn stores `creator_key` as `burn:<device-id>`, whereas the notification outbox accepts a bare, validated device identifier. The producer now calls the strict namespace parser. The test-alert outbox was also changed to carry `target_subscription_id`; a diagnostic test can no longer fan out to other active subscriptions on the same product device. An additive schema migration and index support existing databases.

The Home Device Settings icon now uses a fixed 24 × 24 viewBox, `preserveAspectRatio="xMidYMid meet"`, and a fixed square 18 × 18 layout box to prevent distortion under flex layout. The Home HTML and runtime drawer version use the corrected icon contract.

Final source test results for this audit: Python **294 passed, 2 skipped, 68 subtests passed** (the separate Burn quota test file was excluded because `werkzeug.test` is unavailable); native Node contract suite **58/58 passed**. Python compilation and JavaScript/Service Worker syntax checks passed. These results do not certify live VAPID/Push-provider delivery or native Android/iOS product notifications. `native_service_notifications` remains `false` by design.


## Superseding platform status — M5.3.1.4B (2026-11-30)

The earlier M5.3.1.3C platform-boundary paragraph above is historical and is superseded by the source integration delivered in M5.3.1.4A and M5.3.1.4B. Native Suite product-event registration and delivery are now implemented in source for Android FCM and iOS ordinary APNs as separate providers. `native_android_service_notifications` and `native_ios_service_notifications` are computed independently from the active server configuration; `native_service_notifications` is their aggregate. A `true` configuration flag means the server transport is configured, not that an individual device is enrolled or that a notification has been presented.

iOS uses ordinary APNs `alert` pushes and a separate token namespace/Keychain item. Apple PushKit remains reserved exclusively for real NESS Voice calls. The signed challenge/register/revoke protocol binds the ordinary APNs token to the paired native device and explicit per-service consent. APNs provider acceptance is not device receipt or presentation. Xcode compilation, live APNs sandbox/production sends, entitlement/profile validation and physical-device lifecycle checks remain mandatory release gates.
