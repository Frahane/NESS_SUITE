# NESS SUITE M5.3.1.44 — Voice Paid Relay and Group-Call Commercial Foundations

Date: 2026-12-07  
Base release: M5.3.1.43 — Payment & Fulfillment Resilience  
Scope: NESS Voice 1:1 paid TURN/IP-masking option, rate accounting, TURN operator guardrails and group-call pricing contract.

## Executive decision

Do not replace the existing NESS Voice system. The existing P-256 identity, signed identity-bound SDP/signaling, device/tab-bound API, DTLS-SRTP media, server-authoritative media heartbeats, call reservations and Voice-wallet ledger remain the source of truth.

The supplied generic Python TURN daemon, separate room schema/Blueprint, mesh WebRTC client and `conference.html` are not imported. They are not a safe drop-in replacement for the current system. The example TURN server is a partial protocol implementation, has no resource/capacity policy, and keeps an old permissive floor-control cache snapshot if the SQLite read fails. The example room routes also rely on body-supplied participant IDs in ways that do not establish authenticated membership for every operation. The room mesh has quadratic peer-connection growth, the supplied HTML fragment contains malformed JavaScript template expressions, and its audit endpoint accepts the host token in the query string. None of those shortcomings is suitable for a security-sensitive production calling service.

Use a standards-compliant Coturn deployment behind the existing NESS Voice REST credential integration. This release does not deploy a TURN server or claim that live TURN network qualification has happened.

## Paid IP masking

- `direct` remains the default and keeps the existing 1:1 P2P behavior.
- `relay` is an explicit, separately-priced option for a new outgoing 1:1 call.
- Both members receive credentials only after the call is accepted, through signed requests bound to the registered identity, current device, current tab, call membership and accepted/connected call state.
- The bootstrap ICE endpoint returns STUN only and never returns TURN credentials.
- Relay calls use `iceTransportPolicy: "relay"`; a missing/malformed TURN route fails closed. No silent direct fallback.
- TURN endpoint parsing accepts only valid `turn:`/`turns:` URLs with a hostname and port, rejects embedded URL credentials and unsupported transport query strings, discards duplicates and caps the configured list at four endpoints.
- ICE credential issuance has a per-identity rate limit.
- A call snapshots privacy mode, payer, billing-enabled state and price. Retrying the same idempotency key cannot change direct/relay mode or rate. Existing calls retain their snapshot when operator configuration changes.

### Pricing contract

The caller pays from their own prepaid NESS Voice wallet. The callee is not billed. The rate is `NESS_VOIP_IP_MASKING_CREDIT_SECONDS_PER_MINUTE` and means wallet credit-seconds consumed per connected real minute; it is not a NCH price.

- 60 means 1 wallet-credit-second per real second.
- 90 means 1.5 wallet-credit-seconds per real second.
- 120 means 2 wallet-credit-seconds per real second.

Ringing, rejected, unanswered and never-connected calls are not billed. A billable interval requires fresh heartbeats and connected media on both sides. Billing derives from server time, not a browser timer. Integer arithmetic carries the fractional rate remainder to avoid drift. Underfunded calls stop at their exact funded wall-time boundary and do not create a negative wallet balance.

Direct-call pricing remains controlled by the existing prepaid setting; this release does not turn free direct calls into paid calls. The paid relay mode always requires an available Voice-wallet balance, even if ordinary direct calls are free.

## TURN credential boundary and required Coturn controls

The application uses Coturn TURN REST `use-auth-secret`. `NESS_VOIP_TURN_SECRET` must match Coturn `static-auth-secret`. The REST username contains expiry, wallet ID and call ID for operator attribution. The call ID is **not** a live authorization check inside Coturn: Coturn does not query the Flask call row.

A credential already issued to a client is a bearer credential until its username expires. Flask cannot instantly revoke that credential at call end. This limitation is explicitly documented; the operator guardrail flag is required before the UI advertises paid relay. It is an operator attestation, not remote proof that Coturn's configuration is correct.

Required before setting `NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED=1`:

1. Coturn per-user and total allocation quotas enabled and tested.
2. Per-allocation bitrate and server-wide capacity limits tuned to measured capacity.
3. Relay UDP range restricted at host and cloud firewalls.
4. TLS certificate installed for any published `turns:` URL.
5. Allocation count, bandwidth, quota denials and server errors monitored with alerts.
6. Operator explicitly accepts that static-secret credentials remain usable until expiry; there is no app-driven immediate revocation.

`deploy/coturn/turnserver.conf.example` and `deploy/coturn/ness-voice-coturn.service.example` are starting points, not a one-click installer. Replace all placeholders, install the Coturn package, verify the service account and writable log directory, use real interface/NAT addresses, and tune quota/capacity values. The systemd unit must be reviewed against the target distribution/package paths before installation. Never expose Coturn's administrative CLI. Do not open the relay port range until the server is configured and tested.

