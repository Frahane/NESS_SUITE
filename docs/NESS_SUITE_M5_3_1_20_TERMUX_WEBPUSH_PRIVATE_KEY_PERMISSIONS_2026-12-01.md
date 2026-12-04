# NESS SUITE — M5.3.1.20
## Termux Web Push Private-Key Permission Qualification

**Date:** 2026-12-01  
**Baseline:** M5.3.1.19  
**Scope:** Termux / Android Web Push provisioning; VPS POSIX permission policy unchanged.

## Problem

On the user's Termux installation, `python scripts/setup_webpush.py --interactive` generated/wrote the Web Push configuration but ended with:

```text
private_key_permissions_invalid
```

The setup-time readiness call passed only the five managed Web Push values to `webpush_runtime_status()`. That discarded Android process context (`ANDROID_ROOT`, `ANDROID_DATA`, `TERMUX_VERSION`, `PREFIX`, and `HOME`). The runtime could therefore not distinguish a key in Termux's app-private home from a key on shared/emulated storage. Android/FUSE filesystems can also report synthetic POSIX mode bits that do not faithfully represent the app UID sandbox.

## Correction

### 1. Preserve platform identity during setup validation

`scripts/setup_webpush.py` now builds the runtime validation environment by merging the current process environment with the exact values written to `.env`. This preserves Android/Termux identity markers while ensuring the `.env` values override stale process values for the readiness check.

### 2. Explicit Android sandbox policy

`webpush_runtime.py` retains strict POSIX owner-only permissions on ordinary Linux/VPS deployments:

- VAPID PEM must be a regular non-symlink file.
- Hard-linked key files are rejected.
- Group/other permissions must be absent (`0600` or stricter).

On Termux only, the key is required to live in the application's private home regardless of the mode bits reported for the file. A synthetic file mode can be accepted when all of these conditions hold:

- Android/Termux environment markers are present.
- The key resolves beneath the canonical `$HOME` (`.../files/home`).
- The package root is `/data/data/<package>` or `/data/user/0/<package>`.
- The package root and the VAPID PEM itself are owned by the current process UID.
- The package root itself has no group/other permission bits.
- The key file itself is owned by the current app UID.
- The key is a regular, non-symlink, single-link file.

This policy relies on the Android application UID boundary, not on shared-storage permissions. A key under `/sdcard`, `/storage/emulated/0`, or any path outside Termux's app-private home is always rejected, even if `stat()` reports `0600`.

### 3. Idempotent repair

When a complete configuration already exists, the setup utility now attempts to tighten the configured secret directory to `0700` and the VAPID PEM to `0600` before runtime qualification. It does not rotate or overwrite an existing VAPID key.

The setup utility reports which policy was verified:

- `POSIX owner-only permissions verified`, or
- `Android Termux app-private sandbox verified`.

The operator runtime checker reports the same classification without printing key contents.

## Operator recovery

The previous run may already have written `.env` and generated the private PEM. The updated utility is idempotent and reuses that material. After replacing the project with M5.3.1.20, run:

```bash
python scripts/setup_webpush.py --interactive
python scripts/check_webpush_runtime.py
```

No dependency reinstall is required for this permission fix. Do not delete the PEM, storage key, or rotate VAPID during this recovery.

Expected successful output includes:

```text
Web Push operator configuration: READY
Private-key isolation: Android Termux app-private sandbox verified.
```

The POSIX message is expected instead if the filesystem reports ordinary restrictive mode bits.

## VPS behavior

VPS behavior is deliberately unchanged. Linux services must keep the VAPID private key in the service-owned data directory with owner-only mode (`0600`), and the parent secret directory must remain protected. The Android sandbox exception is never active on a non-Android runtime.

## Validation

- Python: **540 passed, 9 skipped, 79 subtests passed**.
- `tests/test_burn_download_quota.py` excluded from this environment's full run because `werkzeug.test` is unavailable in the builder; not counted as passing.
- Native/JavaScript Node test suite: **98 passed**.
- Python compilation: PASS.
- Termux shell installer syntax (`bash -n`): PASS.
- New regressions cover Android app-private sandbox acceptance, rejection of shared-storage keys, rejection of a permissive package root, and preservation of platform context during setup-time validation.

No external browser push delivery was performed in the build environment. This release fixes the operator provisioning gate; actual notification delivery still requires a registered browser subscription and a live provider request.

## Security boundary

The exception is intentionally narrow. It does not weaken VPS permissions and does not accept shared storage. A Termux package-private home is isolated by Android's per-application UID sandbox; unrelated applications cannot traverse the package data directory. The same VAPID keypair is preserved during the repair.
