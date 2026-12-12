# NESS SUITE M5.3.1.48 — Release Report

Date: 2026-12-08  
Base archive: `NESS_SUITE_M5_3_1_47_LIVEKIT_SFU_CONTROL_PLANE_STAGING_2026-12-08.zip`

## Release scope

M5.3.1.48 hardens the staged NESS Voice LiveKit authorization and moderation control plane. It does not enable group audio, ship browser/native LiveKit clients, deploy an SFU, or qualify physical devices.

### Implemented

- Participant JWT issuer has no caller-controlled `can_publish` parameter. Every issued participant token has `canPublish=false`, `canSubscribe=false`, `canPublishData=false`, and `canUpdateOwnMetadata=false`.
- New `/media/authorize` flow requires the participant to be connected to the expected opaque LiveKit identity, then checks current signed NESS membership, lease, role/mute, ban status, room lifecycle and owner-paid monthly subscription.
- Full LiveKit permission read-back verifies publish, subscribe and data-channel permissions before authorization succeeds.
- Speaker/moderator promotion and unmute, including idempotent branches, re-evaluate current database authority instead of replaying stale grants.
- Expired membership leases are excluded even while the row still says active; subscription expiry closes the room and queues durable LiveKit room deletion.
- SFU participant removals/permission repairs execute in a bounded parallel batch of at most eight workers while SQLite's `BEGIN IMMEDIATE` lock preserves same-host serialization.
- Operator `doctor`/`status` diagnostics report image digest attestation and all independent release gates without disclosing secrets.
- Operational documentation now records the confirmed upstream LiveKit/Pion security hold.

## Validation evidence

| Validation | Result |
|---|---:|
| Full Python suite, excluding unavailable BURN quota module | **800 passed** |
| Python skipped tests | 12 skipped |
| Python subtests | 81 passed |
| Python warnings | 11 warnings |
| Targeted SFU + conference moderation suites | **63 passed** |
| Native Node suite | **98/98 passed** |
| `py_compile` on modified Python modules | PASS |
| `ness_voice_ops.py migrate` on a fresh temporary DB | PASS |
| `ness_voice_ops.py doctor` (`quick_check`, foreign keys, WAL, mode 0600) | PASS |
| `ness_voice_ops.py status` read-only diagnostic | PASS |
| SFU readiness default | **FAIL-CLOSED / NOT READY** as expected |

The Python command was:

```sh
PYTHONPATH=. pytest -q --ignore=tests/test_burn_download_quota.py --disable-warnings
```

`tests/test_burn_download_quota.py` was not collected because the build environment does not provide `werkzeug.test`; it is not included in the 800 passed count. The 11 warnings are retained in the test output and are not represented as zero warnings.

The native command was:

```sh
cd native && npm test
```

The targeted command was:

```sh
PYTHONPATH=. pytest -q tests/test_ness_voice_sfu.py tests/test_voip_conference_moderation.py --disable-warnings --maxfail=1
```

The operational CLI smoke test used a new temporary SQLite database; it did not touch the user's active database.

## Explicit production blockers

1. The local browser bundle `static/vendor/livekit-client-2.26.2.umd.min.js` is not included. No CDN fallback is permitted.
2. Android does not yet include/qualify a LiveKit-native group-room client. The existing raw WebRTC engine is not a substitute.
3. No real LiveKit server or DTLS/SRTP audio path was deployed or tested in this environment.
4. The exact server image is not approved. On 2026-12-08 the official release listing still showed LiveKit v1.13.11 as latest. LiveKit issue #5303 records contributor confirmation that the embedded `livekit/dtls` fork is affected by CVE-2026-135388 and the `webrtc-pion` fork is affected by GHSA-9pr8-85xc-qhv7. See:
   - https://github.com/livekit/livekit/issues/5303
   - https://github.com/advisories/GHSA-7c2r-jhm9-43vf
   - https://github.com/pion/webrtc/security/advisories/GHSA-9pr8-85xc-qhv7
5. Self-hosted token revocation/replay and refreshed-token behavior have not been proven on an exact patched image.
6. No physical Android Doze, foreground service, Bluetooth/wired audio route, LTE/Wi-Fi/NAT traversal or production VPS qualification was performed.

All relevant gates remain disabled in `.env.example`. The `server_image_attested` function checks an exact digest syntax and explicit operator assertion; it does not itself prove supply-chain provenance or runtime image identity. The operator must independently verify SBOM, build provenance, embedded Go forks/replacements, runtime digest and vulnerability state. A tag signature or scanner result alone is insufficient.

## Deployment compatibility

The same Flask/SQLite control plane and migrations remain supported on Termux and Linux/VPS. SQLite is still a **single-host** database; this release does not add multi-host consensus, distributed leases or NFS support. The SFU itself must run on a separately hardened Linux/VPS media host for public group audio.

## Release disposition

**STAGING / NOT FOR LIVE GROUP AUDIO.** This release hardens authorization and concurrency but deliberately does not open the microphone or group media path. Do not set media gates to `1` to bypass missing clients or the server security hold.
