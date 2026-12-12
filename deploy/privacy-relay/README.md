# NESS Voice — crossed-operator IP privacy relay (v2)

Status: **implementation and local tunnel integration tests are present; live VPS deployment and public-network qualification are still required.** Paid IP Privacy must remain unavailable until both independent operators have deployed the reciprocal route and the live qualification checklist has passed.

This design protects a 1:1 call against the other participant learning the user's public IP through WebRTC ICE. It does not make the user anonymous to their carrier, ISP, NESS HTTPS edge or a global traffic analyst.

## 1. Architecture: TURN TLS remains end-to-end

Two independent operators each run a public ingress, an mTLS egress bridge and one Coturn instance. Each caller enters its own operator's ingress, but that ingress transports the **opaque browser-to-Coturn TLS session** to the other operator's Coturn.

```text
Participant A
    │ turns:turn-b-via-a.operator-b.example.net:5349?transport=tcp
    │ inner TLS (not terminated at ingress A)
    ▼
Ingress A  ── outer mTLS tunnel ──► Egress B ── opaque TCP ──► Coturn B
                                                                  │
                                                        UDP relay allocation B
                                                                  │
                                                UDP media to relay allocation A
                                                                  │
Coturn A  ◄── opaque TCP ── Egress A ◄── outer mTLS tunnel ── Ingress B
    ▲
Participant B connects to turns:turn-a-via-b.operator-a.example.net:5349?transport=tcp
```

The client-facing `turns:` TLS session is end-to-end from the browser to the remote Coturn. The ingress proxy does not load a public TURN certificate and does not terminate or inspect the TURN protocol. It only forwards TCP bytes inside a second, independently authenticated mTLS connection to the partner's egress bridge. The egress bridge verifies the partner ingress certificate, unwraps the outer tunnel and forwards the still-encrypted inner stream to Coturn on loopback. The TURN hostname belongs to the egress/Coturn operator, but DNS points to the other operator's ingress; this keeps the public TLS key with its owner.

The remote Coturn terminates the browser's TURN TLS session. TURN uses TLS-over-TCP for client-to-server control and UDP for server-to-peer relay transport; this is an explicit transport combination in RFC 8656. The WebRTC DTLS-SRTP media remains encrypted at the media layer while traversing the two Coturn allocations. See [RFC 8656, Section 3.1](https://www.rfc-editor.org/rfc/rfc8656.html).

**Crossing is mandatory:**

- A → Ingress A → Egress B → Coturn B.
- B → Ingress B → Egress A → Coturn A.

A single shared Coturn, one operator controlling both nodes, or a TLS-terminating ingress does not provide the intended operator separation and must not be qualified.

## 2. What each party can see

| Party | Network information visible | Not exposed by this design |
|---|---|---|
| Participant A | Own network details; Coturn B relay candidate for B | Participant B's public host/srflx IP candidates |
| Participant B | Own network details; Coturn A relay candidate for A | Participant A's public host/srflx IP candidates |
| Operator A | A's source IP at Ingress A; B's *Ingress B public IP* at Egress A; relay traffic to/from Coturn A | B's original source IP at Coturn A |
| Operator B | B's source IP at Ingress B; A's *Ingress A public IP* at Egress B; relay traffic to/from Coturn B | A's original source IP at Coturn B |
| NESS HTTPS/signaling edge | Source IPs of ordinary HTTPS/API connections, depending on hosting/proxy topology | No public IP is placed into the relayed SDP/ICE exchange by this feature |
| Carrier / ISP | The subscriber's network connection and destination ingress | The remote call participant's public IP is not revealed by this fact alone |

This is participant IP protection plus split relay-operator visibility, **not a general-purpose anonymity network**. The user's own access provider necessarily knows the source connection. The NESS web/API hosting edge can also observe the source IP of HTTPS requests. Timing and volume correlation remain possible. Two operators must be genuinely independent in ownership, administration, credentials, VPS accounts and logging; colluding operators can combine their observations.

