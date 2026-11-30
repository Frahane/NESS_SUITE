# NESS SUITE UI/UX and NESS Voice Call Manager Update — 2026-11-24

## User-facing changes

- The Suite dashboard title is now a compact `Home` heading with a local SVG house mark; the drawer uses `Home` with its own SVG icon rather than `NESS SUITE Home`.
- Shared navigation icons, drawer contrast and the theme toggle have a common visual treatment. The drawer declares its own light/dark palette instead of inheriting each product's legacy variables, preventing low-contrast text across services.
- The Home header uses disciplined brand, action and theme-control groups. Device settings and installation controls remain available in the shared shell.
- The shared device settings panel has a responsive, keyboard-accessible layout with explicit notification and storage sections. It remains honest about browser permissions: a site cannot override a notification permission that the user has blocked in browser settings.
- NESS Voice outgoing calls now open a focused, non-dismissible call manager. Incoming invitations open the same manager automatically. The caller identity state is explicit; acceptance remains disabled until the contact is saved and its complete fingerprint has been confirmed on this device.
- The call manager separates incoming invitation, outbound ringing, media setup and live-call controls. It provides explicit Accept, Decline, Block caller, Review contact, Cancel call, Mute, Audio and End actions, with modal focus management and mobile layout.
- In free mode, user-facing copy describes calling availability without discussing internal pricing rationale or operator business decisions. Network-recovery and call-end wording is also mode-aware.

## Runtime and compatibility

- Shared static asset URLs were cache-busted: `suite-nav.css?v=4`, `suite-nav.js?v=5`, `ness-suite-runtime.js?v=4`; NESS Voice assets: `voip.css?v=16`, `voip.js?v=20`.
- Existing `/voip` launch behavior and the installed-app identity are preserved. `/suite` remains an additional dashboard, not a forced migration.
- The existing identity verification gate, signed signaling, call lifecycle control and server-side authoritative accounting are retained. No client-side control is allowed to declare a call accepted or connected.

## Validation

- JavaScript syntax checks: passed for `voip.js`, `suite-nav.js`, `ness-suite-runtime.js`, and `theme.js`.
- Python compilation: passed for the core Flask/product modules checked in this environment.
- Focused/available test suite: 114 passed, 59 subtests passed. `tests/test_burn_download_quota.py` was excluded because the environment lacks its `werkzeug` dependency.
- Template IDs were scanned; pre-existing duplicate `wh-access-label` IDs remain in the two Wormhole variants and were not altered in this UI-only update.
- Browser visual automation and physical Android 10 calls were not run because no Playwright Chromium binary or Android device is available in this environment. Live two-device audio, microphone permission, real incoming call behavior and visual rendering must still be acceptance-tested on target devices.

## Deployment

Deploy templates and static assets together. The updated query-string versions force Android browsers to fetch the revised shared navigation, runtime and call-manager assets. No database schema migration or wallet-key migration is introduced by this update.
