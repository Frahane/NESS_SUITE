# NESS Voice — Audible alert hardening report

Date: 2026-11-25  
Base: `NESS_SUITE_Voice_Call_Presentation_Animation_2026-11-25`  
Scope: foreground Web Audio proof/lease reliability, honest caller status, Web Push alert request and native Android boundary.

## Delivered in this build

### 1. Stronger foreground audio-output probe

The PWA no longer uses only `AudioContext.currentTime` where the browser exposes a more direct output timeline. The shipped `confirmCallAudioRenderer()` helper:

- Requires the AudioContext to be `running` and the page to remain visible.
- Requires the audio context clock to progress after the looping source starts.
- Uses two advancing `AudioContext.getOutputTimestamp()` performance timestamps where available.
- Falls back to the weaker context clock only when the API is unavailable.
- Refuses to send an audio lease if the probe does not progress before its bounded timeout.

The result is named `output_timestamp` or `audio_context_clock`. It is stored in the append-only call event details for diagnostics. It is deliberately not named `speaker_confirmed`, `audible` or `heard` because the browser cannot attest those facts.

The helper was executed in system Chromium using a real AudioContext and a low-amplitude audio graph. In that run, the output timestamp advanced and the helper returned `output_timestamp`. This verifies the browser API path only, not an Android handset's speaker.

### 2. Serialized, recoverable server audio lease

- One `signalInFlight` guard prevents overlapping interval heartbeats.
- Start and heartbeat requests remain serialized through the per-page request chain.
- Transient network/server failures use bounded exponential retry (1–15 seconds).
- If the server reports that a lease expired, the same authenticated device/tab may reopen it with an idempotent `start`.
- Other authentication, ownership and terminal call-state rejections stop the local ring and withdraw the UI's ability to claim a live lease.
- The server remains the source of truth. A missed heartbeat causes the short lease to expire; the caller cannot infer ringing from local state alone.

### 3. Honest UI semantics

The caller-facing label is now `RINGING · PWA`. The callee-side status copy and settings copy explain that a fresh server lease means the foreground browser output pipeline is active, not that Android's speaker is acoustically verified.

If the local ringtone plays but the server has not accepted the lease, the callee settings explicitly say that the caller remains at `ALERTED/CALLING`, not `RINGING · PWA`. This avoids a false-success message during network outages.

### 4. Request telemetry validation

The signed `alert-audio` route accepts only the bounded renderer probe values:

- `output_timestamp`
- `audio_context_clock`
- `unspecified` (compatibility for older clients)

Unrecognized claims such as `speaker_confirmed` are rejected. The server records the accepted probe type as client-reported telemetry in the append-only call event. It does not interpret it as acoustic proof.

### 5. Web Push background request retained

The Service Worker continues to request the browser/OS default notification sound and vibration. The server sends high Web Push urgency with a short TTL. This is a best-effort request; no PWA code can receive a hardware sound-playback acknowledgement from Android.

## Test results

Executed:

`PYTHONPATH=. pytest -q -rs --disable-warnings --ignore=tests/test_burn_download_quota.py`

Result: **236 passed, 2 skipped, 65 subtests passed**.

Skipped browser tests:

- `tests/test_voice_identity_storage_browser.py`: system-managed Chromium blocks its local HTTP test page.
- `tests/test_voip_webrtc_browser_smoke.py`: same managed Chromium restriction.

A new browser test uses an in-memory page instead of a local HTTP origin and executes the exact shipped output-probe helper. It passed in system Chromium.

Additional checks:

- `python -m py_compile voip.py tests/test_voip_audio_output_probe_browser.py`
- `node --check static/js/voip.js`
- `node --check static/service-worker.js`
- ZIP integrity and package secret scan (see delivery verification).

`tests/test_burn_download_quota.py` was excluded because Werkzeug is not installed in this build environment. Therefore these results are not the full repository test suite.

## Not implemented / cannot be claimed

This repository has no Android Gradle app, Firebase Android configuration, native FCM registration, Android Keystore pairing, native ringtone player/service or signed native alert receipt endpoint.

Consequently this release does **not** provide a guaranteed looping Android ringtone while the PWA is backgrounded, screen-locked, suspended or force-stopped. The PWA can request an ordinary notification sound/vibration, but Android/browser settings decide whether it sounds. A native companion is required for a proper Android call-alert channel and managed ringtone lifecycle.

Even the native app can report only platform-level evidence (notification posted, player active, settings allow alerts), not that a human heard acoustic output. DND, mute, volume, routing, battery and force-stop remain authoritative.

The native implementation contract is documented in `NESS_VOICE_AUDIBLE_ALERTS_ANDROID_2026-11-25.md`. It must be implemented and tested as a separate Android deliverable with a real package ID, Firebase project, signing and device-pairing ceremony. No credentials or private identity keys belong in this source archive.

## Release judgment

- PWA foreground ringtone / server lease: hardened and tested at code/browser level.
- PWA background notification request: implemented as best effort, not a sound guarantee.
- Native Android call ringing: **not implemented; release gate remains open**.
- Physical Android 10 validation: not performed in this environment.
