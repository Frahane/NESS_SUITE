# NESS SUITE M5.3.1.48 — SFU Authorization Race Hardening

Date: 2026-12-08
Base: M5.3.1.47 LiveKit SFU control-plane staging archive

## Release decision

This is a security and concurrency hardening increment for the staged NESS Voice LiveKit control plane. It is **not** a group-audio production launch. The browser LiveKit SDK bundle, Android LiveKit-native client, exact safe SFU image and self-hosted token revocation strategy are not qualified in this environment. All media release gates remain fail-closed by default.

## 1. Bootstrap credentials are deny-by-default

`LiveKitSFU.participant_token()` no longer accepts a `can_publish` argument. Every issued participant JWT is explicitly constrained to:

- `roomJoin=true` for one opaque room;
- `canPublish=false`;
- `canSubscribe=false`;
- `canPublishData=false`;
- `canUpdateOwnMetadata=false`;
- a bounded 30–120 second initial TTL, which must end at least 15 seconds before the configured NESS membership lease.

The display name sent to LiveKit is generic; no wallet ID, account identifier or user-entered display name is placed in the SFU identity/name. The NESS API secret remains server-only.

The initial token does not grant a member a microphone or remote audio. After the client has connected to the assigned room, it must call the authenticated `/media/authorize` route. NESS verifies the connected opaque participant identity, active device/tab-bound membership, fresh member lease, current room lifecycle, owner subscription and ban state. It then converges the entire room's connected participants against current NESS authority, fetches the LiveKit permissions again, and only returns an authorization success when all four permission dimensions (`canPublish`, `canSubscribe`, `canPublishData`, and the exact `canPublishSources` allowlist) match the current database state and there are no pending revocation operations. For NESS Voice, the only permitted publish source is `MICROPHONE`; camera, screen share and screen-share audio are never allowed.

## 2. No stale grant replay

Speaker promotion, moderator promotion and unmute no longer send a cached `canPublish=true` instruction after committing an old decision. These paths run a fresh SFU snapshot against current NESS membership/role/mute/lease/subscription state. This includes idempotent retry branches. A newer revocation that wins the SQLite serialization point therefore cannot be overwritten by an older promotion retry.

`_reconcile_sfu_snapshot()` also treats an expired `last_seen_at` lease as ineligible even if a delayed cleanup has not yet changed `member_state` from `active`. Participants which are unknown, waiting, stale, banned, left, or part of an ineligible/closed room are removed. Every retained connected participant has explicit `canPublish`, `canSubscribe`, `canPublishData`, and `canPublishSources` checked; missing permission fields or any non-microphone source are treated as drift rather than as implicit deny.

## 3. Bounded parallel SFU convergence

A conference is capped at eight participants. Previously, reconciliation applied every participant mutation sequentially while holding SQLite's write reservation. In the worst case, eight control requests could multiply the configured four-second request timeout and hold up all room lifecycle/moderation writes for a prolonged interval.

M5.3.1.48 first calculates the complete mutation set from the current database authority, then executes independent participant removals/permission repairs in a `ThreadPoolExecutor` bounded to at most eight workers. The `BEGIN IMMEDIATE` write transaction remains held until the batch completes, preserving same-host linearizability against concurrent moderation, lease renewal, owner/subscription changes and grants. This caps the expected network wait close to one configured SFU request timeout rather than one timeout per participant.

If one mutation fails, the transaction is rolled back and the caller must keep media degraded. Some independent provider operations may already have succeeded; the next reconciliation re-reads the provider snapshot and the unchanged NESS authority, then converges again. This is intentional fail-closed recovery, not a false all-or-nothing claim about a remote API.

The design is still **single-host SQLite**. Do not share the DB over NFS or among multiple VPS instances. A multi-host deployment requires a server database, distributed lease/fencing and a shared durable media-command system.

## 4. Subscription expiry is a media lifecycle transition