The concise product promise is: **“Your call partner cannot see your public IP.”** Do not claim that IP is hidden from the user's ISP, the NESS HTTPS hosting edge, both relay operators acting together, or a global observer.

## 3. Required server layout

Use two Linux VPS hosts from separate providers/administrative trust domains. Each host runs all three local components:

| Component on each VPS | Bind / exposure | Purpose |
|---|---|---|
| Ingress bridge | Public TCP `5349` | Raw TCP L4 proxy; no TLS termination |
| Egress bridge | TCP `7443`, firewall-allowlisted to partner ingress IP | Outer mTLS endpoint; connects only to local Coturn |
| Coturn | TLS TCP `5350` on `127.0.0.1`; UDP relay `49152–65535` on public interface | Terminates inner browser TURN TLS and relays media |

The NESS web application can run on Termux for development, but these public relay services require Linux VPS networking, routable public interfaces, firewall control and stable DNS/IP. Do not run production relay bridges on Android/Termux.

The public TURN DNS names are deliberately owned by the remote Coturn operator, while their A/AAAA records point to the participant's local ingress:

- `turn-b-via-a.operator-b.example.net` is controlled by Operator B but resolves to Operator A's ingress IP; TLS terminates on Coturn B.
- `turn-a-via-b.operator-a.example.net` is controlled by Operator A but resolves to Operator B's ingress IP; TLS terminates on Coturn A.

This avoids copying a public TURN certificate private key between operators. The owner of each DNS zone issues the certificate on its own Coturn host using DNS-01. The ingress operator needs only the alias hostname and its own IP for the configuration audit; it does not hold the Coturn TLS key.

Do not put these raw TCP ingress endpoints behind an HTTP reverse proxy or an HTTP-only CDN proxy. Any network proxy in front must support transparent TCP stream forwarding without terminating TLS or modifying bytes.

## 4. Ports and firewall policy

Apply host firewall rules and provider security-group rules on **both** operators. Replace all example addresses with the actual public addresses.

### On Operator A

- TCP `5349`: public ingress, rate-limited by the bridge and provider firewall.
- TCP `7443`: allow only Operator B's ingress public IP (`/32` or `/128`); deny all others.
- TCP `5350`: loopback only; do not publish it.
- UDP `49152–65535`: allow media packets only from Operator B's Coturn public relay IP; allow outbound UDP media only to Operator B's Coturn public relay IP and its relay range.
- Coturn's own peer ACL must deny the complete IPv4 and IPv6 destination spaces, with exact `allowed-peer-ip` exceptions only for Operator B's public Coturn relay IP address(es). This is enforced in the provided split-relay configuration and deployment audit.
- Deny public access to UDP/TCP `3478`, TCP `5350` on Coturn itself, Coturn CLI and management services. TCP `5349` is exposed only by the raw ingress, never by Coturn directly.

### On Operator B

Apply the reciprocal rules: TCP `7443` only from Operator A's ingress IP; UDP relay packets only from Operator A's Coturn public relay IP; TCP `5350` loopback only. Coturn B must deny all IPv4/IPv6 peer destinations except the exact public relay IP address(es) of Coturn A.

The application can validate declared addresses and route configuration, but it cannot remotely prove that a cloud firewall or host firewall is actually enforcing these rules. The guardrail confirmation flags must remain `0` until the live checks are complete.

## 5. Install both bridge roles on each VPS

Install Python 3.11+ from the operating system, create a dedicated service user and install the bridge files:

```bash
sudo useradd --system --home /var/lib/ness-privacy --shell /usr/sbin/nologin ness-privacy
sudo install -d -o root -g ness-privacy -m 0750 /opt/ness-privacy-relay
sudo install -d -o root -g ness-privacy -m 0750 /etc/ness-privacy-relay
sudo install -o root -g ness-privacy -m 0640 ness_privacy_tunnel.py /opt/ness-privacy-relay/ness_privacy_tunnel.py
```

