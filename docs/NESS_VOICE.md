# NESS Voice — implementation, operations and release gates

NESS Voice is an anonymous, cryptographically addressed, browser-based voice-calling module inside NESS SUITE. It does **not** use phone numbers, SIM identifiers, email addresses, social-login identity, or the device address book. There is no conventional account-registration flow.

## Product rules

- The caller is the only party who pays. Receiving calls is free.
- A call is not billable while ringing, being accepted, negotiating ICE/DTLS, or failing to connect.
- Billing begins only after both endpoints independently report an established WebRTC media connection.
- Calls are accounted in server-measured milliseconds. Whole seconds are deducted; a sub-second remainder is carried forward in that wallet, including across calls. No per-call round-up occurs.
- The service reserves a short rolling window of seconds and releases unused reservations when a call ends.
- Billing pauses when either endpoint reports a media interruption. The caller can initiate a bounded ICE-restart attempt.
- Unused seconds do not expire and have no inactivity or custody fee.
- A user identity is a locally generated P-256 signing key. The server retains its public key and an opaque wallet ID derived from it.
- Users exchange complete `NESSVOICE1:` public identity codes. The primary **Copy identity code** action copies the complete importable code directly; the optional code disclosure is only for manual viewing. The internal `nv_…` reference is not exposed as a share credential and cannot be imported by itself.
- Each browser profile and origin has its own identity. A separate or private browsing profile therefore creates a distinct identity that can be added as a contact. Private-browsing storage is temporary and may be deleted when all private tabs are closed; users should not keep lasting credits on an identity they have not backed up.
- An identity cannot add itself as another contact in the same browser profile. A different profile's complete public identity code is a separate contact and follows the same cryptographic verification and fingerprint-pinning flow as any other contact.
- Before pinning a contact, the UI asks the user to compare the complete 256-bit key fingerprint with the other person through a separate trusted channel. A valid code proves key consistency, not a real-world name.
- Contact records are scoped to their owning Voice identity in IndexedDB. Contact names and notes remain local to that browser profile. The contact book has a 500-entry limit enforced inside the IndexedDB write transaction, not only in the interface.
- The contact book can be searched and filtered by all contacts, ready-to-call contacts, contacts awaiting fingerprint review, and blocked contacts. Filter counts reflect the validated local contact set; blocked identities without a saved contact remain in the separate blocked-identities list. A newly saved contact is brought into the ready-to-call view so the result is immediately visible.
- A contact must have a recorded fingerprint comparison before the UI will place or accept a call. Older records without that confirmation are retained but require an explicit fingerprint review before use.
- Blocking is enforced by the server in either call direction. It terminates any active call between the two identities and prevents a later call attempt while the block remains in force. Removing a contact does not remove a block. Because the address book remains local, the server cannot know whether an incoming caller is saved in the recipient's profile; an identity that knows a public Voice ID may still send an unverified call request, but the UI will not allow it to be accepted until the recipient has imported and fingerprint-pinned that identity. Unknown requests can be declined or blocked.
- Call creation is rate-limited by source and destination identity (8 attempts per destination per minute). In addition, every Voice API POST passes a coarse pre-authentication limiter keyed by the trusted client IP (600 requests/minute per IP and 12,000/minute process-wide). Narrower route-specific limits remain in force. These buckets are fixed-window, in-memory limits for a single application process; they are not distributed coordination and must be moved to shared storage before multi-worker or multi-host scaling. The limiter never trusts a caller-supplied device ID as its rate key.
- Open tabs for the same origin synchronize contact and block changes through `BroadcastChannel`, with a `storage` event fallback. Only event type, opaque identity reference, tab nonce and timestamp are broadcast; local names and notes are not included. If another tab replaces the active identity, stale tabs reload to avoid continuing with mismatched local state.

## Components

| Component | Responsibility |
|---|---|
| `voip.py` | Identity registration, signed API authentication, wallet ledger, NCH intent integration, call state machine, signaling relay, heartbeats, blocking and cleanup |
| `templates/voip.html` | NESS Voice UI; no phone-number field or address-book permission |
| `static/css/voip.css` | Isolated NESS Voice styling |
| `static/js/voice-identity.js` | Strict parser for public contact codes; rejects incomplete identifiers, malformed payloads and any private-key material |
| `static/js/voip.js` | Browser identity lifecycle, shared-vault envelope integration and legacy migration, optional encrypted recovery file, trusted contacts, WebRTC, signed signaling, audio adaptation and heartbeat client |
| `static/js/ness-crypto.js` | Shared NESS Vault API for authenticated AES-GCM envelopes used across suite services |
| `tests/test_voip_ledger.py` | Wallet conservation, append-only ledger, signature replay/tamper, fractional-second carry and funded-time caps |

