# NESS SUITE — M5.3.1.7
## Production Runtime Hardening, Off-site Backup Assurance & Recovery

**Release state: SOURCE HARDENING COMPLETE / PRODUCTION BLOCKED**  
**Baseline:** M5.3.1.6 — Native Release Qualification & Runtime Assurance  
**Date:** 2026-11-30

---

## 1. Executive decision

NESS SUITE is **not production-ready yet**. M5.3.1.7 closes an important operational gap by adding authenticated off-host backup replication, byte-level remote verification, a serialized backup-marker protocol, a fail-fast backup cycle, and an off-site recovery command. The production preflight remains deliberately fail-closed.

This release does not claim that a real rclone provider, production host, public DNS/TLS, SMTP ingress, FCM/APNs, Android device, or iPhone has been qualified. No production credentials were present in the execution environment and no live provider operation was performed.

## 2. New capability: encrypted off-site backup

### 2.1 End-to-end cycle

`scripts/backup_cycle.sh` executes exactly this order:

1. `scripts/backup_database.py backup` — SQLite online snapshot, AES-256-GCM encryption, authenticated metadata and local integrity verification.
2. `scripts/backup_offsite.py sync-latest` — re-authenticate the local backup, copy ciphertext with `rclone copyto --immutable`, then compare remote and local bytes with `rclone check --download`.
3. `scripts/backup_database.py prune --retain-days 30` — remove old local backup files only after remote verification has succeeded.

The shell script uses `set -euo pipefail`. A failed local backup or failed remote copy/check stops the cycle before retention pruning. A new local marker explicitly starts with `offsite_verified=false` and no off-site digest. Readiness remains blocked until a matching remote byte comparison has completed.

### 2.2 Marker concurrency control

`scripts/backup_lock.py` serializes transitions on `.ness-backup.lock` using `flock(LOCK_EX)`. Lock file constraints include `O_NOFOLLOW`, exact mode `0600`, regular-file type, single hard link, and service-account ownership.

Local marker creation and remote attestation use the same lock. Off-site publication re-reads the current marker under lock and compares backup filename, local SHA-256, and verification state. If a newer local backup replaced the marker while the previous backup was being uploaded, the stale worker cannot attest the old backup as the current latest backup. The operator must retry the backup cycle for the newer snapshot.

### 2.3 Remote integrity and trust boundary

The remote object is only marked verified after `rclone check --download` succeeds and the local ciphertext digest is unchanged after the copy/check window. `rclone` is invoked as an argument array without a shell; output and credentials are suppressed from service logs.

The tool never purges or deletes remote objects and uses `--immutable` on the copy operation. **This does not by itself create provider-enforced immutability.** Production storage must separately enforce appropriate least-privilege credentials, versioning/retention, and provider-side object lock where supported. Those provider-side settings were not available for inspection and are not certified by this release.

The rclone configuration must be an absolute regular non-symlink file with exact mode `0600`, readable by the service account. Its path is configured using `NESS_RCLONE_CONFIG`; the remote root is configured using `NESS_BACKUP_OFFSITE_REMOTE`.

## 3. Off-site recovery procedure

New capability: `scripts/backup_offsite.py restore-offsite`.

It accepts only a strictly formatted NESS backup filename, downloads that object into a fresh private temporary directory below the designated restore directory, checks that the downloaded object is a regular single-link file, applies mode `0600`, then calls the authenticated restore path. The restore path verifies AES-256-GCM authentication, authenticated database size and SHA-256 metadata, and SQLite `PRAGMA integrity_check` before publishing the database. It never overwrites an existing destination.

Example (run as the dedicated service account, using the installed virtual environment):

```bash
install -d -m 0700 /srv/ness-recovery
/opt/ness-suite/.venv/bin/python /opt/ness-suite/scripts/backup_offsite.py \
  restore-offsite ness-suite-YYYYMMDDTHHMMSSZ-xxxxxxxx.nessbak \
  --output /srv/ness-recovery/ness-recovered.sqlite3
```

The command loads the protected installation `.env` through `python-dotenv`; do not source `.env` as a shell script and do not put encryption keys on the command line. The restore destination must be an absolute, new path in a non-symlink directory with exact mode `0700`. The key is the externally backed-up `NESS_BACKUP_ENCRYPTION_KEY`; loss of that key makes authenticated backup recovery impossible.

A recovery drill must be completed before production approval: restore a real object from the configured remote provider to a clean recovery directory, verify SQLite integrity, then perform an application-level consistency check on a staging copy. No such live restore drill has been performed in this environment.

## 4. Readiness gate