The bridge requires only the Python standard library. `cryptography` is used by the local tests, not by the production tunnel process. The bridge supports a local `--check-config` mode for both `ingress` and `egress`; it validates the keypair, allowlist and path permissions without opening a listener. Run it from a controlled root shell with the corresponding protected environment file loaded, or invoke a temporary systemd validation unit using the same `EnvironmentFile`. Do not place secret values in command-line arguments. This local check does not prove network reachability.

Install the two systemd unit examples from this directory:

- `ness-privacy-ingress.service.example` → `/etc/systemd/system/ness-privacy-ingress.service`
- `ness-privacy-egress.service.example` → `/etc/systemd/system/ness-privacy-egress.service`

Create each host's `/etc/ness-privacy-relay/ingress.env` and `egress.env` from the corresponding `.example` files. Make each file `root:ness-privacy` mode `0640`; private keys must be separate files with mode `0600` or `0640`, owned/readable only by the intended service identity. The bridge runs as `ness-privacy`, so `root:root` mode `0600` keys and scripts are not readable by the service. The settings are intentionally different on each operator. Never copy one operator's private keys or CA private keys to the other operator.

## 6. PKI and certificates

There are **two different TLS layers and certificate purposes**.

### Layer 1 — browser TURN TLS (publicly trusted)

Participant A connects to `turn-b-via-a.operator-b.example.net`, which is a DNS name controlled by Operator B and points to Operator A's ingress. Coturn B presents the publicly trusted certificate for that name. Participant B connects to `turn-a-via-b.operator-a.example.net`, controlled by Operator A and pointing to Operator B's ingress; Coturn A presents its certificate for that name. Obtain each certificate on the Coturn host that terminates that browser's TURN TLS using DNS-01 validation. **No public TURN certificate private key is transferred to the partner operator.** The L4 ingress does not hold or terminate this certificate.

### Layer 2 — bridge mTLS (private operator trust)

Use separate CA chains for the two directions:

- B bridge server CA signs B's `bridge-b.example.net` server certificate; A ingress trusts this CA.
- A ingress-client CA signs the `operator-a-ingress` client certificate; B egress trusts this CA and requires the exact CN `operator-a-ingress`.
- A bridge server CA signs A's `bridge-a.example.net` server certificate; B ingress trusts this CA.
- B ingress-client CA signs the `operator-b-ingress` client certificate; A egress trusts this CA and requires the exact CN `operator-b-ingress`.

Issue CA certificates offline, keep CA private keys offline, and transfer only their public CA certificates and the intended leaf certificate/key to the relevant host through an independent secure channel. Restrict private keys to `0600` or service-group-readable `0640`; do not put these keys in the NESS project ZIP, web root or ordinary project `.env`.

The sample environment files show the exact paths and identity settings. The bridge validates the egress server name and CA, requires a client certificate at egress, and checks the expected partner ingress CN after TLS authentication. Rotate bridge certificates with a coordinated two-operator change window. Rotate Coturn REST secrets by changing the app private configuration and both Coturn instances as a coordinated operation; do not leave two live generations indefinitely.

## 7. Configure Coturn on each operator

Install Coturn from the VPS distribution package repository. Copy `turnserver.split-relay.conf.example` to `/etc/turnserver.conf` and replace:

- `OPERATOR_PUBLIC_INTERFACE_IP` with this host's actual public relay interface address.
- Certificate/key paths with this Coturn's publicly trusted TURN certificate for the TURN DNS alias that the remote ingress operator advertises to clients.
- `server-name` with that same egress-owned TURN alias. Its DNS A/AAAA record must point to the partner ingress IP.
- `static-auth-secret` with a cryptographically random secret of at least 32 ASCII bytes. Put that exact secret only in the application private environment route that targets this Coturn.
- Every `allowed-peer-ip` line with one exact public IP address of the **partner operator's Coturn relay** (the `egress_relay_ips` from the route that enters this operator). Add one line per partner relay IP; do not use CIDRs, ranges, hostnames or broad network blocks.