On first launch, the browser creates a P-256 identity and stores its private-key material in IndexedDB only inside an AES-GCM envelope produced by the shared NESS Vault (`NessVault` in `static/js/ness-crypto.js`). New Voice records do not persist a separate Voice-specific wrapping key or a WebCrypto `CryptoKey` object. Older records are read through a one-way compatibility path, verified against their public key, and atomically rewritten into the shared-vault envelope before legacy fields are removed. The normal NESS Vault device mode wraps its data-encryption key with a secret in the same browser profile: this protects against partial/casual data inspection, but **does not protect against same-origin XSS or theft of the complete browser profile**. It is not hardware-backed storage. A passphrase-locked vault is not silently replaced; Voice fails closed if it cannot be unlocked. The optional recovery file is independently encrypted locally using PBKDF2-SHA-256 (600,000 iterations) and AES-256-GCM. The recovery passphrase and private key are never sent to the server. Anyone who loses both the local identity and their recovery backup cannot recover that identity or its credits. Restoring a backup intentionally restores the same cryptographic wallet on another device.

## Identity and contact experience

The identity code shown to a user is the complete `NESSVOICE1:` public code. The short `nv_…` reference is for display and lookup only; it is never offered as a standalone contact credential. When a user enters their own identity, the interface offers to copy the complete code. A short or incomplete identifier receives a direct explanation. A duplicate identity can be opened from the import result, and a blocked identity can be unblocked from the same flow without requiring the user to locate a separate settings screen.
The contact manager combines text search with accessible status filters (All, Ready, Needs review and Blocked). Counts are calculated from the current validated contact set, and search and status filtering work together. A clear action restores the complete list. Adding a contact switches to the Ready view and scrolls the new contact into view.

Secondary identity guidance, the contact manager, Voice Wallet details and minute-package details are native HTML disclosures and start collapsed on a first visit. Their summaries retain the information needed for orientation: identity/storage state, contact count and readiness, current available call time, and the live package catalogue/sales state. Opening or closing a disclosure is remembered per browser profile using a small allow-listed set of boolean UI preferences; no identity, contact, fingerprint, wallet or call data is stored in that preference record. If browser preference storage is unavailable or cleared, all disclosures simply return to their safe collapsed defaults. A successful contact import opens the contact manager and brings the newly saved card into view. The contact list uses explicit bounded pages instead of an independently scrolling nested region.

The Voice Wallet summary always keeps the server-reported available call time visible without expanding the panel. The expanded view shows purchased, consumed and (when non-zero) temporarily reserved seconds. A failed balance refresh is shown as unavailable or last-confirmed rather than being presented as a fresh balance; a wallet endpoint outage alone does not disable the identity/contact experience or free incoming-call polling. Available seconds exclude a reservation made for an active outgoing call; a reservation is not a consumption and unused reserved seconds are released by the server when the call ends. The summary does not run a client-side countdown or use the device clock to estimate a balance. It changes only when a successful wallet refresh returns a new server balance. The package summary derives its duration range and availability notice from the API response; it does not imply that sales are open when the server release gate is closed.

Import is a staged operation: parse and size-check the input, validate the versioned public-only payload, import the P-256 public key, recompute the opaque identity reference and fingerprint, check self/duplicate/block state, then ask for an explicit fingerprint comparison before saving. Contact creation uses an IndexedDB `count` plus `add` inside one read-write transaction to enforce the profile limit under concurrent tabs. Successful imports are scrolled into view and highlighted. Clipboard failure exposes a dedicated selectable field; the contact-code input is never overwritten by a copy fallback.

Contact detail editing stores the local alias and note only in the local contact book. Fingerprints can be copied or reconfirmed. Blocking, unblocking and removing are separate actions. Contact removal leaves a server-side block untouched. Recovery backups contain a validated, encrypted contact-book snapshot; restore presents a review summary and requires explicit confirmation before replacing that snapshot. The version-1 recovery format remains supported and, because it contains no contact snapshot, preserves existing local contacts.