`scripts/backup_health.py` requires both a recent verified local backup and a recent off-site attestation with a matching digest and expected configured remote prefix. The check stays O(1) on the readiness endpoint. It intentionally relies on the backup writer having performed authenticated local verification and the off-site writer having completed byte-level remote verification; it does not re-download/re-hash remote objects on every HTTP health probe.

`/health/ready` therefore remains unavailable when off-site backup configuration is absent, stale, or unverified. Liveness and readiness remain distinct.

## 5. Production deployment hardening

Both deployment paths have been updated to require:

- a configured off-site rclone remote and a private rclone config;
- an available `rclone` binary;
- the sequential `backup_cycle.sh` service rather than independent local-only backup and prune commands;
- a successful initial backup cycle before the deployment can be considered successful;
- strict systemd service sandboxing and explicit write paths;
- no `EnvironmentFile=` parsing of application `.env` values; application processes load `.env` through `python-dotenv`.

The user-systemd deployment additionally requires an active systemd user manager and `loginctl` linger. It does not silently fall back to `tmux`, `nohup`, or an unmanaged background process.

The VPS deployment requires the off-site configuration before it can enable the backup service. The operator must provision the rclone remote configuration securely before running the deployment script.

## 6. Secrets, filesystem and repository controls

The existing fail-closed production preflight now checks exact private permissions and off-site backup prerequisites. Production `.env` is mode `0600`; private data directories are mode `0700`; database files are mode `0600`; backup data is required to reside on a distinct storage device from the database; rclone configuration is mode `0600` and non-symlinked.

The source audit is clean for the current source tree. `.gitignore` exclusions protect local secrets, cloud credentials, native signing artifacts, runtime databases, backups, caches, and generated build output. `.gitignore` does not remove secrets already tracked or erase them from previous Git commits. A real repository's index and history still require a separate operator-side audit; the current environment did not contain the project's actual `.git` directory.

## 7. Verification performed

- Python: `377 passed, 2 skipped`, plus `79` subtests. The test invocation explicitly excluded `tests/test_burn_download_quota.py` because `werkzeug.test` is absent from this environment. Two skips and two warnings were reported by pytest.
- Node: `98 passed, 0 failed, 0 skipped`.
- Targeted backup/runtime/deployment contracts: `37 passed`.
- New off-site recovery tests cover a successful restore, destination non-overwrite, bad-key authentication failure, cleanup of staging, invalid filenames, and unsafe destination permissions.
- `python -m py_compile app.py burn.py config.py scripts/*.py`: PASS.
- `bash -n scripts/deploy-user.sh scripts/deploy-vps.sh scripts/backup_cycle.sh`: PASS.
- Deployment source audit: HEALTHY, 326 source files scanned, zero findings.
- Local production preflight: BLOCKED, 23 blockers and 6 degraded checks. This is a local environment snapshot, not a claim that a specific external production host has been inspected.

## 8. Explicit limitations

Not performed:

- deployment to the real VPS or production host;
- live DNS, MX, TLS, SMTP ingress or outbound mail test;
- actual xPub/explorer and NCH chain connectivity validation;
- actual rclone remote upload, remote byte check, provider retention/object-lock inspection, or restore drill;
- real FCM/APNs provider send/receive;
- Android Gradle build, signing, or Android 10 physical qualification;
- Xcode build/signing or physical iPhone qualification;
- the 39 physical runtime scenarios established by M5.3.1.6 (still 0/39 proven here);
- scan of the real repository's Git object history.

## 9. Release conclusion

M5.3.1.7 strengthens the source and deployment mechanics required for production operations, especially backup recovery and fail-closed readiness. It is not a production certification. **Production remains BLOCKED until the actual deployment environment is provisioned, the preflight passes there, a real remote backup and restore drill succeeds, real provider/device paths are qualified, and the release gates are backed by evidence.**

## 8. Repository hygiene finding corrected during release packaging

The final packaging audit found that the broad `.gitignore` rule `*_backup*` also ignored legitimate source files named `tests/test_backup_database.py`, `tests/test_backup_health.py`, and `tests/test_backup_offsite.py`. This was a real quality defect: backup implementation tests could silently disappear from a `git add -A` release. The pattern has been narrowed to backup directories (`*_backup/`), and `scripts/package.py` has been corrected to use the same directory-only intent. A regression test now proves that backup-named Python source files remain packageable while generated backup directories remain excluded. The three previously omitted tests are present in this release archive.

## 9. Baseline inventory and preservation

Compared with the M5.3.1.6 archive: 309 baseline files, 10 modified files, 16 newly tracked files, and zero deletions. The final Git-staged source archive contains 325 files. The packaging run uses an isolated temporary Git repository and packages only the paths actually accepted by `git add -A`; it excludes `.git`, local caches, credentials, runtime databases and generated native artifacts. POSIX executable mode is preserved for `scripts/backup_cycle.sh`.
