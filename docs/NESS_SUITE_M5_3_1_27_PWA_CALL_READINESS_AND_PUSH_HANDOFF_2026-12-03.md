> Historical release note. The optional Screen Wake Lock feature described below was removed in M5.3.1.29 at the product owner's direction. It is not part of the current NESS Voice UI or runtime.

# NESS SUITE M5.3.1.27 — PWA call readiness, background handoff and Push receipts

**Baseline:** M5.3.1.26  
**Scope:** PWA-only call readiness improvements; no mandatory native build, FCM or APNs configuration added.

## 1. Findings from M5.3.1.26

The root Service Worker already attempted `showNotification()` for every valid `incoming_call` Push regardless of whether a same-origin Voice window was open. There was no foreground-client suppression branch in the Push handler.

The page lifecycle did have a consequential gap: when the document became hidden, `setupCallAudioControls()` stopped the in-page Web Audio ringtone and withdrew its short server audio lease; the bootstrap lifecycle also stopped foreground polling and released tab leadership. This is correct for a suspended audio renderer, but a call already discovered by foreground polling had no explicit, durable foreground-to-system-notification handoff at that transition. Push remained the fallback for calls arriving after the page was hidden, but the actual Service Worker receipt and `showNotification()` outcome were not observable by the server.

This release closes the known-call transition gap and instruments the remaining background Push path. It does not claim that a Service Worker receipt proves a user saw or heard a notification.

## 2. Foreground-to-background call handoff

`/api/voip/incoming` now includes the matching opaque `push_event_id` and expiry for the authenticated recipient's pending invitation. When an already-open Voice page becomes hidden with a known pending invitation, it sends `NESS_VOICE_HANDOFF_ALERT` to its active Service Worker. The same handoff is issued on `pagehide` and Chromium's `freeze` lifecycle event as a redundant, idempotent safeguard.

A second gap was closed for foreground polling: if the incoming-call UI is displayed but the in-page Web Audio ringtone cannot start (disabled preference, locked/suspended AudioContext, missing audio capability or runtime rejection), NESS Voice now requests the same system notification fallback immediately. If an already-playing AudioContext is later suspended, the page also requests that fallback. This is the important distinction for the reported case where the page is open but its audio renderer is not actually available.

The Service Worker uses the same validation and deduplication path for both a server Push and a page handoff:

- event ID format and bounded expiry are checked;
- an existing notification for the same event/sequence prevents duplicate presentation;
- a newer reminder cannot be replaced by an older delayed message;
- notification copy and destination remain locally defined;
- the notification contains no caller identity or call authority;
- tapping it still requires fetching and authorizing the current call through the signed Voice API.

Calls that arrive only after the page is already hidden continue to use the server Web Push path. A page handoff is an additional transition safeguard, not a replacement for Push.

## 3. Push receipt diagnostics

A minimal `voip_push_client_receipts` table records, per random Push event ID and alert sequence:

- `push_received`;
- `notification_posted`;
- `notification_failed`;
- `duplicate_suppressed`;
- corresponding page-handoff receipt/post/failure events.

The unauthenticated receipt endpoint accepts only the unguessable, random event ID already embedded in the Push payload, an alert sequence from 0 to 4, a fixed source enum and fixed stage enum. It is rate-limited and can only append bounded diagnostics. It cannot authorize, accept, reject, cancel or mutate a call. Older rows cascade with the corresponding outbox event.

`notification_posted` means the browser's `showNotification()` promise resolved. It does **not** prove that the operating system visibly displayed the card, played a sound, vibrated, woke the screen, or that a human noticed it. The operator diagnostic script reports only aggregate stage counts for the previous 24 hours and never exposes event IDs, Push endpoints, subscription secrets or identities.

This is specifically intended to distinguish:

1. server provider accepted the Web Push;
2. the Service Worker actually received the Push event;
3. the browser successfully posted a system notification;
4. the page-to-worker handoff path was used.

If a locked-device test has a provider attempt but no `push_received`, investigate browser push transport/OS delivery. If it has `push_received` but no `notification_posted`, investigate Service Worker runtime or notification API errors. If `notification_posted` exists but no sound is heard, investigate the Android notification channel, site notification category, volume, DND, lock-screen privacy and OEM policy; Web Push cannot inspect the acoustic result.

## 4. User-controlled screen-on readiness

NESS Voice now offers an explicit **Keep NESS Voice ready while the screen is on** setting backed by `navigator.wakeLock.request("screen")`.

- Disabled by default.
- Preference is stored in the current browser profile.
- On the next page launch, NESS Voice attempts to reacquire the screen lock while visible.
- The screen lock is released when the document becomes hidden or when Android/browser revokes it.
- A visible state indicator explains whether it is active or unavailable.
- The page does not create a silent audio loop, hidden media session or covert background task.

The Screen Wake Lock API prevents the display from dimming/locking while the document remains active and visible. It is not a CPU/partial wake lock. It cannot keep a screen-off device out of Doze, keep a Service Worker continuously running, or auto-launch a PWA after reboot. The saved preference can be re-applied only after the user opens NESS Voice again.

This feature is a best-effort foreground option for users who explicitly accept an always-on display and increased battery consumption. It is not represented as the background-call guarantee.

## 5. Silent-audio keepalive decision

No silent-audio keepalive has been added. A looping silent audio element or zero-gain Web Audio graph is not a supported browser contract for acquiring a reliable system wake lock, keeping Chrome's page JavaScript alive, preserving Web Push execution, or auto-starting after boot. On Android, background-audio policy evolves and audio APIs may be denied when the app lacks the appropriate visible activity or foreground media service. A PWA cannot create that native service.

A covert or inaudible audio loop would also create battery, audio-focus and user-trust problems while producing no verified guarantee. The product exposes only the official, visible Screen Wake Lock capability.

## 6. Deployment and compatibility

No new environment variables or secrets are introduced. Existing VAPID credentials, subscriptions and `NESS_VOIP_PUSH_STORAGE_KEY` remain unchanged. The database change is additive and runs through the normal Voice schema initialization, so the same release path supports Termux and VPS with their existing SQLite database.

Deploy the Python module, Service Worker, Voice JavaScript, template, styles, runtime registration URL and diagnostics script together. The shared Service Worker URL version is bumped to `20261203-call-handoff-ready-mode`; the Voice script and shared-runtime cache versions are also bumped so stale clients request the new lifecycle logic.

## 7. Qualification boundaries

Automated tests cover:

- Service Worker Push while a same-origin Voice page is already open;
- page handoff notification posting;
- system-notification fallback when the in-page ringtone fails to start or is suspended;
- redundant pagehide/freeze handoff paths;
- deduplication when the original server Push arrives after a page handoff;
- fresh reminder sequence and stale/duplicate sequence handling;
- receipt endpoint validation, event scoping and non-authoritative behavior;
- incoming inbox returns the opaque Push event ID only to its authenticated callee;
- Screen Wake Lock setting is explicit, user-controlled and not implemented with silent audio.

Physical verification remains mandatory on the target Android device:

1. page visible, screen awake, call arrives;
2. call is already shown in Voice, then the user locks the screen;
3. page is hidden first, then a second identity calls;
4. repeat with Chrome page open, PWA standalone, and Chrome fully closed;
5. compare `push_received`, `notification_posted` and `page_handoff` aggregates;
6. record actual sound, vibration and lock-screen behavior separately.

The release does not claim that pure PWA can play the custom NESS ringtone while suspended in Doze, force the system to wake the display, bypass DND/mute, or auto-start after reboot. Native Android/iOS alert bridges remain the only route to OS-managed call UI and persistent native alert behavior.
