# NESS SUITE M5.3.1.21 — External Project, Private Secrets

## Deployment invariant

The project directory does **not** need to move into Termux `$HOME`. NESS Suite may remain at `/storage/emulated/0/NESS_SUITE` (or another Android shared-storage project directory). Only sensitive runtime material is kept in the Termux app-private sandbox.

## Configuration model

The project `.env` contains the non-secret public configuration and one pointer:

```dotenv
NESS_PRIVATE_ENV_FILE=/data/data/com.termux/files/home/.config/ness-suite/secrets/ness-suite-secrets.env
NESS_VOIP_WEB_PUSH_ENABLED=1
NESS_VOIP_VAPID_PUBLIC_KEY=<public-vapid-key>
NESS_VOIP_VAPID_SUBJECT=mailto:operator@example.com
```

The protected file contains only the Web Push secrets:

```dotenv
NESS_VOIP_VAPID_PRIVATE_KEY=/data/data/com.termux/files/home/.config/ness-suite/secrets/ness-voice-vapid-private.pem
NESS_VOIP_PUSH_STORAGE_KEY=<32-byte-base64url-key>
```

On Termux, both the protected dotenv and VAPID PEM must be under the actual `$HOME` belonging to the Termux package UID. Shared storage paths are rejected even if `chmod` appears to report `0600`.

On VPS/Linux, the same code accepts a configured protected dotenv file owned by the service account, mode `0600`, in an owner-only directory. No platform-specific source-code edit is required.

## Migration from M5.3.1.20

Run from the existing project directory. The wizard reads the legacy Web Push values from the project `.env`, validates the VAPID public/private pair, copies the same PEM to the protected directory, writes the storage key to the protected dotenv, then updates the project `.env` atomically. It does not regenerate VAPID material, change the storage key, move the project, or delete the old shared-storage PEM automatically.

```bash
python scripts/setup_webpush.py --interactive
python scripts/check_webpush_runtime.py
```

After READY has been confirmed, remove the old PEM copy from shared storage. Because shared storage may have been indexed or backed up by Android, operators should consider the old exposed copy compromised and schedule VAPID rotation only with a subscription migration plan.

## Runtime loading

`config.py` loads the project `.env`, reads `NESS_PRIVATE_ENV_FILE`, validates the protected file, and injects only its approved secret keys into the process environment. A failure degrades Web Push readiness only; unrelated NESS Suite services continue to boot. The production preflight uses the same loader rules.

## VPS parity

Use the same `NESS_PRIVATE_ENV_FILE` contract. Point it to a service-account-owned private data directory, for example `/opt/ness-suite/data/secrets/ness-suite-secrets.env`, with directory mode `0700` and file mode `0600`. Preserve the file and VAPID PEM across deployments; do not put them in source archives or version control.

## Security scope

This migration moves the two Web Push secrets only. Other active credentials that may already exist in the project `.env` (for example mail, TURN, API peppers, backup keys or wallet-related material) are not silently rewritten by this release. They require a separate inventory and migration plan; this release does not claim that the entire shared-storage `.env` is private.
