# NESS Voice — Paid IP Masking Relay and Group Call Commercial Policy

Release target: M5.3.1.44  
Baseline: M5.3.1.43  
Status: implementation integrated; relay remains closed by default; group calling is not implemented.

## 1. Preserve the existing NESS Voice architecture

NESS Voice remains the existing 1:1 WebRTC service. It keeps its P-256 identity, signed identity-bound signaling, signed/device/tab-bound API requests, DTLS-SRTP media, server-authoritative heartbeat accounting, wallet-second ledger, idempotent call creation, and existing mobile call lifecycle.

This change does **not** replace the current call subsystem with the pasted generic Flask Blueprint, `schema.sql`, `conference.html`, or a new Python TURN daemon. It uses the existing REST TURN integration and expects a standards-compliant TURN server such as Coturn.

The suggested Python relay is not accepted as a production implementation. It only implements a narrow subset of TURN, has no defensible resource quotas or complete TURN lifecycle, and its floor-control cache retains the last permissive snapshot when SQLite reads fail. The example room API also trusts body-supplied participant/actor IDs in several routes, its polling endpoint does not authenticate membership, and the mesh topology grows each participant's peer connections with room size. The sample HTML contains malformed JavaScript template expressions. These are architectural and security defects, not cosmetic omissions.

## 2. Paid IP masking semantics

`direct` remains the default call mode. The existing P2P path is unchanged.

`relay` is an explicit option on an outgoing 1:1 call. Both peers receive call-scoped TURN REST credentials only after the call is accepted and their identity, device, tab, call membership, and accepted call state have been validated. The resulting `RTCPeerConnection` uses `iceTransportPolicy: "relay"`; if TURN configuration is unavailable, the call fails closed and never falls back to direct ICE.

The caller pays from their own prepaid NESS Voice wallet. The callee is not charged. The configured rate is **wallet credit-seconds per connected real minute**, not NCH per minute:

- `60` = 1 wallet-credit-second per real second.
- `90` = 1.5 wallet-credit-seconds per real second.
- `120` = 2 wallet-credit-seconds per real second.

Ringing, unanswered, rejected, and calls that never establish two-sided connected media do not consume call time. Billing uses server timestamps, fresh two-sided media heartbeats, the immutable call-level rate snapshot, integer arithmetic and a carried fractional remainder. A configuration change does not rewrite the price of an existing call.

The product does not claim anonymity against the TURN operator. Relay mode hides the peers' network addresses from one another, but the TURN operator can observe client transport IPs, timing, traffic volume and relay metadata. DTLS-SRTP remains end-to-end between the two WebRTC endpoints; TURN forwards encrypted media and does not terminate the media encryption.

## 3. TURN credentials and operator risk

The application uses Coturn's TURN REST `use-auth-secret` model. The `static-auth-secret` must exactly match `NESS_VOIP_TURN_SECRET`. The generated username includes expiry, wallet identity and call ID for operational attribution. **The call ID is an audit tag, not an authorization check enforced by Coturn.** Coturn authenticates the timestamped username with the shared secret; it does not query the NESS Voice call table.

Consequently, the Flask application cannot instantly revoke an already-issued REST credential when a call ends. The credential remains a bearer credential until its username expires. This is why `NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED` is an explicit operator attestation. It must not be set until:

1. Coturn per-user and total allocation quotas are enabled and tested.
2. Per-allocation bitrate and server capacity caps are set to measured limits.
3. The relay UDP port range is restricted at the host and cloud firewalls.
4. TLS listener/certificate is enabled if `turns:` URLs are published.
5. Logs, quotas, bandwidth and allocation counts are monitored and alerts are configured.
6. The operator accepts the limitation that Flask cannot live-revoke a credential already delivered to a client; expiry is the credential revocation boundary.

The application cannot inspect the remote Coturn configuration. The environment flag records an explicit human attestation; it is not remote proof that Coturn is configured correctly.

The sample Coturn configuration is `deploy/coturn/turnserver.conf.example`. Tune its values to the actual server capacity; do not copy the placeholder values blindly. Open only TCP/UDP 3478 as needed, TCP 5349 when `turns:` is enabled, and the configured UDP relay range. Do not expose Coturn's administrative CLI.

TURN REST credentials default to a one-hour lifetime. `NESS_VOIP_TURN_CREDENTIAL_TTL_SEC` accepts 600–86400 seconds. A shorter lifetime reduces credential exposure but requires active TURN allocations to refresh before expiration; long calls must be tested against the chosen Coturn version and mobile client behavior. A longer lifetime improves call continuity but increases the exposure window if credentials are copied. Choose this value deliberately and monitor allocations.

RFC 8656 defines TURN allocation and permission lifetimes and the Refresh lifecycle. The implementation must be tested against a real Coturn instance before paid relay is enabled; unit tests do not prove public UDP reachability, NAT behavior or server capacity.

## 4. Required environment configuration

Safe default (relay not sold):

```dotenv
NESS_VOIP_IP_MASKING_ENABLED=0
NESS_VOIP_IP_MASKING_CREDIT_SECONDS_PER_MINUTE=0
NESS_VOIP_TURN_URLS=
NESS_VOIP_TURN_SECRET=
NESS_VOIP_TURN_CREDENTIAL_TTL_SEC=3600
NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED=0
```

Only after Coturn is deployed and qualified, configure for example:

