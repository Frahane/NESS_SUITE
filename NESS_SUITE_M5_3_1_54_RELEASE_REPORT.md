# NESS SUITE M5.3.1.54 — Group Calls Repair

**Release date:** 2026-12-10  
**Base delivery:** M5.3.1.53 — XBTS Dynamic Economic Engine  
**Focus:** NESS Voice Groups initialization, customer-facing UX, project architecture audit.

## Delivered

1. Fixed the NESS Voice identity-readiness race. The per-tab session identifier is created before the `ness-voice-identity-ready` event is emitted, so the Groups API bridge is ready when the workspace receives the event.
2. Added bounded readiness polling, `pageshow` recovery and a user-facing retry action. A missed event or a delayed identity initialization no longer leaves the Groups page in an unbounded loading state.
3. Removed the infrastructure disclosure panel from the Groups page. Users now see product-level availability and guidance, not SFU, TURN, SDK, digest, provider or release-gate details.
4. Hid create/join and subscription purchase actions while live group audio is not qualified. The room list remains available for recovery/history; private NESS Voice calls remain unaffected.
5. Mapped conference and media setup errors to user-facing messages, including room-resume failures. Detailed provider/security causes remain in operator diagnostics.
6. Added a whole-project source architecture map and a complete Group Calls repair/blockers report under `docs/`.

## Group Calls state

The room-control plane already contains identity-bound membership, invitations, admission, owner/moderator/speaker/listener roles, floor/hand control, mute controls, room lock, kick/ban, reports, audit history, membership leases and revocation reconciliation. The owner is the only payer for the 30-day plan; invited participants and moderators are free.

**Live group audio is not yet production-qualified.** The local pinned browser SDK artifact is absent, the official server image reviewed for this release is not approved for deployment, and external VPS transport/revocation/device tests have not been completed. The SFU/media and sales flags remain disabled by default. This release does not bypass those checks or claim real-world audio has been tested.

The browser SDK build command for a network-enabled Termux/VPS environment is:

```bash
cd native
npm run build:sfu-sdk
```

A successful SDK build alone does not qualify a server image or participant-token revocation. See `docs/NESS_SUITE_M5_3_1_54_GROUP_CALL_REPAIR_AND_PROJECT_AUDIT.md` for the full sequence and architecture map.

## Validation

- Focused Groups/frontend/privacy contracts: **150 passed, 1 skipped, 68 subtests passed**.
- Full Python suite: **837 passed, 12 skipped, 82 subtests passed, 9 warnings**.
- Root Node suite: **48/48 passed**.
- Native suite: **118/118 passed**.
- `node --check`: `voip.js`, `voip-conferences.js`, and `voip-conference-media.js` passed.

`tests/test_burn_download_quota.py` was excluded from the Python run because `werkzeug.test` is not installed in the build environment. It was not collected and is not counted as passed. No public SFU session, TURN traversal or physical-device microphone/speaker test was performed.

## Archive hygiene

The delivery contains source, tests, documentation and example configuration. Runtime databases, local caches, Python bytecode, node_modules, `.env` secrets and private key/certificate files are excluded. `.env.example` files are included.
