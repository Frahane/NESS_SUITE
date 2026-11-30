# NESS Voice Push Operations

## What this subsystem does

The application owns its VAPID credentials, device-subscription records, encrypted subscription authentication secrets, dispatch queue, retry policy, expiry, and invitation checks. The browser vendor's Push service is used only as the delivery transport required by the Web Push standard. No paid notification SaaS account is required.

Push is deliberately not a signaling channel and not an authorization mechanism. The Service Worker displays a generic notification with an opaque event ID. Opening NESS Voice causes the page to authenticate and fetch the current invitation inbox. The user must still explicitly accept inside NESS Voice.

## Operator setup

1. Deploy behind HTTPS. The Service Worker is served at `/service-worker.js` with root scope. Do not place it behind an authentication page or rewrite it to HTML.
2. Install the pinned application dependencies from `requirements.txt`, including `pywebpush`.
3. In a protected operator directory, run `python /path/to/NESS_SUITE/scripts/generate-voice-push-keys.py`. The script creates a mode-0600 P-256 VAPID PEM file and prints the public VAPID key and a separate 256-bit storage-encryption key.
4. Set the generated values in the server environment:
   - `NESS_VOIP_VAPID_PRIVATE_KEY`: absolute path to the generated PEM file.
   - `NESS_VOIP_VAPID_PUBLIC_KEY`: generated uncompressed P-256 public point, base64url encoded.
   - `NESS_VOIP_PUSH_STORAGE_KEY`: generated 32-byte base64url key. It encrypts browser subscription auth secrets in SQLite.
   - `NESS_VOIP_VAPID_SUBJECT`: a real operator contact such as `mailto:ops@your-domain.example`.
5. Restart the application. Confirm `/api/voip/push/public-key` reports `supported: true` from an HTTPS browser context.
6. Open NESS Voice, expand **Call notifications & device availability**, and explicitly enable notifications. Permission is never requested automatically.

Back up the VAPID private key and storage-encryption key separately from the database. If the storage key is lost, existing stored subscription auth secrets cannot be decrypted; revoke those subscriptions and have devices subscribe again. Rotating VAPID credentials also requires a planned subscription refresh.


## Browser permission and installation behavior

