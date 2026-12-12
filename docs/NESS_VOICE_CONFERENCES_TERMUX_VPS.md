# NESS Voice — Conference Governance, Termux and VPS Operations

## Scope of this release

M5.3.1.46 added the persistent conference **governance control plane**: room lifecycle, invitations, admission queue, owner/moderator roles, floor requests, speaker grants/revocation, mute, lock/unlock, kick, bans, reports, moderation review and append-only audit. M5.3.1.47 adds the LiveKit server-side SFU controller and moderation bridge described below.

**This is not yet an end-to-end group audio release.** The PWA/Android LiveKit media clients are not bundled or qualified, and the exact self-hosted SFU image plus token-revocation strategy have not passed production security testing. `NESS_VOIP_SFU_CLIENT_SDK_READY=0` and `NESS_VOIP_SFU_TOKEN_REVOCATION_READY=0` therefore keep the `start` endpoint fail-closed with `503 GROUP_MEDIA_NOT_READY`. Coturn remains a TURN packet relay and is not used as the group SFU.

## Same code, two deployment profiles

The Flask blueprint and SQLite schema are shared between Termux and VPS. Do not maintain a separate Android implementation of room logic. Run additive migrations before upgrading the app process. `NESS_VOIP_CONFERENCES_ENABLED=1` enables the conference lifecycle/control plane. Setting it to `0` makes every conference endpoint return HTTP 503 without mutating state. Group audio remains controlled by separate SFU release gates and is disabled by default.

Room creation and invitation issuance require stable client `request_id` values. The browser persists these opaque operation identifiers before sending the signed request. If the network response is lost, a retry reuses the identifier and recovers the original room/invitation operation; the server revokes and replaces the one-time invitation secret because raw invitation tokens are never stored in recoverable form. A retry cannot create a second room or silently leave multiple active secrets.

### Termux

Use the Termux private home directory for the live SQLite database when possible. Android shared storage (`/storage/emulated/0`, `/sdcard`) is convenient for exports and backups, but its filesystem bridge may not provide the locking/fsync semantics expected from SQLite WAL under multiple processes. Do not move an existing production database automatically; make a verified backup, choose a private path, then update `DB_PATH` deliberately.

```sh
cd "$HOME/NESS_SUITE"
python scripts/ness_voice_ops.py doctor
python scripts/ness_voice_ops.py migrate
python scripts/ness_voice_ops.py doctor
./start.sh --background --no-browser
python scripts/launch.py status
```

To reconcile expired conference sessions manually:

```sh
python scripts/ness_voice_ops.py cleanup
```

Stop the app using the existing launcher:

```sh
python scripts/launch.py stop
```

The app's normal cleanup worker also reconciles conference leases. The CLI cleanup is an operator tool, not a required foreground process.

### VPS / Linux

Run the same commands from the deployed release directory and under the same Unix account/environment used by the WSGI application:

```sh
cd /opt/ness-suite
python3 scripts/ness_voice_ops.py doctor
python3 scripts/ness_voice_ops.py migrate
python3 scripts/ness_voice_ops.py doctor
```

Then restart the **existing** NESS SUITE WSGI service using the service name already configured by the operator. Do not create an additional Flask development server or a second cleanup process. All workers must use the same `DB_PATH`, environment, and protected secrets file. SQLite is suitable only while the app is deployed on one host with a filesystem that supports SQLite locking; do not place one SQLite file on NFS and share it between VPS hosts.

## Conference lifecycle

1. Owner creates a lobby and receives a one-use invitation token. The database stores only its SHA-256 hash.
2. Invitee joins with an identity-signed request, the invitation token, registered device ID and tab ID. The member enters `waiting` and is muted by default.
3. Owner/moderator admits or denies. The admitted member is a listener and remains muted.
4. Owner/moderator may grant/revoke speaker, mute/unmute, lock/unlock, kick, temporary/permanent ban and review reports. The owner alone may appoint/demote moderators, transfer ownership, unban and end the room.
5. Every state transition is recorded in append-only `voip_conference_audit`. Audit can be browsed newest-first in pages or exported by the local operator to a mode-0600 JSON file.
6. Heartbeats maintain a member lease. If a page/app is suspended and a lease expires, the same identity on the same registered device may resume the previous membership. A resumed member is forced muted and must be granted the floor again. Voluntary leave, kick and ban do not use this recovery path.
7. When a room is ended, invitations are revoked and members are released. The owner can still inspect the closed room and its audit in read-only mode.
8. Lobby expiry closes the room and revokes invitations. Closed room records and audit events are retained in SQLite; no destructive retention purge is enabled in this release.

## Moderation model

- Owner: full room administration, moderator appointment/demotion, ownership transfer, unban, room termination.
- Moderator: admission, deny, speaker floor, mute, lock/unlock, kick/ban, reports and audit; cannot moderate the owner or another moderator, appoint moderators, transfer ownership, unban or end the room.
- Speaker/listener: raise/lower hand, report another member, leave.
- New admissions enter waiting and muted. In M5.3.1.47, floor grants, mute/unmute, removal and permission repair are connected to LiveKit server APIs. The client media SDK is still a release blocker, so this staging code must not be described as usable group audio.
- Temporary bans accept durations from 60 seconds to 90 days. `0`/omitted means permanent. Expired bans are removed during join processing.
- Invitations default to one use; owners/moderators can issue bounded multi-use invitations. The raw token is shown only at creation and is never recoverable from the server. Create a new invitation if the token is lost.

