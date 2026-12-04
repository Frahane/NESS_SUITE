# NESS SUITE M5.3.1.17 — Optional Dependency Control & User Error Privacy

**Date:** 2026-12-01  
**Baseline:** M5.3.1.16  
**Status:** Source delivery qualified; wallet/runtime acceptance remains operator-side.

## What changed

1. Payment-intent failures shown to end users are reduced to one neutral, non-technical message. Internal failure codes, exception descriptions, storage details, endpoint information, and wallet configuration do not enter customer responses or browser console output. Server logs retain a random diagnostic reference and bounded internal classifications.
2. Optional dependencies are separated from the base application. Missing `pywebpush` does not block payment intents or general application startup when browser Web Push is not configured.
3. xPub capability checks require more than the presence of `bip_utils`: the runtime must have an operational secp256k1 backend.
4. A Termux profile adds pure-Python `ecdsa` without requiring a `coincurve` native build. `scripts/configure_xpub_backend.py` safely backs up `bip_utils/ecc/conf.py` once and selects `EccConf.USE_COINCURVE=False`.
5. The validator checks the secp256k1 backend before prompting for wallet material. The standard path still asks only for the Account xPub; branch xPubs remain optional.
6. Launcher and production preflight keep xPub fail-closed when its backend is not ready, without disabling unrelated products.

## Termux procedure

User-reported environment: Python 3.13.13, aarch64, `bip_utils` installed, `pywebpush`, `ecdsa`, and `coincurve` missing.

With the same interpreter used by Flask/NESS Suite:

```bash
python -m pip install -r requirements-xpub-termux.txt
python scripts/configure_xpub_backend.py
python scripts/configure_xpub_backend.py --check-only
python scripts/validate_nch_xpub.py
```

`requirements-xpub-termux.txt` installs only `ecdsa>=0.18,<0.20`, assuming `bip_utils==2.9.3` is already installed. The configurator keeps `conf.py.ness-backup` next to the installed `bip_utils/ecc/conf.py`. Restart the application after configuring the backend.

`pywebpush` is unrelated to xPub and payment-intent creation. Install `requirements-webpush.txt` only when browser Web Push credentials and transport are configured.

## Qualification performed

- Python: **516 passed, 9 skipped, 79 subtests passed**.
- `tests/test_burn_download_quota.py` excluded from this run because the isolated build environment lacks `werkzeug.test`; this is not counted as passed.
- JavaScript: **10 test scripts passed**; all modified JavaScript files passed `node --check`.
- Python compilation: passed for changed modules and scripts.
- ZIP integrity: verified with `zip -T`.

The isolated build environment does not include the user's Termux `bip_utils`, `ecdsa`, or `coincurve` packages. The backend selector and configuration logic were tested with deterministic fixtures, but this release does not claim a real xPub derivation against the user's wallet. No live NCH transfer or explorer settlement was performed.

## External reference

The `bip_utils` 2.9.3 documentation states that `coincurve` is the default secp256k1 backend and that `ecdsa` is a pure-Python alternative selected by setting `EccConf.USE_COINCURVE=False`: https://pypi.org/project/bip-utils/2.9.3/ and https://github.com/ebellocchia/bip_utils.
