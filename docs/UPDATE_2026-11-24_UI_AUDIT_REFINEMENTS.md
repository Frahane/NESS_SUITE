# NESS SUITE — UI Audit Refinements

**Date:** 2026-11-24  
**Baseline:** `NESS_SUITE_UIUX_CallManager_2026-11-24.zip`

## Changes

- Removed the internal P-256 / post-quantum caveat paragraph from the rendered NESS Voice page at the operator's request. This is a presentation change only: Voice identity signatures remain classical P-256 ECDSA and the standard browser WebRTC media stack remains in use. This build is **not post-quantum** and must not be marketed as quantum-resistant. Technical security documentation continues to state this limitation.
- Removed the second Home glyph from the Home page title, leaving one Home SVG mark. Anchored the Light/Dark action at the upper-right edge of the Home viewport and reserved header space so the action does not collide with the title/actions on narrow screens.
- Fixed the drawer appearance control. Drawer clicks intentionally stop bubbling, so the shared document-delegated theme handler could not see the click; the drawer control now calls the shared `NessTheme.toggle()` API directly. Theme persistence and cross-tab synchronization remain centralized in `theme.js`.
- Normalized sidebar service SVGs into centered 36px square icon tiles.
- Added persistent styling for Device settings and Install NESS SUITE controls to the shared navigation stylesheet, instead of relying solely on styles injected when the settings panel opens.
- Corrected the notification action state machine: when event alerts are off, show Enable; when active, show Disable; show Update only when the selected service set differs from the registered set. Busy states disable controls. Disabling NESS SUITE business-event notifications removes the server-side business-event association without destroying the browser Push subscription that may still serve NESS Voice call alerts.
- Clarified live-call controls. The microphone mute, remote-audio mute and playback-volume controls remain hidden while an invitation is ringing or an outgoing call is waiting for acceptance. They become available after the peer accepts and local media preparation succeeds. A browser page cannot reliably force Android's physical audio route to loudspeaker through standard Web APIs; the provided controls mute/unmute remote playback and set the remote audio element's volume. The Android/browser system volume and route controls remain authoritative.
- Removed the inaccurate `Speaker` label from the remote-audio mute button; it now says `Mute audio` / `Unmute audio`. The volume slider is separately labelled `Playback volume`.
- Fixed duplicate `wh-access-label` IDs in the DPO and offline Wormhole templates. The access state is now rendered into two uniquely identified UI locations, avoiding nondeterministic `getElementById`/`querySelector` behavior.
- Updated cache-busting versions for the changed Voice and Wormhole JavaScript assets.
- Added a regression test ensuring IDs are unique across all HTML templates.

## Security and product boundaries

No post-quantum cryptography was added. A PQ migration must not be improvised by swapping a signature algorithm in the browser. It requires a reviewed identity/key-agreement design, protocol versioning, hybrid or replacement key establishment, authenticated downgrade handling, media-key integration, interoperability and performance testing on target browsers/devices, and a migration plan for already-issued identities.

The call volume slider controls `HTMLAudioElement.volume`. It is not a hardware speakerphone selector. No claim of Android speaker-route switching is made.

## Validation

- Python compilation: passed.
- JavaScript syntax checks (`suite-nav.js`, `ness-suite-runtime.js`, `voip.js`, `wormhole-pay.js`): passed.
- Pytest selection excluding `tests/test_burn_download_quota.py`: **123 passed, 60 subtests passed**.
- Template ID uniqueness audit: passed across all HTML templates.
- ZIP integrity: checked after packaging.

`tests/test_burn_download_quota.py` was not executed because this environment does not have `Werkzeug` installed and package installation was unavailable. No real Android 10 device test, real Push delivery test, or two-device WebRTC call test was performed in this environment. Static checks are not a substitute for those acceptance tests.