## Operations CLI

```sh
python scripts/ness_voice_ops.py doctor
python scripts/ness_voice_ops.py status
python scripts/ness_voice_ops.py migrate
python scripts/ness_voice_ops.py cleanup
python scripts/ness_voice_ops.py export-audit --conference-id ROOM_ID --output "$HOME/ness-audit/ROOM_ID.json"
```

The audit export is read-only, is created without overwriting an existing file, stores the export with mode `0600`, and prints a SHA-256 digest. Treat it as sensitive because it contains wallet identifiers and moderator actions.

An alternate database path may be supplied with `--database /path/to/tempmail.db` before the command. `doctor` and `status` are read-only. `migrate` is additive/idempotent. `cleanup` mutates conference lease/invitation state and writes audit entries.

## Limits intentionally retained

- Group audio remains unavailable pending PWA/Android LiveKit client integration, a security-fixed digest-pinned SFU image, and self-hosted token-revocation qualification. The server-side SFU controller is present in M5.3.1.47 staging.
- Commercial group access is a 30-day monthly NCH subscription paid by the conference owner/initiator. Invitees are free and are not charged from their prepaid Voice balances. Expiry closes the room, releases participants, revokes invitations and queues SFU room deletion. No participant-minute billing is active.
- No Python TURN relay replacement is provided; retain the existing Coturn path for individual relay calls.
- Closed conference/audit records are retained indefinitely in this release. Implement and test an explicit retention/export workflow before enabling automatic deletion.
- SQLite is single-host. Multi-host active/active deployment requires a server database and a shared distributed lease/notification backend.
- Notifications for room invitations are not a media guarantee. A future push integration must use opaque wake-up hints and retrieve room state only after identity-authenticated app startup.

## Retry and migration hardening (M5.3.1.46)

Moderation mutations are safe to retry after a lost HTTP response when the current member/room state and append-only audit prove the exact earlier transition. This includes admission/denial, speaker-floor grants/revocation, mute/unmute, kick/ban, ownership transfer, leave, hand raise/lower, invitation revocation, unban and report creation/review. A retry with conflicting parameters (for example a different ban reason or duration) is not treated as the same operation.

The invitation `request_id` migration is additive and is tested against a legacy invite table that lacks the column. Existing invitation hashes and usage counters are preserved. The migration can be run repeatedly; it must not reset or replace the current database.

For Termux and VPS, keep one authoritative SQLite database per running host. The CLI `doctor`, `status`, `migrate`, `cleanup` and `export-audit` commands are supported on both environments. Do not use shared Android storage as the live WAL database when private Termux storage is available. Do not share the SQLite file between multiple VPS hosts.


## SFU and owner subscription addendum — M5.3.1.47

The server-side LiveKit adapter (`ness_voice_sfu.py`) uses the LiveKit Twirp RoomService API. It creates isolated rooms, issues room-scoped short-lived JWTs, updates publisher permissions server-side, removes participants, reconciles the SFU snapshot against the NESS membership ledger, and retries media revocations through a durable SQLite outbox.

**Commercial rule:** Group calling is a monthly subscription paid exclusively by the conference initiator/owner. Every invitee and moderator joining via the initiator's shared link participates for free; they are not required to own Voice credits and are never checked or debited per minute. The fixed entitlement period is 30 days. Renewals extend from the current expiration; expired entitlements close the entire live room and revoke invitations. The price is an operator-owned NCH value and defaults to `0` (not configured), never guessed by the application.

The payment checkout uses the suite's payment-intent and transaction-claiming primitives. It is disabled by default until `NESS_VOIP_GROUP_SUBSCRIPTION_PRICE_USDT`, `NESS_VOIP_GROUP_SUBSCRIPTION_SALES_ENABLED`, and `NESS_VOIP_GROUP_SUBSCRIPTION_PAYMENT_BINDING_CONFIRMED`. The payer-facing NCH coin-hour amount is recalculated for each new intent using complete XBTSX.USDT bid depth; a missing/insufficient book blocks new sales. are explicitly configured and the production payment binding has been qualified. Purchase/renewal events and subscription records are append-only; the same intent/transaction retry is idempotent.

The PWA/native LiveKit SDK integration and production SFU security qualification remain deliberately gated. A `RemoveParticipant` success must not be confused with self-hosted token revocation. Keep `NESS_VOIP_SFU_TOKEN_REVOCATION_READY=0` until the exact deployed image and reconnect/replay tests prove revocation or an equivalent generation-fenced room strategy. The packaged UI exposes the monthly subscription checkout but does not claim that group audio is usable while the PWA/native media client release gate remains closed.