The call inbox reports whether polling is connected, paused or reconnecting. Polling is single-flight to avoid overlapping requests. It pauses while the page is hidden and resumes on visibility restoration. When Web Push is configured and explicitly enabled, a generic best-effort wake-up notification can be delivered while the page is backgrounded or closed. Push is not guaranteed, is not a presence signal, contains no call authorization, and never replaces authenticated inbox retrieval or explicit acceptance inside NESS Voice. There is no native Android call service. Keep the page available when timely incoming-call delivery matters. See [NESS_VOICE_PUSH_OPERATIONS.md](NESS_VOICE_PUSH_OPERATIONS.md).

## Media and signaling security

Media uses browser WebRTC with standard DTLS-SRTP endpoint-to-endpoint protection. The peer connection may be direct or may traverse a TURN relay; a TURN relay forwards encrypted WebRTC packets and does not terminate DTLS-SRTP. The signaling service uses authenticated HTTP requests/polling to relay signed SDP and ICE messages; it does not receive audio. Signatures are checked against the contact key that the user explicitly pinned. This implementation does not use Flask-SocketIO/WebSocket signaling or a custom RTP Insertable Streams media transform.

**This build is not post-quantum.** Identity signatures use classical P-256 ECDSA. Standard browser WebRTC DTLS-SRTP is used for media. No ML-KEM, ML-DSA, or post-quantum media-key agreement is implemented. Do not market this build as quantum-resistant. PQC requires a reviewed, interoperable, authenticated key-establishment and media-encryption design, implementation review, and browser compatibility testing.

Direct P2P ICE can disclose a participant's public network address to the other peer. For privacy-sensitive deployments, configure TURN and set `NESS_VOIP_ICE_TRANSPORT_POLICY=relay`. TURN adds bandwidth cost and must be monitored. The example STUN server is a convenience default, not a production availability guarantee.

The caller and callee both send signed, short-lived heartbeats. The server clock—not the browser clock—accumulates funded connected milliseconds. This prevents a modified browser clock from changing a bill. However, because the server deliberately cannot inspect encrypted media, it cannot independently prove that intelligible sound reached a human. Billing depends on both endpoint clients truthfully attesting that their WebRTC connection is connected. A malicious client controlling both endpoints can lie about its own session; this is a known trust boundary of P2P E2EE without a trusted media observer.

## NCH purchase safety gate — do not enable sales yet

NCH verification reuses NESS SUITE's on-chain verifier, exact-amount check, and global `_claim_tx` anti-replay claim. The wallet credit, product intent, generic intent and transaction claim are committed together in one SQLite transaction.

However, the existing payment rail uses one shared merchant destination address and the chain transaction does not currently carry a cryptographically verified NESS Voice intent reference or a buyer binding. Transaction hashes are public. A third party could observe an otherwise valid payment hash and race the legitimate customer to claim it against another pending intent with the same amount. The cross-product anti-replay table prevents reuse **after the first claim**; it does not establish which anonymous wallet actually funded the transfer.

For that reason:

- `NESS_VOIP_ENABLE_SALES` defaults to `0`.
- Payment-intent creation is rejected while the flag is `0`.
- Package prices default to an empty catalog.
- Do not enable sales until the NCH payment protocol supports unique per-intent NESS-chain deposit addresses derived from a validated account-level xpub, or another equally strong, independently verifiable binding. The current build enforces this with a hard-coded code-level release gate; setting `NESS_VOIP_ENABLE_SALES=1` is not sufficient. See [NESS_VOICE_IDENTITY_AND_PURCHASE_SAFETY.md](NESS_VOICE_IDENTITY_AND_PURCHASE_SAFETY.md).

The payment route is wired to the existing NESS NCH verifier, but this specific anonymous-buyer binding is a **production release blocker**, not something solved by an unguessable HTTP intent ID.

## Configuration

Copy the following settings into the deployment environment only after the operational prerequisites are ready. `.env.example` contains the same variable names.

```dotenv
# Commercial catalog — values are NCH integer amounts. Choose prices deliberately.
NESS_VOIP_PACKAGE_PRICES_NCH={"5m":1,"15m":2,"30m":4,"60m":7,"120m":13,"300m":30}

# Keep 0 until intent-specific NCH payment binding is implemented and audited.
NESS_VOIP_ENABLE_SALES=0

# STUN is included as a development/convenience default.
NESS_VOIP_STUN_URLS=stun:stun.l.google.com:19302

# Production: deploy coturn and use a strong random shared secret.
NESS_VOIP_TURN_URLS=turn:turn.example.net:3478?transport=udp,turns:turn.example.net:5349?transport=tcp
NESS_VOIP_TURN_SECRET=replace-with-a-long-random-secret
NESS_VOIP_ICE_TRANSPORT_POLICY=relay
```

