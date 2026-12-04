# NESS SUITE M5.3.1.33 — Notification Permission Ownership & PWA Routing

Date: 2026-12-04

## Problem

The installed PWA guidance treated `display-mode: standalone` as though it proved that the Android operating system owned notifications under a distinct `NESS SUITE` application entry. That inference is invalid. A standalone web window may still use browser-managed, origin-scoped Web Push permission.

On the reported Android installation, the notification shade identified the sender as `Chrome • ness-suite-dev.serveousercontent.com`. This is evidence that the tested alert was being presented through Chrome for the NESS SUITE website, not attributed to a separate NESS SUITE notification owner. Consequently, changing only a separately listed `NESS SUITE` app switch may not affect those alerts.

## Changes

- Android installed-PWA guidance now treats the NESS SUITE website permission in the installing browser as the primary Web Push permission.
- The user is instructed to inspect the sender shown on a test notification:
  - browser name + website address: manage that site's permission and alert presentation in that browser; also ensure the browser is allowed by the OS;
  - `NESS SUITE`: manage the app-level notification setting for NESS SUITE.
- The app switch is no longer presented as a universal replacement for browser/site permission.
- The permission-denied action path now uses the same platform-aware recovery helper. It no longer unconditionally points standalone users to Android Apps → NESS SUITE.
- Installed-web-app runtime status no longer claims that the PWA necessarily has its own app notification channel.
- The initial static guidance before JavaScript detection now explains that the sender label determines which settings own the alert.
- Shared NESS SUITE notification permission guidance uses the same distinction.
- Cache keys advanced: `voip.js?v=61`, `ness-suite-runtime.js?v=22`.
- Regression contracts were updated to verify the permission-owner distinction rather than the previous incorrect app-first assumption.

## Platform boundary

`Notification.permission` reports the permission for the website in the current browser context. It does not provide a general API to inspect or modify the OS-level notification switch for a PWA package. A pure PWA also cannot launch arbitrary system settings screens in a browser-neutral manner.

Chromium supports WebAPK installation and notification permission delegation in supported configurations, but standalone display mode alone is not proof that a given installation is using that route. The operating system's notification sender label is the actionable runtime evidence.

This release does not attempt to bypass operating-system controls or silently open browser settings. It guides the user to the setting that actually owns the alert.

## Deployment

- No new environment variable.
- No VAPID key rotation.
- No Firebase or APNs setup required for the PWA Web Push path.
- Preserve `.env`, the existing database and private keys.
- `scripts/package.py` excludes `static/og/`, secrets, local databases and runtime caches.

## Qualification

- Python: 600 passed, 10 skipped; `tests/test_burn_download_quota.py` excluded because `werkzeug.test` is unavailable in this environment.
- Node: 42 passed.
- JavaScript syntax checks: passed for `static/js/voip.js` and `static/js/ness-suite-runtime.js`.
- Targeted permission-owner contracts: passed.
- Physical notification settings and audible/haptic behavior remain device-level checks; these cannot be certified by source tests.