`deploy/livekit/docker-compose.yml.example` requires a digest-pinned, security-reviewed image via `LIVEKIT_SERVER_IMAGE`; it does not silently pull an unqualified tag. The SFU has not been installed or exercised against a real deployment in this environment. Termux runs the same NESS control plane; use a remote VPS/SFU for public media, not a phone-hosted public SFU.

See [`NESS_VOICE_SFU_LIVEKIT_TERMUX_VPS.md`](NESS_VOICE_SFU_LIVEKIT_TERMUX_VPS.md) and [`NESS_SUITE_M5_3_1_47_GROUP_SFU_OWNER_SUBSCRIPTION.md`](NESS_SUITE_M5_3_1_47_GROUP_SFU_OWNER_SUBSCRIPTION.md) for the operational model, flags, ports, payment flow and release criteria.


## SFU authorization and reconciliation hardening — M5.3.1.48

M5.3.1.48 makes every participant token a bootstrap-only credential. Initial JWTs explicitly deny `canPublish`, `canSubscribe`, and `canPublishData`; the token issuer no longer accepts a caller-provided publication grant. After the participant has connected, `/media/authorize` checks the server-observed opaque identity, re-reads the active signed NESS membership and lease, checks the owner's monthly subscription, reconciles the complete LiveKit permission object and reads it back before returning authorization.

All grant operations (speaker promotion, moderator promotion and unmute, including idempotent retry paths) now recompute current authority from SQLite instead of replaying a cached `canPublish=true` decision. Reconciliation excludes expired member leases even if a delayed cleanup has not rewritten their membership row. It closes the room and queues durable SFU deletion when the owner-paid subscription expires.

The reconciliation algorithm holds one SQLite `BEGIN IMMEDIATE` write reservation across its bounded control-plane mutation batch so a concurrent revoke cannot be overtaken by an older grant. Independent participant mutations are dispatched concurrently with at most eight workers (room capacity is capped at eight), limiting control-plane lock time to the SFU request timeout rather than one timeout per participant. Any failed operation aborts convergence; callers mark media degraded and new authorization remains blocked. This remains a **single-host SQLite** design: do not share the database across multiple VPS hosts or NFS.

The release gate now also requires an exact image digest (`NESS_VOIP_SFU_SERVER_IMAGE_DIGEST`) plus explicit operator attestation (`NESS_VOIP_SFU_SERVER_IMAGE_ATTESTED`). The digest syntax check alone is not supply-chain verification. As of 2026-12-08, the latest official LiveKit server tag is still v1.13.11; LiveKit issue #5303 records confirmation that its embedded Pion DTLS fork is affected by CVE-2026-135388 and its WebRTC fork is affected by GHSA-9pr8-85xc-qhv7. No official image is approved here. Keep all audio release gates closed until an exact patched image, browser/native clients and self-hosted revocation strategy pass real integration and device tests.

Validation for this increment is documented in `docs/NESS_SUITE_M5_3_1_48_SFU_AUTHORIZATION_RACE_HARDENING.md` and the external release report. Unit tests use deterministic SFU doubles; they do not prove public media deployment or device audio.


## Client media lifecycle hardening — M5.3.1.49

The PWA/WebView client exposes separate controls for speaker playback and microphone publication. If browser autoplay is blocked, a listener can use **Enable speaker audio** without receiving any publication permission. Microphone publication still requires a fresh NESS `/media/authorize` response and `canPublish=true`.

A failed membership heartbeat (429, 5xx, network error or timeout) immediately disconnects local media and stops microphone capture. The client reconnects only after a new authenticated NESS room-state response confirms an active membership, live room, ready SFU and current media generation. Invalid identity/session responses reset the local room session.

The supported product client is the browser-installed PWA. On Android PWA, iOS/iPadOS, macOS, Windows and Linux, microphone capture and playback use the browser's standard secure-context `getUserMedia`, `RTCPeerConnection` and Web Audio/media-element APIs, with the same locally served LiveKit JavaScript bundle. No APK, Android SDK, Gradle, Xcode or native LiveKit SDK is required for this product path. Browser/OS policy differences (permissions, autoplay, suspension and background execution) are handled as capability constraints; the PWA must fail safely when a browser suspends or revokes media access.

`NativeConferenceMediaSessionService` and `NessSuiteNativeBridge` remain an optional adapter for a separately maintained trusted Android WebView host only. They are not called by a normal browser-installed PWA, must not gate conference start, media authorization or release readiness, and are not a deliverable or prerequisite. Physical Android host tests are relevant only if that optional wrapper is deliberately retained.

Do not set `NESS_VOIP_SFU_CLIENT_SDK_READY=1` until the exact local bundle exists at `static/vendor/livekit-client-2.26.2.umd.js`, the independently verified SHA-256 is configured, and real browser ICE/audio tests pass. The bundle can be produced from the exact npm package using `cd native && npm run build:sfu-sdk`. The SFU, group-call, server-image and token-revocation gates must remain `0` until the universal PWA qualification matrix is signed off. The optional `NESS_VOIP_SFU_ANDROID_HOST_ATTESTED` diagnostic is not part of this gate. See [`NESS_SUITE_M5_3_1_49_RELEASE_REPORT.md`](NESS_SUITE_M5_3_1_49_RELEASE_REPORT.md).