The prices above are illustrative placeholders, **not a recommendation or an enabled price list**. Leave the sales flag off until the on-chain binding release blocker is resolved. TURN credentials are minted as short-lived per-wallet coturn REST credentials; the long-lived secret stays on the server.

The browser microphone APIs require a secure context (HTTPS in production; localhost for development). The deployment must also allow microphone use through the existing `Permissions-Policy` header.

The identity QR scanner uses `getUserMedia({ video })` only on `/voip`. The server keeps `camera=()` on every other route and sets `camera=(self)` on `/voip` so the browser or Android WebView can display its normal camera-permission prompt. Android WebView additionally requires the host `WebChromeClient` to handle `onPermissionRequest` and the Android `CAMERA` runtime permission. Do not globally enable camera access. The **Choose saved QR image** action is a file picker only; it must not request camera capture.

## Runtime behavior and current limits

- Incoming calls are polled while the `/voip` page is open. An optional Web Push wake-up path may alert a supported browser/device while the page is backgrounded or closed, but delivery is best effort and never authorizes a call. There is no native Android background call service and no guaranteed incoming-call delivery after the browser has been closed or suspended.
- Signaling currently uses authenticated HTTP polling (roughly 900 ms during a call and 2.6 s for incoming calls), not WebSocket/Flask-SocketIO. It is a functional single-instance implementation, not the final high-concurrency signaling plane.
- SQLite WAL and a single application process are the current deployment assumptions. Do not run multiple independent app instances against this SQLite database as a horizontal-scaling strategy. A future multi-instance release should move the authoritative wallet ledger and call coordination to PostgreSQL and use a dedicated signaling pub/sub layer.
- TURN is strongly recommended for mobile networks, restrictive NATs, and IP-address privacy. Without TURN, some peers cannot connect and direct ICE can disclose network addresses.
- The UI exposes three discrete bandwidth presets (Economy, Balanced, Quality), not a continuous slider. They request sender `maxBitrate` caps of 16, 32 and 64 kbit/s when the browser exposes configurable audio sender encodings. Opus is preferred where codec preference controls are available. A live status message reports whether a cap was accepted or native browser control is being used; packet-loss feedback can lower the requested cap. These values are ceilings, not guaranteed measured codec bitrates or quality levels. FEC/PLC behavior and parameter support vary by browser/device and require validation on target Android devices and real constrained networks.
- The first version permits one active call per identity. Call transfers, credit transfers between identities, group calls, server-side call recording, and contact discovery are intentionally absent.

## Test and validation commands

From the repository root:

```bash
python -m py_compile app.py voip.py tests/test_voip_ledger.py
node --check static/js/voice-identity.js
node --check static/js/voip.js
node --check static/js/theme.js
node tests/test_voice_identity_parser.js
node tests/test_theme_sync.js
PYTHONPATH=. pytest -q tests/test_voice_identity_ui.py tests/test_frontend_contracts.py tests/test_voip_visual_contracts.py tests/test_voip_ledger.py tests/test_voip_routes.py
```

The current validation run passed the two Node checks, Python compilation, 47 targeted pytest cases (47 subtests), a duplicate-ID and label-target audit of the Voice page, a check of all 105 static JavaScript DOM selectors, and a CSS parser audit. The full historical repository suite could not be collected in this environment because `werkzeug` is not installed; a live Flask server, real Android devices, real-chain payment verification, and an end-to-end two-device media call were not tested in this run. Static browser contracts do not substitute for those integration tests.

The ledger tests cover public-key-derived wallet IDs, browser-compatible raw P-256 signature verification, nonce replay rejection, tamper rejection, reservation/consumption/release conservation, both-sided heartbeat requirements, fractional-second carry across calls, funded-time caps, and append-only audit rows.

A production acceptance run must additionally exercise two actual Android devices on different networks, microphone permission denial, call rejection/missed/timeout, concurrent incoming calls, packet loss and jitter, ICE restart, TURN-only relay, process restart during a reserved call, SQLite busy/backup/restore, and confirmed NCH payment verification against the production chain. The current build environment did not have Flask/Werkzeug installed and could not download dependencies, so a live Flask test client and real-chain transaction test were not run here. A separate isolated Chromium visual harness rendered the Voice markup and styles at mobile sizes in both themes; it did not exercise the live Flask APIs, microphone permission flow, signaling, or media transport. Do not treat those runtime/integration checks as passed.

