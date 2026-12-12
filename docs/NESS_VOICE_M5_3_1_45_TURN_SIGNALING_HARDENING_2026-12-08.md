# NESS Voice — TURN and relay signaling hardening

Release target: **M5.3.1.45**  
Baseline: **M5.3.1.44**  
Date: **2026-12-08**  
Status: static code and unit-test qualification complete; live Coturn qualification is still required.

## 1. Why this increment exists

M5.3.1.44 introduced a paid per-call TURN mode using NESS Voice's existing P-256 identity, signed signaling, device/tab binding, prepaid Voice wallet and 1:1 call lifecycle. This increment does not replace that architecture and does not implement group calling.

The review identified two weaknesses that needed closing before a public relay deployment:

- Repeated `/api/voip/ice` requests could mint new timestamped TURN usernames before the previous credentials expired. Coturn's REST username is `timestamp:username`; the exact username is part of the authentication/quota identity. Reusing a persisted expiry per call participant prevents normal retries from multiplying quota identities.
- The relay signaling route relied on the receiver to verify the signed envelope and did not independently reject non-relay candidates. A modified client could therefore attempt to publish host/srflx/private addresses through SDP or trickle ICE.

A third deployment issue was found in the Coturn template: loopback/multicast blocks alone were not a sufficient deny policy for private networks reachable from the TURN host.

## 2. Server-side signaling enforcement

For calls whose immutable `privacy_mode` is `relay`, `POST /api/voip/calls/<call_id>/signal` now performs all of these checks before writing to `voip_signals`:

1. The authenticated wallet is a member of the accepted/connected call and controls the bound device/tab.
2. The envelope contains the inner `message` and `signature`.
3. `v`, `call_id`, `from`, `to` and `type` match the active call, the authenticated sender and the only valid recipient.
4. The sender's registered active P-256 public JWK verifies the inner signature.
5. `offer`, `answer` and `ice-restart` SDP pass the relay-only address filter.
6. `ice` trickle candidates pass the same candidate grammar and relay-IP allowlist.

Direct calls retain their existing signaling path. The added restrictions apply to the paid relay mode only.

### Candidate filter

A relay candidate is accepted only when it:

- uses ICE component `1` (the current peer-connection configuration requires RTCP mux);
- specifies UDP or TCP, a valid 32-bit priority and a valid port;
- declares `typ relay` at the correct grammar position;
- contains a globally routable IP literal;
- matches exactly one IP in `NESS_VOIP_TURN_RELAY_IPS`;
- omits `raddr` and `rport` related-address extensions.

Host, server-reflexive, peer-reflexive, private, link-local, reserved, unknown and unpinned candidates are rejected. Empty end-of-candidates markers are allowed because they contain no address.

### SDP address filter

Relay SDP is rejected if it contains:

- any non-relay candidate;
- `a=remote-candidates`;
- a concrete address in the `o=` origin line;
- a concrete `c=` connection address;
- a concrete `a=rtcp` address;
- a candidate whose address is not in the pinned public relay allowlist.

The browser performs matching preflight filtering, but the Flask server is authoritative. Client-side filtering is not treated as a security boundary.

## 3. Pinned relay IP allowlist

New environment variable:

```dotenv
NESS_VOIP_TURN_RELAY_IPS=203.0.113.10
```

The value above is an example only and is intentionally not globally routable; do not use it. Replace it with the exact public IP address(es) that Coturn actually advertises in `XOR-RELAYED-ADDRESS` / browser relay candidates.

Rules:

- 1 to 16 comma-separated public IPv4/IPv6 literals;
- no DNS names, port suffixes, CIDR ranges or IPv6 zone identifiers;
- private, loopback, link-local, reserved, multicast and unspecified addresses are rejected;
- if the allowlist is absent or invalid, `_turn_configured()` is false and paid relay is unavailable;
- for a server behind NAT, pin the public side of Coturn's `external-ip=PUBLIC/PRIVATE` mapping, not the private `relay-ip` interface address.

The Flask app cannot infer this mapping safely from the TURN listener URL. It is an explicit operator-owned deployment fact.

## 4. TURN credential lease persistence

New table: `voip_turn_credential_leases`.

The primary key is `(call_id, wallet_id)`. The row also binds the lease to the call's exact `device_id` and `tab_id`, and stores a generation and expiry.

- First call-scoped ICE authorization creates generation 1.
- Retries return the same expiry, username and HMAC credential.
- When the lease enters the configured renewal window, the server advances the generation exactly once under `BEGIN IMMEDIATE` and a compare-and-swap update.
- SQLite triggers reject lease insertion or renewal unless the call is still an accepted/connected relay call and the exact member device/tab binding remains true.
- Audit events store generation and expiry, never the generated password.

The shared-secret REST username follows Coturn's documented `timestamp:username` form. Coturn derives the temporary password using HMAC-SHA1 with the shared secret. This release's stable lease prevents normal client retries from creating a new username each time.

