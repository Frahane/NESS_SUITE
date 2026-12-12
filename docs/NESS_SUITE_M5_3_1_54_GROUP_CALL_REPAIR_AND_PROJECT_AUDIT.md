# NESS SUITE M5.3.1.54 — NESS Voice Group Calls Repair and Project Audit

**Release date:** 2026-12-10  
**Base:** M5.3.1.53 — XBTS Dynamic Economic Engine  
**Scope:** full-project architectural review with a focused repair of the NESS Voice Groups workspace.

## 1. Release outcome

This release fixes the Group workspace's identity-readiness race and removes internal deployment/security language from the customer-facing interface. It does not claim that live group audio is production-enabled. The Groups control plane and moderation code are present, but the media service remains deliberately unavailable until its exact browser SDK, server image, network configuration and revocation behaviour pass independent qualification.

The PWA remains the supported end-user client. A native Android APK is not required to use NESS Voice. Termux is supported as a development/application runtime; the public media relay/SFU belongs on a properly networked Linux VPS, not on a battery-managed Android Termux process.

## 2. Confirmed cause of the stuck Groups screen

The browser API bridge in `static/js/voip.js` defines readiness as:

`identity && deviceId && tabInstanceId`

Before this repair, `bootstrap()` awaited `initializeIdentity()` and immediately dispatched `ness-voice-identity-ready`. The tab identifier was only created later inside `startCrossTabSync()`, after native-device and push setup. The Groups module handled the event once, saw `NessVoiceConferenceApi.ready() === false`, returned, and received no second readiness event. Consequently the UI remained at “Initializing…” / “Waiting for your NESS Voice identity…” even though the cryptographic identity itself had initialized.

### Repair

- Extracted tab identity creation into idempotent `ensureTabInstanceId()`.
- Called it immediately after identity initialization and before dispatching `ness-voice-identity-ready`.
- Kept BroadcastChannel and cross-tab leader election at their existing later lifecycle point.
- Added a bounded readiness poll to the Groups module for missed events, browser restores and slower startup. It stops after 20 seconds and offers a visible “Try again” action rather than waiting forever.
- Added contract tests that assert the tab ID is initialized before the event is emitted.

This is an ordering repair, not a change to the cryptographic identity format or key storage.

## 3. Customer-facing UX changes

The former amber disclosure explained internal details about release checks, LiveKit, SFU images, SDK digests, TURN and participant-token revocation. It has been removed from the Groups page.

The interface now communicates only product-level information:

- The Groups panel explains room creation, invitations and moderation in ordinary language.
- The owner is shown as the payer of the 30-day plan; guests and moderators join free.
- The plan is displayed in USDT. The NCH amount is presented only as the exact amount attached to a particular checkout request; it is not described as a fixed NCH price.
- A checkout explains the exact payment amount, address and expiry, without exposing order-book blocks, maker data, asset IDs or oracle internals.
- Create/join forms and the subscription panel are hidden while group audio is unavailable. The room list remains available for recovery/history, and an ordinary message tells users that private NESS Voice calls remain available.
- The microphone and speaker guidance is user-oriented. The microphone stays off until the participant chooses to turn it on.
- Technical server/media errors are mapped to concise user-facing messages; detailed reasons remain in backend/operator logs.

## 4. Whole-project architecture map

The archive was reviewed as a connected application rather than treating the screenshot as an isolated component. The principal source areas and their responsibilities are:

| Area | Main source paths | Responsibility |
|---|---|---|
| Web application/runtime | `app.py`, `config.py`, `private_env.py`, `start.sh`, `stop.sh` | Flask application entry, runtime configuration, environment loading and process lifecycle. |
| Identity and Voice | `voip.py`, `voip_conferences.py`, `ness_voice_sfu.py`, `static/js/voip*.js`, `templates/voip.html` | NESS identity-backed messaging/calling, conference governance, media policy and PWA interface. |
| Payments and settlement | `payment_intents.py`, `payment_security.py`, `invoice.py`, `fiber_payment_assets.py` | Payment intents, verification controls, invoice lifecycle and asset-specific settlement support. |
| NCH wallet and economic oracle | `nch_xpub.py`, `nch_xpub_vectors.py`, `xbts_economic_oracle.py` | Wallet derivation/allocation safeguards and XBTS market observation/valuation. |
| Product services | `storage.py`, `burn.py`, `burn_public_api.py`, `tempmail` service modules, `wormhole.py`, `ssh.py` | Storage, burn, temporary mail, cross-chain and SSH product workflows. |
| Notifications | `notifications.py`, `native_push_delivery.py`, `native_suite_push_delivery.py`, `webpush_runtime.py` | Web Push, native push delivery, event processing and delivery receipts. |
| Operator/admin | `console.py`, `native_suite_operations.py` | Operator console, service operations and native-suite administration. |
| PWA presentation | `templates/`, `static/js/`, `static/css/`, `static/vendor/`, service-worker assets | Browser UI, local scripts/styles, offline/installable app behaviour and shared frontend modules. |
| Native shells and device integrations | `native/` (Android/iOS projects, bridge code, tests and build scripts) | Optional native platform adapters and qualification harnesses. The intended installed PWA does not require an APK. |