## Current implementation security notes (2026-11-25)

- New Voice private-key writes use the shared `NessVault` AES-GCM envelope. The old Voice-specific AES-GCM format exists only as a read-only migration reader for previously created records; successful migration validates the P-256 keypair and commits the new envelope before replacing the old record. This reduces duplicate cryptographic implementations but does not make device-mode storage resistant to XSS or full-profile compromise.
- `voip.js` contains no `innerHTML`, `insertAdjacentHTML`, `outerHTML`, `document.write` or `eval` sink. Dynamic payment amount markup is built with text nodes. This is a reviewed source-level property, not a substitute for a full XSS audit of every dependency and every page script.
- `/voip` uses same-origin-only script, style and font CSP directives. The Voice page has no Google Fonts request or third-party runtime script. Other legacy NESS Suite pages have separate CSP policies and are not implicitly covered by this Voice-specific policy.
- Voice identity uses classical P-256 ECDSA. Media uses the browser's standard WebRTC DTLS-SRTP. There is no PQC, no ML-KEM/ML-DSA, and no application-layer Insertable Streams transform in this release. Do not describe it as post-quantum or quantum-resistant.
- `_voip_purchase_binding_ready()` is intentionally hard-coded to return `False`. No environment variable enables paid Voice minute sales. This release does not lift the purchase gate.

## Production release gates

1. Implement intent-bound NCH settlement using a unique per-intent deposit address derived from a validated account-level xpub, or another chain-supported independently verifiable binding, and add adversarial race-condition tests before enabling sales.
2. Configure and load-test TURN; default to relay-only if hiding peer IP addresses is a product requirement.
3. Validate real Android/browser behavior, audio quality and reconnection on constrained networks.
4. Validate Web Push delivery, installation contexts, Android battery-policy behavior and notification revocation on the actual supported device/browser matrix; add a native background call service only if product requirements justify its additional platform and privacy surface.
5. Replace in-memory fixed-window rate buckets and HTTP polling with shared rate-limit/pub-sub infrastructure before scaling beyond a single application process.
6. Complete a reviewed PQC roadmap before making any post-quantum security claim. The present release is classical cryptography only.
7. Review privacy retention, abuse limits, refunds, service-closure treatment of non-expiring balances, and applicable prepaid-credit regulations for each launch market.

## Shared interface and theme behavior

NESS Voice uses the NESS SUITE-wide theme preference. `static/js/theme.js` is loaded synchronously in the document head on every first-party service so the saved `ness_theme` (`light` or `dark`) is applied before the page styles paint. The same controller owns the theme button on every service; product scripts must not register their own toggle handlers. Changes propagate to other open same-origin tabs through `BroadcastChannel`, with the `storage` event as a fallback. A new page reads the same preference on navigation, and a page restored from the back/forward cache re-reads the durable preference on `pageshow`/visibility restoration. Synchronization is scoped to the same browser profile and origin; it is not cross-device account sync.

The suite drawer is styled by `static/css/suite-nav.css`, shared by every service. NESS Voice intentionally does not import the full TempMail `app.css` because its isolated visual system should not inherit unrelated global form, body, and layout rules. Its stylesheet maps the same theme preference onto all Voice panels, forms, dialogs, status elements, and navigation surfaces.

Incoming and outgoing call states use an embedded, same-document SVG symbol sprite. The direction is derived from the actual call role (`caller` or `callee`), not from a client-supplied label. Incoming request cards distinguish locally pinned contacts from identities that have not been pinned; an unpinned identity cannot be accepted. The call controls use accessible SVG icons and explicit labels. No icon font, third-party icon CDN, remote SVG, or additional runtime dependency is introduced. Both directions have separate dark/light theme tokens and responsive layouts down to 320 CSS pixels.

