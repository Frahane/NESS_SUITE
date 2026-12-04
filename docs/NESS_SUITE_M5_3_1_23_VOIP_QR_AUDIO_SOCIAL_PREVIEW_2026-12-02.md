# NESS SUITE M5.3.1.23 — Voice QR, Call Audio & Social Preview

**Date:** 2026-12-02  
**Baseline:** M5.3.1.22 Fiber Source-Bound Payment & Push Diagnostics  
**Delivery type:** Source release and regression qualification

## Scope

This release addresses the four user-reported UI/runtime areas visible in the supplied Android screenshots:

1. NESS Voice identity QR scan rejected an identity when the QR was encoded as an invitation URL from a different tunnel/domain, and a centered logo obscured QR data modules.
2. Outgoing call UI continued to show `Calling…` after the peer connection reached `CONNECTED`; caller-side ringback was missing or could not start because of a stale JavaScript variable reference in the audio-context initializer.
3. TempMail and invoice/payment QR rendering depended on a remote QR service or an unverified remote fallback instead of using the bundled local QR generator.
4. Social preview metadata/assets were incomplete or not consistently mapped; `/suite` requires a dedicated home preview. Voice notification assets must use the PrivateNess Network mark.

## Implementation

### NESS Voice identity QR

- Identity QR now encodes the portable public `NESSVOICE1:` identity payload directly.
- Removed the centered logo overlay. The QR has a quiet zone, high-resolution canvas and medium error correction; scanner reliability no longer depends on recovering modules hidden under a logo.
- QR invitation parsing accepts an HTTPS `/voip` URL from a different tunnel/domain as an inert data envelope, provided it contains exactly one valid `ness_voice_identity` fragment parameter.
- The scanner never navigates to, fetches, or opens the URL's origin. It extracts only the public identity code; the existing review and full fingerprint confirmation remain required before saving a contact.
- Legacy URL QR payloads remain accepted when structurally valid; raw identity payloads are the preferred new format.

### Call audio and state

- Fixed a strict-mode `ReferenceError` caused by an obsolete `callRingtoneBuffer` assignment after the ringtone cache was changed to a keyed buffer map.
- Outgoing ringback now has distinct local patterns for `calling`, `alerted`, and recipient-confirmed `ringing` states.
- The caller-side audio context is unlocked synchronously from the explicit call-start gesture before network awaits; ringback is stopped on answer, connection, terminal state or teardown.
- Browser visibility/audio-context resume paths restart the appropriate tone only for the active call.
- The call title is updated to `On call` when the encrypted peer connection becomes connected, and phase labels follow the signaling state.
- Incoming PWA ringtone profiles remain configurable per browser profile (Classic, Bright, Soft). These are foreground Web Audio tones. A PWA cannot select or override Android's native notification-channel sound; when fully backgrounded, notification sound/vibration remain controlled by Android and the browser. The UI copy must not imply native ringtone control.

### Local QR rendering

- TempMail/payment and invoice QR generation use the bundled local QRCode library.
- Removed third-party QR image service dependencies. Payment addresses are not sent to a QR-generation website.
- When the local generator is unavailable, the page offers the address-copy path rather than an empty image or silent failure.
- Relevant static asset cache keys were incremented.

### Open Graph and notification identity

- `/suite` has its own `home` Open Graph metadata and uses `static/og/og-home.png` (1200×630).
- Route-specific preview cards are included in `static/og/` and package distribution.
- The VoIP page emits Open Graph and Twitter card metadata; the Voice route uses the branded PrivateNess Network preview card.
- Absolute image and canonical URLs are produced from the validated public origin. For a tunnel/VPS deployment, set `PUBLIC_BASE_URL` to the exact externally reachable HTTPS origin, or configure the reverse proxy as trusted so forwarded HTTPS host data is accepted. Social crawlers must be able to fetch the image URL without authentication.
- NESS Voice push notifications use the PrivateNess Network mark (`ness-suite-network-mark-128.png`) and matching badge, not the generic suite icon.

## Operator configuration

For public social previews through a stable tunnel/domain, configure:

```dotenv
PUBLIC_BASE_URL=https://YOUR-PUBLIC-HTTPS-HOST
```

Replace the placeholder with the exact public origin only; do not add a path, credentials, query or trailing application route. If the tunnel hostname changes, update this value. Do not trust arbitrary forwarded-host headers; the reverse proxy must be listed in `TRUSTED_PROXIES` when relying on proxy-derived origin information.

No new secrets are introduced by this release.

## Validation

- Python: **557 passed, 9 skipped, 79 subtests passed**.
- The module `tests/test_burn_download_quota.py` was excluded from this audit run because `werkzeug.test` is unavailable in the audit environment; it is not counted as passed.
- Native Node suite: **98 passed, 0 failed, 0 skipped** (`npm test` from `native/`).
- Additional direct Node checks: Platform Bridge, Vault runtime, Voice QR parser, Theme synchronization and Voice identity parser passed.
- `python -m compileall` for application/runtime code: PASS.
- JavaScript syntax checks for `voip.js`, `ness-voice-qr.js`, `app.js`, `invoice.js` and `service-worker.js`: PASS.
- Shell syntax checks: PASS.
- Tests were updated for the new cache keys, portable cross-origin QR data-envelope policy and no-logo QR rendering.

## Explicit limitations

- No real two-device call was run from this audit environment.
- No Android acoustic output measurement was performed. Web Audio output is browser-managed; a PWA cannot force Android system volume or notification-channel sound.
- No real remote Web Push was delivered during this source audit.
- Social preview cards were checked for file presence, dimensions, template metadata and packaging. A real third-party crawler cache refresh was not performed. Some social platforms cache cards; use their URL inspection/debugger after deploying and ensure `PUBLIC_BASE_URL` resolves publicly.
- Chromium visual rendering was not available in this run. Structural, frontend-contract and script tests passed; this is not represented as a live screenshot/browser certification.

## Packaging and security

- The package script excludes `.env`, private environment files, PEM/key material, SQLite databases, WAL/SHM files, caches, logs, compiled bytecode and temporary test artifacts.
- All Open Graph PNG files under `static/og/` are included in the packaged source release.
- No private VAPID key, subscription secret, payment wallet material or database is included.
