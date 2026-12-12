# NESS SUITE M5.3.1.51 — Groups Workspace & NCH Subscription UI

**Release date:** 2026-12-09  
**Base:** NESS SUITE M5.3.1.50 full project  
**Target runtime:** Browser/PWA + Flask backend on Termux/SmartIDE or Linux/VPS

## Executive summary

This is a full-project release. It makes the conference and owner-paid NCH subscription experience discoverable in NESS Voice and corrects server policy reporting and payment gating. It does not enable group audio or subscription sales by default.

## User-visible changes

- Adds a first-class **Groups** tab to the main NESS Voice navigation: Voice, Contacts, Activity, Groups, Settings.
- Moves the full conference workspace and 30-day NCH subscription panel out of the hidden Settings view and into Groups.
- Leaves wallet settings, Voice minute packages, audio preferences and general security settings in Settings.
- Shows the configured monthly price or an explicit “not configured” state, whether sales are available, current media qualification state, and the server-side reason the media gate remains closed.
- Keeps owner-only billing: the room owner pays for the 30-day plan; invitees and moderators are not charged.
- Uses the same browser/PWA client model across supported browsers. No Android APK or native Android host is required for the PWA path.

## Backend and safety corrections

- `/api/voip/config` no longer reports group calls as permanently disabled by a hard-coded return value. It reports availability only when the operator requested group calls, a positive NCH subscription price is configured, and the PWA/SFU/client/revocation release gate is actually ready.
- The optional Android native host attestation is diagnostic only and is not a PWA release requirement.
- Subscription checkout readiness now requires the group media release gate as well as a valid price, explicit sales enablement, confirmed payment binding and the required payment-verification services.
- The subscription buy button requires both `sales_available=true` and `media_release_ready=true`; its retry/finally path rechecks the same gate.
- A 30-day subscription cannot be sold while group media cannot be started. This avoids taking NCH payment for an unavailable service.
- Existing 1:1 calling and the already validated background/foreground notification flows were not intentionally changed by this release.

## Configuration: do not turn flags on just to reveal the UI

The Groups tab is a product UI element and is visible independently of `.env` feature flags.

The supplied `.env.example` remains fail-closed:

```dotenv
NESS_VOIP_GROUP_CALLS_ENABLED=0
NESS_VOIP_GROUP_SUBSCRIPTION_PRICE_NCH=0
NESS_VOIP_GROUP_SUBSCRIPTION_SALES_ENABLED=0
NESS_VOIP_GROUP_SUBSCRIPTION_PAYMENT_BINDING_CONFIRMED=0
NESS_VOIP_SFU_ENABLED=0
NESS_VOIP_SFU_GUARDRAILS_CONFIRMED=0
NESS_VOIP_SFU_SERVER_IMAGE_ATTESTED=0
NESS_VOIP_SFU_TOKEN_REVOCATION_READY=0
NESS_VOIP_SFU_CLIENT_SDK_READY=0
```

Do not set these flags to `1` until the exact self-hosted SFU image/digest, WSS/API configuration, network guardrails, browser SDK artifact hash, participant-token revocation behavior and NCH payment binding have all been verified. The Android host flag is not required for browser/PWA use.

The price remains `0` because no commercial amount was supplied for this release. Once the owner-approved monthly price is decided, configure `NESS_VOIP_GROUP_SUBSCRIPTION_PRICE_NCH` with that positive integer. This only configures the displayed SKU; it does **not** open checkout while the remaining release gates are false.

## Browser SDK artifact

The project includes `native/scripts/build-livekit-client.mjs`, pinned to `livekit-client@2.26.2`. The locally generated UMD bundle is not included in this archive because the binary built in the user's SmartIDE workspace was not uploaded into the release workspace. Preserve the existing file when overlaying this full source archive. If performing a clean installation or the bundle is absent, run:

```bash
cd native
npm run build:sfu-sdk
cd ..
sha256sum -c static/vendor/livekit-client-2.26.2.umd.js.sha256
```

The user's verified bundle hash was:

```text
98f28b9999472f45fb933b1ee566fefb6abed399f8154345642fce8de4aa2494
```

Do not set `NESS_VOIP_SFU_CLIENT_SDK_READY=1` until the deployed bundle is present and its digest has been verified against the exact file served by the application.

## Verification performed in the build workspace

- Python regression: **808 passed**, **12 skipped**, **82 subtests passed**, **9 warnings**.
- The test module `tests/test_burn_download_quota.py` remains excluded from collection because `werkzeug.test` is not installed in the build environment. It is not counted among the passing tests.
- Node suite: **118/118 passed**.
- `node --check` passed for the touched NESS Voice JavaScript modules.
- `python -m py_compile voip.py voip_conferences.py` passed.
- HTML structure checks confirmed five tabs and five matching panels; the conference and subscription panels are descendants of `voice-view-groups`, while wallet and minute-package settings remain in `voice-view-settings`.
- No production LiveKit deployment, real NCH chain payment, physical device media call, cross-browser audio matrix, or production payment binding is claimed as tested.

## Sensitive data and runtime state

The release archive excludes `.env`, SQLite databases, WAL/SHM files, private keys, generated Python caches, pytest caches, Node `node_modules`, local user data and runtime state. `.env.example` is included.

## Deployment note

This archive contains the complete NESS SUITE project under the `NESS_SUITE/` top-level directory. It is not an incremental patch. When extracting over the existing SmartIDE project, the locally generated LiveKit UMD bundle is not deleted by the archive and should remain in place.