The UI does not request, infer, import, or use phone numbers, SIM identifiers, email addresses, or the device address book. The primary **Copy identity code** action copies the complete public `NESSVOICE1:` code directly, with a selectable manual-view fallback when clipboard access is unavailable. The internal `nv_…` reference is not presented as a user-shareable identity; incomplete identifiers receive a direct instruction to use **Copy identity code**. The import parser validates the version, P-256 public-key coordinates, payload size and public-only shape; Web Crypto then imports the point as a P-256 verification key, and the wallet ID is recomputed and matched. It rejects private-key/recovery material and provides specific guidance for malformed codes, self-import attempts, blocked identities or duplicate contacts. Contextual actions allow the user to copy their complete identity, open an existing contact or unblock a contact directly from the import feedback. Trust confirmation is an in-app dialog that displays the complete fingerprint and supports keyboard focus/escape handling. There is no local self-contact preview: a separate browser profile creates a distinct identity and can follow the real contact-import and trust flow.


## Presence, call history and continuity

The detailed lifecycle invariants, device/tab ownership rules, idempotency model, recovery semantics, ICE retry bounds, billing conservation rules and event retention policy are documented in [NESS Voice Continuity Engine](NESS_VOICE_CONTINUITY_ENGINE.md). This specification is the operational reference for these behaviors; it also lists the single-process and physical-device validation limits.


- Presence is an ephemeral server lease, not a guarantee that a person can answer. Visible clients refresh their signed presence lease every 25 seconds; leases expire after 75 seconds. `online`, `away`, and `busy` are published states. An active call forces `busy` on the next presence update. `offline` is best-effort on page exit; lease expiry is the authoritative fallback.
- Presence lookup is requested only for identities in the local contact book (maximum 100 per request). It returns coarse states only, not last-seen timestamps or network addresses. Presence may be stale for up to the lease expiry and must never be used as authorization to call or accept.
- The incoming-call inbox remains authenticated and browser-page based. An opt-in Web Push wake-up path exists, but delivery and OS wake-up are best effort; callers must not interpret `online` or an active Push subscription as guaranteed background reachability.
- Outgoing call presentation has distinct evidence levels: `CALLING` means the invitation exists; `ALERTED` means the authenticated callee page displayed it; `RINGING · PWA` means the foreground page's Web Audio output pipeline progressed and the server is receiving a fresh signed, device/tab-bound audio-session heartbeat. Where supported, the page probes `AudioContext.getOutputTimestamp()`; older browsers fall back to the weaker context clock. This proves browser output-pipeline activity, **not** physical speaker output or human hearing. Background Push never creates `RINGING · PWA`. Native Android ringtone delivery requires a separate native companion and is specified in `NESS_VOICE_AUDIBLE_ALERTS_ANDROID_2026-11-25.md`; it is not present in this repository.
- The focused call dialog uses an opaque theme surface rather than the translucent panel backdrop effect, preventing diagonal translucent overlays from reducing text contrast on mobile compositors. Avatar pulse animations are phase-driven (`calling`, `ringing`, `connecting`, `connected`, `reconnecting`) and explicitly disabled for users who request reduced motion. These animations indicate call lifecycle state, not measured audio amplitude.
- Completed call history is scoped to the authenticated Voice identity and exposes only call direction, peer identity, coarse outcome, timestamps, and server-accounted billed seconds. Local contact names remain local. The server's existing call-retention cleanup removes ended call rows after 90 days.
- On page restoration, the client asks the server to reconcile active sessions and refreshes call history. A browser reload destroys its `RTCPeerConnection`; this build does not claim seamless media resumption after reload. Existing server heartbeats, reconnect grace, billing settlement and reservation release remain authoritative. If both media endpoints do not resume heartbeats, the server ends the session and releases unused reserved time.
- Presence is advisory and call-state authorization remains enforced by the signed call endpoints. It is not a durable user account, cross-device sync, or an always-on notification service.


## Background notification transport

The PWA manifest and root Service Worker support opt-in Web Push wake-up notifications. The application server owns VAPID signing, subscription storage, a transactional outbox, short-lived delivery, and revocation. The browser's push service remains a transport dependency, not an application SaaS dependency. The notification contains only an opaque event ID and expiry; it cannot authorize an answer. Opening NESS Voice causes an authenticated fetch of the current inbox. Push delivery and OS wake-up are best effort and must never be represented as guaranteed.

Incoming-call push asks the browser/OS to use its default notification sound (`silent: false`) and a vibration pattern; the dispatcher uses Web Push urgency `high`. These are platform requests, not playback receipts. A PWA cannot configure Android's notification-channel ringtone URI or inspect whether the speaker emitted sound. The visible-page Web Audio ringtone is a separate foreground-only path and is not treated as background playback.

