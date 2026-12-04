# NESS SUITE M5.3.1.29 — Voice UI bootstrap repair and no-screen-lock policy

## Critical UI boot failure

The Android-only `open-call-notification-settings` listener had been accidentally placed in `setupInstallControls()`. That function runs in the PWA path, but the handler referenced `callNotificationSettingsButton`, `platformBridge` and `readinessStatus`, which exist only inside `setupNativeDeviceControls()`. This raised `ReferenceError: callNotificationSettingsButton is not defined` during `setupPushControls()`, aborting the remainder of push initialization. The top-level bootstrap consequently displayed `Secure setup unavailable`, and the Web Push opt-in control remained disabled.

The native settings listener is now scoped to `setupNativeDeviceControls()`, uses `nativeBridge.openCallNotificationSettings()` (the actual host-adapter method), and is exposed only on Android native runtime. Android battery/settings controls are hidden in browser PWA and iOS contexts. PWA install UI is isolated from the critical Web Push initialization path and cannot abort it.

## Product decision: no display wake lock

The optional Screen Wake Lock feature was removed completely:

- removed its HTML control and explanatory panel;
- removed `navigator.wakeLock` usage and state handlers;
- removed its CSS;
- removed the persisted preference on the first launch of this build;
- corrected README/current-product guidance;
- retained M5.3.1.27 documentation as explicitly historical.

NESS Voice does not require users to keep the display awake. Web Push remains the browser background alert path.

## Notification UI behavior

The browser PWA exposes Web Push opt-in only when the secure context, Service Worker, PushManager, Notification API and server VAPID public-key endpoint are available. Native pairing, native notification channel settings and Android battery settings are not shown as PWA controls.

## Validation

Regression coverage verifies that:

- no Screen Wake Lock API or UI remains in current NESS Voice runtime;
- Web Push setup continues after installation UI initialization;
- `setupInstallControls()` contains no native-only identifiers;
- Android notification settings are handled only in the native Android control scope;
- prior page-to-Service-Worker call alert handoff remains intact.

Physical browser verification is still required to confirm that the updated JS is served and that the Web Push enable control reaches its real permission/subscription flow.