```dotenv
NESS_VOIP_IP_MASKING_ENABLED=1
NESS_VOIP_IP_MASKING_CREDIT_SECONDS_PER_MINUTE=90
NESS_VOIP_TURN_URLS=turn:turn.example.net:3478?transport=udp,turns:turn.example.net:5349?transport=tcp
NESS_VOIP_TURN_SECRET=<same high-entropy secret as Coturn static-auth-secret>
NESS_VOIP_TURN_CREDENTIAL_TTL_SEC=3600
NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED=1
```

`NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED=1` is not a convenience toggle. It is the operator's attestation that the safeguards in section 3 are in place and that the lease-until-expiry limitation is accepted.

The app validates TURN/TURNS URL syntax, secret length, the positive rate and the attestation before advertising paid IP masking as available. Invalid TURN URLs are discarded; a STUN-only URL cannot satisfy the paid relay requirement. When relay mode was selected, a missing TURN route is a hard error, never a silent direct-call fallback.

The existing Voice purchase-binding release gate remains unchanged. This change does not bypass `NESS_VOIP_ENABLE_SALES` or `_voip_purchase_binding_ready()`. The relay charge can only use wallet seconds that already exist in the Voice wallet; the relay implementation must not create free wallet credit or bypass payment purchase binding.

## 5. Group call pricing policy — not yet implemented

Group calling remains hard-disabled even if `NESS_VOIP_GROUP_CALLS_ENABLED=1` is set. The current schema, active-call invariant, signaling authorization, heartbeat and billing model are 1:1. A client-side mesh is not an acceptable shortcut for a production group feature.

The commercial target is:

- Rate: `NESS_VOIP_GROUP_CALL_CREDIT_SECONDS_PER_PARTICIPANT_MINUTE`.
- Billing unit: connected participant-minutes.
- Each participant pays from their own prepaid Voice wallet.
- A listener who is connected to group media is still a participant and is charged according to the published policy; ringing/invitation time is not charged.
- A participant with insufficient balance is removed or downgraded according to a clearly disclosed policy; their wallet must never be charged by the room owner.
- The room host is not silently billed for every other participant.

The group feature requires a separate authenticated group schema and lifecycle, signed membership and device binding, server-authoritative per-participant media heartbeats, idempotent per-participant settlement, capacity limits, reconnect handling and a tested SFU/forwarding architecture. Until those pieces are implemented and adversarially tested, `enabled` and `available` remain false in the API and no group endpoint is exposed.

## 6. What this release does and does not claim

Implemented in M5.3.1.44:

- Per-call direct/relay selection.
- Immutable privacy and billing snapshots on the 1:1 call.
- Caller-funded wallet credit-second rate for connected relay media.
- Exact integer rate arithmetic and remainder carry.
- TURN URLs and secret validation.
- Call-member/device/tab-bound credential issuance after acceptance.
- STUN-only bootstrap; no TURN credentials before an accepted call.
- Relay-only ICE policy and no direct fallback for a relay call.
- Explicit Coturn guardrail attestation before advertising the paid product.
- Hard-disabled group-call policy with an explicit future commercial model.

Not claimed:

- No custom Python STUN/TURN implementation.
- No packet-level per-speaker media kill switch.
- No immediate Coturn credential revocation from Flask after call end.
- No anonymity from the TURN operator.
- No production Coturn deployment or real-world NAT/capacity qualification in the unit-test environment.
- No group call implementation or SFU.

## 7. Required real-server qualification before enabling relay

Run at least two independent mobile networks (for example Wi-Fi ↔ LTE and LTE ↔ LTE) and verify:

1. Direct call: peer candidates are not forced through TURN and existing behavior is unchanged.
2. Relay call: both sides select a relay candidate, and the selected candidate-pair type is `relay` at both ends.
3. Candidate and signaling logs do not expose the peer's host/srflx candidates to the other participant.
4. Ringing, reject, no answer and failure-before-connect consume zero wallet seconds.
5. Connected relay call consumes the configured rate from caller only; callee wallet is unchanged.
6. Changing `.env` during a call does not change its snapshotted rate.
7. Insufficient balance ends the call without a negative wallet balance.
8. TURN server outage after a relay call is selected fails closed; it never falls back to direct P2P.
9. Expired credentials cannot create new allocations; monitor how existing allocations behave through refresh/expiry.
10. Coturn user-quota, total-quota, max-bps and bps-capacity actually constrain allocations under concurrent load.

Do not enable paid IP masking until this real-server qualification passes.

## Protocol and operator references

- TURN protocol lifecycle, default allocation lifetime, Refresh and permission lifetime: [RFC 8656](https://www.rfc-editor.org/rfc/rfc8656.html).
- Coturn quotas and bandwidth controls: [Coturn example turnserver.conf](https://github.com/coturn/coturn/blob/master/docker/coturn/turnserver.conf) and [Coturn turnserver options](https://github.com/coturn/coturn/wiki/turnserver).

The optional systemd template is `deploy/coturn/ness-voice-coturn.service.example`. It assumes the OS package provides `/usr/bin/turnserver` and a `turnserver` service account; validate these names on the target distribution before installing it. Protect `/etc/turnserver.conf` (including the shared secret) as root-owned and readable only by the Coturn service account, and create `/var/log/turnserver` with the same account as owner. Do not copy the example into systemd and start it without first replacing IPs, certificate paths and the secret.
