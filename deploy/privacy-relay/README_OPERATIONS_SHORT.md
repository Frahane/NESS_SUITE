# NESS Voice crossed IP Privacy — operations card

**Do not enable sales until both independent operators have passed the full checklist in `README.md`.** The public ingress is L4 TCP only; browser TURN TLS must terminate at the partner Coturn, not at the ingress.

## Each operator runs

- Ingress bridge: public TCP `5349`, raw TCP forwarding only.
- Egress bridge: TCP `7443`, outer mTLS, partner-ingress certificate allowlist.
- Coturn: TLS TCP `5350` on loopback, public UDP relay ports `49152–65535`.

## Crossed routes

- A browser → Ingress A → mTLS → Egress B → Coturn B.
- B browser → Ingress B → mTLS → Egress A → Coturn A.
- Coturn A and Coturn B exchange encrypted WebRTC media over UDP.

The ingress must not terminate browser TURN TLS. The TURN DNS name is owned by the remote Coturn operator but resolves to the participant's local ingress: A uses `turn-b-via-a.operator-b.example.net` (DNS → A ingress, TLS → B Coturn); B uses `turn-a-via-b.operator-a.example.net` (DNS → B ingress, TLS → A Coturn). Issue public TLS certificates on the owning Coturn host with DNS-01. No public TURN private key is copied between operators. Bridge mTLS uses separate private CAs/certificates and checks the partner ingress CN.

## Critical ports

| Port | Public exposure |
|---|---|
| TCP 5349 | Public on ingress only |
| TCP 7443 | Partner ingress public IP only |
| TCP 5350 | Loopback only |
| UDP 49152–65535 | Coturn relay media; peer IP allowlist restricted to partner Coturn relay IP |
| 3478 UDP/TCP | Closed |

Each split Coturn config must deny the complete IPv4 and IPv6 peer spaces, then allow only exact public IP literals for the partner Coturn relay (`allowed-peer-ip`, one line per partner IP). Coturn allows destinations with no rule by default, and an explicit allow overrides a deny; private-range blocks alone are insufficient. The read-only deployment audit verifies that this allowlist exactly equals the reciprocal route IP set and rejects broad ranges/CIDRs. The host firewall must also restrict media to the partner Coturn relay IP/range.

Coturn: keep `no-udp`, `no-tcp`, `no-dtls`, `no-stun`, `no-tcp-relay`; do not set `no-tls` or `no-udp-relay`. Do not set Coturn `CA-file` for the browser listener; client certificates are enforced on the separate egress bridge mTLS layer.

## App private environment

- `NESS_VOIP_TURN_TOPOLOGY=crossed_split_tls_v2`
- `NESS_VOIP_PRIVACY_RELAY_ROUTES_JSON`: exactly two reciprocal routes, each with its local ingress URL (the alias is owned by the remote Coturn operator), partner Coturn public relay IP and partner Coturn REST secret. Keep this entire JSON only in the Termux/VPS app-private secret file referenced by `NESS_PRIVATE_ENV_FILE`; it is not accepted from the project `.env` on shared storage.
- `NESS_VOIP_PRIVACY_CROSS_RELAY_CONFIRMED=0`
- `NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED=0`

Keep both flags at `0` until the public Allocate tests, certificate checks, packet captures and two-device/two-network WebRTC test are complete. Bridge private keys are local to each operator and are never copied into the central app or audit workspace. The audit script reads public certificates and config only; each host validates its private-key pair locally with the bridge's `--check-config` mode. The code fails closed: route drift, credential renewal failure or a non-relay ICE pair ends the protected call; direct fallback is forbidden.

## Privacy boundary

The other caller sees only the allocated relay candidate, not the subscriber's public ICE host/srflx candidate. Each ingress operator sees its own entering subscriber IP. The other operator's Coturn sees the partner ingress IP, not that subscriber's source IP. ISPs/carriers, the NESS HTTPS network edge and operators who collude can still correlate network activity. This is not an anonymity network.

## Public DNS/TLS probe

From an independent public network, run the read-only probe once per TURN alias, with the public ingress IP that alias must resolve to. The probe enforces an exact A/AAAA set and validates the end-to-end certificate through the L4 ingress; it does not allocate TURN permissions or qualify UDP media.

```bash
python scripts/probe_voip_split_privacy_public.py --endpoint 'turns:turn-b-via-a.operator-b.example.net:5349?transport=tcp' --expected-ingress-ip OPERATOR_A_INGRESS_PUBLIC_IP
python scripts/probe_voip_split_privacy_public.py --endpoint 'turns:turn-a-via-b.operator-a.example.net:5349?transport=tcp' --expected-ingress-ip OPERATOR_B_INGRESS_PUBLIC_IP
```

## Local qualification

Run from the project environment after installing the project's test dependencies:

```bash
PYTHONPATH=. pytest -q tests/test_voip_split_privacy_tunnel.py tests/test_voip_paid_ip_masking.py
python -m py_compile deploy/privacy-relay/ness_privacy_tunnel.py voip.py
```

These tests verify local code and the nested TLS/mTLS tunnel only. They do not qualify public VPS/Coturn deployment. Use the complete `README.md` checklist before setting the two confirmation flags to `1` or enabling sales.
