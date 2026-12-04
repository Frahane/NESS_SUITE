# NESS SUITE M5.3.1.32 — Device Settings, Durable Alert State & Call-Ring Presentation

## Release scope

M5.3.1.32 completes the device-settings and incoming-call state experience across the shared PWA/runtime surfaces. It does not introduce a native build requirement, Firebase/APNs dependency, Screen Wake Lock, silent-audio keepalive, or a change to the three-second Web Push call-reminder schedule.

## Device Settings UX

- The Device Settings panel remains a bounded dialog on short mobile viewports. Its title and close control remain visible while only the content area scrolls.
- The close control retains a 44 × 44 CSS-pixel target. Focus returns to the control that opened the panel, Escape closes the panel, and the focus trap remains active while it is open.
- User-facing storage copy now accurately describes the browser's persistent-storage request. It asks the device/browser to avoid automatically removing saved NESS SUITE information when storage space is low. It does not claim to encrypt, secure, or back up the data.
- The action button changes state during the asynchronous request (`Saving preference…`), then reports `Enabled`, `Try again`, or `Not offered here` according to the actual result. The surrounding status text explains the outcome and preserves the recovery-copy warning.
- End-user status messages do not expose internal provider names or transport implementation details.

## Background-alert test history

- The most recent NESS Voice background-alert test is restored from the authenticated server route `/api/voip/push/test/latest` after reload.
- The lookup is scoped to the authenticated Voice identity and the exact currently active subscription endpoint. It does not disclose another identity's test record or another device's subscription history.
- The client refreshes unresolved results when the page becomes active again, without sending a second test notification.
- Terminal results remain visible after reload. If history cannot be retrieved, the UI reports that condition instead of replacing the result with an unqualified “not tested” state.

## Incoming-call presentation

- The server's incoming-call response exposes `push_alert_posted_at` only when the notification worker has reported a successful `notification_posted` or page-handoff presentation receipt for the matching call event.
- NESS Voice displays `ALERT RINGING` when that receipt exists or when the foreground audio pipeline confirms that playback has started.
- This is a confirmed software presentation state, not proof that the user physically heard the tone or felt vibration. Silent mode, notification-channel settings, Do Not Disturb, OS policy, hardware volume and provider delay remain under device/platform control.

## Cache and migration

- Shared `ness-suite-runtime.js` cache version advanced to `v=20` on all templates that load it.
- No data-clearing operation or subscription/key rotation is required.
- The release continues to preserve existing VAPID keys, Web Push subscriptions, NESS Voice identity data and local Open Graph assets on the user's device/server.

## Validation

- Python: 599 passed, 10 skipped, 79 subtests passed.
- Node.js: 42 passed.
- `node --check static/js/voip.js`: passed.
- `node --check static/js/ness-suite-runtime.js`: passed.
- `python -m compileall -q .`: passed.
- The BURN download-quota test module was not collected because `werkzeug.test` is unavailable in this build environment.
- The release packager excludes `static/og/` explicitly, as required; template references remain intact.

## Deployment

Back up `.env`, the SQLite database and protected secret files. Extract the archive over the existing project. Preserve the local `static/og/` directory; it is intentionally absent from the archive. Restart NESS SUITE and reload the installed app so the runtime cache version `v=20` is fetched. Do not clear site data or uninstall the PWA.

## Device verification still required

Automated tests cannot prove that a real device produced audible sound or vibration. Verify the Device Settings modal on short mobile screens, the storage-preference interaction on a browser that supports it, a test alert followed by a reload, and a real incoming call that transitions to `ALERT RINGING` only after the notification presentation receipt or foreground audio-start confirmation.