The sample begins with full-family `denied-peer-ip` rules for IPv4 and IPv6, then adds narrowly scoped partner `allowed-peer-ip` exceptions. This is intentional: Coturn allows peer addresses that have no explicit rule, and an allowed rule overrides a matching denied rule. Therefore, a private-range deny-list alone does not prevent an authenticated client from using the server as a generic public UDP relay. The crossed deployment audit rejects a missing full-family deny, missing partner allowlist, extra IP, CIDR or range. See [Coturn's peer allow/deny semantics](https://github.com/coturn/coturn/wiki/turnserver) and [the official example configuration](https://github.com/coturn/coturn/blob/master/examples/etc/turnserver.conf).

The Coturn client TLS listener binds only to `127.0.0.1:5350`; the egress bridge connects locally. `no-udp`, `no-tcp`, `no-dtls` and `no-stun` disable unnecessary client-side transports and STUN-only discovery. `no-tcp-relay` disables TURN TCP relay allocations; media remains UDP between the Coturn relay addresses. Do **not** set `no-tls` or `no-udp-relay`: the former would remove the TLS listener, and the latter would disable the UDP media relay required for WebRTC.

Do not configure `CA-file` in Coturn for the browser TURN listener: that option requires TURN clients to present TLS client certificates, which normal browser WebRTC TURN clients do not do. Bridge mTLS is enforced separately by the egress bridge on TCP `7443`.

Use the example quota and bandwidth settings only as starting values. They are not capacity guarantees. Load-test CPU, file descriptors, NIC throughput, relay ports, packet loss, concurrent allocations and provider bandwidth before opening sales. Application and bridge logs must not contain TURN passwords, raw TURN usernames, SDP bodies or participant addresses. Coturn's own operational logs can contain the immediate peer/relay IPs that Coturn necessarily handles; treat those logs as sensitive operator data, restrict access to the relay administrators, disable unnecessary verbose logging, define short retention and protect log export/backups. Do not promise that Coturn cannot observe or log its own relay endpoints.

## 8. NESS application configuration

Set these values in the protected app-private environment file selected by `NESS_PRIVATE_ENV_FILE`, not in the ordinary project `.env`, shared Android storage or public frontend configuration. `NESS_VOIP_PRIVACY_RELAY_ROUTES_JSON` is explicitly filtered out of the project `.env`; only the protected secret file or an explicitly managed process environment may provide it. Keep the entire route JSON private because it contains both remote Coturn static-auth secrets:

```dotenv
NESS_VOIP_TURN_TOPOLOGY=crossed_split_tls_v2
NESS_VOIP_PRIVACY_CROSS_RELAY_CONFIRMED=0
NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED=0
NESS_VOIP_TURN_CREDENTIAL_TTL_SEC=3600
NESS_VOIP_TURN_CREDENTIAL_RENEW_BEFORE_SEC=180
NESS_VOIP_PRIVACY_RELAY_ROUTES_JSON='[
  {"operator_id":"operator-a","ingress_urls":["turns:turn-b-via-a.operator-b.example.net:5349?transport=tcp"],"egress_operator_id":"operator-b","egress_relay_ips":["203.0.113.20"],"turn_secret":"REPLACE_WITH_OPERATOR_B_COTURN_STATIC_SECRET"},
  {"operator_id":"operator-b","ingress_urls":["turns:turn-a-via-b.operator-a.example.net:5349?transport=tcp"],"egress_operator_id":"operator-a","egress_relay_ips":["198.51.100.20"],"turn_secret":"REPLACE_WITH_OPERATOR_A_COTURN_STATIC_SECRET"}
]'
```

The IP addresses above are documentation-only TEST-NET placeholders and are not routable. Use actual public relay IP literals. Each route's `turn_secret` belongs to the **egress Coturn named by `egress_operator_id`**, not the ingress operator. The two route entries must be reciprocal and relay IP sets must not overlap. Keep the route JSON and secrets in the private environment file; never expose them through `/api/voip/config` or frontend JavaScript. The deployment audit reads public leaf/CA certificates and configuration files only; it must be run from a trusted administration environment because it parses the secret-bearing private app environment and Coturn configuration. Do not copy any private key or CA private key to the audit workspace. Each relay host runs `--check-config` locally against its own key files.

The app snapshots one reciprocal route pair into each protected call. Caller and callee receive different ingress operators and TURN credentials signed by their corresponding remote Coturn. TURN usernames are random opaque tags with expiry; they contain no wallet ID or call ID. The server pins all relayed ICE candidates to the assigned route IPs, rejects host/srflx candidates and fails closed if route configuration changes during a call.

The TURN lease is bounded by the monthly IP Privacy subscription expiry. It is renewed before expiration with a new opaque tag and an ICE restart. If renewal, route validation or relay-pair verification fails, the client ends the protected call; it never falls back to direct media.

## 9. Qualification sequence — do not enable sales early

Keep all three values at `0` until every item is proven:

1. Both operators are separate legal/administrative trust domains with independent VPS/cloud accounts, operators, bridge keys, Coturn secrets and logging.
2. Each egress operator controls its TURN TLS DNS alias and certificate. `turn-b-via-a.operator-b.example.net` must resolve only to Operator A's ingress IP, and `turn-a-via-b.operator-a.example.net` only to Operator B's ingress IP. From an independent public network, run `scripts/probe_voip_split_privacy_public.py` separately for each alias with its expected ingress IP; it checks exact A/AAAA resolution and trusted TLS 1.2+ through the raw ingress. The browser must see the remote Coturn certificate whose SAN matches that egress-owned alias. No public TURN private key is copied between operators. This probe does not perform a TURN Allocate or prove UDP media reachability.
3. Each ingress-to-partner egress mTLS connection succeeds with its intended client identity; an untrusted CA, wrong CN, expired certificate or wrong server name fails closed.
4. Egress can reach only the local loopback Coturn TLS listener. Public TCP `5350`, UDP/TCP `3478`, CLI and management endpoints are not reachable. On each Coturn, an explicit deny-all IPv4/IPv6 peer policy plus an exact partner-Coturn `allowed-peer-ip` set is present; the deployment audit must report no extra peer destinations.
5. `turnutils_uclient` or an equivalent TURN Allocate test from a public host can allocate against each `turns:` ingress with a short-lived REST credential. A CreatePermission/ChannelBind to the partner Coturn relay must succeed, while permissions targeting an unrelated public address, private address, loopback, metadata IP or multicast range must fail.
6. Two real devices on separate networks establish a paid protected call. On **both** devices, `getStats()` confirms the selected local and remote ICE candidates are `relay`; each selected relay IP matches the other participant's assigned egress Coturn, never a public host/srflx address.
7. Packet capture on each ingress shows opaque TLS records only; no TURN attributes, usernames, peer IPs or SDP are visible. Packet capture on the Coturn hosts shows TURN TLS from the partner ingress and UDP media only between the two declared relay IPs.
8. A deliberately blocked partner egress, expired certificate, invalid TURN credential, expired subscription and changed route fingerprint each cause a clean failure with no direct-media fallback.
9. Load/abuse tests cover connection floods, per-IP caps, allocation quotas, UDP port exhaustion, bandwidth, process restart, certificate rotation, Coturn restart and monitoring alerts.
10. The product privacy notice explains the boundary in Section 2.

Only after these checks set `NESS_VOIP_PRIVACY_CROSS_RELAY_CONFIRMED=1`, `NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED=1`, and enable IP Privacy sales. These are operator attestations, not remote measurements. A code test does not set them automatically.

## 10. What local tests can and cannot prove

The repository integration tests generate temporary certificates and exercise an actual inner TLS handshake through the raw ingress, the outer mTLS tunnel and the egress-to-Coturn socket. They prove that the browser-facing TLS certificate is the remote Coturn certificate, that the ingress does not terminate the inner TLS session, and that an unauthorized ingress client certificate is rejected.

Local tests cannot prove public DNS, VPS firewall rules, public TLS trust, Coturn's runtime configuration, operator independence, mobile-network reachability, real WebRTC ICE candidate pairs, bandwidth capacity or actual privacy on two devices. Those require the qualification sequence above. Until completed, a production deployment should show IP Privacy as not deployed and must not accept payment for it.