`NESS_VOIP_TURN_CREDENTIAL_TTL_SEC` is bounded to 600–86400 seconds and defaults to 3600. A shorter TTL limits credential exposure but makes TURN allocation refresh behavior more sensitive; a longer TTL improves continuity but increases the bearer-credential exposure window. Long-duration mobile calls must be tested against the selected Coturn release and browser/WebView stack.

The safe defaults remain:

```dotenv
NESS_VOIP_IP_MASKING_ENABLED=0
NESS_VOIP_IP_MASKING_CREDIT_SECONDS_PER_MINUTE=0
NESS_VOIP_TURN_URLS=
NESS_VOIP_TURN_SECRET=
NESS_VOIP_TURN_CREDENTIAL_TTL_SEC=3600
NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED=0
```

The operator must additionally deploy/qualify Coturn before changing the feature flags. The application cannot confirm the remote TURN firewall, TLS certificate, quota or capacity configuration.

## Group calls

Group calls remain hard-disabled. Setting `NESS_VOIP_GROUP_CALLS_ENABLED=1` cannot make them available. The current active-call invariant, signaling, media engine, heartbeat and billing schema are strictly 1:1. A client-side mesh is not a production group architecture.

The commercial target is a participant-minute model: every connected participant pays the configured number of Voice credit-seconds per participant-minute from their own wallet. The room owner does not pay other participants' charges. No group route, UI, media session or wallet debit is introduced in this release.

A future group release requires a separate authenticated group/member/device model, SFU/forwarding design, signed group signaling, per-member media heartbeats, per-member idempotent settlement, admission/capacity limits, reconnect/failure handling and adversarial tests. Until then the API returns `enabled=false` and `available=false` regardless of the operator's requested flag.

## Environment keys added/used

```dotenv
NESS_VOIP_IP_MASKING_ENABLED=0
NESS_VOIP_IP_MASKING_CREDIT_SECONDS_PER_MINUTE=0
NESS_VOIP_TURN_CREDENTIAL_TTL_SEC=3600
NESS_VOIP_TURN_RELAY_GUARDRAILS_CONFIRMED=0
NESS_VOIP_GROUP_CALLS_ENABLED=0
NESS_VOIP_GROUP_CALL_CREDIT_SECONDS_PER_PARTICIPANT_MINUTE=0
NESS_VOIP_GROUP_CALL_MAX_PARTICIPANTS=4
```

Group values describe the planned price/capacity only; they are not executable. Existing `NESS_VOIP_ENABLE_SALES` and the hard `_voip_purchase_binding_ready()` release gate are unchanged. This release cannot bypass the existing Voice credit-purchase release gate; relay calls can only consume Voice credit-seconds already present in the wallet.

## Validation

- Focused paid-relay + all Voice Python tests: 185 passed, 1 skipped, 18 subtests passed.
- Full Python suite, excluding only `tests/test_burn_download_quota.py` because `werkzeug.test` is unavailable in the build environment: 721 passed, 12 skipped, 9 warnings, 80 subtests passed.
- Node tests (`node --test tests/*.mjs tests/*.js`): 48 top-level tests passed, 0 failed, 0 skipped.
- `python -m py_compile voip.py`: passed.
- `node --check static/js/voip.js`: passed.

Unit tests use the existing route/test adapters and do not prove public Coturn UDP/TCP reachability, mobile NAT traversal, TLS deployment, server capacity or actual end-to-end IP masking. A real Coturn qualification matrix is required before enabling the paid relay flags.

## Explicit non-claims / remaining work

- No custom Python STUN/TURN daemon is included.
- No packet-level speaker/floor kill switch is implemented by this release.
- No immediate Coturn credential revocation from Flask after call termination.
- No protection against the TURN operator observing transport metadata.
- No group calling or SFU implementation.
- No real VPS Coturn deployment or physical-device network qualification.
- The existing Voice credit sales release gate remains closed until its separate financial acceptance work is completed.
- `tests/test_burn_download_quota.py` is not collected in this environment because `werkzeug.test` is unavailable; it is not counted as passed.

## Main implementation files

- `voip.py`
- `static/js/voip.js`
- `templates/voip.html`
- `static/css/voip.css`
- `.env.example`
- `tests/test_voip_paid_ip_masking.py`
- `deploy/coturn/turnserver.conf.example`
- `deploy/coturn/ness-voice-coturn.service.example`
- `docs/NESS_VOICE_PAID_RELAY_AND_GROUP_CALL_POLICY_M5_3_1_44.md`
