# NESS Voice — Audible incoming-call alerts and Android bridge boundary

Date: 2026-11-25  
Status: PWA foreground alert path hardened; native Android alert companion specified, **not implemented**.

## Executive decision

The current NESS SUITE deliverable is a web/PWA application. A PWA can render a foreground ringtone through Web Audio after a user gesture unlocks the AudioContext, and it can ask the browser/OS to display a notification with the platform's normal sound and vibration. It cannot configure Android's notification-channel ringtone URI or ringtone audio usage, keep a guaranteed looping audio player alive after the page is suspended/terminated, or obtain an acoustic speaker-playback receipt.

Therefore:

- Foreground PWA alerts can be made more observable and fail-closed.
- Background PWA notifications remain best-effort platform requests.
- A native Android companion is required for a native call-alert lifecycle that controls a ringing notification channel and a managed repeating ringtone player.
- Even a native app cannot honestly prove that a human heard sound. Android can mute or suppress output through user settings, DND, volume, device routing, battery policy, force-stop or vendor-specific behavior.

This document is an implementation contract for the native phase. It is not evidence that a native Android app currently exists.

## Current PWA behavior

### State semantics

| Caller state | Evidence | What it does not prove |
|---|---|---|
| `CALLING` | Invitation/outbox transaction committed | Delivery, display or sound |
| `ALERTED` | Authenticated recipient page displayed the invitation and acknowledged it | Audio playback |
| `RINGING · PWA` | Foreground Web Audio graph has started and an audio-output probe is advancing; signed device/tab lease heartbeat is fresh | Physical speaker output or human hearing |
| `CONNECTING` | Recipient accepted; encrypted WebRTC negotiation is underway | Media is already flowing |
| `CONNECTED` | Media connection reached the application connected state | Quality is acceptable for the whole call |

A background Web Push event never creates `RINGING · PWA`.

### Foreground ring proof

1. The recipient explicitly enables and tests the in-page ringtone. This records a local preference and satisfies browser autoplay policy through a user gesture.
2. When a visible invitation arrives, NESS Voice resumes the AudioContext and starts the looping ring graph.
3. The page waits for progress through the Web Audio output pipeline. Where available, it samples `AudioContext.getOutputTimestamp()` and requires the output timestamp to advance. Browsers without that API use the weaker `AudioContext.currentTime` probe.
4. The page sends a signed `start` request containing a bounded renderer-probe label. The label is telemetry from the client, not cryptographic attestation of hardware output.
5. A 2.2-second heartbeat renews a server lease. Requests are serialized per tab; overlapping heartbeat requests are suppressed. Transient network errors use bounded exponential retry. A stale server lease can be reopened by the same bound device/tab, but a competing live tab cannot take ownership.
6. The server exposes `RINGING · PWA` only while a fresh lease exists. The lease expires after missed heartbeats; stop, hidden page, suspended AudioContext, call acceptance, cancellation and end withdraw it.

The output timestamp is stronger evidence that the browser's output timeline advanced than `currentTime` alone. It is still not a microphone measurement of the speaker, an Android audio-focus acknowledgement, or proof a person heard the tone.

### Background notification request

The Service Worker posts an incoming-call notification using `silent: false`, a vibration pattern, a stable event tag, and a short expiry. The server requests high Web Push urgency. These are requests to the browser/OS, not a receipt that sound or vibration occurred. A successful `showNotification()` promise means the notification request was accepted by the service-worker notification API; it does not report speaker output.

## Native Android companion — required architecture

### Scope of the first native release

Implement a small Android alert companion, not a second voice identity system and not a second WebRTC stack. Its responsibilities are:

- Receive native FCM messages while the PWA is backgrounded or closed (subject to Android force-stop and platform policy).
- Display an immediate generic incoming-call notification.
- Start and manage the native ringtone lifecycle while the invitation is still valid.
- Stop promptly on answer, reject, caller cancellation, expiry or session revocation.
- Open/focus the existing NESS Voice PWA at `/voip` on user action. The PWA remains authoritative for identity display, invitation verification, acceptance and WebRTC media in the first phase.

### Native device identity binding

Do not export or duplicate the NESS Voice browser private key into Android storage.

1. Android creates a per-install P-256 signing key in Android Keystore. Prefer hardware-backed storage when the device provides it; report the actual security level rather than assuming it.
2. The user initiates a pairing ceremony inside the authenticated PWA.
3. The browser identity signs a one-time challenge that binds the wallet identity, native public key, app installation ID, requested capabilities and short expiry.
4. The server verifies the browser signature and records the native public key/capability binding.
5. Later native receipts use the non-exportable Keystore key to sign server challenges. Device ID or FCM token alone is never accepted as identity proof.
6. Revoke the native binding independently when the installation is removed, lost or reset. FCM token rotation updates the transport token but never changes identity ownership.

### Native FCM delivery

