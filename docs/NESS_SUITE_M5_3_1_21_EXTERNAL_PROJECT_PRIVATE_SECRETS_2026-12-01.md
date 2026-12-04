# NESS SUITE M5.3.1.21 — External Project, Private Secrets

**Release:** M5.3.1.21  
**Date:** 2026-12-01  
**Scope:** Termux shared-storage project support, Web Push secret separation, VPS parity.

## User constraint honored

The project is not moved. It may remain at `/storage/emulated/0/NESS_SUITE`, including its code, assets, templates, tests and project `.env`.

The release corrects the earlier operational mistake of requiring the entire project to move into Termux `$HOME`. Only the two Web Push secret values are migrated to Termux's app-private storage:

- `NESS_VOIP_VAPID_PRIVATE_KEY`
- `NESS_VOIP_PUSH_STORAGE_KEY`

The VAPID public key, VAPID subject, enable flag and the pointer remain in the project `.env`.

## New configuration contract

The project `.env` contains:

```dotenv
NESS_PRIVATE_ENV_FILE=/data/data/com.termux/files/home/.config/ness-suite/secrets/ness-suite-secrets.env
NESS_VOIP_WEB_PUSH_ENABLED=1
NESS_VOIP_VAPID_PUBLIC_KEY=<public-key>
NESS_VOIP_VAPID_SUBJECT=mailto:operator@example.com
```

The protected dotenv file contains:

```dotenv
NESS_VOIP_VAPID_PRIVATE_KEY=/data/data/com.termux/files/home/.config/ness-suite/secrets/ness-voice-vapid-private.pem
NESS_VOIP_PUSH_STORAGE_KEY=<32-byte-base64url-key>
```

`config.py` now loads the project `.env`, validates and loads the protected dotenv through `private_env.py`, then exposes the approved values to existing application modules without changing their environment-variable contracts. The Web Push runtime requires the protected dotenv pointer on Android/Termux. Production preflight follows the same rules.

A failure in the private Web Push dotenv degrades Web Push readiness only; it does not prevent unrelated NESS Suite services from booting.

## Migration behavior

Run the wizard from the current project directory. It reads the old Web Push values from the existing `.env`, validates that the current VAPID PEM matches the configured public key, copies the same PEM into the private Termux/VPS secrets directory, preserves the existing 32-byte storage key, writes the protected dotenv atomically, and strips the two secret values from the project `.env` while adding `NESS_PRIVATE_ENV_FILE`.

It does not move the project, rotate VAPID, regenerate the storage key, or automatically delete the old PEM copy. The old shared-storage PEM is retained until the operator confirms runtime readiness and removes the obsolete copy manually.

Commands, from the existing `/storage/emulated/0/NESS_SUITE` directory:

```bash
python scripts/setup_webpush.py --interactive
python scripts/check_webpush_runtime.py
```

Then restart Flask from the same existing project directory.

## VPS behavior

The same code and environment-variable contract works on VPS. Set `NESS_PRIVATE_ENV_FILE` to a service-readable protected file under the unit's writable `data` area, for example:

`/opt/ness-suite/data/secrets/webpush/ness-suite-secrets.env`

The parent directory must be owner-only (`0700`); the protected dotenv and PEM must be owner-only (`0600`). This path is outside `/root` and `/home`, respecting the systemd `ProtectHome=true` sandbox. No source-code branch or patch is needed for VPS.

## Security scope and caveats

This release migrates only the two Web Push secrets. It does not claim that every other active credential in a shared-storage `.env` is protected. Other application secrets (SMTP, TURN, API peppers, backup encryption, wallet privacy material, etc.) require their own inventory and controlled migration plan.

The prior PEM copy is not automatically deleted because deletion must not happen before the migrated keypair and runtime are proven valid. After `Web Push: READY`, remove the old PEM from shared storage. Since it was previously in shared storage, an operator may choose an explicit VAPID rotation only with a browser re-subscription plan.

## Qualification results

- Python: **546 passed, 9 skipped, 79 subtests passed**.
- `tests/test_burn_download_quota.py` could not be collected in this audit environment because `werkzeug.test` is unavailable; it is excluded from the Python count and is not declared passed.
- Native/Node suite: **98/98 passed**.
- Python compilation: passed.
- Test coverage includes shared project path preservation, VAPID keypair-preserving migration, removal of Web Push secrets from project `.env`, protected dotenv loading, Termux sandbox acceptance/rejection, and production preflight loading.

No live Android handset, external browser push endpoint or live VPS was available for this source audit. Real delivery still requires a Termux restart, browser subscription and provider round-trip test.
