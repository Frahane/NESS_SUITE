# NESS Voice — LiveKit SFU, Termux and VPS

## Architecture boundary

NESS is the control and billing authority. LiveKit is the media forwarding plane. Coturn remains a separate ICE relay for the existing one-to-one call path; Coturn is not used as a group SFU and does not enforce NESS speaking rights.

The shared Flask backend (`voip_conferences.py`) controls the media adapter (`ness_voice_sfu.py`) through LiveKit's server-side Twirp `RoomService` API. Participant credentials are signed only by NESS using the server-only LiveKit API secret. Browser/native code must never receive that API secret or a room-admin JWT.

LiveKit room and participant IDs are HMAC-derived opaque values. Wallet identifiers and NESS public identities are not sent as SFU identities. The LiveKit participant `name` is generic; NESS display names remain in the NESS control-plane database. Participant grants are room-scoped, `canPublish` is assigned from the authoritative role/mute state, `canSubscribe` is enabled, and `canPublishData` is explicitly denied.

## Implemented server-side functions

- Idempotent room provisioning/deletion and recovery after a lost Twirp response.
- Server-issued short-lived participant JWTs; listener JWTs cannot publish audio/data.
- Server-side permission enforcement for floor grants, mute, floor revoke and demotion.
- Kick/ban/leave/expiry revocation requests persisted in a durable SQLite outbox.
- SFU participant snapshot reconciliation: unknown/waiting/kicked/banned/lease-expired identities are removed; publish/subscribe/data permissions are repaired to match NESS membership/role/mute. Independent per-participant mutations run in a bounded parallel batch while a single SQLite write reservation prevents stale moderation grants from overtaking newer transitions.
- Subscription entitlement enforcement: the conference owner must hold an active 30-day NCH Group subscription. Invited participants are not charged and their Voice wallets are not read or debited for conference attendance.
- Subscription expiry closes the room, releases all members, revokes outstanding invitations and queues an idempotent LiveKit room deletion. A maintenance cleanup and participant heartbeat both reconcile this lifecycle.
- No participant-minute billing is active in this architecture. Legacy participant billing tables are not used by the live monthly-subscription path.

The release gates are intentionally independent:

```dotenv
NESS_VOIP_SFU_ENABLED=0
NESS_VOIP_GROUP_CALLS_ENABLED=0
NESS_VOIP_SFU_GUARDRAILS_CONFIRMED=0
NESS_VOIP_SFU_SERVER_IMAGE_ATTESTED=0
NESS_VOIP_SFU_SERVER_IMAGE_DIGEST=
NESS_VOIP_SFU_CLIENT_SDK_READY=0
NESS_VOIP_SFU_TOKEN_REVOCATION_READY=0
```

Do not enable these values simply to test the API. The client SDK gate must only be raised after PWA and native clients are bundled, permissions are verified, and real devices pass background/resume/network tests. The token-revocation gate requires proof against the exact production SFU build, including replay of the original JWT and any token refreshed while connected.

## Client integration status

The server-side SFU control plane is implemented, but this delivery does **not** bundle the LiveKit browser SDK or native Android LiveKit SDK. The current PWA conference view remains a governance/control-plane UI; it cannot yet capture a microphone, publish an audio track or subscribe to remote audio. The `NESS_VOIP_SFU_CLIENT_SDK_READY` gate therefore remains `0`, and the conference start endpoint must remain fail-closed. A local SDK bundle/build pipeline and Android native integration must be completed and tested before audio can be described as operational. No third-party CDN script is permitted by the strict `/voip` Content Security Policy.

## Important self-hosted security limitation

LiveKit's access-token documentation distinguishes Cloud revocation from self-hosted behavior. Self-hosted removal and permission changes do not invalidate already-issued participant JWTs; connected clients may also receive refreshed tokens. Therefore a 30–120 second initial JWT TTL is a useful exposure limiter, but it is not by itself a strict kick/ban revocation guarantee.

NESS fails closed by default with `NESS_VOIP_SFU_TOKEN_REVOCATION_READY=0`. Do not set this to 1 until the deployed LiveKit version has a documented self-hosted token revocation mechanism enabled and verified, or NESS has implemented and tested an equivalent generation-fenced room rotation. A successful `RemoveParticipant` response is not sufficient evidence.

## SFU image security hold

As checked on 2026-12-08, LiveKit's published release listing still identifies `v1.13.11` as latest. LiveKit issue #5303 records a maintainer/contributor confirmation that this image's `livekit/dtls/v3` fork is affected by CVE-2026-135388 because its fixes were not backported. The same response confirms that the `webrtc-pion` fork included in the reviewed server revision is also affected by GHSA-9pr8-85xc-qhv7. The upstream Pion DTLS fixed release is 3.1.13; the Pion WebRTC fix is 4.2.28. Those upstream version numbers do not certify a downstream LiveKit fork: inspect the actual replace directives and embedded module code. See LiveKit issue #5303 and the Pion advisories linked below. The official scanner can miss a fork because its embedded module path differs from upstream. Accordingly, this release does **not** approve v1.13.11 or any unverified custom rebuild for production.