This map is a source-level responsibility map, not a claim that every product backend has been exercised against production services during this repair. The Group Calls work was traced across the page template, browser identity bridge, conference client, media client, signed API routes, SFU adapter, persistence and deployment configuration.

## 5. What the project already contains

The following capabilities are present in the audited M5.3.1.53 codebase and were preserved:

### Identity and client

- `static/js/voip.js`: P-256 NESS Voice identity lifecycle, signed same-origin requests, device identity, per-tab session coordination, presence, contacts, call UI and cross-tab leadership.
- `voice-identity-storage.js` and the shared NESS Vault modules: local identity/key persistence and recovery flows.
- `static/js/voip-conferences.js`: Groups workspace, room lifecycle UI, invitations, room list, owner subscription, admission/moderation UI, reports and audit history.
- `static/js/voip-conference-media.js`: PWA audio lifecycle, explicit audio-connect gesture, microphone-off startup, remote audio playback, reconnect and state reconciliation.

### Backend and governance

- `voip_conferences.py`: signed conference routes and group subscription/payment routes.
- `ness_voice_sfu.py`: LiveKit adapter, token construction and media service policy.
- SQLite schema includes rooms, memberships, invitations, bans, reports, audit events and a durable media-command outbox.
- The room lifecycle supports lobby/live/closed states, member leases, session recovery, invitations, capacity checks and owner/moderator/speaker/listener roles.
- Admission queues, raise-hand/floor controls, mute/unmute, mute-all, room lock, kick/ban, reports, audit and invitation revocation are implemented.
- Invite tokens are stored as hashes. Room membership is bound to a registered NESS identity, device and tab session.
- A participant's initial media token is deny-by-default. The server reconciles current NESS membership, checks the active owner subscription, reads back provider permissions and permits microphone-only publishing only for a currently authorized speaker/owner/moderator. Pending revocations prevent authorization from being reported as complete.
- Group billing is owner-only for 30 days. Invitees and moderators are not charged.

### Pricing and checkout

- The catalogue anchor remains USDT-denominated (`NESS_VOIP_GROUP_SUBSCRIPTION_PRICE_USDT`).
- The amount payable in NCH is recalculated for a new checkout from the executable XBTS buyer bids and the market-quality policy.
- Each payment intent persists its exact NCH amount and market snapshot. A retry of the same intent reuses its original amount; it must not be repriced after creation.
- The previous 5,000,000 NCH amount is not used as a live fixed tariff.

## 6. What is not yet production-qualified

The control plane is not the same as a working, publicly reachable audio service. These items remain blockers and must not be bypassed:

1. **Local browser SDK artifact:** `static/vendor/livekit-client-2.26.2.umd.js` is not present in this archive. The pinned reproducible builder is `native/scripts/build-livekit-client.mjs`, invoked with `cd native && npm run build:sfu-sdk`. The builder fetches the exact `livekit-client@2.26.2` package, verifies package name/version, copies the UMD bundle and license and records its SHA-256. In this build environment, `npm pack livekit-client@2.26.2` did not finish before the 120-second command timeout; no placeholder SDK file was added. Run the builder in Termux/VPS when npm registry connectivity is available, then independently verify the produced hash.

2. **LiveKit server image security:** As checked on 2026-12-10, the official LiveKit release page still lists `v1.13.11` as latest. LiveKit issue #5303 records a maintainer confirmation that the v1.13.11 `livekit/dtls` fork is affected by CVE-2026-135388 and that its forked Pion WebRTC dependency also lacked the GHSA-9pr8-85xc-qhv7 fix at the reviewed revision. The upstream Pion WebRTC advisory identifies `4.2.28` as the fixed upstream version, but this alone does not patch LiveKit's fork. Therefore **do not deploy the official `livekit/livekit-server:v1.13.11` image** and do not open the media gates on that basis. A patched LiveKit release or a separately built, dependency-audited, digest-pinned image is required.

