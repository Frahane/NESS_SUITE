# NESS SUITE M5.3.1.64 — Crossed IP Privacy Relay Hardening

**Release date:** 2026-12-11  
**Release type:** source implementation, deployment profile, security audit and local integration tests  
**Production status:** **NOT YET QUALIFIED** — paid IP Privacy sales remain closed until two independent operators complete the external deployment and live-network qualification below.

## 1. Delivery scope

M5.3.1.64 completes the local software implementation for a reciprocal two-operator TURN-over-TLS design for NESS Voice 1:1 IP Privacy. It does not claim that public VPS nodes, Coturn, DNS, provider firewalls or real-world calls have already been deployed from this build environment.

Each participant uses a different ingress operator. The ingress forwards the browser's TLS/TURN byte stream unchanged through an independently authenticated mTLS tunnel to the other operator's Coturn. The ingress never terminates the inner browser-to-Coturn TLS session. The Coturn public certificate and key remain with the operator who owns the TURN DNS name.

## 2. Security and lifecycle work

- **Crossed independent routes:** Participant A → Ingress A → mTLS → Egress B → Coturn B; Participant B uses the reciprocal path.
- **Opaque transport:** the public ingress validates only the first TLS record framing/ClientHello type, forwards that complete first record unchanged and never reads TURN attributes, credentials, SDP, peer addresses or media contents.
- **mTLS bridge:** TLS 1.2 minimum, server CA and hostname verification at ingress, client certificate required at egress, expected client CN pin, source ingress IP allowlist and loopback-only Coturn target.
- **Bridge abuse controls:** bounded concurrent sessions, per-source connection caps, token-bucket connection rate limits, connection/handshake/idle timeouts, bounded stream buffers and privacy-minimal error logs.
- **TURN client transport:** `turns:` over TCP/TLS only. Coturn's plain UDP/TCP and DTLS client listeners are disabled; independent STUN requests and TCP relay allocations are disabled. TLS client access and UDP relay media remain enabled.
- **Coturn peer restriction:** full IPv4 and IPv6 peer ranges are denied by default, with `allowed-peer-ip` exceptions restricted to the exact globally routable Coturn relay IP set of the partner operator. The deployment audit rejects missing full-family denies, extra IPs, CIDRs and ranges.
- **Private configuration:** reciprocal route JSON and both Coturn REST secrets are accepted only from the app-private environment loader; they are not accepted from the ordinary project `.env` on Android shared storage and are not returned by public configuration endpoints.
- **Call binding:** each call snapshots a fingerprint of the reciprocal operator route pair. Each participant receives credentials for its own assigned ingress route; route drift, unrecognized routes or changed fingerprints fail closed.
- **Opaque short-lived credentials:** random 192-bit per-call/member tags, stable within a lease generation for Coturn quota accounting; lease expiration is bounded by the monthly entitlement.
- **Renewal:** both caller and callee renew their own TURN lease. The callee's renewal request is identity-signed, call-bound and generation-bound; the designated offerer performs ICE restart. Credentials are rotated before expiry. The last lease cannot exceed the paid subscription end time.
- **No direct fallback:** paid calls require relay-only ICE, reject host/srflx candidates and related-address disclosure in protected signaling, verify that the selected local and remote candidate pair are relayed on the assigned Coturn IPs, and end the call if renewal or relay verification fails.

## 3. Exact privacy boundary

The product promise is limited to: **the other call participant does not receive the subscriber's public host/srflx IP through WebRTC ICE when the paid protected call is active and its selected pair is verified as relay-to-relay.**

This is not an anonymity network. Each local ingress necessarily receives the source IP of the participant connecting to it. The reciprocal topology prevents the remote Coturn from receiving that participant's original source IP; it sees the partner ingress transport and the opposite relay allocation. The participant's ISP/carrier still knows its own subscriber connection, the NESS HTTPS/signaling edge can observe ordinary web/API source addresses according to its hosting/proxy topology, and two colluding relay operators or a global timing/volume observer may correlate traffic. Coturn necessarily handles its immediate peer and relay IPs, and its own logs may contain those addresses; those logs are sensitive operator data and must be access-restricted, minimally verbose and retained only for a defined short period. Operator independence must be real (separate ownership, administration, VPS accounts, credentials and logs); a pair of VPSs controlled by one administrator does not satisfy that trust assumption.

