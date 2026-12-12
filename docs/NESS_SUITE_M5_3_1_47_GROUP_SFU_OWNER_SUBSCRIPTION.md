# NESS SUITE M5.3.1.47 — Group SFU and Owner-Paid Monthly Subscription

Date: 2026-12-08
Base: M5.3.1.46 conference lifecycle/moderation archive

## Commercial invariant

A group-call entitlement is a fixed 30-day monthly subscription attached to the NESS wallet identity that creates/owns the room. That initiator is the only payer. Participants and moderators joining through the initiator's shared invitation link pay nothing, do not need prepaid Voice credit, and must not be queried or debited against their Voice wallet for group attendance. There is no per-participant-minute billing in this build. NCH monthly price is an operator-set product value; `0` is intentionally treated as not configured.

## Implemented

- LiveKit server-side control adapter (`ness_voice_sfu.py`) using RoomService/Twirp calls, opaque HMAC room and participant identities, bounded room-scoped participant JWTs, server-side publish-permission changes, participant removal and room deletion.
- NESS control plane remains authoritative for registered identity, device/tab session, conference admission, floor ownership, moderation and membership.
- Durable SQLite media outbox for participant revocation and room deletion after transient SFU/API outages.
- Append-only subscription purchase/renewal event history and append-only subscription entitlements, linked to payment intent and unique chain TXID.
- Monthly checkout intent, exact-amount transaction verification, transaction claim and receipt persistence using the suite payment-security helpers. Checkout keys are wallet-bound and idempotent.
- Renewal starts at the current expiry when the owner subscription is still active; otherwise a new 30-day period begins at successful settlement.
- Owner entitlement is checked before room start and before participant media-token issue. When the owner's entitlement expires, the whole room ends, all members are left/muted, invitations are revoked, and an idempotent room-delete operation is persisted.
- A signed control API and UI panel expose subscription status, checkout address, exact NCH amount, clipboard copy and transaction verification.
- Same Python/SQLite/Flask code for Termux and VPS. For stable public media, the SFU itself must run on a separately provisioned Linux/VPS host; Termux may connect to that remote SFU.

## Security and fail-closed defaults

The sample `.env.example` leaves all group-call and subscription sales flags disabled. Set an actual monthly price before sales can become ready. Sales additionally require explicit operator confirmation of the exact payment binding. SFU release requires the server, guardrail, client SDK and token-revocation gates; the PWA/native client and real-server revocation qualification are not certified by unit tests. Do not enable group media simply because the Python API is present.

LiveKit-issued JWTs and self-hosted token revocation must be evaluated against the exact pinned server build. A successful `RemoveParticipant` response alone is not accepted as proof that an already-issued token cannot reconnect or refresh. Keep `NESS_VOIP_SFU_TOKEN_REVOCATION_READY=0` until deployment evidence supports the attestation.

SQLite remains single-host. Do not share its active database file among multiple VPS nodes or place a WAL database on NFS. The LiveKit service is a separate media plane; Coturn alone is not an SFU.

## Test and delivery qualification

The release package contains unit/integration tests for server-side SFU calls, conference lifecycle and moderation, invitee token access without guest billing, zero per-participant conference ledger activity, owner entitlement expiry, and durable room-delete retries. Test results and artifact SHA-256 are recorded in the release summary delivered with the archive. No live blockchain payment, public LiveKit deployment, production VPS, or physical Android audio session is claimed unless independently performed and evidenced.


## Client media boundary

This archive includes the server-side LiveKit control adapter, but does not yet bundle the LiveKit browser SDK or the native Android LiveKit group-audio client. The current PWA conference view remains control-plane only; it does not capture, publish or subscribe to group audio. `NESS_VOIP_SFU_CLIENT_SDK_READY=0` therefore remains mandatory. The exact self-hosted image and token-revocation path are also unqualified; `NESS_VOIP_SFU_TOKEN_REVOCATION_READY=0` remains mandatory. No audio-live or production-SFU claim is made from fake-control-plane tests.