3. **Public VPS networking:** Configure and test a stable public address, TLS/WSS reverse proxy, firewall policy, UDP media port range, TURN credentials and external reachability. The example compose/YAML files are templates, not deployable production credentials/configuration.

4. **Exact-image revocation qualification:** Run the complete create/connect/authorize/read-back/mute/kick/ban/leave/expiry/reconnect sequence against the exact server image and SDK pair. Verify that stale tokens or a disconnected participant cannot resume audio after membership or permission revocation. A successful API response alone is not proof; the existing server code intentionally reads back provider state.

5. **Physical-device acceptance:** Test the installed PWA in supported Android browsers, desktop browsers and iOS Safari where applicable. Verify microphone permissions, speaker playback after a user gesture, Bluetooth/audio routing, screen lock/background suspension, reconnect and browser process termination. Browser and OS background policies are not equivalent to a native foreground service; do not promise universal incoming/background-call behaviour.

## 7. Configuration state and release policy

`.env.example` deliberately keeps the following disabled:

- `NESS_VOIP_GROUP_CALLS_ENABLED=0`
- `NESS_VOIP_GROUP_SUBSCRIPTION_SALES_ENABLED=0`
- `NESS_VOIP_GROUP_SUBSCRIPTION_PAYMENT_BINDING_CONFIRMED=0`
- `NESS_VOIP_SFU_ENABLED=0`
- `NESS_VOIP_SFU_GUARDRAILS_CONFIRMED=0`
- `NESS_VOIP_SFU_SERVER_IMAGE_ATTESTED=0`
- `NESS_VOIP_SFU_CLIENT_SDK_READY=0`
- `NESS_VOIP_SFU_TOKEN_REVOCATION_READY=0`

`NESS_VOIP_CONFERENCES_ENABLED=1` keeps the signed conference governance routes available for development/recovery. It does not release live group audio or subscription sales. Do not switch these flags on until all qualification items above have been completed for the deployed build.

## 8. Deployment topology

- **Termux / SmartIDE:** develop, run the Flask application, validate the PWA and manage a single-host SQLite database. The same Python application code is used on Termux and VPS.
- **Linux VPS:** recommended for the always-reachable application service and required for the public SFU/media service. Keep the SFU independently monitored and updateable; do not run the public media service inside a mobile Termux lifecycle.
- **PWA:** browser-served static assets and standard WebRTC APIs. No APK build is required for the intended PWA path.

The SQLite design is single-host and is not to be placed on a shared network filesystem as if it were a multi-writer database. A future multi-instance deployment would need an explicit database/outbox architecture change.

## 9. Validation in M5.3.1.54

This release adds frontend contracts for the identity-ordering repair and for the absence of internal deployment language in the user workspace. Error handling was also updated so room-resume failures and media setup failures return product-level messages instead of internal provider details.

Validation results:

- Focused Groups/frontend/privacy contracts: **150 passed, 1 skipped, 68 subtests passed**.
- Full Python suite: **837 passed, 12 skipped, 82 subtests passed** (9 warnings).
- Root Node suite: **48/48 passed**.
- Native suite: **118/118 passed**.
- `node --check`: all three modified Voice modules passed.

`tests/test_burn_download_quota.py` was explicitly excluded from the Python run because `werkzeug.test` is not installed in this build environment; it was not collected and is not counted as passed. No live SFU session, external TURN traversal or physical Android microphone/speaker session was performed. Those are deployment acceptance tests, not results that can be inferred from source-level unit tests.

## 10. Next implementation order

1. Build and pin the local browser SDK bundle from the pinned npm package on a network-enabled Termux/VPS environment.
2. Obtain or build a LiveKit server image with both the DTLS fork and WebRTC fork updated to verified patched code; record its immutable digest and SBOM.
3. Deploy that exact image on a Linux VPS with TLS, public UDP and TURN configuration.
4. Run participant-permission, revocation, reconnect and expiry acceptance tests against that exact image.
5. Run Android PWA and desktop browser device tests.
6. Only then qualify the backend release flags and enable Group Calls/subscription sales.

The customer interface must continue to stay simple. The qualification details belong in operator documentation and diagnostics, not in the user's Groups workspace.
