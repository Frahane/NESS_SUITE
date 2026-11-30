# NESS Voice installation and notification-permission UI

## Installation entry point

The app-install action is available in the NESS Voice header rather than hidden in the notification disclosure. Chromium's `beforeinstallprompt` event is captured and used only after the user activates the button. Where that non-standard event is unavailable, the button reveals platform-specific instructions instead of pretending that the website can trigger an install prompt.

On iPhone and iPad, users add the site to the Home Screen from the browser Share menu. If the current browser does not expose that action, Safari is the fallback. Web Push on iOS/iPadOS requires a Home Screen web app on version 16.4 or later.

## Identity continuity

The manifest app identity remains stable (`id: /voip`); the suite launch target is `/suite` and scope remains `/`. Installation itself does not create a Voice identity. The existing IndexedDB identity database name and schema are not changed by this release. Voice remains a distinct service at `/voip`.

Some browser / Home Screen app combinations can have a distinct storage context. If an installed standalone context has no identity record, NESS Voice pauses startup and requires the user to restore an encrypted backup or explicitly create a genuinely new identity. It does not silently create a replacement identity. Users should create and verify an encrypted recovery backup before installation or changing browser/device context.

## Notification permission state

The UI distinguishes three browser permission states:

- `default`: not decided; the enable action may ask the browser, but the browser can show a quieter prompt or record no choice.
- `granted`: consent already exists; the browser should not show another permission dialog. NESS Voice proceeds to subscription and identity-bound server registration.
- `denied`: blocked by site or device settings; the page cannot force another prompt. The user must change the site's permission in browser/device settings.

Permission is requested only from a direct user click, with no preceding network or Service Worker await. However, the server's VAPID public key, private key, subject, and Push-storage encryption key must be configured first. If they are absent or invalid, the enable control is disabled and the UI explicitly says that no browser prompt will be requested because the server-side Push transport is not ready. This avoids collecting notification consent for a feature that cannot yet function.

## Toast placement

NESS Voice's toast region and the Suite-wide `#toasts` container are top-anchored. Mobile positioning accounts for `safe-area-inset-top` and uses bounded viewport height to avoid covering the entire page.

## Validation and known limits

The install prompt API (`beforeinstallprompt`) is not implemented consistently across browsers. Fallback instructions are therefore required and are not evidence of installability. The browser and OS ultimately control whether installation and background delivery are available.

This code release has been validated with syntax checks, contract tests, CSS parsing, HTML structural checks, and targeted automated tests. It has not yet been validated with a real browser Push subscription, real VAPID delivery, or physical Android/iOS devices in this environment. Delivery and wake-up remain best-effort and must not be treated as guaranteed call reachability.


Current launch contract (2026-11-25): the installed NESS SUITE opens `/suite` (Home). The stable manifest `id` remains `/voip`; incoming-call notifications still deep-link to `/voip` and are not redirected to Home.
