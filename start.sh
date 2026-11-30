#!/bin/sh
# NESS Suite - start (Linux, macOS, BSD). Usage: ./start.sh [--background] [--no-browser]
cd "$(dirname "$0")" || exit 1
for py in python3 python; do
  if command -v "$py" >/dev/null 2>&1 &&
     "$py" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
    exec "$py" scripts/launch.py start "$@"
  fi
done
echo "[ness] Python 3.10 or newer is required (Debian/Ubuntu: sudo apt install python3 python3-venv)" >&2
exit 1
