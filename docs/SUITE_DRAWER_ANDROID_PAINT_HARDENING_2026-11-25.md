# NESS SUITE — Shared Drawer Paint/Scroll Hardening

**Date:** 2026-11-25  
**Base:** `NESS_SUITE_Home_Console_Masthead_2026-11-25.zip`

## Reported failure

On Android 10, the shared navigation drawer showed horizontal raster-corruption bands in its lower section once the runtime-injected Device settings action appeared. The affected area coincided with the longer drawer content becoming scrollable.

## Technical assessment

The previous implementation combined all of the following on one element:

- a viewport-fixed drawer;
- horizontal `transform` animation;
- vertical overflow scrolling;
- `backdrop-filter: blur(20px)`;
- an isolated stacking context with a full-size pseudo-element gradient.

This is an unnecessarily complex paint/compositing model for an Android WebView/Chromium scroll surface. The screenshot is consistent with a GPU tile/compositing artifact. The screenshot alone cannot prove which individual compositor primitive triggers the device-specific failure, so the fix removes the risky combination rather than asserting a single proven root cause.

## Changes

1. The fixed, animated `.suite-drawer` is now a non-scrolling shell with `overflow: hidden` and a fully opaque theme-aware background.
2. A child `.suite-drawer-scroll` owns vertical scrolling, `-webkit-overflow-scrolling: touch`, and safe-area padding.
3. Backdrop blur and the full-size pseudo-element gradient were removed from the drawer. The page backdrop still dims the application behind the drawer.
4. Runtime-injected `.ness-suite-tools` controls remain inside the new scrollport. The existing insertion point before `.suite-drawer-foot` continues to work because it queries descendants, not direct children.
5. `suite-nav.css` cache version advanced from `v=6` to `v=7`; `suite-nav.js` advanced from `v=8` to `v=9` across every first-party template.

## Verification

- Browser runtime harness loaded the real shared CSS and JavaScript and confirmed Device settings is inserted inside `.suite-drawer-scroll`.
- Chromium tested at 320×640, 360×740, 393×800, 414×896 and 768×1024.
- All five sizes had no horizontal overflow, no page errors, and could scroll the drawer to the Device settings control and footer.
- Installed-app presentation was simulated by hiding the install action, matching the reported menu state.
- Python suite: 202 passed, 64 subtests passed; `tests/test_burn_download_quota.py` remains excluded because Werkzeug is unavailable in this build environment.
- Direct Android 10 device verification has not been performed. The user should retest the new build on the affected device before the defect is considered closed.

## Non-regression boundaries

No service routes, payment logic, wallet derivation, Voice identity, notification behavior, or service-worker lifecycle were changed. The `static/og/` directory remains excluded by the existing package policy, not deleted from the operator's environment.