- Maintain a separate native FCM registration table; do not overload the Web Push subscription table.
- Use high-priority, user-visible incoming-call messages only. FCM high priority is intended for time-sensitive user-visible alerts and can be deprioritized when an app repeatedly fails to produce visible notifications.
- Keep the payload small and privacy-minimal: opaque event identifier, expiry, protocol version and a server-verifiable token or nonce. No caller display name, wallet balance, call media, private identity key or reusable authorization secret.
- `FirebaseMessagingService.onMessageReceived()` must render the generic alert immediately. Do not block notification presentation on a network round trip. Validate authoritative call state before the PWA accepts the call; a stale native alert is stopped when server state is checked.
- Native FCM delivery is not the same channel as the current VAPID/Web Push delivery. It requires a Firebase project, Android application ID, signing configuration, registration credentials and operator-side token lifecycle.

### Android alert channel and ringtone lifecycle

- Create a dedicated high-importance incoming-call notification channel before first use.
- Configure a stable ringtone URI with `NotificationChannel.setSound(uri, AudioAttributes)` and `USAGE_NOTIFICATION_RINGTONE`.
- Add vibration only when the user enables it and system settings permit it.
- Channels persist. After channel creation Android lets the user control its sound/importance; application updates cannot silently rewrite those user choices. If the product changes channel behavior, use a deliberate migration/new channel ID with an explicit user explanation, never delete/recreate channels to bypass settings.
- For repeat-until-dismissed ringtone behavior, use a managed native ringtone player (`Ringtone.setLooping(true)` is available from API 28) with a narrowly scoped lifecycle. If a foreground service is required for sustained playback, implement it according to the target SDK's foreground-service rules and display its required ongoing notification.
- Stop the player and cancel/update the notification on accept, reject, remote cancel, expiry, timeout, device logout and revocation. Every stop path must be idempotent.
- Full-screen incoming-call UI is intrusive and should only be used for a genuine, user-enabled time-sensitive calling experience where Android grants the required permission and the app meets platform/store policy. Normal heads-up notification is the safe baseline.

### Native alert state reported to caller

Do not reuse `RINGING · PWA` as proof of native playback.

Suggested future status layers:

- `NATIVE_ALERT_POSTED`: Android app posted the incoming-call notification.
- `NATIVE_RINGTONE_ACTIVE`: native player reports `isPlaying()` and a fresh device-signed heartbeat is received.
- `NATIVE_ALERT_SUPPRESSED`: the native app can positively identify a blocker (for example, notifications disabled, channel importance NONE, ringer mode silent or ring stream volume zero).
- `NATIVE_ALERT_UNKNOWN`: no reliable signal is available.

`NATIVE_RINGTONE_ACTIVE` still means that Android's ringtone player reports active playback. It does not prove acoustic sound at the speaker or human hearing. The UI must say this plainly.

### Native lifecycle protocol

1. FCM high-priority event arrives.
2. Native service validates payload shape and expiry, then immediately posts generic notification.
3. Native player starts according to user-configured ringtone and vibration preferences.
4. Native Keystore key signs a receipt containing event ID, device nonce, event type, monotonic sequence and timestamp.
5. Server validates signature, registration, call membership, call state, nonce/sequence and expiry before accepting `NATIVE_ALERT_POSTED` / `NATIVE_RINGTONE_ACTIVE`.
6. Native service receives stop instructions where reachable; local stop is mandatory on all native UI actions and local expiry. Server call state remains authoritative.
7. User action opens PWA `/voip`; the PWA independently fetches the call and requires its normal identity-authenticated acceptance.

Native receipts must be replay-protected, short-lived, monotonic per alert, idempotent, and append-only in the audit log. They cannot authorize call acceptance or payment.

## Security and reliability gates before native release

- Android source project, Gradle wrapper, pinned dependencies and reproducible build.
- Firebase project, application ID, signing key and documented FCM credential rotation.
- Keystore pairing/revocation tests; no private identity key exported to native.
- Signed native receipt endpoint with nonce, sequence, expiry, device ownership and call-state checks.
- Notification channel setup and channel-settings inspection UX.
- Permission path (including notification runtime permission on Android versions that require it), DND/silent/volume disclosure and opt-out.
- Doze tests, force-stop tests, reboot tests, FCM token rotation, process death and vendor battery restrictions.
- Call answer/reject/cancel/timeout races; duplicate push; delayed push; stale event; replay; multi-device competition.
- Android 10/API 29 baseline and current supported Android targets.
- Full-screen intent only when policy/permission permits it; normal notification fallback otherwise.
- Physical tests with ringer volume zero, silent/vibrate, DND, Bluetooth routing, wired headset and speaker routing.
- No claim of guaranteed delivery or audible human reception.

## Explicit non-goals

- Do not bypass DND or silent mode.
- Do not change user-selected notification channel settings after creation.
- Do not use persistent foreground services for unrelated background work.
- Do not put caller identity or sensitive call data in push payloads.
- Do not accept calls from a notification action without the PWA's normal authenticated flow.
- Do not describe browser output timestamps, `Ringtone.isPlaying()`, or notification posting as proof that a human heard audio.

## Current repository status

The current repository contains the PWA, Web Push/VAPID dispatch, Service Worker, Web Audio foreground ringtone and signed browser audio leases. It does **not** contain an Android Gradle application, Firebase Android configuration, FCM native token registration, native ringtone service, Android Keystore pairing or native receipt endpoint. No native background ringing capability is claimed as implemented.