- Permission is requested only after an explicit user click. The page does not prompt on load. The request is made synchronously in the click handler before any network or Service Worker await.
- `Notification.permission` is treated as a three-state value: `granted`, `denied`, or `default`. A `default` result is not reported as an explicit denial; browsers can dismiss or time out a quieter prompt without recording a choice. In that case, guide the user to the origin's Site Controls / notification settings. If permission is `denied`, the site cannot force a new prompt; the user must change it in browser or OS settings.
- The server's VAPID public key is checked before asking for permission. The app must not request notification consent if the Push transport is not configured. If the UI says the transport is not configured, no browser prompt is expected: the operator must configure `NESS_VOIP_VAPID_PUBLIC_KEY`, `NESS_VOIP_VAPID_PRIVATE_KEY`, `NESS_VOIP_VAPID_SUBJECT` and `NESS_VOIP_PUSH_STORAGE_KEY`, then restart the service.
- A browser prompt is expected only when `Notification.permission` is `default`, the browser supports Push in the current secure context, the page is not blocked by platform restrictions, and the user activates the enable control. If permission is already `granted`, the browser must not show another prompt. If it is `denied`, the user must change the origin permission in browser/device settings; scripts cannot force the prompt. A dismissed/quieter prompt can leave permission at `default` and may not result in a visible modal.
- On iPhone and iPad, Web Push is available to Home Screen web apps on supported OS versions. The user must add NESS Voice to the Home Screen using the browser Share menu (Safari is the fallback if the current browser does not offer the action) and launch it from that icon before enabling Push. See [WebKit's Web Push guidance](https://webkit.org/blog/13878/web-push-for-web-apps-on-ios-and-ipados/).
- Chromium's `beforeinstallprompt` event is used when available. Other browsers receive truthful browser-menu or Safari Share-menu instructions; the site never attempts a silent installation.
- The install action is discoverable in the page header. On Chromium, the browser-provided `beforeinstallprompt` UI is invoked only after a direct user click; on iOS, the UI gives Safari Share → Add to Home Screen instructions.
- The manifest `id` (`/voip`), `start_url` (`/suite`) and origin scope remain stable. Installation does not intentionally rotate or regenerate the Voice identity. If an installed standalone context has no local identity, startup pauses and offers either encrypted-backup restoration or an explicit new-identity action. It never silently mints a second identity in that case. This is a safeguard for platforms that isolate Home Screen app storage from ordinary browser tabs.
- Users should create and retain an encrypted recovery backup before installing, changing browser profiles, changing origins, or moving to another device. Browser storage is origin- and context-dependent; installation itself is not an identity migration mechanism.
- Local toast messages are anchored at the top of the viewport with safe-area handling.

## Egress security

The server rejects non-HTTPS endpoints, IP literals, local names, nonstandard ports, and hostnames outside recognized browser push-service suffixes. This is a first-line validation only. Production firewall policy MUST block loopback, private, link-local, cloud metadata and internal service networks from the dispatcher process, and permit outbound HTTPS only to the browser push services required by the supported clients. Hostname validation alone does not fully defeat DNS rebinding.

## Delivery semantics

- Invitation creation and outbox insertion share one SQLite transaction.
- Outbox delivery has a 30-second expiry, a lease for crash recovery, bounded retries, and idempotent event IDs.
- Canceled, accepted, expired or otherwise non-ringing calls are discarded before dispatch when observed by the dispatcher.
- HTTP 404/410 subscriptions are revoked automatically.
- The Service Worker rejects malformed, duplicate-tagged or expired notifications and never accepts a call.
- A sent notification is not evidence that the user saw it, the device is online, or the call can be connected.
- If Push is unconfigured, the app still works in the foreground; outbox rows expire without being delivered.

## Incoming-call sound semantics

The PWA has two separate alert paths:

1. **Foreground in-page ringtone:** after an explicit user gesture unlocks Web Audio, the visible NESS Voice page renders a repeating tone. It probes output-pipeline progress with `AudioContext.getOutputTimestamp()` where supported, otherwise falls back to the weaker context clock. It then reports a signed, device/tab-bound audio lease. The caller sees `RINGING · PWA` only while that lease has a fresh heartbeat. The page stops the tone and withdraws the lease when hidden, suspended, ended, or disabled. Heartbeat requests are serialized; transient failures use bounded retry; stale leases can be reopened by the same bound tab. After a page reload, the user must interact once to unlock Web Audio again.
2. **Background notification alert:** the Service Worker requests the browser/OS default notification sound (`silent: false`) and a vibration pattern. Web Push urgency is `high`; a notification uses a stable event tag and does not re-alert when an identical notification replaces it. This remains best effort.

Neither path can confirm that a physical speaker emitted sound. Web Audio's render clock proves only that the browser audio renderer is running; Android can still mute or suppress output. A fulfilled `showNotification()` call proves that a notification was posted to the browser/OS interface, not that its sound played. The web platform does not expose an Android notification-channel sound URI, `AudioAttributes.USAGE_NOTIFICATION_RINGTONE`, or a hardware-playback receipt.

A true native-grade background ringing experience requires an Android application/companion with its own push registration and native call-alert lifecycle. On Android 10/API 29 this can use a high-importance notification channel configured with the system ringtone URI and ringtone audio usage, a managed repeating alert canceled on answer/reject/timeout, and—only after explicit user consent and platform eligibility—a full-screen call intent. Android can still suppress sound because of user channel settings, DND, silent mode, volume, battery policy or force-stop. This repository is a web/PWA project and contains no Android Gradle application, FCM project configuration or native service; the native path is specified as a future release gate, not represented as implemented here. See `NESS_VOICE_AUDIBLE_ALERTS_ANDROID_2026-11-25.md` for the native pairing, FCM, Keystore, receipt and release-gate contract.

## Platform limits

Browser Push delivery, OS wake-up, sound, vibration and notification presentation are controlled by the browser and operating system. Incoming-call notifications request normal sound and vibration but provide no proof of hardware playback. Force-stop, battery policy, revoked permission, missing connectivity, vendor throttling and platform-specific installation requirements can prevent or delay delivery. A successful subscription is not an online-presence signal. Test actual Android devices and each target browser before making any reliability claim.


Current launch contract (2026-11-25): the installed NESS SUITE opens `/suite` (Home). The stable manifest `id` remains `/voip`; incoming-call notifications still deep-link to `/voip` and are not redirected to Home.