The only payer remains the room initiator through a 30-day monthly NCH group subscription. Invitees/moderators are free and are not charged to their Voice wallets. The reconciliation transaction re-checks the owner's active entitlement. If it has expired, the room is ended, members are released/muted, invitations are revoked and a durable `delete_room` operation is queued. The media authorization path returns an explicit expiry failure and never opens permissions for an expired room.

## 5. Exact image attestation and upstream security hold

The `.env.example` and operator diagnostics now include:

- `NESS_VOIP_SFU_SERVER_IMAGE_ATTESTED=0`
- `NESS_VOIP_SFU_SERVER_IMAGE_DIGEST=`

The digest must be written as `sha256:` followed by 64 hexadecimal characters. The Boolean attestation is a separate operator decision. **This syntactic check is not itself a signed supply-chain attestation** and does not prove that the running container matches a reviewed image. Operators must independently record the exact running image digest, SBOM, source/build provenance, Go `replace` directives and embedded forks, patched module code, vulnerability scan and runtime deployment identity before raising the flag.

As of 2026-12-08 the official LiveKit release listing still shows v1.13.11 as latest. LiveKit issue #5303 contains a contributor confirmation that the `livekit/dtls/v3` fork in v1.13.11 was not patched for CVE-2026-135388, and that the forked `webrtc-pion` dependency in the reviewed revision also lacked GHSA-9pr8-85xc-qhv7. The fact that an image scanner reports the fork under a downstream module name does not establish safety. NESS therefore does not approve the v1.13.11 official image or any unverified custom build.

Security references reviewed on 2026-12-08:

- LiveKit release listing: https://github.com/livekit/livekit/releases
- LiveKit issue #5303 and contributor confirmation: https://github.com/livekit/livekit/issues/5303
- Pion DTLS CVE-2026-135388 / GHSA-7c2r-jhm9-43vf: https://github.com/advisories/GHSA-7c2r-jhm9-43vf
- Pion WebRTC GHSA-9pr8-85xc-qhv7: https://github.com/pion/webrtc/security/advisories/GHSA-9pr8-85xc-qhv7
- LiveKit token grant defaults and self-hosted revocation behavior: https://docs.livekit.io/frontends/reference/tokens-grants/

## 6. Release gates remain closed

The following are separate gates; setting one does not substitute for another:

- `NESS_VOIP_SFU_ENABLED`
- `NESS_VOIP_GROUP_CALLS_ENABLED`
- `NESS_VOIP_SFU_GUARDRAILS_CONFIRMED`
- `NESS_VOIP_SFU_SERVER_IMAGE_ATTESTED` plus the exact image digest
- `NESS_VOIP_SFU_CLIENT_SDK_READY` plus local browser SDK file and matching SHA-256
- `NESS_VOIP_SFU_ANDROID_HOST_ATTESTED` is optional evidence for a separately maintained native Android host/bridge only. It does not gate the browser-installed PWA on Android or any other OS.
- `NESS_VOIP_SFU_TOKEN_REVOCATION_READY` after self-hosted reconnect/token-refresh/revocation testing or an equivalently proven fencing design

The browser bundle is pinned as a version target in the adapter, but the bundle is not present in this archive. No runtime CDN fallback is allowed. The existing native libwebrtc call engine is not the LiveKit room client. No real DTLS/SRTP media path or audio routing was exercised against a deployed SFU in this environment.

## 7. Validation scope

The release tests cover token construction/signature and deny-by-default permissions, exact image digest formatting, explicit permission writes, expired member leases, owner subscription expiry, stale grant races, authorization read-back and bounded parallel participant mutations. The tests use deterministic SFU doubles and do not replace tests against a patched, digest-pinned LiveKit deployment, PWA/browser clients, Android devices in Doze/foreground service, LTE/Wi-Fi/NAT traversal, audio route switching, or production VPS operations.

See the external M5.3.1.48 release report for exact test counts, known uncollected test module and archive/manifest checksums.
