# M5.3.1.17 — Optional Dependencies, Termux xPub Backend & Customer Error Privacy

## Release intent

This release keeps optional capabilities from blocking unrelated NESS Suite products and prevents internal payment diagnostics from leaking into customer-facing notifications, page messages, or browser console output.

## Customer-facing payment errors

Payment-intent failures return one neutral message to end users: `We couldn't prepare your payment right now. Please try again shortly.` The API does not return internal error codes, exception text, source endpoint details, database errors, wallet identifiers, or chain configuration. Server logs retain a random diagnostic reference and bounded internal context (product surface, stable code, exception class and cause class). Raw exception messages are not copied to the diagnostic line.

HTTP 429 remains distinct and uses a neutral retry instruction. Technical codes such as `treasury_xpub_missing`, `chain_source_unavailable`, and SQLite lock causes remain operator-side only.

## Optional dependency policy

The base runtime does not require `bip_utils` or `pywebpush`.

- xPub is optional until `NCH_XPUB_ENABLED=1`. When enabled, the runtime requires `bip_utils==2.9.3` and a usable secp256k1 backend.
- Browser Web Push is optional until the VAPID transport is configured. Missing `pywebpush` must not block payment intents, ordinary notifications, or startup of unrelated products.
- The launcher checks core dependencies separately from optional capabilities. Optional dependency warnings are operator-terminal output only; they are never sent to end users.

## Termux / Android ARM64 xPub backend

The user's Termux inventory reported Python 3.13.13 / aarch64, with `bip_utils` present but `coincurve` and `ecdsa` absent. The presence of the top-level `bip_utils` package does not prove secp256k1 derivation is available.

`bip_utils` uses `coincurve` by default for secp256k1 and documents a pure-Python `ecdsa` backend by setting `EccConf.USE_COINCURVE=False`. The project now includes:

- `requirements-xpub-termux.txt`: installs only the pure-Python `ecdsa` backend when `bip_utils==2.9.3` is already installed.
- `scripts/configure_xpub_backend.py`: detects the available backend, backs up `bip_utils/ecc/conf.py` once, and changes `USE_COINCURVE` to `False` for the ecdsa backend. It never reads or modifies wallet material.
- `nch_xpub.xpub_backend_status()`: checks the actual backend, not just `find_spec("bip_utils")`.
- Runtime and production preflight gates: xPub allocations remain fail-closed until the package and secp256k1 backend are ready.

Termux procedure, using the same Python interpreter as Flask/NESS Suite:

```bash
python -m pip install -r requirements-xpub-termux.txt
python scripts/configure_xpub_backend.py
python scripts/configure_xpub_backend.py --check-only
python scripts/validate_nch_xpub.py
```

Restart NESS Suite after backend configuration. The configurator keeps the original ECC configuration in `conf.py.ness-backup`. If `coincurve` is already available, the configurator keeps the default backend and makes no change.

Do not install or compile `coincurve` on Termux for this profile. Do not install `pywebpush` to repair payment intents; it is unrelated. Install `requirements-webpush.txt` only if browser Web Push delivery is configured.

## Verification boundary

Automated tests cover customer error redaction, optional dependency gating, Termux backend selection/configuration, xPub validator input behavior, and the rest of the collectable Python suite. They do not prove that the user's real Account xPub matches the wallet's first three receiving addresses. That validation must run in the user's Termux runtime after the ecdsa backend is configured. No real NCH transfer or live explorer settlement was performed as part of this source qualification.

The isolated build environment lacks Flask/Werkzeug (`werkzeug.test`), `bip_utils`, `ecdsa`, `coincurve`, and `pywebpush`. Consequently, `tests/test_burn_download_quota.py` was excluded from the full Python run because it could not be collected; the xPub backend was validated through deterministic unit contracts, not live derivation in this environment.

## External technical reference

The `bip_utils` 2.9.3 documentation identifies `coincurve` as the default secp256k1 backend and `ecdsa` as its pure-Python alternative, selectable with `EccConf.USE_COINCURVE=False`: https://pypi.org/project/bip-utils/2.9.3/ and https://github.com/ebellocchia/bip_utils.