`NESS_VOIP_TURN_CREDENTIAL_RENEW_BEFORE_SEC` defaults to 180 seconds and is bounded against the configured TTL.

**Known continuity limit:** credentials are refreshed when the client requests call-scoped ICE configuration, including during an ICE restart/recovery. This increment does not yet force a proactive ICE restart solely because an otherwise healthy call is approaching TURN credential expiry. Very long uninterrupted sessions must therefore be qualified against the selected Coturn version and client behavior; a proactive, glare-safe renewal protocol is a separate hardening item.

## 5. Client-side relay-path proof and billing gate

The browser continues to request `iceTransportPolicy: "relay"` for a paid relay call. Before it reports a relay call as connected, it reads the selected ICE candidate pair from WebRTC statistics and requires both the local and remote candidate types to be `relay`.

- Explicitly selected relay/relay pair: the call may report connected.
- Explicitly selected non-relay pair: the client closes the call and ends the server call; it does not fall back to direct media.
- Missing or ambiguous stats: the client reports the media path as disconnected, so server-authoritative connected-time billing does not start.

The client no longer treats a merely nominated/historical candidate pair as proof when no selected pair can be identified.

## 6. Coturn peer-network denial

The Coturn example now includes explicit `denied-peer-ip` ranges for:

- IPv4 unspecified/current-network, RFC1918 private ranges, CGNAT, link-local, protocol-assignment, documentation/test networks, benchmarking, multicast and reserved ranges;
- IPv6 IPv4-mapped, NAT64 translation, special protocol, documentation, 6to4, ULA and link-local ranges.

These rules supplement `no-loopback-peers` and `no-multicast-peers`. Coturn documents that a matching `allowed-peer-ip` rule takes precedence over a matching deny rule, so the NESS public relay profile forbids `allowed-peer-ip` exceptions altogether. This prevents a later broad allow rule from silently undoing the private-network protections. [Coturn peer IP allow/deny semantics](https://manpages.debian.org/trixie/coturn/coturn.1.en.html).

The profile also requires an explicit realm and disables SSLv3, TLS 1.0 and TLS 1.1. Any private-peer exception requires a separately reviewed relay profile, not an in-place broad allow rule.

## 7. Static Coturn deployment audit

New read-only script:

```bash
python scripts/check_voip_coturn_config.py \
  --env-file .env \
  --turnserver-conf /etc/turnserver.conf
```

It checks:

- valid TURN/TURNS URLs;
- shared-secret length and exact equality with Coturn `static-auth-secret`;
- pinned public relay IPs;
- credential TTL and renewal bounds;
- paid relay price and guardrail attestation;
- explicit `realm`, `use-auth-secret`, fingerprint, no-CLI, SSLv3/TLS 1.0/TLS 1.1 disable flags;
- absence of `allowed-peer-ip` overrides;
- relay port range, per-user/global quotas and bandwidth ceilings;
- public relay IP or `external-ip` NAT mapping against the app allowlist;
- private/internal `denied-peer-ip` ranges;
- TLS port/certificate/key presence when `turns:` URLs are configured.

The script is deliberately read-only. It does not restart services, write files, contact DNS, open UDP sockets or prove the active Coturn process has loaded the inspected file.

## 8. Environment additions

```dotenv
NESS_VOIP_TURN_URLS=
NESS_VOIP_TURN_RELAY_IPS=
NESS_VOIP_TURN_SECRET=
NESS_VOIP_TURN_CREDENTIAL_TTL_SEC=3600
NESS_VOIP_TURN_CREDENTIAL_RENEW_BEFORE_SEC=180
NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED=0
NESS_VOIP_IP_MASKING_ENABLED=0
NESS_VOIP_IP_MASKING_CREDIT_SECONDS_PER_MINUTE=0
NESS_VOIP_GROUP_CALLS_ENABLED=0
```

Keep group calls disabled. The group SFU, member-level billing, signed group membership, capacity limits and crash-recovery ledger are not implemented by this increment.

## 9. Validation boundary

Build qualification on 2026-12-08:

- Python: 733 passed, 12 skipped, 80 subtests passed. The run explicitly excluded only `tests/test_burn_download_quota.py` because `werkzeug.test` is unavailable in the build environment; it is not counted as passed.
- Node: 48 passed, 0 failed, 0 skipped (`node --test tests/*.mjs tests/*.js`).
- Python compilation: passed for `voip.py`, the Coturn audit script and the modified VoIP tests.
- Browser JavaScript syntax: passed (`node --check static/js/voip.js`).
- Focused static Coturn configuration and paid-relay tests: passed.

No real Coturn binary/service, live UDP path, TLS listener, NAT mapping, firewall, Android WebView or impaired mobile network was available in the build environment. The static audit validates the files on disk only; it does not prove that the running process loaded them or that the public path is reachable.

Paid relay remains disabled by default. Do not set `NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED=1` until the VPS-side configuration audit and live end-to-end mobile tests have passed.
