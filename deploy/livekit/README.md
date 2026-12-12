# NESS Voice SFU — LiveKit deployment

This is an independent media service. Flask/SQLite remains the NESS control and billing plane; Coturn remains an optional ICE relay for 1:1 calls and is not the group SFU.

## Deployment topology

- `wss://voice-media.example.net` → reverse proxy → LiveKit TCP 7880.
- TCP 7881 and UDP 50000–50100 → LiveKit directly, restricted at cloud and host firewalls.
- NESS backend → LiveKit HTTP/Twirp API on the private host network (or HTTPS).
- NESS SQLite database → local persistent storage on one host. Do not share an SQLite file between VPS nodes.

`livekit.yaml.example` and `docker-compose.yml.example` are templates, not ready-to-run production values. The compose file deliberately refuses to start until `LIVEKIT_SERVER_IMAGE` is supplied as a digest-pinned, security-reviewed image. **Do not deploy the official `livekit/livekit-server:v1.13.11` image for production.** As of 2026-12-08, the official release listing still identifies v1.13.11 (2026-10-25) as latest. In LiveKit issue #5303, a LiveKit contributor confirms that the image's `livekit/dtls` fork is affected by CVE-2026-135388 and that the forked `webrtc-pion` dependency also lacks the GHSA-9pr8-85xc-qhv7 fix at the reviewed revision. The upstream Pion fixes are not sufficient by themselves: the LiveKit fork has to be updated and the exact resulting server image rebuilt and reviewed. The official image scanner may not identify the fork under the upstream module name. No image is approved by this release. Configure public IP, TLS reverse proxy, firewall, monitoring, backups and host resource limits. The API key and secret must be independently generated and kept out of the compose file.

## NESS environment

The compose template requires an explicit pinned image value:

```dotenv
LIVEKIT_SERVER_IMAGE=registry.example.net/livekit-server@sha256:REPLACE_WITH_VERIFIED_DIGEST
```

Do not use a floating tag such as `latest`, and do not substitute the known `v1.13.11` image while either Pion issue remains unresolved. `NESS_VOIP_SFU_SERVER_IMAGE_DIGEST` must contain the exact `sha256:<64 lowercase hex>` image digest and `NESS_VOIP_SFU_SERVER_IMAGE_ATTESTED=1` must only be set after the digest, SBOM, embedded Go module replacements/forks, CVE state, build provenance and runtime image have been independently matched. The format check is not a cryptographic supply-chain attestation; the operator owns the evidence and must keep the gate at 0 if it is incomplete.

```dotenv
NESS_VOIP_SFU_ENABLED=0
NESS_VOIP_SFU_URL=wss://voice-media.example.net
NESS_VOIP_SFU_API_URL=https://voice-media.example.net
NESS_VOIP_SFU_API_KEY=REPLACE_WITH_LIVEKIT_KEY
NESS_VOIP_SFU_API_SECRET=REPLACE_WITH_RANDOM_SECRET_48_PLUS_CHARS
NESS_VOIP_SFU_TOKEN_TTL_SEC=60
NESS_VOIP_SFU_TIMEOUT_SEC=4
NESS_VOIP_SFU_GUARDRAILS_CONFIRMED=0
NESS_VOIP_SFU_SERVER_IMAGE_ATTESTED=0
NESS_VOIP_SFU_SERVER_IMAGE_DIGEST=
NESS_VOIP_SFU_CLIENT_SDK_READY=0
NESS_VOIP_SFU_CLIENT_SDK_SHA256=
NESS_VOIP_SFU_ANDROID_HOST_ATTESTED=0
NESS_VOIP_SFU_TOKEN_REVOCATION_READY=0
NESS_VOIP_GROUP_CALLS_ENABLED=0
NESS_VOIP_GROUP_SUBSCRIPTION_PRICE_USDT=<configured-monthly-catalogue-price-in-USDT>
NESS_VOIP_GROUP_SUBSCRIPTION_DAYS=30
NESS_VOIP_GROUP_SUBSCRIPTION_SALES_ENABLED=0
NESS_VOIP_GROUP_SUBSCRIPTION_PAYMENT_BINDING_CONFIRMED=0
```

The API secret must match the LiveKit `keys` entry. If the API URL is omitted, NESS derives HTTPS from the WSS origin; plaintext HTTP/WS is accepted only for loopback development. Keep the service disabled until the checks below pass, then set the explicit attestation flags. Never expose the API secret or control JWT to browsers.

## Enforcement model

