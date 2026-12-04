# NESS SUITE — M5.3.1.19
## Web Push Operator Provisioning, Device Settings Readiness & VPS Parity

**Date:** 2026-12-01  
**Baseline:** M5.3.1.18  
**Status:** Source delivered; live browser delivery still requires operator provisioning and device acceptance.

## Executive result

The reported Device Settings state was the expected fail-closed result of an incomplete operator configuration, not a browser permission defect. The Termux installer installed the Web Push dependency stack but did not create VAPID credentials, did not create the separate subscription-storage key, and did not enable `NESS_VOIP_WEB_PUSH_ENABLED`. The checked-in `.env.example` explicitly defaults that switch to `0`, while all VAPID values are blank. Consequently `/api/notifications/config` returned `supported: false`; the browser UI correctly kept service-selection checkboxes disabled and did not request a browser notification permission.

M5.3.1.19 adds a single, repeatable operator provisioning flow. It generates a VAPID P-256 keypair and a separate 32-byte storage key, writes the five relevant environment values to `.env` atomically, protects the private PEM and `.env` permissions, enables the shared transport, verifies the exact resulting configuration, and requires a process restart. The wizard is idempotent and refuses partial material or silent key rotation.

## Implementation

### 1. `scripts/setup_webpush.py`

- First-time generation of VAPID P-256 material and a separate 256-bit base64url subscription-encryption key.
- Stores the VAPID PEM outside the project tree by default, under `~/.config/ness-suite/secrets`.
- Creates secret directories with mode `0700`, private PEM with mode `0600`, and `.env` with mode `0600`.
- Writes `NESS_VOIP_WEB_PUSH_ENABLED=1`, VAPID public key, private-key path, operator `mailto:` subject and storage key in one atomic `.env` replacement.
- Preserves unrelated settings and comments, normalizes duplicate managed keys, rejects symlink `.env` files, and refuses to overwrite an existing key file.
- Idempotently reuses complete configured material; refuses partial existing material and never silently rotates it.
- Checks for process-level environment overrides which would supersede the `.env` values.
- Imports the actual `pywebpush` synchronous sender and runs `webpush_runtime_status()` against the exact values written before reporting READY.
- Does not print VAPID private material or the subscription-storage key.

### 2. Termux installer

`scripts/install_webpush_termux.sh` now opens the operator provisioning wizard after the pure-Python Web Push dependencies pass the import check. `NESS_SKIP_WEBPUSH_SETUP=1` explicitly skips provisioning and prints the later command. Non-interactive sessions do not prompt and receive the manual setup command.

For the existing Termux installation, where the dependency installation already completed, the operator can run directly:

```bash
python scripts/setup_webpush.py --interactive
```

### 3. Device Settings UX

- Service checkboxes remain disabled until the backend has a verified, enabled Web Push transport and returns its public VAPID key. This fail-closed rule is retained; users cannot opt in to a transport that cannot deliver.
- Unconfigured/temporarily unavailable states use user-facing language and no longer expose low-level server exception text.
- Shared runtime JavaScript cache version is incremented from `v=12` to `v=13` in all templates so stale browser caches do not retain the old message handling.
- Once the server returns `supported: true`, checkboxes become selectable; the user can choose products and explicitly enable alerts. Browser permission is still requested only after that deliberate action.

### 4. NESS Voice relationship

The VAPID transport and sender readiness are shared by NESS Suite service alerts and NESS Voice incoming-call wake-up alerts. Their subscriptions, registration flows and user consents remain independent. Configuring the operator transport does not silently subscribe a browser or opt any service in; the user must explicitly enable general service alerts in Device Settings and call alerts separately in NESS Voice.

### 5. VPS parity

No VPS-specific application patch is required. Use the same source archive and setup tool:

```bash
sudo /opt/ness-suite/.venv/bin/pip install -r /opt/ness-suite/requirements-webpush.txt
sudo install -d -o ness -g ness -m 700 /opt/ness-suite/data/secrets/webpush
sudo -u ness -H /opt/ness-suite/.venv/bin/python /opt/ness-suite/scripts/setup_webpush.py \
  --dotenv /opt/ness-suite/.env \
  --subject mailto:ops@your-domain.example \
  --private-key-dir /opt/ness-suite/data/secrets/webpush
sudo -u ness -H /opt/ness-suite/.venv/bin/python /opt/ness-suite/scripts/check_webpush_runtime.py
sudo systemctl restart ness-suite
```

Replace the service account, installation path and operator contact as appropriate. The system VPS unit uses `ProtectHome=true`, so the VAPID PEM must not be placed under `/root` or `/home`; the recommended path is under the service-owned `$INSTALL_DIR/data`, which is already writable/readable by the unit's sandbox policy. The `.env` file must remain owned and readable only by the service account.

For a database migration from Termux to VPS, preserve the original VAPID public/private pair and storage key along with the notification database. If new key material is intentionally generated, existing browsers must create fresh subscriptions; old encrypted subscription auth secrets cannot be decrypted using a new storage key.

## Configuration gate

Web Push readiness requires all of the following:

1. `NESS_VOIP_WEB_PUSH_ENABLED=1`.
2. `pywebpush` and its runtime import dependencies are available in the same Python environment that runs the app.
3. Valid VAPID P-256 public key and readable, non-symlink private PEM with restrictive permissions.
4. Public key matches the private key.
5. Valid operator `mailto:` VAPID subject.
6. Separate canonical 32-byte base64url `NESS_VOIP_PUSH_STORAGE_KEY`.

A successful dependency installation alone is not activation. The operator wizard validates the whole configuration and `scripts/check_webpush_runtime.py` reports a secret-safe READY/NOT READY result. After any `.env` change, restart the running Flask/WSGI process.

## Validation

- Python suite: **536 passed, 9 skipped, 79 subtests passed**.
- `tests/test_burn_download_quota.py` excluded from this environment's full run because `werkzeug.test` is not installed in the builder runtime. This is not counted as passing.
- Node test files: **5/5 passed**.
- `node --check static/js/ness-suite-runtime.js`: PASS.
- `bash -n` on shell scripts: PASS.
- Python compilation for modified runtime/setup files: PASS.
- New setup tests cover first-time generation, keypair match, private permissions, `.env` atomic update, idempotency, refusal of partial credentials, invalid contacts, duplicate-key cleanup and symlink rejection.

No external browser push was sent from the build environment. Actual acceptance still requires the operator wizard to report READY, server restart, HTTPS browser subscription, explicit user consent, and a test alert from the live device.

## Files changed

- `scripts/setup_webpush.py` (new)
- `scripts/install_webpush_termux.sh`
- `webpush_runtime.py` unchanged readiness contract; now used by setup verification
- `static/js/ness-suite-runtime.js`
- `templates/*.html` (shared runtime cache version v13)
- `.env.example`
- `README.md`
- `docs/NESS_VOICE_PUSH_OPERATIONS.md`
- `tests/test_webpush_setup.py` (new)
- `tests/test_optional_dependency_policy.py`
- `tests/test_ui_audit_fixes.py`

## Security notes

- Do not include `.env`, VAPID PEM, storage key or browser subscription records in release archives.
- Back up `.env`, VAPID private PEM and notification database as one protected set.
- Do not rotate VAPID or storage keys casually.
- Web Push is a best-effort wake-up transport. It does not provide audio, replace WebRTC, guarantee background wake-up, or prove OS-level display/sound.
