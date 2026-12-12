# NESS SUITE M5.3.1.58 — Cross-device QA and feature readiness

## Purpose

This release opens every safe user-facing test surface that does not require a
missing media provider. In particular, it separates the conference governance
plane from group audio: authenticated devices can create rooms, share invitations,
request admission, assign roles, moderate, report and inspect room history even
while group audio is not released.

## Operator configuration

Append `NESS_SUITE_M5_3_1_58_QA_FEATURE_OVERRIDES.env` to the end of the existing
project `.env`. Do not replace the private secret file, xPub account or receiving
vectors. The override intentionally requests Groups and IP Privacy, while keeping
SFU/TURN attestations at zero until actual infrastructure tests have passed.

## Read-only readiness audit

From the project root:

```bash
python scripts/ness_feature_audit.py --env-file .env --json reports/feature-readiness.json
```

The audit never prints secret material. It checks USDT catalogue keys, XBTS
configuration, xPub vectors, payment-source configuration, Web Push runtime,
TURN inputs, conference control-plane availability, local LiveKit browser SDK
artifact presence, SFU release gate, Burn API and optional native push settings.
It does not claim DNS, firewall, blockchain settlement, media path, or physical
device tests. Follow it with:

```bash
python scripts/production_preflight.py --json
python scripts/validate_nch_xpub.py
python scripts/xbts_economic_probe.py --asset NCH --price-usdt 5.00 --buffer-bps 250 --json reports/xbts-nch-quote.json
```

## Cross-device test matrix

Use at least two different NESS identities on two physical devices. A single
wallet opened in multiple tabs is not a substitute for separate participant
identities because conference membership is wallet- and device-bound.

1. Device A creates a room and copies the one-use invitation.
2. Device B opens the invitation, requests admission, and remains in the waiting
   state until Device A admits it.
3. Device A promotes Device B to moderator, creates a further invite, locks and
   unlocks the room, and checks participant state on both devices.
4. Device B raises/lowers its hand, leaves, and attempts a rejoin. Confirm that a
   fresh invitation is required after leaving.
5. Device A bans/unbans a test identity, revokes an invitation, reviews reports
   and the append-only audit. Verify all changes converge on Device B after refresh.
6. Repeat with a reload, browser background/foreground, Wi-Fi/mobile switching,
   and stale tab/session recovery. Confirm the lease and one-session-per-device
   rules behave as designed.
7. Confirm that room controls remain available while audio controls clearly say
   live audio is not ready. No media token or subscription checkout is issued.

## IP Privacy 1:1 test

Direct 1:1 calling remains free and can be tested without TURN. The IP Privacy
option is shown separately as a monthly subscription, but purchase and relay mode
must remain unavailable until Coturn is deployed with public listener URLs, exact
public relay IP allowlist, strong shared secret, certificates, firewall and
per-user/aggregate quotas. After setup, run `scripts/check_voip_coturn_config.py`,
then test two phones on different networks and verify the nominated ICE candidate
pair is relay/relay before declaring the feature ready.

## Group audio release

The browser SDK must be built locally (no runtime CDN):

```bash
cd native
npm run build:sfu-sdk
cd ..
```

Then pin and deploy an exact self-hosted SFU image from a source revision whose
DTLS/WebRTC dependency tree has been reviewed. Configure WSS/API credentials,
firewall/UDP media ports, server guardrails, room limits, monitoring and restart
policy. Test actual participant removal/rejoin, old-token replay, room-generation
rotation, grants after concurrent revocation, multi-device speaker/microphone and
network changes. Do not set the release attestation flags until the exact deployed
build passes those tests. `RemoveParticipant` alone is not treated as revocation
of an already issued JWT.

## Current known external dependencies

- Public Coturn deployment and two-network relay qualification.
- Local `livekit-client` browser artifact (not present in the source ZIP at this
  release) and exact digest.
- Exact, reviewed, digest-pinned SFU server build with proven token fencing.
- Public NCH payment source reachability and an end-to-end test transaction.
- FCM/APNs provider credentials only if native-shell notifications are required;
  these are not prerequisites for the browser/PWA product.

## User-facing states

Do not show architecture vocabulary such as SFU, SDK digest, revocation epoch,
JWT or TURN to normal users. Show simple states such as “Rooms available”,
“Live audio is being prepared”, “Privacy relay is not available yet”, and a
clear retry action. Diagnostics belong in the operator readiness report.
