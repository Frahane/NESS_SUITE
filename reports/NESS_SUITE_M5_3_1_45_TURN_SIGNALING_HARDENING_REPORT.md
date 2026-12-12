# NESS SUITE M5.3.1.45 — TURN Signaling and Coturn Deployment Hardening

**Date:** 2026-12-08  
**Baseline:** M5.3.1.44  
**Release type:** security and deployment-hardening increment  
**Status:** code/unit qualification passed; live Coturn deployment remains unqualified.

## Executive summary

M5.3.1.45 hardens the existing paid 1:1 NESS Voice relay path. It does not replace the NESS Voice identity, signed-call signaling, device/tab ownership, prepaid wallet or call lifecycle. Direct 1:1 calls remain the existing default. Paid IP masking remains disabled unless the operator configures a real TURN deployment, pins the exact public relay IPs and explicitly confirms its guardrails. Group calls remain disabled; no SFU or group billing path is claimed as implemented.

## Changes

### 1. Stable, call-scoped TURN REST credential leases

- A SQLite lease is persisted for each `(call_id, wallet_id)` and bound to that participant's exact device and tab.
- Repeated `/api/voip/ice` requests reuse the same timestamped TURN username and credential expiry.
- Lease renewal advances a generation atomically inside a write transaction and only within the configured renewal window.
- Audit records include lease generation and expiry, not the credential secret.
- The app requires a strong shared secret, valid TURN URLs, a bounded credential TTL and an explicit public relay-IP allowlist.

Coturn's REST username uses the documented `timestamp:username` form and the temporary password is derived with HMAC-SHA1 using the shared secret. This is why generating a new timestamp on every retry was unsafe for a quota identity. Sources: Coturn's upstream README and manpage.

### 2. Server-side signed signaling validation

For calls whose immutable privacy mode is `relay`, the Flask signaling endpoint now independently verifies the inner P-256 signature, active sender identity, call ID, sender/recipient, signal type and active device/tab binding before writing the signal. The receiver-side signature validation remains in place.

### 3. Relay-only candidate and SDP privacy enforcement

- Candidates must be component 1, UDP/TCP, with valid priority/port and exact `typ relay` grammar.
- Candidate IPs must be globally routable literals pinned in `NESS_VOIP_TURN_RELAY_IPS`.
- `raddr`/`rport`, host/srflx/prflx and unknown/unpinned candidates are rejected.
- SDP containing `a=remote-candidates`, concrete `o=` origin, concrete `c=` connection or concrete `a=rtcp` addresses is rejected.
- The browser prefilters too, but server validation is authoritative.
- WebRTC billing can start only after stats show an explicitly selected relay/relay candidate pair and both participant heartbeats are fresh. Unknown or ambiguous selected-pair state does not qualify as connected.

### 4. Coturn peer-network denial and config audit

The Coturn example adds explicit IPv4/IPv6 `denied-peer-ip` ranges for private, CGNAT, link-local, special-purpose, documentation, benchmarking, multicast and reserved networks. The standard NESS profile forbids `allowed-peer-ip` exceptions because Coturn documents that an allowed rule takes precedence over a matching deny rule. It also requires an explicit realm and disables SSLv3, TLS 1.0 and TLS 1.1.

New read-only command:

```bash
python scripts/check_voip_coturn_config.py \
  --env-file .env \
  --turnserver-conf /etc/turnserver.conf
```

The audit compares the app secret with Coturn `static-auth-secret`, checks pinned relay IPs and NAT mapping, TURN URL/TLS settings, quotas, bandwidth caps, denied ranges, duplicate flag declarations and allowed-peer overrides. It does not contact the network, restart services or prove the active Coturn daemon loaded the file.

### 5. Commercial controls preserved

- Paid IP masking remains off by default.
- Caller-funded billing continues to use the immutable call-level price snapshot and connected relay time.
- No free fallback to direct media is introduced for a relay-priced call.
- The caller pays under the existing configured rate; the callee is not charged for the 1:1 relay.
- Group calls remain hard-disabled until a real SFU, participant-level wallet reservations/settlement, signed group membership, capacity and crash-recovery are implemented.

## Validation

- Python: **733 passed, 12 skipped, 80 subtests passed**.
- The run excluded only `tests/test_burn_download_quota.py` because `werkzeug.test` is unavailable. This module is not reported as passed.
- Node: **48 passed, 0 failed, 0 skipped**.
- Python compilation: passed for the modified modules/tests.
- `node --check static/js/voip.js`: passed.
- Focused Coturn config audit and relay tests: passed.

## Known limits and production gate

1. No Coturn binary or running TURN service was available in the build environment. The example file has not been parsed by the actual target Coturn build.
2. No live DNS, external IP/NAT mapping, UDP/TCP/TLS reachability, firewall, mobile-network or Android WebView end-to-end test was run.
3. The static audit checks the files supplied to it, not the configuration actually loaded by systemd.
4. TURN credentials are bearer credentials until their timestamp expiry; ending the Flask call cannot instantly revoke credentials already issued.
5. The client obtains renewed credentials on ICE restart/recovery; there is not yet a glare-safe proactive ICE restart solely because a healthy call is approaching credential expiry. Long uninterrupted sessions require qualification.
6. Group calling is not implemented and must remain disabled.
7. `tests/test_burn_download_quota.py` remains uncollected in this environment until `werkzeug.test` is available.

**Production decision:** staging-only. Keep `NESS_VOIP_IP_MASKING_ENABLED=0` and `NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED=0` until Coturn configuration, firewall/NAT, relay candidates, TLS as applicable, mobile call quality and actual billing have been checked on the target VPS.
