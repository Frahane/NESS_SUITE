# NESS SUITE M5.3.1.59 — Termux dotenv dependency hotfix

**Date:** 2026-12-10  
**Release class:** dependency and configuration-loading hotfix

## Root cause

M5.3.1.58 documented `python -m pip install -r requirements-xbts-oracle.txt`,
but that optional requirements file contained only `websockets`. The readiness
audit and XBTS probe both call `private_env.load_application_environment()`,
which imports `python-dotenv` to read the project `.env` and protected secret file.
On Termux installations that followed only the documented optional install, both
scripts failed with `ModuleNotFoundError: No module named 'dotenv'`.

## Fixes

1. Added `python-dotenv>=1.0.0` to `requirements-xbts-oracle.txt`, so the exact
   documented install command now installs both required runtime dependencies.
2. Added an actionable missing-dependency error in `private_env.py`.
3. Confirmed `config.py` keeps fail-closed configuration loading: an incomplete
   environment is not silently treated as a valid default configuration.
4. Updated the M5.3.1.58 QA runbook, XBTS operating guide and README.

## Operator action

From the already-open `NESS_SUITE` directory, install the dependency file once:

```bash
python -m pip install -r requirements-xbts-oracle.txt
```

Then run the readiness audit and XBTS probe normally. No `.env`, xPub, private
secret file, database, wallet index or project directory path needs to be changed.
No `cd`, updater CLI or automatic deployment is required.

## Validation

- Python syntax compilation: `private_env.py`, `config.py`, readiness audit and XBTS probe.
- Targeted tests: dotenv merge precedence, protected-secret loading, missing-dependency
  diagnostics and requirements-file contract.
