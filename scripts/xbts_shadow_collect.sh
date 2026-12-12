#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python3}"
INTERVAL_SECONDS="${NESS_XBTS_SHADOW_INTERVAL_SECONDS:-900}"
DATA_DIR="${NESS_XBTS_SHADOW_DATA_DIR:-${HOME}/.local/share/ness-suite}"
DB_PATH="${NESS_XBTS_SHADOW_DB:-${DATA_DIR}/xbts-pricing-shadow.sqlite3}"
LOG_PATH="${NESS_XBTS_SHADOW_LOG:-${DATA_DIR}/xbts-pricing-shadow.log}"

case "$INTERVAL_SECONDS" in
  ''|*[!0-9]*) echo "Invalid NESS_XBTS_SHADOW_INTERVAL_SECONDS" >&2; exit 2 ;;
esac
if (( INTERVAL_SECONDS < 60 || INTERVAL_SECONDS > 3600 )); then
  echo "Shadow interval must be between 60 and 3600 seconds" >&2
  exit 2
fi

umask 077
mkdir -p "$DATA_DIR"
chmod 700 "$DATA_DIR" 2>/dev/null || true

if [[ ! -f "$ROOT/scripts/xbts_market_probe.py" ]]; then
  echo "Missing scripts/xbts_market_probe.py under $ROOT" >&2
  exit 2
fi

printf 'NESS XBTS shadow collector started\nProject: %s\nInterval: %s seconds\nSQLite: %s\nLog: %s\n' \
  "$ROOT" "$INTERVAL_SECONDS" "$DB_PATH" "$LOG_PATH" | tee -a "$LOG_PATH"
printf 'Stop safely with Ctrl+C. No orders or prices are changed.\n' | tee -a "$LOG_PATH"

while true; do
  printf '\n[%s] Collecting XBTS market snapshots...\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" | tee -a "$LOG_PATH"
  set +e
  "$PYTHON_BIN" "$ROOT/scripts/xbts_market_probe.py" \
    --timeout 15 \
    --db "$DB_PATH" 2>&1 | tee -a "$LOG_PATH"
  result=${PIPESTATUS[0]}
  set -e
  case "$result" in
    0) printf '[%s] OK: both pairs cover the 50 USDT observation depth.\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" | tee -a "$LOG_PATH" ;;
    3) printf '[%s] WARNING: valid API response but insufficient 50 USDT depth on at least one pair.\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" | tee -a "$LOG_PATH" ;;
    2) printf '[%s] ERROR: API/network/schema failure; no observation appended for this run.\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" | tee -a "$LOG_PATH" ;;
    130) exit 130 ;;
    *) printf '[%s] ERROR: probe exited with code %s.\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$result" | tee -a "$LOG_PATH" ;;
  esac
  sleep "$INTERVAL_SECONDS"
done