- A NESS device-signed request must authenticate a registered wallet, device, tab and active conference membership before a media token can be issued.
- Room and participant IDs are HMAC-derived opaque identifiers; wallet IDs and NESS public identities are never used as LiveKit identities.
- Client JWTs are room-scoped and have a 30–120 second initial TTL (60 seconds by default), expiring at least 15 seconds before the member lease. This TTL alone is **not** a strict revocation guarantee: LiveKit can refresh participant tokens while connected, and the official self-hosted documentation states that `RemoveParticipant`/permission updates do not invalidate already-issued tokens. Therefore NESS now has an independent `NESS_VOIP_SFU_TOKEN_REVOCATION_READY=0` release gate. It must stay 0 until the exact deployed server build has a documented and tested self-host token-revocation implementation or an equivalent generation-fenced room strategy. Do not change it merely because `RemoveParticipant` returns success.
- Every initial client JWT is a bootstrap credential with `canPublish=false`, `canSubscribe=false` and `canPublishData=false`, even for owners and speakers. The token issuer has no `can_publish` argument, so callers cannot override this invariant. After `Room.connect`, the client must call `/media/authorize`; NESS checks that exact opaque identity is present, reconciles every connected member, reads permissions back from LiveKit and only then returns authorization. A participant cannot publish or listen merely because a valid JWT exists.
- Permission reconciliation explicitly sets `canPublish`, `canSubscribe` and `canPublishData`; omitted LiveKit permission fields are not accepted because the platform grants omitted permissions by default. Floor grant/promotion uses `UpdateParticipant` to enable publication. Mute/revoke/demotion revokes `CanPublish`, which unpublishes tracks. Kick/ban uses `RemoveParticipant`; room termination uses `DeleteRoom`.
- Build the local browser bundle with `cd native && npm run build:sfu-sdk`. The script downloads the exact npm package `livekit-client@2.26.2`, validates package metadata, copies its upstream self-contained UMD file plus Apache-2.0 license and writes the bundle SHA-256. Runtime pages do not use a CDN. `NESS_VOIP_SFU_CLIENT_SDK_READY=1` is insufficient by itself: `static/vendor/livekit-client-2.26.2.umd.js` must exist as a regular local file and its SHA-256 must match `NESS_VOIP_SFU_CLIENT_SDK_SHA256`. Do not load the SDK from a third-party CDN at runtime. The same browser bundle serves installed PWAs and ordinary secure browser tabs on Android, iOS/iPadOS, macOS, Windows and Linux. Microphone capture and playback use standard browser WebRTC/media APIs. `NESS_VOIP_SFU_ANDROID_HOST_ATTESTED` is an optional diagnostic for a separately maintained native WebView host/bridge; it is not required by, and never gates, the browser-installed PWA. No APK, native SDK, Gradle or Xcode build is required for the PWA product path.
- Commercial entitlement is a 30-day monthly subscription owned and paid by the conference initiator. Invitees and moderators who join through the initiator's invitation link pay nothing and are never checked for, or debited from, prepaid Voice balances. The room is closed when the owner's subscription expires. There is no participant-minute billing.
- If the SFU control plane cannot verify participants or enforce a moderation change, NESS fails the request, marks media degraded and stops issuing tokens. Existing media may remain connected during an SFU network partition. The initial JWT TTL is not asserted as the only rejoin boundary because LiveKit token refresh behaviour must also be considered. Keep group-media release disabled until self-host token revocation or a generation-fenced room rotation has been proven on the deployed build.
- Snapshot reconciliation computes all expected mutations from the newest NESS state while holding a SQLite write transaction. Independent participant removals/permission repairs execute in a bounded parallel batch (at most eight operations, matching the room capacity) so the four-second SFU request timeout is not multiplied serially by each participant. The transaction is released only after all operations finish; any failure aborts convergence and media stays degraded. This is still a single-host SQLite design, not distributed consensus or multi-node locking.

## Termux and VPS

The NESS Flask adapter and SQLite database can run unchanged in Termux or on Linux/VPS. The SFU is a separate service; a public, high-bandwidth SFU running inside Android Termux is not a production deployment target. For Termux development, connect to a remote LiveKit SFU or a loopback test SFU on a supported Linux host. Do not bind public UDP media ports on a mobile device expected to roam or sleep.

## Release checklist

1. Provision a LiveKit host with stable public IP, WSS, TCP/UDP media reachability and resource monitoring.
2. Use a private backend-to-SFU API path; verify API key/secret parity and no secret leakage in logs or response payloads.
3. Confirm listener cannot publish; grant floor and verify publish works; mute/revoke floor and verify publication stops server-side; attempt to reconnect with the old token and verify the 120-second expiry boundary.
4. Verify kick, ban, room delete, concurrent admission and duplicate HTTP retries against a real self-hosted server. Also prove that a removed participant cannot reconnect using either the original JWT or any server-refreshed JWT.
5. Test ICE paths over Wi-Fi, LTE, symmetric NAT and background/resume. Confirm audio track subscription, packet flow, jitter, packet loss and continuity.
6. Confirm exactly one monthly subscription is purchased by the initiator; invitees can join with zero/no Voice balance and no participant wallet ledger rows are created. Verify renewal extends the owner entitlement and expiry closes the room for everyone.
7. Load-test at the configured 8-person maximum and monitor CPU, memory, packet loss, network egress and recovery behavior.
8. Only after all required universal PWA/SFU checks, set `NESS_VOIP_SFU_ENABLED=1`, `NESS_VOIP_GROUP_CALLS_ENABLED=1`, `NESS_VOIP_SFU_GUARDRAILS_CONFIRMED=1`, `NESS_VOIP_SFU_CLIENT_SDK_READY=1` with the exact local bundle digest, and `NESS_VOIP_SFU_TOKEN_REVOCATION_READY=1` after self-hosted revocation/rejoin testing. `NESS_VOIP_SFU_ANDROID_HOST_ATTESTED` is optional and must not be required for browser-installed PWA users on any OS. These attestations do not replace actual tests.

M5.3.1.49 established the PWA conference media controller, speaker-playback user gesture, fail-closed heartbeat handling, local SDK build pipeline and media-epoch room rotation. The browser-installed PWA uses browser WebRTC APIs on every supported OS; no APK, Gradle, Android SDK or native LiveKit SDK is required. The optional legacy Android native-host bridge is not part of the universal PWA gate. Group calls remain unavailable until server-image security, token-rejoin fencing, real ICE/audio and moderation tests pass.
