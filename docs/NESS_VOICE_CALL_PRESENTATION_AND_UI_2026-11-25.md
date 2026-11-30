# NESS Voice — Call presentation, ringing acknowledgement and visual hardening

Date: 2026-11-25  
Base: `NESS_SUITE_Voice_Identity_Recovery_Hardening_2026-11-25.zip`

## 1. Defects addressed

The outgoing-call modal showed an uneven dark-to-light wash across the card. The cause in the current stylesheet was the combination of a translucent diagonal gradient on `.call-dialog-card` and the inherited `backdrop-filter` declared by the generic `.panel` rule. This left portions of the card dependent on the blurred content behind the modal and visibly reduced text contrast.

The call surface now uses the theme's opaque `--panel` token and explicitly disables backdrop filtering on the card. The surrounding modal backdrop may remain blurred/dimmed; the call card itself no longer samples the page behind it. Both light and dark tokens are preserved.

## 2. Lifecycle-driven animation

The focused call surface now has explicit `data-call-phase` states:

- `calling`: the caller has created an invitation; the recipient app has not yet acknowledged presentation.
- `ringing`: the recipient's authenticated foreground NESS Voice UI has acknowledged that the invitation dialog was displayed.
- `incoming-ringing`: the callee's invitation dialog is displayed.
- `connecting`: the recipient accepted and encrypted media setup is underway.
- `connected`: WebRTC media connection is established.
- `reconnecting`: the peer connection was interrupted and bounded recovery is running.

The avatar uses restrained expanding rings while calling/ringing, a low-amplitude glow while connecting/reconnecting, and a slow breathing halo while connected. The status beacon pulses during ringing. These effects describe call lifecycle state; they are not presented as measured audio amplitude or proof of audible output.

All new animations honor `prefers-reduced-motion`. Existing page-level motion reduction remains active.

## 3. Authoritative ringing acknowledgement

A server-created call was previously stored as `state='ringing'` immediately, even though that only meant the invitation was created. It did not prove that the callee's app had received or displayed it. The caller therefore stayed at a generic `CONNECTING` status and could not distinguish “request created” from “the recipient is being alerted.”

A new signed endpoint was added:

`POST /api/voip/calls/<call_id>/alert-presented`

Contract:

1. `_auth()` must authenticate the callee's P-256 identity signature.
2. The request must include valid device and tab tokens.
3. Only the `callee_id` may acknowledge; other identities receive the same non-disclosing 404 used for an unavailable call.
4. The call must still be in the unexpired `ringing` state.
5. `BEGIN IMMEDIATE` plus a conditional `callee_alerted_at IS NULL` update makes the acknowledgement idempotent under concurrent tabs/devices.
6. A single `recipient_alert_presented` call event is written to the audit table.
7. The timestamp is persisted in the new nullable `voip_calls.callee_alerted_at` column.
8. Existing databases are forward-migrated by `_schema()`; no existing call rows are rebuilt or discarded.

The authenticated caller's `/status` response now exposes `recipient_alerted`. For the callee it always returns `false`, so the new signal is only disclosed to the caller.

The frontend sends the acknowledgement only after the incoming dialog is visibly presented in a foreground, leader tab. If the signed POST fails transiently, the next inbox poll retries while the same live dialog remains visible. It does not infer success from local state.

### Meaning and limits

`ALERTED` means that the recipient's foreground NESS Voice page displayed the incoming invitation and the server recorded that acknowledgement. `RINGING · PWA` means the foreground Web Audio output pipeline progressed and the server holds a fresh signed audio lease. It does **not** prove that the OS speaker emitted audible sound or that the recipient heard it. Web Push remains a best-effort wake-up/notification path; push delivery alone sets neither state. If the recipient page is backgrounded, suspended or closed, the caller remains at `CALLING` or `ALERTED` until a valid foreground audio lease exists.

## 4. Files changed

- `voip.py`: schema migration, signed alert-presentation route, caller-only status field.
- `static/js/voip.js`: foreground presentation acknowledgement, retry/deduplication, caller-side phase transition, phase updates for connect/reconnect.
- `static/css/voip.css`: opaque call surface, call-phase animations, higher-contrast direction/status colors, reduced-motion handling.
- `templates/voip.html`: polite live regions and asset cache-busting (`voip.css?v=20`, `voip.js?v=26`).
- `tests/test_voip_routes.py`: authentication, wrong-side rejection, idempotence, call expiry, status disclosure and schema-migration tests.
- `tests/test_voip_visual_contracts.py`: visual/accessibility state contracts.
- `tests/browser/voip-call-ui-smoke.html` and `tests/test_voip_call_ui_browser_smoke.py`: Chromium regression fixture using the shipped CSS.
- `docs/NESS_VOICE.md`: lifecycle semantics and platform limitations.

## 5. Validation results

Executed from the consolidated project tree:

`PYTHONPATH=. pytest -q --disable-warnings --ignore=tests/test_burn_download_quota.py`

Result: **230 passed, 2 skipped, 65 subtests passed**.

The new Chromium call-surface test passed in both themes, for incoming and outgoing direction, at widths 320, 393 and 414 CSS px. It asserted:

- Opaque expected theme background.
- No gradient background image on the card.
- No inherited card backdrop filter.
- Expected ringing and status-pulse animations.
- No horizontal document overflow.
- At least 4.5:1 contrast for status and explanatory text.
- Reduced-motion animation duration is clamped to 0.01 ms.

The new route tests cover authenticated callee acknowledgement, wrong-side rejection, missing device/tab context, idempotent duplicate acknowledgement, caller-only disclosure, acceptance race behavior and expiration. A migration test removes the new column from an existing schema and confirms `_schema()` adds it back.

Additional checks passed: `compileall`, `node --check static/js/voip.js`, `node --check static/js/voice-identity-storage.js`, and shell syntax checks.

## 6. Explicit limitations

- `tests/test_burn_download_quota.py` could not be collected because `werkzeug` is not installed in this isolated build environment. It was explicitly excluded from the passing count.
- The WebRTC two-peer browser test and the browser identity-storage test were skipped because the managed Chromium policy blocks their local HTTP test pages (`ERR_BLOCKED_BY_ADMINISTRATOR`).
- The call-surface visual regression test itself was executed via `page.set_content()` and passed; it does not exercise a physical Android compositor.
- No two-phone NESS Voice call was performed. Android 10, real network variation, background wake behavior and actual audible alert output remain physical-device acceptance tests.
- The call presentation acknowledgement is not a ringtone confirmation and does not change billing. Billing continues to begin only after both endpoints establish and report connected media.
- NESS Voice paid-minute sales remain hard-locked by `_voip_purchase_binding_ready() == False`.

## 7. Release posture

This is a call-UI and signaling-state refinement. It does not authorize NCH sales, claim post-quantum security, guarantee background reachability or claim that a recipient heard an audible ringtone. The next device acceptance test should verify that a foreground call dialog and live Web Audio lease on device B cause device A to transition from `CALLING` / `ALERTED` to `RINGING · PWA`, then to `CONNECTING` only after acceptance, and finally to `CONNECTED` after media establishment. A separate native Android companion is required before claiming native background ringing; see `NESS_VOICE_AUDIBLE_ALERTS_ANDROID_2026-11-25.md`.
