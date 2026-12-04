#!/data/data/com.termux/files/usr/bin/bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ -z "${PREFIX:-}" || "$PREFIX" != *com.termux* ]]; then
  echo "This installer must run inside Termux. No changes were made."
  exit 2
fi

PYTHON_BIN="${PYTHON_BIN:-python}"
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "Python was not found in Termux. No changes were made."
  exit 2
fi

"$PYTHON_BIN" - <<'PY'
import platform, sys
if sys.version_info < (3, 10):
    raise SystemExit("Web Push requires Python 3.10 or newer.")
if platform.machine().lower() not in ("aarch64", "arm64"):
    raise SystemExit("This profile targets Termux ARM64 (aarch64). Use requirements-webpush.txt for other systems.")
print(f"Termux Web Push profile: Python {sys.version_info.major}.{sys.version_info.minor}, {platform.machine()}")
PY

# aiohttp is imported by pywebpush even when NESS uses its synchronous requests
# sender. Force documented pure-Python implementations so this profile does
# not need to compile C extensions on Android. It trades some speed for lower
# build complexity; the dispatcher is deliberately low-volume and bounded.
export AIOHTTP_NO_EXTENSIONS=1
export MULTIDICT_NO_EXTENSIONS=1
export YARL_NO_EXTENSIONS=1
export PROPCACHE_NO_EXTENSIONS=1

# frozenlist uses the PEP 517 pure-python build setting rather than an env flag.
"$PYTHON_BIN" -m pip install \
  --no-binary=frozenlist \
  --config-settings=pure-python= \
  "frozenlist>=1.1.1"

# Build only the packages whose maintainers document pure-Python fallbacks.
"$PYTHON_BIN" -m pip install \
  --no-binary=aiohttp,multidict,yarl,propcache \
  "aiohttp>=3.13,<4"

"$PYTHON_BIN" -m pip install -r requirements-webpush-termux.txt

"$PYTHON_BIN" scripts/check_webpush_runtime.py --imports-only

# Installation alone does not activate push. Provision the shared VAPID keys,
# encrypted-subscription storage key and .env switch in one explicit operator
# step. The wizard is idempotent and never rotates existing key material.
if [[ "${NESS_SKIP_WEBPUSH_SETUP:-0}" == "1" ]]; then
  echo "Web Push dependencies installed. Operator provisioning was explicitly skipped."
  echo "Later run: python scripts/setup_webpush.py --interactive"
elif [[ -t 0 && -f .env ]]; then
  "$PYTHON_BIN" scripts/setup_webpush.py --interactive
else
  echo "Web Push dependencies installed. Operator provisioning is still required."
  echo "Run from the project root: python scripts/setup_webpush.py --interactive"
fi