Subscription endpoints are restricted to HTTPS browser push service host suffixes. Operators must also enforce outbound network egress restrictions to prevent private-network and metadata-service access; DNS hostname checks alone are not a complete SSRF boundary.

### Installable app and background notifications

NESS Voice can be added to a supported device home screen through the browser's install flow. It retains the same origin, manifest identity (`/voip`) and launch route. On supported browsers, Web Push is requested only after an explicit user action. On iPhone and iPad, the user must add the web app to the Home Screen before requesting Push permission.

An installed app context with no local Voice identity does not silently create a replacement identity: it asks the user to restore an encrypted recovery backup or explicitly create a new identity. This protects existing identity continuity when a platform uses a separate storage context for installed web apps. Create a recovery backup before installation or moving between browser contexts. Push remains best-effort and does not establish presence or guarantee call delivery.


## Workspace navigation and identity QR sharing — 2026-11-28

NESS Voice now presents four focused workspace views: Voice, Contacts, Activity and Settings. The tab list supports keyboard arrow navigation and remembers the active view for the current browser tab. Incoming call surfaces and call-media behavior remain unchanged; the UI reorganization does not alter call signaling, NCH accounting, identity storage or native media ownership.

The identity action opens a locally generated QR code with a NESS mark. The code contains a same-origin `/voip` invitation URL whose public identity is carried in the URL fragment, not the HTTP query string. Fragments are processed by the receiving browser and are not included in the initial HTTP request. The receiver gets a pre-filled public identity code and must explicitly review it. Saving a contact still requires the existing full-fingerprint comparison through a separate trusted channel.

NESS Voice does not send SMS or chat messages. The QR can be scanned in person; alternatively, the user can copy the invitation URL or public identity code and paste it into a messaging channel they choose. The QR generator is vendored locally (`qrcode@1.5.3`, MIT license) and pinned with Subresource Integrity; no third-party QR service or operating-system share sheet is invoked.

Contact lists are paginated at 12 entries per page rather than placed in an independently scrolling box. Call history uses the existing server cursor (`before_id`) with 12 entries per page and explicit Newer/Older controls.

## Paid IP masking relay and group-call policy — M5.3.1.44 / M5.3.1.45 hardening

The optional IP-masking path uses the existing Coturn REST integration and the existing 1:1 signed call lifecycle. It is not a replacement VoIP stack. Direct calls remain the default. Paid relay is only advertised when TURN/TURNS endpoints, a strong shared secret, an exact public relay IP allowlist (`NESS_VOIP_TURN_RELAY_IPS`), a valid credit-second rate, a bounded credential TTL and an explicit operator guardrail attestation are configured. The server validates the sender's inner identity signature and binds call/from/to/type before it accepts relay SDP or ICE. Relay candidates must use a pinned public Coturn relay IP; SDP origin, connection and RTCP addresses may not disclose a concrete endpoint. Caller-funded relay time is charged only after the browser confirms both selected ICE candidates are relay and both media heartbeats are fresh; the per-call rate is immutable. See [Paid relay and group-call policy](NESS_VOICE_PAID_RELAY_AND_GROUP_CALL_POLICY_M5_3_1_44.md), the [M5.3.1.45 TURN/signaling hardening note](NESS_VOICE_M5_3_1_45_TURN_SIGNALING_HARDENING_2026-12-08.md), and the sample [Coturn configuration](../deploy/coturn/turnserver.conf.example).

The Coturn static-secret credentials are bearer credentials until expiry; the Flask application cannot revoke a credential already issued to a client at call end. The app reuses one per-call/per-participant credential lease across retries and rotates it only in the configured renewal window. Operators must configure Coturn quotas, bitrate/capacity limits, firewalling, private-peer deny ranges and monitoring, and must explicitly accept this boundary before setting `NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED=1`. Run `python scripts/check_voip_coturn_config.py --env-file .env --turnserver-conf /etc/turnserver.conf` before deployment; this is a static file audit, not a live NAT/UDP/TLS test. Real Coturn/mobile-network qualification is required before enabling paid relay. Group calling remains release-gated. Its commercial model is a monthly subscription paid only by the conference initiator; invitees and moderators joining through the shared link are free and are never charged participant-minute Voice credits. Server-side LiveKit control and subscription enforcement are implemented, but the actual PWA/native SFU client and production token-revocation qualification must pass before group audio is exposed.