Do not advertise that the user's IP is hidden from their ISP, from NESS's HTTPS edge, from a colluding pair of operators or from a global observer.

## 4. Deployment artifacts

- `deploy/privacy-relay/ness_privacy_tunnel.py` — standard-library ingress/egress bridge.
- `deploy/privacy-relay/ness-privacy-ingress.service.example` and `ness-privacy-egress.service.example` — hardened systemd service examples.
- `deploy/privacy-relay/ness-privacy-ingress.env.example` and `ness-privacy-egress.env.example` — per-role configuration templates.
- `deploy/privacy-relay/turnserver.split-relay.conf.example` — Coturn TLS-only client profile, UDP relay, peer deny/allow policy and quotas.
- `deploy/privacy-relay/README.md` — full two-operator architecture, PKI, DNS, firewall, installation, private app configuration and qualification runbook.
- `scripts/check_voip_split_privacy_deployment.py` — read-only static audit of reciprocal routes, public certificates, CA chains, mTLS peer bindings, Coturn TLS domain ownership, relay addresses, peer ACLs and sale gates. It never prints secrets or private key contents.
- `scripts/probe_voip_split_privacy_public.py` — read-only DNS A/AAAA exact-match and end-to-end TLS 1.2+ probe through a public L4 ingress. It does not perform TURN Allocate or qualify UDP media.

## 5. Automated validation performed in this environment

| Test group | Result |
|---|---:|
| Privacy deployment audit + opaque tunnel integration + public DNS/TLS probe + paid IP Privacy backend + production preflight | **63 passed** |
| Additional Voice shared-vault / visual / browser smoke contracts | **43 passed, 1 skipped, 10 subtests passed** |
| WebPush runtime/setup + XBTS oracle/market probe + xPub backend regressions | **52 passed** |
| Project JavaScript suite (`node --test tests/*.mjs tests/*.js`) | **54 passed** |
| Native module suite (`cd native && npm test`) | **118 passed** |
| Jinja templates | **12 parsed successfully** |
| Python compilation / JavaScript syntax (`compileall`, `node --check static/js/voip.js`) | **passed** |

The full Python command collected **905 tests** when the unavailable legacy module was excluded, but exceeded the 180-second execution limit after approximately 90% progress and produced no final summary. Therefore this release does **not** claim that all 905 tests passed. `tests/test_burn_download_quota.py` remains uncollected in this environment because `werkzeug.test` is not installed. The focused privacy and deployment tests listed above completed with a final passing summary after the latest changes.

The local tunnel integration test creates temporary test certificates and exercises the nested TLS/mTLS stream to a fake local Coturn TLS listener. It confirms that the browser receives the remote Coturn certificate through the ingress and that an untrusted bridge identity is rejected. The tests do not contact the user's VPSs.

## 6. Mandatory external qualification before sales

Keep these values at `0` until the complete checklist in `deploy/privacy-relay/README.md` passes:

- `NESS_VOIP_PRIVACY_CROSS_RELAY_CONFIRMED=0`
- `NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED=0`
- `NESS_VOIP_IP_MASKING_SUBSCRIPTION_SALES_ENABLED=0`

External qualification requires two independent Linux VPS operators, correct public A/AAAA DNS records, DNS-01 Coturn certificates, bridge mTLS certificates, provider and host firewall rules, loopback-only Coturn TLS listeners, bounded UDP relay ports, successful authenticated TURN Allocate and CreatePermission/ChannelBind tests in both directions, negative peer-destination tests, packet captures confirming the expected address visibility, two real devices on separate networks with selected relay-to-relay ICE pairs, subscription-expiry and no-direct-fallback tests, and load/abuse testing.

The current environment did not have access to those two public VPSs or their DNS/provider/firewall controls. No public TLS endpoint, production Coturn process, live TURN allocation, UDP permission, real two-device call, packet capture, bandwidth capacity or operator independence is claimed as qualified. The system is intentionally fail-closed until those external facts are evidenced.

## 7. Release integrity and data exclusions

The project archive is built using `scripts/package.py`. The packaging policy rejects symlinks and known private-key/secret patterns and excludes `.env` files, private keys/certificates, SQLite databases and WAL/SHM files, uploads, user state, logs, caches, virtual environments, local Open Graph images and nested ZIP archives. The release manifest and the external SHA-256 file accompany the ZIP.