The Compose template requires `LIVEKIT_SERVER_IMAGE` to be provided as an audited, digest-pinned image. Do not point it at `latest`, v1.13.11, or an unverified fork. `NESS_VOIP_SFU_SERVER_IMAGE_ATTESTED=1` and `NESS_VOIP_SFU_SERVER_IMAGE_DIGEST=sha256:<64-hex>` are separate mandatory release gates; they are operator evidence fields, not an automated proof that the runtime image matches a reviewed source tree. Re-run software composition analysis against the exact image, inspect vendored/replace dependencies, verify build provenance and confirm both Pion fixes before deployment. This environment has no running LiveKit server, so the media plane has not received a real network/device qualification.

Security references reviewed 2026-12-08:

- LiveKit issue #5303: https://github.com/livekit/livekit/issues/5303
- Pion DTLS GHSA-7c2r-jhm9-43vf / CVE-2026-135388: https://github.com/advisories/GHSA-7c2r-jhm9-43vf
- Pion WebRTC GHSA-9pr8-85xc-qhv7: https://github.com/pion/webrtc/security/advisories/GHSA-9pr8-85xc-qhv7
- LiveKit access token, self-hosted revocation and grant defaults: https://docs.livekit.io/frontends/reference/tokens-grants/

## Deploy profile

### VPS / Linux

LiveKit should run as a separate Linux service on a stable, public IP. Use `deploy/livekit/livekit.yaml.example` and `docker-compose.yml.example` as templates. Docker host networking is the recommended deployment mode for WebRTC UDP media. Put the signaling/API port behind a TLS reverse proxy; use a trusted certificate. Do not expose the management API publicly if a private backend network is available.

Typical LiveKit ports to plan and firewall deliberately:

- TCP 7880: signaling and server API, normally behind reverse proxy/TLS.
- TCP 7881: WebRTC ICE/TCP fallback.
- UDP 50000–50100: WebRTC media range in this template.
- Optional embedded LiveKit TURN/UDP 3478 and TURN/TLS 5349 (or 443 when no L4 load balancer is used), with dedicated DNS and trusted certificate.

The embedded LiveKit TURN service is distinct from the existing NESS Coturn service. If enabling it, configure the `turn` section with its own domain/certificate and verify ICE relay using real devices. Keep ports closed when the feature is not configured.

### Termux

The Flask API and SQLite business/control logic run unchanged in Termux. Run the active DB in Termux's private app home, not Android shared storage. Do not run a public multi-user SFU on an ordinary Android phone: mobile lifecycle, public UDP reachability, thermal limits and bandwidth make it unsuitable as a production media host. The Termux backend should connect over authenticated HTTPS to a separately deployed LiveKit SFU on a VPS or other supported Linux host.

### SQLite constraint

SQLite remains single-host. A Termux backend may use its own local SQLite DB while connecting to a remote SFU; a VPS deployment may use the same schema and code. Do not share the SQLite database file over NFS between multiple Flask/SFU hosts. Multi-host active/active control-plane deployment requires a server database and distributed lease/locking/outbox design.

## Operational checks

Before starting the SFU:

1. Confirm the LiveKit image tag and immutable digest; scan the exact image and verify patched Pion DTLS dependencies.
2. Confirm API key/secret match between LiveKit YAML and the NESS environment; keep the API secret private and mode-restricted.
3. Configure DNS, TLS, public IP discovery, firewall and optional embedded TURN.
4. Run `python scripts/ness_voice_ops.py doctor`, `migrate`, then `doctor` again. Confirm `sfu_readiness.server_image_digest_and_attestation_verified` remains false until the exact runtime digest is audited and attested.
5. Keep `NESS_VOIP_SFU_ENABLED=0`, `NESS_VOIP_GROUP_CALLS_ENABLED=0`, `NESS_VOIP_SFU_CLIENT_SDK_READY=0` and `NESS_VOIP_SFU_TOKEN_REVOCATION_READY=0` until the client, image and token-revocation controls are independently qualified.

After client and server security qualifications, validate listener publish denial, speaker grant, mute/unmute, kick/ban, reconnect/replay, room termination, subscription purchase/renewal/expiry, zero guest wallet debits, Wi-Fi/LTE/symmetric-NAT connectivity, Android Doze/foreground-service behavior, packet loss/jitter and recovery after SFU/API outages. Only then may an operator attest the corresponding release gates and perform a limited canary.

## Validation status of this code delivery

Python tests use a deterministic fake LiveKit control plane. They validate JWT shape/signature/scope, control API call formation, role permissions, owner-subscription entitlement checks, expiry/room teardown, no participant Voice-wallet debits, durable media-outbox retries and participant snapshot reconciliation. They do not prove that real DTLS/SRTP audio passes through a deployed LiveKit server, nor that the Android/PWA clients are production-ready. Those validations remain release blockers, not assumed successes.
