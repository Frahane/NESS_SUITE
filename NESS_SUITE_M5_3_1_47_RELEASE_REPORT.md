# NESS SUITE M5.3.1.47 — LiveKit SFU Control Plane (Staging)

**Release date:** 2026-12-08  
**Base:** NESS SUITE M5.3.1.46 — Conference Lifecycle & Moderation  
**Release status:** backend integration delivered for staging; group audio is **not enabled for production**.

## Executive summary

M5.3.1.47 adds a LiveKit-backed SFU control-plane integration to the existing NESS Voice conference lifecycle. The same Flask/SQLite application code is retained for Termux and Linux/VPS. The intended production topology is NESS on Termux or VPS connecting over authenticated HTTPS/WSS to a separately operated Linux/VPS LiveKit SFU. Termux is not treated as a production public media server.

This is not an end-to-end group-audio release. The PWA conference screen is still a governance/control-plane UI; this archive does not vendor the browser LiveKit SDK or integrate the native Android LiveKit SDK. It therefore does not capture microphones, publish audio tracks or subscribe to remote participants. The conference start flow remains fail-closed while the release gates are false.

## Implemented in this release

- New `ness_voice_sfu.py` adapter for LiveKit's server-side room/participant control API, with bounded HTTP timeouts and server-held credentials.
- Opaque server-derived room and participant identities. NESS wallet identifiers and application identities are not used as LiveKit participant IDs.
- Room-scoped, short-lived participant JWTs. Listener tokens are non-publishing; speaker publishing permissions are derived from the authoritative NESS role and mute/floor state.
- LiveKit room creation, participant snapshot, permission reconciliation, participant removal and room deletion.
- NESS conference moderation operations wired to the SFU control plane. If a moderation operation cannot be confirmed at the media layer, the control plane does not report a false success.
- Durable SQLite media outbox for kick/ban/leave/expiry revocations and room deletion, with retry/reconciliation behavior after temporary SFU/API outages.
- Entitlement reconciliation for the existing commercial model: the **conference owner** pays for a 30-day NCH group subscription. Invitees and moderators are not billed by participant-minute and their prepaid Voice wallets are not read or debited for group attendance.
- Termux/VPS diagnostics extended to verify group-subscription tables and report active, expired and revoked entitlement counts.
- LiveKit deployment examples and operating documentation. The Compose template requires an operator-supplied security-reviewed, digest-pinned server image; no floating `latest` image is prescribed.

## Fail-closed release gates

The example environment keeps all relevant features disabled:

- `NESS_VOIP_SFU_ENABLED=0`
- `NESS_VOIP_GROUP_CALLS_ENABLED=0`
- `NESS_VOIP_SFU_GUARDRAILS_CONFIRMED=0`
- `NESS_VOIP_SFU_CLIENT_SDK_READY=0`
- `NESS_VOIP_SFU_TOKEN_REVOCATION_READY=0`

Do not change these to `1` to bypass testing. The browser and native Android clients must first be integrated with locally bundled, version-pinned SDKs, and microphone/background/reconnect behavior must be validated on real devices. The exact deployed LiveKit build must also be audited and the self-hosted token replay/refresh/revocation model proven. Successful `RemoveParticipant` alone is not proof that an already issued JWT is revoked.

The supplied LiveKit Compose template deliberately requires `LIVEKIT_SERVER_IMAGE` to reference an audited digest. This environment did not deploy a LiveKit server; therefore no actual DTLS/SRTP traffic, NAT traversal, media moderation or audio quality test was possible. The release does not claim those validations.

## Commercial and wallet invariants

- The subscription payer is the conference owner/initiator.
- The subscription term is configured for 30 days by default.
- Guest participants do not incur group-call minute charges.
- Guest Voice wallet balances and active 1:1 reserved seconds are not consumed by group attendance.
- Subscription expiry closes the room, revokes outstanding invitations, releases participants and queues idempotent room deletion.
- No per-participant billing behavior is activated by this release. Legacy billing tables remain historical/compatibility structures and are not the live monthly subscription path.

## Validation performed in this build environment

| Validation | Result |
|---|---:|
| Focused SFU, conference moderation and ops Python tests | 56 passed |
| Python suite excluding unavailable `tests/test_burn_download_quota.py` | 789 passed, 12 skipped, 81 subtests passed |
| JavaScript / MJS tests | 48 passed, 0 failed |
| Python compile checks for Voice backend and ops | PASS |
| JavaScript syntax checks for Voice client files | PASS |
| SQLite migrate + doctor smoke test on temporary DB | PASS |
| Real LiveKit server/network/media test | NOT RUN — no deployed SFU available |
| PWA microphone capture / publish / remote subscribe | NOT IMPLEMENTED / NOT QUALIFIED |
| Native Android LiveKit media integration | NOT IMPLEMENTED / NOT QUALIFIED |
| Android Doze, foreground service and device wake validation for group audio | NOT RUN |
| Production VPS deployment and load/failover test | NOT RUN |

`tests/test_burn_download_quota.py` could not be collected because `werkzeug.test` is not installed in this environment (`ModuleNotFoundError`). This module is excluded from the 789-pass Python run; it is not counted as successful. The 12 skips and 9 warnings are shown in the pytest run. The 81 subtests are reported by pytest's subtest plugin.

## Security notes / unresolved release blockers

1. **Client media:** bundle and pin a local LiveKit JS SDK under the strict same-origin CSP; integrate native Android SDK/bridge, runtime microphone permission, foreground service, audio routing, Doze/reconnect handling and remote-track lifecycle. Do not use a CDN shortcut.
2. **Token revocation:** self-hosted deployments must prove revocation or use a tested generation-fenced room rotation/session design that handles the original token and any refreshed token. Short JWT TTL is exposure reduction, not proof of immediate revocation.
3. **Server image / DTLS dependency:** the exact image must pass SBOM/SCA and patched DTLS dependency verification, be digest-pinned, and be tested against the chosen LiveKit server version. Do not deploy a floating tag or an image whose DTLS dependency remains affected by a known advisory.
4. **Media release gates:** retain fail-closed values until client, SFU build, token revocation, permission enforcement and payment binding are separately attested.
5. **Deployment topology:** SQLite remains single-host. Do not share its live database over NFS or use it as a multi-VPS distributed database. A horizontally scaled architecture needs a different shared transactional datastore and explicit distributed lease design.
6. **Termux role:** Termux can run the NESS control plane and SQLite for a single-host deployment; use a separately operated Linux/VPS SFU for internet-facing group media.

## Operational documents and key files

- `docs/NESS_VOICE_SFU_LIVEKIT_TERMUX_VPS.md`
- `docs/NESS_VOICE_CONFERENCES_TERMUX_VPS.md`
- `docs/NESS_SUITE_M5_3_1_47_GROUP_SFU_OWNER_SUBSCRIPTION.md`
- `deploy/livekit/README.md`
- `deploy/livekit/docker-compose.yml.example`
- `deploy/livekit/livekit.yaml.example`
- `ness_voice_sfu.py`
- `scripts/ness_voice_ops.py`

## Deployment decision

**Staging/control-plane integration: delivered. Production group audio: BLOCKED.**

This release can be installed for code review and staging without enabling group media. Do not announce or expose group audio to users until all release blockers above are resolved and the release gates are independently verified on the exact production build and supported Android/PWA clients.
