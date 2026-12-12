# NESS SUITE M5.3.1.46 — Conference Lifecycle & Moderation for Termux/VPS

Date: 2026-12-08
Baseline: M5.3.1.45 — TURN Signaling Hardening

## Executive summary

M5.3.1.46 completes and hardens the NESS Voice conference **control plane** for the same application codebase on Termux and single-host VPS deployments. It does not create a separate Android implementation. The SQLite database remains authoritative for rooms, membership, invitations, bans, reports and append-only moderation audit.

## Delivered capabilities

- Persistent conference lifecycle: lobby, waiting/admission, active membership, cancellation, end, expiry and read-only archive access for the owner.
- Roles: owner, moderator, speaker and listener with enforced privilege boundaries.
- Invitations: one-use by default, bounded multi-use, expiry, revocation, hashed-at-rest token storage and idempotent creation recovery after a lost HTTP response.
- Moderation: admit/deny, grant/revoke speaker floor, mute/unmute, mute all, lock/unlock, kick, temporary/permanent ban, owner-only unban, moderator appointment/demotion and owner transfer.
- Safety/reporting: participant reports, moderator review and actioned reports only after an actual kick/ban.
- Session recovery: same identity/device can recover a stale mobile session; resumed/rebound membership is forced muted and hand-raised state is cleared. Voluntary leave, kick and ban do not qualify for lease recovery.
- Lifecycle cleanup: expired room, invitation, member lease and temporary ban reconciliation with audit records. Closed room and audit history are retained; no destructive purge is enabled.
- Append-only audit with newest-first cursor pagination and owner-side read-only access to archived conferences.
- Idempotent retries for room/invitation creation and state transitions after lost HTTP responses, verified against the current state and the append-only audit. Conflicting parameters are rejected.
- Same-source migration repair: old `voip_conference_invites` schemas missing `request_id` receive the column once; repeated migrations are safe and existing rows are preserved.
- Termux/VPS operator CLI: `doctor`, `status`, `migrate`, `cleanup`, and private no-overwrite `export-audit` with SHA-256.
- Responsive conference moderation UI and mobile lifecycle polling/heartbeat.

## Critical media boundary

**Group audio is not enabled in this release.** The conference control plane and moderation state are implemented, but the group-media start endpoint intentionally returns HTTP 503 `GROUP_MEDIA_NOT_READY`. Coturn is a TURN packet relay, not an SFU. It forwards encrypted DTLS-SRTP and cannot authoritatively enforce per-participant mute, kick or floor control. A server-enforcing SFU adapter, per-participant media leases, wallet settlement, crash-recovery semantics and live mobile/network qualification must be implemented before group audio is enabled. This release does not pretend that a moderation database flag can mute encrypted media.

## Portability and operational constraints

- Same Python/Flask/SQLite implementation on Termux and VPS.
- Termux: keep the active SQLite WAL database in Termux private `$HOME` where possible; use Android shared storage for exports/backups, not the live database when the private filesystem is available.
- VPS: one host and one authoritative SQLite file; all WSGI workers use the same DB path and environment. SQLite on NFS or active/active multi-host is unsupported.
- Use the existing NESS SUITE launcher/service. Do not start an additional Flask development server or duplicate cleanup process.
- No live deployment on the user's Termux device or VPS was performed as part of this build.

## Qualification

- Python: **775 passed, 12 skipped, 9 warnings, 81 subtests passed** using `python -m pytest -q --ignore=tests/test_burn_download_quota.py --disable-warnings`.
- Node: **48/48 passed** using `node --test tests/*.js tests/*.mjs`.
- Python compilation: passed for `voip.py`, `voip_conferences.py`, `scripts/ness_voice_ops.py`.
- JavaScript syntax: passed for `static/js/voip.js` and `static/js/voip-conferences.js`.
- Focused conference moderation tests: **38 passed**.

The module `tests/test_burn_download_quota.py` was explicitly excluded because `werkzeug.test` is not installed in the build environment. Its tests are not counted as passed. No live Termux, VPS, Coturn, SFU or external-network qualification is claimed.

## Deployment commands

From the existing application directory, under the same Unix user and environment used by NESS SUITE:

```sh
python scripts/ness_voice_ops.py doctor
python scripts/ness_voice_ops.py migrate
python scripts/ness_voice_ops.py doctor
```

Then restart the existing NESS SUITE process/service using its current launcher. Do not wipe or replace `tempmail.db`. Make a verified backup before migration. See `docs/NESS_VOICE_CONFERENCES_TERMUX_VPS.md` for Termux and VPS operating procedures.

## Safety properties retained

- New members enter waiting and muted.
- Only owner may appoint moderators, transfer ownership, unban and terminate the room.
- Moderator cannot moderate owner or another moderator.
- Audit update/delete is rejected by SQLite triggers.
- Invitation token raw values are not stored in the database.
- Retry success requires current state plus the exact prior audit event; mismatched action parameters are rejected.
- Group media remains fail-closed until an SFU is qualified.
